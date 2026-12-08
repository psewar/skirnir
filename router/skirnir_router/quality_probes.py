"""The probe set of the Ollama update quality gate (router 0.61.0, ADR-0176 on this branch): load and check the operator's
file, build each probe's request, and judge the answer with a fixed outcome code.

No state, no network: config.py loads the file with `load` (a bad file refuses the configuration), quality_gate.py runs
the probes. A probe asks a concrete model something with a known result: a tool call with given arguments, no tool call,
or an answer matched by a regular expression, a text, contained texts or a JSON value. Nothing is executed. `fill` puts
deterministic neutral filler before the last message, so a long-context probe needs no real text in the file;
`min_prompt_tokens` makes a probe whose prompt Ollama cut to its context invalid instead of failed.
"""

import copy
import hashlib
import json
import os
import random
import re

import yaml

from . import values
from .outcome import invalid

MAX_FILE_BYTES = 1 << 20
MAX_PROBES = 200
MAX_FILL_CHARS = 200_000
MAX_JUDGE_CHARS = 1 << 16   # an answer is judged on its first 64 Ki characters (limits the work on a long answer)
MAX_JSON_DEPTH = 32         # nesting of a probe's values (tools, options, format, expectations)
MAX_JSON_VALUES = 20_000    # values in one probe, counted with YAML aliases expanded (router 0.62.0)
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
PROBE_KEYS = {"name", "model", "think", "options", "format", "tools", "messages", "fill", "min_prompt_tokens", "expect"}
EXPECT_KEYS = {"tool_call", "no_tool_call", "answer_regex", "answer_equals", "answer_contains", "json_equals"}
ROLES = {"system", "user", "assistant", "tool"}

# Outcome of one probe run. OK and the failures are compared before and after an update; INVALID ones are not judged.
OK = "ok"
NO_CALL = "no_call"                     # a tool call expected, the answer is empty (Ollama's silent loss)
TEXT_NOT_CALL = "text_instead_of_call"  # a tool call expected, the answer is text
WRONG_TOOL = "wrong_tool"
WRONG_ARGUMENT = "wrong_argument"
EXTRA_CALL = "extra_call"               # no tool call expected, the model called one
WRONG_ANSWER = "wrong_answer"
ERROR = "error"                         # the node answered with an error or not at all
FAILURES = (NO_CALL, TEXT_NOT_CALL, WRONG_TOOL, WRONG_ARGUMENT, EXTRA_CALL, WRONG_ANSWER, ERROR)
TRUNCATED = "truncated"                 # fewer prompt tokens arrived than min_prompt_tokens: Ollama cut the prompt
BUDGET = "budget"                       # empty answer at the token limit (thinking used num_predict)
MISSING = "missing_model"               # the node does not have the model
INVALID = (TRUNCATED, BUDGET, MISSING)

WORDS = {
    "de": ("Garten", "Fenster", "Wolke", "Brücke", "Laterne", "Kiesel", "Ufer", "Stunde", "Tafel", "Mantel", "Wiese",
           "Spiegel", "Treppe", "Kerze", "Hafen", "Feder", "Schale", "Pfad", "Glocke", "Rinde", "liegt", "steht", "wartet",
           "glänzt", "ruht", "neben", "unter", "hinter", "ruhig", "alt", "hell", "breit", "schmal", "weich", "und", "doch",
           "dort", "heute", "selten", "immer"),
    "en": ("garden", "window", "cloud", "bridge", "lantern", "pebble", "shore", "hour", "table", "coat", "meadow",
           "mirror", "stair", "candle", "harbour", "feather", "bowl", "path", "bell", "bark", "lies", "stands", "waits",
           "shines", "rests", "beside", "under", "behind", "quiet", "old", "bright", "wide", "narrow", "soft", "and", "yet",
           "there", "today", "rarely", "always"),
}


def _json_only(v, depth=0, seen=None):
    """Plain JSON (a mapping with text keys, a list, a text, a finite number, true/false, null): YAML also gives dates
    and other types that a request body cannot carry and an answer can never equal. At most MAX_JSON_DEPTH levels deep
    and MAX_JSON_VALUES values: a YAML alias repeats a value without repeating its text, so a few lines could stand for
    more values than the digest and the request bodies can be built from."""
    seen = [0] if seen is None else seen
    seen[0] += 1
    if depth > MAX_JSON_DEPTH or seen[0] > MAX_JSON_VALUES:
        return False
    if v is None or isinstance(v, (str, bool, int)):
        return True
    if isinstance(v, float):
        return values.finite(v)
    if isinstance(v, list):
        return all(_json_only(x, depth + 1, seen) for x in v)
    if isinstance(v, dict):
        return all(isinstance(k, str) and _json_only(x, depth + 1, seen) for k, x in v.items())
    return False


def _int(x, low, high):
    return isinstance(x, int) and not isinstance(x, bool) and low <= x <= high


def _problem(index, name, message):
    where = f"probe {name!r}" if name else f"probe #{index + 1}"
    return invalid(f"modes.ollama_update.quality_probes: {where}: {message}")


def _check_expect(exp, has_tools):
    """None for a valid `expect`, else the message."""
    if not isinstance(exp, dict) or not exp:
        return "expect must be a non-empty mapping"
    if set(exp) - EXPECT_KEYS:
        return f"expect: unknown keys {sorted(set(exp) - EXPECT_KEYS)}"
    if "tool_call" in exp:
        tc = exp["tool_call"]
        if len(exp) > 1:
            return "expect: tool_call stands alone"
        if not has_tools:
            return "expect.tool_call needs tools"
        if not isinstance(tc, dict) or not isinstance(tc.get("name"), str) or not tc["name"] or set(tc) - {"name", "arguments"}:
            return "expect.tool_call must be {name, arguments?}"
        if "arguments" in tc and not isinstance(tc["arguments"], dict):
            return "expect.tool_call.arguments must be a mapping"
        return None
    if "no_tool_call" in exp and exp["no_tool_call"] is not True:
        return "expect.no_tool_call must be true"
    if "answer_regex" in exp:
        if not isinstance(exp["answer_regex"], str) or not exp["answer_regex"]:
            return "expect.answer_regex must be a text"
        try:
            re.compile(exp["answer_regex"])
        except re.error:  # exception-ok: re.compile is the only full check of a regular expression
            return "expect.answer_regex is not a valid regular expression"
    if "answer_equals" in exp and not isinstance(exp["answer_equals"], str):
        return "expect.answer_equals must be a text"
    if "answer_contains" in exp:
        c = exp["answer_contains"]
        if not isinstance(c, list) or not c or not all(isinstance(s, str) and s for s in c):
            return "expect.answer_contains must be a non-empty list of texts"
    return None


def _check_probe(p, index):
    """The probe as a dict with its defaults, or a Problem."""
    if not isinstance(p, dict):
        return _problem(index, None, "must be a mapping")
    name = p.get("name")
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        return _problem(index, None, "name: 1 to 64 of A-Z a-z 0-9 . _ - expected")
    if set(p) - PROBE_KEYS:
        return _problem(index, name, f"unknown keys {sorted(set(p) - PROBE_KEYS, key=str)}")   # YAML keys need not be texts
    if not _json_only(p):
        return _problem(index, name, f"only JSON values, up to {MAX_JSON_DEPTH} levels deep and {MAX_JSON_VALUES} in all, "
                                     "expected (quote dates, times and other special YAML values)")
    if not isinstance(p.get("model"), str) or not p["model"] or len(p["model"]) > 200:
        return _problem(index, name, "model: a concrete model name expected")
    if not isinstance(p.get("think"), bool):
        return _problem(index, name, "think: true or false expected (each probe says it)")
    options = p.get("options", {})
    if not isinstance(options, dict):
        return _problem(index, name, "options must be a mapping")
    if "format" in options:
        return _problem(index, name, "format is a probe key, not an option")
    fmt = p.get("format")
    if fmt is not None and fmt != "json" and not isinstance(fmt, dict):
        return _problem(index, name, 'format: "json" or a JSON Schema expected')
    tools = p.get("tools")
    if tools is not None and (not isinstance(tools, list) or not all(isinstance(t, dict) for t in tools)):
        return _problem(index, name, "tools must be a list of mappings")
    msgs = p.get("messages")
    if (not isinstance(msgs, list) or not msgs
            or not all(isinstance(m, dict) and m.get("role") in ROLES and isinstance(m.get("content"), str) for m in msgs)):
        return _problem(index, name, "messages: a non-empty list of {role, content} expected")
    fill = p.get("fill")
    if fill is not None:
        if (not isinstance(fill, dict) or set(fill) - {"chars", "seed", "lang"} or not _int(fill.get("chars"), 1, MAX_FILL_CHARS)
                or not _int(fill.get("seed", 0), 0, 2 ** 31) or fill.get("lang", "de") not in WORDS):
            return _problem(index, name, f"fill: {{chars: 1..{MAX_FILL_CHARS}, seed?, lang?: de|en}} expected")
    if "min_prompt_tokens" in p and not _int(p["min_prompt_tokens"], 1, 10_000_000):
        return _problem(index, name, "min_prompt_tokens: a positive whole number expected")
    message = _check_expect(p.get("expect"), bool(tools))
    if message:
        return _problem(index, name, message)
    return {**p, "options": options}


def load(path):
    """{"probes": [...], "digest": "<12 hex>", "path": path} from the operator's YAML file ({probes: [...]}), or a Problem.
    The digest names the probes the file defines (their checked values as canonical JSON: sorted keys, no spaces), so a
    baseline is only compared with results of the same probes, while a comment, the key order or the YAML layout leaves
    it as it is (router 0.62.0; before, the file's bytes counted, and a comment made the next result probes_changed)."""
    where = "modes.ollama_update.quality_probes"
    if not os.path.isfile(path):
        return invalid(f"{where}: no file at {path}")
    if os.path.getsize(path) > MAX_FILE_BYTES:
        return invalid(f"{where}: {path} is larger than {MAX_FILE_BYTES} bytes")
    try:
        with open(path, "rb") as f:
            raw = f.read(MAX_FILE_BYTES + 1)
        doc = yaml.safe_load(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError):  # exception-ok: file system and the operator's YAML text
        return invalid(f"{where}: {path} is not readable UTF-8 YAML")
    probes = doc.get("probes") if isinstance(doc, dict) else None
    if not isinstance(probes, list) or not probes or len(probes) > MAX_PROBES:
        return invalid(f"{where}: {{probes: [...]}} with 1 to {MAX_PROBES} probes expected")
    out, names = [], set()
    for i, p in enumerate(probes):
        checked = _check_probe(p, i)
        if not isinstance(checked, dict):
            return checked
        if checked["name"] in names:
            return _problem(i, checked["name"], "name used twice")
        names.add(checked["name"])
        out.append(checked)
    canonical = json.dumps(out, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return {"probes": out, "digest": hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12], "path": path}


def filler(chars, seed=0, lang="de"):
    """`chars` characters of neutral sentences from a fixed word list, the same for the same seed."""
    rng, words, parts, size = random.Random(seed), WORDS[lang], [], 0
    while size < chars:
        sentence = " ".join(rng.choice(words) for _ in range(rng.randint(6, 12)))
        sentence = sentence[0].upper() + sentence[1:] + ". "
        parts.append(sentence)
        size += len(sentence)
    return "".join(parts)[:chars]


def request_body(p):
    """The /api/chat body of a probe (not streamed). With `fill`, the filler is a user message before the last one."""
    messages = copy.deepcopy(p["messages"])
    if p.get("fill"):
        f = p["fill"]
        messages.insert(len(messages) - 1, {"role": "user", "content": filler(f["chars"], f.get("seed", 0), f.get("lang", "de"))})
    body = {"model": p["model"], "messages": messages, "stream": False, "think": p["think"],
            "options": copy.deepcopy(p["options"]), "keep_alive": "5m"}
    for key in ("tools", "format"):
        if p.get(key) is not None:
            body[key] = copy.deepcopy(p[key])
    return body


def _same(a, b):
    """Argument equality: texts trimmed and without case, numbers as JSON (1 == 1.0), true is not 1."""
    if isinstance(a, str) and isinstance(b, str):
        return a.strip().casefold() == b.strip().casefold()
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b, strict=True))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)
    return a == b


def _arguments(call):
    """The call's arguments as a mapping (Ollama sends a mapping; a JSON text is read too), or None."""
    fn = call.get("function") if isinstance(call, dict) else None
    args = fn.get("arguments") if isinstance(fn, dict) else None
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except (ValueError, RecursionError):  # exception-ok: the model's argument text is untrusted JSON
            return None
    return args if isinstance(args, dict) else None


def _call_name(call):
    fn = call.get("function") if isinstance(call, dict) else None
    return fn.get("name") if isinstance(fn, dict) else None


def _json_equal(text, want):
    try:
        return _same_json(json.loads(text), want)
    except (ValueError, RecursionError):  # exception-ok: the model's answer text is untrusted JSON
        return False


def _same_json(a, b):
    """JSON equality (exact texts, 1 == 1.0, true is not 1)."""
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_same_json(x, y) for x, y in zip(a, b, strict=True))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same_json(a[k], b[k]) for k in a)
    return a == b


def _answer_ok(exp, text):
    folded = text.strip().casefold()
    if "answer_regex" in exp and not re.search(exp["answer_regex"], text.strip(), re.IGNORECASE):
        return False
    if "answer_equals" in exp and folded != exp["answer_equals"].strip().casefold():
        return False
    if "answer_contains" in exp and not all(s.casefold() in folded for s in exp["answer_contains"]):
        return False
    return not ("json_equals" in exp and not _json_equal(text, exp["json_equals"]))


def judge(p, answer):
    """The outcome code of a probe's native /api/chat answer (a dict), see OK, FAILURES and INVALID."""
    if not isinstance(answer, dict) or not isinstance(answer.get("message"), dict):
        return ERROR
    want = p.get("min_prompt_tokens")
    got = answer.get("prompt_eval_count")
    if want and (not _int(got, 0, 10 ** 9) or got < want):
        return TRUNCATED
    msg, exp = answer["message"], p["expect"]
    raw_calls = msg.get("tool_calls")
    calls = [c for c in raw_calls if isinstance(c, dict)] if isinstance(raw_calls, list) else []
    text = msg.get("content")[:MAX_JUDGE_CHARS] if isinstance(msg.get("content"), str) else ""
    at_limit = answer.get("done_reason") == "length"
    if "tool_call" in exp:
        if not calls:
            if text.strip():
                return TEXT_NOT_CALL
            return BUDGET if at_limit else NO_CALL
        named = [c for c in calls if _call_name(c) == exp["tool_call"]["name"]]
        if not named:
            return WRONG_TOOL
        want_args = exp["tool_call"].get("arguments") or {}
        for c in named:
            args = _arguments(c)
            if args is not None and all(k in args and _same(args[k], v) for k, v in want_args.items()):
                return OK
        return WRONG_ARGUMENT
    if exp.get("no_tool_call") and calls:
        return EXTRA_CALL
    if set(exp) - {"no_tool_call"}:
        if not text.strip():
            return BUDGET if at_limit else WRONG_ANSWER
        return OK if _answer_ok(exp, text) else WRONG_ANSWER
    return OK
