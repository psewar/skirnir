#!/usr/bin/env python3
"""Self-test (router 0.61.0, ADR-0176): the Ollama update quality gate.

The spill gate (ADR-0159) holds a rollout when a model needs more system RAM under a new Ollama version; this gate holds
it when a model answers the operator's probes worse. Checked here:
1. the probe file: a valid set loads with a digest; unknown keys, bad expectations, a regex that does not compile,
   duplicate names, missing think, a filler out of bounds, a value that is not plain JSON (a YAML date), a missing or
   oversized file are refused; the configuration resolves a relative path against config.yaml, needs a canary, bounds
   quality_min_lost and the pass budget, and refuses a night window too short for the baseline,
2. the filler is deterministic and the request body puts it before the last message without changing the probe,
3. judge: every outcome code, including the invalid ones (prompt cut to the context, empty answer at the token limit)
   and the Prüfstand's red-green checks: a wrong expectation turns red, a long-context probe with a too small context
   comes out invalid and not as a failure,
4. compare: paired count per model, the hold rule (lost >= min_lost and lost - gained >= min_lost), noisy probes of the
   A/A baseline and probes invalid in the baseline left out; ok twice before and cut or empty at the limit after is lost,
5. the rollout: no canary update without a baseline under the running version, a baseline that does not fit the rest of
   the window does not start, the after pass waits for SETTLE_S, a clean result lets the follower go on, a model that
   answers worse holds every other node (problem ollama_update_quality), a pass past its budget, changed probes and a
   model without compared probes are unclear and not clean, a gate switched on after the update records no_baseline and
   holds nothing, an unclear result is retried after RETRY_S, a busy or OpenAI canary or one without auto-update gets no
   probes,
6. the override needs the canary's version and a printable reason, refuses what is not held, and is a journal entry,
   (review fixes) a held version is no baseline for the next release, which is compared with the version before it,
   or, without such a baseline, waits as no_reference until an override; the threshold applies as it is set now; a
   record broken by hand is no result; no pass during an update; probes use the request keep_alive and the canary is
   prewarmed again after the passes,
7. nothing of a prompt or an answer reaches the log, the journal or the registry.
Runs without router, network and Ollama (real config from router/config.example.yaml, synthetic names)."""
import asyncio
import json
import logging
import os
import sys
import tempfile
import time
from types import SimpleNamespace

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "router"))
from skirnir_router import config, nodes, ollamaupdate, perf, poll, problems, quality_gate, settings, state   # noqa: E402
from skirnir_router import quality_probes as qp   # noqa: E402
from skirnir_router.common import GIB   # noqa: E402
from skirnir_router.outcome import failed   # noqa: E402

FAILS = []


def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{info}]" if info else ""))
    if not cond:
        FAILS.append(name)


EXAMPLE = os.path.join(HERE, "..", "router", "config.example.yaml")
state.CFG = config.Config(EXAMPLE, use_overrides=False)
state.CFG.prewarm_on_online = False
state.CFG.unload_on_busy = False
poll.evaluate = lambda node, now: None
OLD, NEW = "0.40.13", "0.40.21"
A, B = "synth-a:8b", "synth-b:4b"
for m in (A, B):
    state.CAPS[m] = ["completion", "tools"]
TAGS = [{"name": m, "digest": m[6:9], "size": 5 * GIB} for m in (A, B)]
PROMPT, ANSWER = "PROMPT-MARKER-91", "ANSWER-MARKER-37"   # must never show up in log, journal or registry

TOOL = {"type": "function", "function": {"name": "get_weather", "description": "weather",
                                         "parameters": {"type": "object", "properties": {"city": {"type": "string"}}}}}


def tool_probe(name, model=A):
    return {"name": name, "model": model, "think": False, "tools": [TOOL],
            "messages": [{"role": "user", "content": f"{PROMPT} {name}"}],
            "expect": {"tool_call": {"name": "get_weather", "arguments": {"city": "Exampletown"}}}}


def text_probe(name, model=B):
    return {"name": name, "model": model, "think": False, "messages": [{"role": "user", "content": f"{PROMPT} {name}"}],
            "expect": {"answer_regex": r"\b42\b"}}


PROBES = [tool_probe(f"a{i}") for i in range(6)] + [text_probe("b0"), text_probe("b1")]


def write(td, name, doc):
    path = os.path.join(td, name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(doc if isinstance(doc, str) else yaml.safe_dump(doc, allow_unicode=True))
    return path


# --- 1. The probe file
with tempfile.TemporaryDirectory() as td:
    good = qp.load(write(td, "good.yaml", {"probes": PROBES}))
    check("a valid set loads: probes, a 12-hex digest, options defaulted", isinstance(good, dict) and len(good["probes"]) == 8
          and len(good["digest"]) == 12 and good["probes"][0]["options"] == {}, str(good)[:200])
    other = qp.load(write(td, "other.yaml", {"probes": PROBES[:7]}))
    check("another set has another digest", other["digest"] != good["digest"])
    # router 0.62.0: the digest covers the probes, not the file's bytes
    layout = qp.load(write(td, "layout.yaml", "# a comment the operator added later" + chr(10)
                           + yaml.safe_dump({"probes": PROBES}, allow_unicode=True, sort_keys=False, indent=4)))
    check("a comment, key order or layout keeps the digest", layout["digest"] == good["digest"],
          f"{layout['digest']} {good['digest']}")
    changed = [dict(p) for p in PROBES]
    changed[0] = {**changed[0], "expect": {"tool_call": {"name": "get_weather", "arguments": {"city": "Othertown"}}}}
    check("a changed expectation changes the digest",
          qp.load(write(td, "changed.yaml", {"probes": changed}))["digest"] != good["digest"])
    check("the shipped example loads", isinstance(qp.load(os.path.join(HERE, "..", "router", "quality-probes.example.yaml")), dict))

    def refused(label, probes_doc, needle):
        r = qp.load(write(td, "bad.yaml", probes_doc))
        check(f"refused: {label}", failed(r) and r.status == 400 and needle in r.message, getattr(r, "message", str(r))[:200])

    def probe(**changes):
        p = dict(tool_probe("p"))
        p.update(changes)
        return {"probes": [{k: v for k, v in p.items() if v is not None}]}

    refused("no probes", {"probes": []}, "1 to 200 probes")
    refused("not a mapping at the top", "- a\n- b\n", "1 to 200 probes")
    refused("too many probes", {"probes": [tool_probe(f"p{i}") for i in range(qp.MAX_PROBES + 1)]}, "1 to 200 probes")
    refused("unknown key", probe(temperature=0), "unknown keys ['temperature']")
    refused("a name with a space", probe(name="a b"), "name:")
    refused("duplicate names", {"probes": [tool_probe("x"), tool_probe("x")]}, "name used twice")
    refused("think missing", probe(think=None), "think: true or false")
    refused("no model", probe(model=""), "model:")
    refused("format inside options", probe(options={"format": "json"}), "format is a probe key")
    refused("empty messages", probe(messages=[]), "messages:")
    refused("a message without content", probe(messages=[{"role": "user"}]), "messages:")
    refused("tool_call without tools", probe(tools=None), "expect.tool_call needs tools")
    refused("tool_call beside another expectation", probe(expect={"tool_call": {"name": "x"}, "answer_equals": "y"}),
            "tool_call stands alone")
    refused("unknown expectation", probe(expect={"answer_like": "x"}), "unknown keys ['answer_like']")
    refused("empty expectation", probe(expect={}), "non-empty mapping")
    refused("a regex that does not compile", probe(tools=None, expect={"answer_regex": "(unclosed"}), "not a valid regular expression")
    refused("no_tool_call false", probe(expect={"no_tool_call": False}), "no_tool_call must be true")
    refused("answer_contains empty", probe(tools=None, expect={"answer_contains": []}), "answer_contains")
    refused("filler too long", probe(fill={"chars": qp.MAX_FILL_CHARS + 1}), "fill:")
    refused("filler in an unknown language", probe(fill={"chars": 10, "lang": "fr"}), "fill:")
    refused("min_prompt_tokens zero", probe(min_prompt_tokens=0), "min_prompt_tokens")
    refused("a date that YAML reads as a date", "probes:\n- name: d\n  model: m\n  think: false\n"
            "  messages: [{role: user, content: x}]\n  options: {seed: 2026-12-08}\n  expect: {answer_equals: x}\n",
            "only JSON values")
    refused("a value nested deeper than 32 levels", probe(options={"x": json.loads("[" * 40 + "]" * 40)}), "only JSON values")
    refused("unknown keys of which one is a number (sorted without a TypeError)", "probes:\n- name: p\n  model: m\n"
            "  think: false\n  1: x\n  extra: y\n  messages: [{role: user, content: x}]\n  expect: {answer_equals: x}\n",
            "unknown keys [1, 'extra']")
    fan = "a0: &a0 [x, x, x, x, x, x, x, x, x, x]\n" + "".join(
        f"a{i}: &a{i} [{', '.join([f'*a{i - 1}'] * 10)}]\n" for i in range(1, 5))
    refused("YAML aliases that stand for 100,000 values", fan + "probes:\n- name: p\n  model: m\n  think: false\n"
            "  messages: [{role: user, content: x}]\n  options: {x: *a4}\n  expect: {answer_equals: x}\n",
            "only JSON values")
    r = qp.load(os.path.join(td, "missing.yaml"))
    check("refused: a missing file", failed(r) and "no file" in r.message, getattr(r, "message", ""))
    big = write(td, "big.yaml", "probes: []\n" + "#" * qp.MAX_FILE_BYTES)
    r = qp.load(big)
    check("refused: a file over 1 MiB, before it is parsed", failed(r) and "larger than" in r.message, getattr(r, "message", ""))
    r = qp.load(write(td, "broken.yaml", "probes: [unclosed\n"))
    check("refused: YAML that does not parse", failed(r) and "not readable UTF-8 YAML" in r.message, getattr(r, "message", ""))

    # configuration
    check("default: the gate is off, 4 lost probes, 15 minutes per pass",
          state.CFG.ollama_update["quality"] is None and state.CFG.ollama_update["quality_min_lost"] == 4
          and state.CFG.ollama_update["quality_pass_budget_min"] == 15.0, str({k: v for k, v in state.CFG.ollama_update.items()
                                                                              if k.startswith("quality")}))
    check("settings: both numbers are web UI settings with their defaults",
          settings.EDITABLE["modes.ollama_update.quality_min_lost"]["default"] == 4
          and settings.EDITABLE["modes.ollama_update.quality_pass_budget_min"]["default"] == 15
          and "modes.ollama_update.quality_probes" not in settings.EDITABLE)
    data = yaml.safe_load(open(EXAMPLE, encoding="utf-8"))

    def load_cfg(name, **ou):
        d = json.loads(json.dumps(data))
        d["modes"]["ollama_update"].update(ou)
        d["modes"]["agent_update"]["canary"] = ou.pop("agent_canary", "") if "agent_canary" in ou else ""
        d["modes"]["ollama_update"].pop("agent_canary", None)
        return config.Config.load(write(td, name, d), use_overrides=False)

    write(td, "probes.yaml", {"probes": PROBES})
    c = load_cfg("rel.yaml", quality_probes="probes.yaml", canary="canary-node")
    check("a relative probe path is read next to config.yaml", not failed(c) and c.ollama_update["quality"]["digest"] == good["digest"]
          and os.path.isabs(c.ollama_update["quality"]["path"]), getattr(c, "message", ""))
    c = load_cfg("agentcanary.yaml", quality_probes="probes.yaml", agent_canary="canary-node")
    check("the agent update's canary is enough", not failed(c), getattr(c, "message", ""))
    c = load_cfg("nocanary.yaml", quality_probes="probes.yaml")
    check("refused: probes without a canary", failed(c) and "needs a canary" in c.message, getattr(c, "message", ""))
    c = load_cfg("missingprobes.yaml", quality_probes="nothing-here.yaml", canary="canary-node")
    check("refused: a probe file that does not exist", failed(c) and "no file" in c.message, getattr(c, "message", ""))
    c = load_cfg("badprobes.yaml", quality_probes="bad.yaml", canary="canary-node")
    check("refused: a probe file with an error refuses the whole configuration", failed(c), getattr(c, "message", ""))
    for key, value, ok in (("quality_min_lost", 1, True), ("quality_min_lost", 0, False), ("quality_min_lost", 101, False),
                           ("quality_min_lost", True, False), ("quality_min_lost", 2.5, False),
                           ("quality_pass_budget_min", 1, True), ("quality_pass_budget_min", 0.5, False),
                           ("quality_pass_budget_min", 241, False), ("quality_pass_budget_min", "15", False)):
        c = load_cfg(f"{key}{value}.yaml", **{key: value})
        check(f"{key} {value!r}: {'accepted' if ok else 'refused'}", failed(c) != ok, getattr(c, "message", ""))
    c = load_cfg("list.yaml", quality_probes=["probes.yaml"], canary="canary-node")
    check("refused: quality_probes that is not a text", failed(c), getattr(c, "message", ""))
    night = {"quality_probes": "probes.yaml", "canary": "canary-node", "window_start": "02:00", "window_end": "05:00"}
    c = load_cfg("window90.yaml", quality_pass_budget_min=90, **night)
    check("refused: a 180 min window and a 90 min budget (the baseline needs 2 x 90 + 10)",
          failed(c) and "lower the budget or widen the window" in c.message, getattr(c, "message", ""))
    c = load_cfg("window85.yaml", quality_pass_budget_min=85, **night)
    check("a 180 min window holds a baseline of 2 x 85 + 10 min", not failed(c), getattr(c, "message", ""))
    c = load_cfg("midnight.yaml", quality_pass_budget_min=60, **dict(night, window_start="23:00", window_end="01:00"))
    check("refused: a window across midnight is measured across it (120 < 130 min)", failed(c), getattr(c, "message", ""))
    c = load_cfg("nogate.yaml", quality_pass_budget_min=90, window_start="02:00", window_end="02:30")
    check("without probes the window is not checked against the budget", not failed(c), getattr(c, "message", ""))

# --- 2. Filler and request body
f1, f2, f3 = qp.filler(5000, seed=3), qp.filler(5000, seed=3), qp.filler(5000, seed=4)
check("filler: exact length, the same for the same seed, another for another seed", len(f1) == 5000 and f1 == f2 and f1 != f3)
check("filler: English words in English", "garden" in qp.filler(20000, lang="en") or "window" in qp.filler(20000, lang="en"))
fp = dict(tool_probe("fill"), fill={"chars": 300, "seed": 1, "lang": "de"}, options={"num_ctx": 4096})
before = json.dumps(fp, sort_keys=True)
body = qp.request_body(fp)
check("request body: the filler stands before the last message, not streamed, think and options passed",
      [m["role"] for m in body["messages"]] == ["user", "user"] and len(body["messages"][0]["content"]) == 300
      and body["messages"][1]["content"].endswith("fill") and body["stream"] is False and body["think"] is False
      and body["options"] == {"num_ctx": 4096} and body["tools"] == [TOOL] and "format" not in body)
check("request body: the probe itself is unchanged", json.dumps(fp, sort_keys=True) == before)


# --- 3. judge
def ans(content="", calls=None, reason="stop", prompt=100):
    msg = {"role": "assistant", "content": content}
    if calls is not None:
        msg["tool_calls"] = calls
    return {"message": msg, "done_reason": reason, "prompt_eval_count": prompt}


def call(name="get_weather", **args):
    return {"function": {"name": name, "arguments": args}}


tp = tool_probe("t")
cases = [
    ("tool call with the right argument", tp, ans(calls=[call(city="Exampletown")]), qp.OK),
    ("argument without case and spaces", tp, ans(calls=[call(city=" exampletown ")]), qp.OK),
    ("arguments as a JSON text", tp, ans(calls=[{"function": {"name": "get_weather", "arguments": '{"city": "Exampletown"}'}}]), qp.OK),
    ("a wrong argument", tp, ans(calls=[call(city="Elsewhere")]), qp.WRONG_ARGUMENT),
    ("arguments that are not JSON", tp, ans(calls=[{"function": {"name": "get_weather", "arguments": "{city"}}]), qp.WRONG_ARGUMENT),
    ("another tool", tp, ans(calls=[call("get_time")]), qp.WRONG_TOOL),
    ("text instead of the call", tp, ans('{"name": "get_weather"}'), qp.TEXT_NOT_CALL),
    ("empty answer: the silent loss", tp, ans(""), qp.NO_CALL),
    ("empty answer at the token limit: invalid", tp, ans("", reason="length"), qp.BUDGET),
    ("no message at all", tp, {"error": "x"}, qp.ERROR),
]
np = {"name": "n", "model": A, "think": False, "tools": [TOOL], "messages": [{"role": "user", "content": "x"}],
      "expect": {"no_tool_call": True, "answer_equals": "42"}}
cases += [
    ("no_tool_call answered in text", np, ans(" 42 "), qp.OK),
    ("no_tool_call but a call", np, ans(calls=[call(city="x")]), qp.EXTRA_CALL),
    ("no_tool_call, wrong text", np, ans("41"), qp.WRONG_ANSWER),
]
jp = {"name": "j", "model": A, "think": False, "format": "json", "messages": [{"role": "user", "content": "x"}],
      "expect": {"json_equals": {"colour": "red", "count": 3}}}
cases += [
    ("json_equals, 3 == 3.0", jp, ans('{"count": 3.0, "colour": "red"}'), qp.OK),
    ("json_equals, true is not 1", dict(jp, expect={"json_equals": {"ok": True}}), ans('{"ok": 1}'), qp.WRONG_ANSWER),
    ("json_equals, a fence is not JSON", jp, ans('```json\n{"colour": "red", "count": 3}\n```'), qp.WRONG_ANSWER),
    ("answer_contains needs every text", dict(jp, expect={"answer_contains": ["red", "three"]}), ans("Red apples"), qp.WRONG_ANSWER),
    ("thinking only, empty text at the limit: invalid", text_probe("x"), ans("", reason="length"), qp.BUDGET),
]
lp = dict(text_probe("long"), fill={"chars": 40000}, min_prompt_tokens=8000)
cases += [
    ("long-context probe whose prompt arrived whole", lp, ans("42", prompt=9500), qp.OK),
    ("red-green: a too small num_ctx cut the prompt -> invalid, not failed", lp, ans("nothing", prompt=4096), qp.TRUNCATED),
    ("prompt_eval_count missing -> invalid", lp, {"message": {"content": "42"}}, qp.TRUNCATED),
    ("red-green: a wrong expectation turns red on a right answer", dict(text_probe("w"), expect={"answer_regex": r"\b43\b"}),
     ans("42"), qp.WRONG_ANSWER),
]
cases += [
    ("a long answer is judged on its first 64 Ki characters", dict(text_probe("long"), expect={"answer_contains": ["needle"]}),
     ans("needle " + "x" * 1_000_000), qp.OK),
    ("... and what lies beyond is not seen", dict(text_probe("long"), expect={"answer_contains": ["needle"]}),
     ans("x" * qp.MAX_JUDGE_CHARS + "needle"), qp.WRONG_ANSWER),
]
cases += [
    ("tool_calls that is not a list: no call", tp, {"message": {"content": "", "tool_calls": 5}, "done_reason": "stop"},
     qp.NO_CALL),
    ("argument text nested deeper than JSON parses: wrong argument, no exception", tp,
     ans(calls=[{"function": {"name": "get_weather", "arguments": "[" * 100_000 + "]" * 100_000}}]), qp.WRONG_ARGUMENT),
]
for label, p, a, want in cases:
    got = qp.judge(p, a)
    check(f"judge: {label} -> {want}", got == want, got)
check("outcome codes: failures and invalid ones are disjoint and fixed",
      not set(qp.FAILURES) & set(qp.INVALID) and qp.OK not in qp.FAILURES + qp.INVALID)

# --- 4. compare
pr = [{"name": f"p{i}", "model": A} for i in range(8)] + [{"name": "q0", "model": B}]
ok_all = {p["name"]: qp.OK for p in pr}


def after_with(**changes):
    return {**ok_all, **changes}


m = quality_gate.compare(pr, (ok_all, ok_all), after_with(p0=qp.NO_CALL, p1=qp.NO_CALL, p2=qp.WRONG_TOOL, p3=qp.NO_CALL), 4)
check("4 lost, 0 gained: hold, with the failure kinds and the probe names",
      m[A]["hold"] and m[A]["lost"] == 4 and m[A]["kinds"] == {"no_call": 3, "wrong_tool": 1}
      and m[A]["lost_probes"] == ["p0", "p1", "p2", "p3"] and m[A]["compared"] == 8 and not m[B]["hold"], str(m))
m = quality_gate.compare(pr, (ok_all, ok_all), after_with(p0=qp.NO_CALL, p1=qp.NO_CALL, p2=qp.NO_CALL), 4)
check("3 lost: below the threshold, no hold", not m[A]["hold"] and m[A]["lost"] == 3)
base = {**ok_all, "p7": qp.WRONG_ANSWER}
m = quality_gate.compare(pr, (base, base), after_with(p0=qp.NO_CALL, p1=qp.NO_CALL, p2=qp.NO_CALL, p3=qp.NO_CALL), 4)
check("4 lost, 1 gained: lost - gained is 3, no hold", not m[A]["hold"] and (m[A]["lost"], m[A]["gained"]) == (4, 1), str(m[A]))
m = quality_gate.compare(pr, (ok_all, {**ok_all, "p0": qp.NO_CALL}), after_with(p0=qp.NO_CALL, p1=qp.NO_CALL, p2=qp.NO_CALL,
                                                                               p3=qp.NO_CALL), 4)
check("A/A: a probe whose two baseline runs disagree is noisy and left out (3 lost, no hold)",
      m[A]["noisy"] == 1 and m[A]["lost"] == 3 and not m[A]["hold"], str(m[A]))
m = quality_gate.compare(pr, (ok_all, ok_all), after_with(p0=qp.TRUNCATED, p1=qp.BUDGET, p2=qp.MISSING, p3=qp.NO_CALL), 4)
check("ok twice before, cut or empty at the token limit after: lost with that kind; a missing model is not judged",
      m[A]["invalid"] == 1 and m[A]["lost"] == 3 and m[A]["compared"] == 7
      and m[A]["kinds"] == {"truncated": 1, "budget": 1, "no_call": 1}, str(m[A]))
cut = {**ok_all, "p0": qp.TRUNCATED}
m = quality_gate.compare(pr, (cut, cut), after_with(p0=qp.NO_CALL), 4)
check("invalid in the baseline: not judged", m[A]["invalid"] == 1 and m[A]["lost"] == 0 and m[A]["compared"] == 7, str(m[A]))
m = quality_gate.compare(pr, (base, base), after_with(p7=qp.BUDGET), 4)
check("failed before and invalid after says nothing: not judged", m[A]["invalid"] == 1 and m[A]["lost"] == 0
      and m[A]["compared"] == 7, str(m[A]))
m = quality_gate.compare(pr, (ok_all, ok_all), {}, 4)
check("a probe missing from a run counts as invalid", m[A]["invalid"] == 8 and m[A]["compared"] == 0)

# --- 5. The rollout
ollamaupdate.LATEST.update(version=NEW, files={"windows/amd64": {"name": "ollama-windows-amd64.zip", "url": "https://example.invalid/x",
                                                                 "size": 1, "sha256": "a" * 64}}, error=None)
with tempfile.TemporaryDirectory() as td:
    PROBESET = qp.load(write(td, "probes.yaml", {"probes": PROBES}))
    OTHERSET = qp.load(write(td, "other.yaml", {"probes": PROBES + [tool_probe("a6")]}))
state.CFG.ollama_update.update(enabled=True, canary="canary-node", canary_clean_h=24.0, window_start="", window_end="",
                               quality=PROBESET, quality_min_lost=4, quality_pass_budget_min=15.0)
state.CFG.agent_update["canary"] = ""
SAVES, ORDERS, CALLS = [], [], []
BAD = {}          # version -> {probe name: kind of bad answer}
SLOW = [0.0]      # seconds per answer
HOOK = []         # called with (node, number of the call) on every answer
LONG_AGO = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - 3600))


def entry(name, version):
    return {"name": name, "state": "approved", "policy": {"ollama_auto_update": True},
            "facts": {"os": "windows", "arch": "amd64", "ollama_managed": True, "agent_version": "0.37.1", "ollama_swap_gate": True},
            "ollama_version": version, "ollama_version_since": LONG_AGO}


REV = [0]


def push(n, tags=TAGS):
    REV[0] += 1
    poll.apply_ollama_push(n, {"up": True, "rev": REV[0], "tags": tags, "ps": []}, time.time())


def setup(canary_version=OLD):
    reg = SimpleNamespace(nodes={"c" * 64: entry("canary-node", canary_version), "f" * 64: entry("follower", OLD)},
                          save=lambda: SAVES.append(1), dirty=False)
    state.REG = reg
    state.NODES = {}
    for fp, e in reg.nodes.items():
        n = nodes.Node(e["name"], {"vram_total_gib": 24.0})
        n.fp, n.tunnel = fp, object()
        state.NODES[n.name] = n
        push(n)
    ollamaupdate._HOLD.clear()
    BAD.clear()
    HOOK.clear()
    SLOW[0] = 0.0
    state.CFG.ollama_update.update(quality=PROBESET, quality_pass_budget_min=15.0, window_start="", window_end="")
    return reg.nodes["c" * 64], state.NODES["canary-node"]


KEEP = []          # keep_alive of every probe request
PREWARMS = []      # (node, reason) of every prewarm


def fake_prewarm(node, delay, reason, since=None):
    PREWARMS.append((node.name, reason))
    return asyncio.sleep(0)


poll.prewarm = fake_prewarm


async def fake_ollama(node, method, path, body=None, timeout=60, answer=True):
    """The canary's Ollama: right answers, or the kind in BAD for its current version."""
    CALLS.append((node.name, path, body["model"]))
    KEEP.append(body.get("keep_alive"))
    if HOOK:
        HOOK[0](node, len(CALLS))
    if SLOW[0]:
        await asyncio.sleep(SLOW[0])
    version = ollamaupdate.current_version(state.REG.nodes[node.fp])
    name = body["messages"][-1]["content"].split()[-1]
    kind = BAD.get(version, {}).get(name)
    if kind == "silent":
        return ans("", prompt=120)
    if kind == "wrong":
        return ans(f"{ANSWER} 41", calls=[call(city="Elsewhere")] if name.startswith("a") else None)
    if name.startswith("a"):
        return {**ans(ANSWER, calls=[call(city="Exampletown")]), "thinking": ANSWER}
    return ans(f"{ANSWER} 42")


async def fake_order(fp, reason="ui", force=False):
    ORDERS.append(state.REG.nodes[fp]["name"])
    return True, "ordered"


perf._ollama = fake_ollama
ollamaupdate.order_update = fake_order


def rollout(now=None):
    ORDERS.clear()
    CALLS.clear()
    asyncio.run(ollamaupdate.rollout_once(now or time.time()))
    return list(ORDERS)


def quality_problems(now=None):
    return [r for r in problems.compute(now or time.time(), unservable=[], lang="en")
            if r["code"] in ("ollama_update_quality", "ollama_update_quality_unclear")]


def update_canary(e, n, version=NEW):
    ollamaupdate.note_version(n, version, source="agent")
    e["ollama_version_since"] = LONG_AGO   # updated an hour ago: settled


LOGS = []


class Capture(logging.Handler):
    def emit(self, record):
        LOGS.append(record.getMessage())


logging.getLogger().addHandler(Capture())
logging.getLogger().setLevel(logging.INFO)
for name in list(logging.root.manager.loggerDict):
    logging.getLogger(name).addHandler(Capture())

# 5a: baseline first, then the canary, then nothing until its result
e, n = setup()
n.state = "busy"
check("busy canary without a baseline: no probes, the canary is not updated, the follower waits",
      rollout() == [] and CALLS == [] and "ollama_quality_baseline" not in e, str(ORDERS))
n.state = "free"
state.CFG.ollama_update["window_start"], state.CFG.ollama_update["window_end"] = (
    time.strftime("%H:%M", time.localtime(time.time() - 3600)), time.strftime("%H:%M", time.localtime(time.time() + 20 * 60)))
check("20 minutes left in the window, the A/A baseline needs 30: it does not start", rollout() == [] and CALLS == [])
state.CFG.ollama_update["window_end"] = time.strftime("%H:%M", time.localtime(time.time() + 50 * 60))
check("50 minutes left: the baseline runs, two passes over the set, no update order in that round",
      rollout() == [] and len(CALLS) == 2 * len(PROBES) and {c[1] for c in CALLS} == {"/api/chat"}, str(len(CALLS)))
state.CFG.ollama_update.update(window_start="", window_end="")
b = e.get("ollama_quality_baseline") or {}
check("baseline: version, probe digest and two runs of outcome codes",
      b.get("version") == OLD and b.get("digest") == PROBESET["digest"] and len(b["runs"]) == 2
      and set(b["runs"][0].values()) == {qp.OK}, str(b)[:300])
check("journal: the baseline is an event", any(d.get("event") == "ollama_quality" and d.get("phase") == "baseline"
                                               and d.get("state") == "done" for d in state.DECISIONS))
check("next round: the canary is updated, no probes", rollout() == ["canary-node"] and CALLS == [], str(ORDERS))
update_canary(e, n)
e["ollama_version_since"] = time.strftime("%Y-%m-%dT%H:%M:%S")
check("just updated: the after pass waits SETTLE_S, the follower waits for the canary", rollout() == [] and CALLS == [])
e["ollama_version_since"] = LONG_AGO
now = time.time()
check("settled: one pass under the new version, nothing ordered in that round",
      rollout(now) == [] and len(CALLS) == len(PROBES), str(len(CALLS)))
r = e.get("ollama_quality") or {}
check("result done: compared per model, nothing lost, no hold",
      r.get("state") == "done" and r["version"] == NEW and r["baseline_version"] == OLD
      and (r["models"][A]["compared"], r["models"][A]["lost"], r["models"][B]["compared"]) == (6, 0, 2)
      and not any(m["hold"] for m in r["models"].values()), str(r)[:300])
check("no quality problem", quality_problems() == [])
check("clean: the follower is ordered once canary_clean_h has passed", rollout(now + 25 * 3600) == ["follower"] and CALLS == [],
      str(ORDERS))
st = ollamaupdate.status_view()
check("update status: gate on, probe count, digest, the canary's result",
      st["quality_gate"]["enabled"] and st["quality_gate"]["probes"] == 8 and st["quality_gate"]["digest"] == PROBESET["digest"]
      and st["quality_gate"]["canary"]["result"]["state"] == "done" and st["quality_gate"]["canary"]["baseline_noise"] == 0,
      str(st["quality_gate"])[:300])
check("node view carries the quality facts", ollamaupdate.update_view(e)["quality"]["baseline_version"] == OLD)

# 5b: a model that answers worse holds the rollout
e, n = setup()
rollout()
BAD[NEW] = {"a0": "silent", "a1": "silent", "a2": "silent", "a3": "wrong", "b0": "wrong"}
rollout()
update_canary(e, n)
rollout()
r = e["ollama_quality"]
check("4 of 6 tool probes lost under the new version: hold for that model only",
      r["state"] == "done" and r["models"][A]["hold"] and r["models"][A]["lost"] == 4 and not r["models"][B]["hold"]
      and r["models"][B]["lost"] == 1, str(r["models"]))
later = time.time() + 48 * 3600
check("canary not clean, even after twice canary_clean_h", not ollamaupdate.canary_clean(ollamaupdate._cfg(), NEW, later))
check("the rollout holds: no order, no probes", rollout(later) == [] and CALLS == [], str(ORDERS))
p = quality_problems()
check("problem ollama_update_quality: node, model, versions, counts and kinds",
      [(x["node"], x["subject"], x["params"]["lost"], x["params"]["gained"], x["params"]["compared"], x["params"]["kinds"])
       for x in p] == [("canary-node", A, 4, 0, 6, "no_call 3, wrong_argument 1")], str(p))
check("English text", p and p[0]["message"] == f"node canary-node: {A} fails 4 of 6 probes under Ollama {NEW} that passed under "
      f"{OLD} (0 newly passed; no_call 3, wrong_argument 1); the rollout holds", p[0]["message"] if p else "")
de = [x["message"] for x in problems.compute(time.time(), unservable=[], lang="de") if x["code"] == "ollama_update_quality"]
check("German text", de == [f"Knoten canary-node: {A} beantwortet unter Ollama {NEW} 4 von 6 Proben falsch, die unter {OLD} "
      "stimmten (0 neu richtig; no_call 3, wrong_argument 1); der Rollout wartet"], str(de))


# 6: the override
class Req:
    def __init__(self, body):
        self.body = body

    async def json(self):
        if self.body is None:
            raise ValueError("no JSON")   # what aiohttp does with a body that is not JSON
        return self.body


def override(body):
    resp = asyncio.run(ollamaupdate.handle_quality_override(Req(body)))
    return resp.status, json.loads(resp.text)


for label, body in (("no JSON", None), ("no reason", {"version": NEW}), ("a blank reason", {"version": NEW, "reason": "   "}),
                    ("a reason with a line break", {"version": NEW, "reason": "ok\nforged line"}),
                    ("a reason that is too long", {"version": NEW, "reason": "x" * 301}),
                    ("another version", {"version": OLD, "reason": "checked by hand"}),
                    ("a version that is not text", {"version": 21, "reason": "checked by hand"})):
    status, out = override(body)
    check(f"override refused: {label} -> 400", status == 400 and "ollama_quality_override" not in e, f"{status} {out}")
status, out = override({"version": NEW, "reason": "  answers checked by hand  "})
check("override with the canary's version and a reason: accepted", status == 200 and out == {"ok": True, "node": "canary-node",
                                                                                            "version": NEW}, f"{status} {out}")
check("override is kept with the trimmed reason and is a journal entry",
      e["ollama_quality_override"]["reason"] == "answers checked by hand"
      and any(d.get("event") == "ollama_quality_override" and d.get("reason") == "answers checked by hand" for d in state.DECISIONS))
check("after the override: no problem, canary clean, the follower is ordered",
      quality_problems() == [] and ollamaupdate.canary_clean(ollamaupdate._cfg(), NEW, later) and rollout(later) == ["follower"],
      str(ORDERS))
e, n = setup(NEW)
e["ollama_quality"] = {"version": NEW, "state": "done", "models": {A: {"hold": False}}, "t": time.time()}
status, out = override({"version": NEW, "reason": "nothing to do"})
check("override refused when nothing is held or unclear -> 409", status == 409 and "ollama_quality_override" not in e, f"{status} {out}")
state.CFG.ollama_update["quality"] = None
status, out = override({"version": NEW, "reason": "gate off"})
check("override refused when the gate is off -> 409", status == 409, f"{status} {out}")
state.CFG.ollama_update["quality"] = PROBESET

# 5c: unclear results
e, n = setup()
rollout()
rollout()
update_canary(e, n)
state.CFG.ollama_update["quality_pass_budget_min"] = 0.001   # 60 ms
SLOW[0] = 0.03
t0 = time.time()
rollout(t0)
r = e["ollama_quality"]
check("a pass past its budget: unclear (budget), not clean, problem ollama_update_quality_unclear",
      r["state"] == "unclear" and r["reason"] == "budget" and not quality_gate.clean(e, ollamaupdate._cfg(), NEW)
      and [(x["code"], x["params"]["reason"]) for x in quality_problems()] == [("ollama_update_quality_unclear", "budget")],
      str(r))
SLOW[0] = 0.0   # the same budget, fast answers from now on
check("unclear is not retried before RETRY_S, and the follower waits", rollout(t0 + 60) == [] and CALLS == []
      and not ollamaupdate.canary_clean(ollamaupdate._cfg(), NEW, t0 + 48 * 3600), str(ORDERS))
rollout(t0 + quality_gate.RETRY_S + 1)
check("after RETRY_S the pass runs again and is done", e["ollama_quality"]["state"] == "done" and len(CALLS) == len(PROBES),
      str(e["ollama_quality"])[:200])
state.CFG.ollama_update["quality_pass_budget_min"] = 15.0

e, n = setup()
rollout()
rollout()
update_canary(e, n)
state.CFG.ollama_update["quality"] = OTHERSET
rollout()
r = e["ollama_quality"]
check("probes changed between baseline and update: unclear (probes_changed), no pass", r["state"] == "unclear"
      and r["reason"] == "probes_changed" and CALLS == [], str(r))

e, n = setup()
rollout()
rollout()
update_canary(e, n)
push(n, [t for t in TAGS if t["name"] != B])   # B is gone after the update
rollout()
r = e["ollama_quality"]
check("a model with no compared probe (missing after the update): unclear (nothing_compared), names it",
      r["state"] == "unclear" and r["reason"] == "nothing_compared" and r["blind"] == [B]
      and r["models"][B]["invalid"] == 2 and not quality_gate.clean(e, ollamaupdate._cfg(), NEW), str(r)[:300])

e, n = setup()
rollout()
rollout()
update_canary(e, n)
push(n, [t for t in TAGS if t["name"] != B])
BAD[NEW] = {f"a{i}": "silent" for i in range(5)}
rollout()
r = e["ollama_quality"]
check("a hold says more than a model that could not be seen: done with a hold", r["state"] == "done" and r["models"][A]["hold"],
      str(r)[:300])
state.CFG.ollama_update["quality_min_lost"] = 6
check("... the threshold raised above the loss afterwards: unclear (nothing_compared), not clean, the follower waits",
      not quality_gate.clean(e, ollamaupdate._cfg(), NEW) and quality_gate.hold(e, ollamaupdate._cfg(), NEW) == []
      and [(x["code"], x["params"]["reason"]) for x in quality_problems()]
      == [("ollama_update_quality_unclear", "nothing_compared")]
      and not ollamaupdate.canary_clean(ollamaupdate._cfg(), NEW, time.time() + 48 * 3600), str(quality_problems()))
t0 = time.time()
check("... it is tried again after RETRY_S, like an unclear result", rollout(t0 + 60) == [] and CALLS == []
      and rollout(t0 + quality_gate.RETRY_S + 1) == [] and CALLS and e["ollama_quality"] is not r
      and e["ollama_quality"]["state"] == "unclear", str(e["ollama_quality"])[:200])
state.CFG.ollama_update["quality_min_lost"] = 4

# 5d: interrupted passes say nothing; a baseline past its budget keeps the canary on its version
e, n = setup()
HOOK.append(lambda node, k: setattr(node, "state", "busy") if k == 3 else None)   # a game starts during the 3rd answer
check("baseline interrupted when the canary goes busy: nothing recorded, the round ends",
      rollout() == [] and len(CALLS) == 3 and "ollama_quality_baseline" not in e and n.inflight == 0, str(len(CALLS)))
HOOK.clear()
n.state = "free"
check("free again: the baseline runs in the next round", rollout() == [] and len(CALLS) == 2 * len(PROBES)
      and quality_gate.baseline_ready(e, ollamaupdate._cfg(), OLD))
rollout()
update_canary(e, n)
HOOK.append(lambda node, k: setattr(node, "tunnel", None) if k == len(PROBES) else None)   # the agent drops at the last answer
check("after pass interrupted when the agent drops at the last answer: no result", rollout() == [] and "ollama_quality" not in e)
HOOK.clear()
n.tunnel = object()
check("connected again: the pass runs and is done", rollout() == [] and e["ollama_quality"]["state"] == "done")

e, n = setup()
state.CFG.ollama_update["quality_pass_budget_min"] = 0.001
SLOW[0] = 0.03
t0 = time.time()
rollout(t0)
b = e.get("ollama_quality_baseline") or {}
check("a baseline past its budget: recorded as unclear (budget), the canary is not updated",
      b.get("state") == "unclear" and b.get("reason") == "budget" and not quality_gate.baseline_ready(e, ollamaupdate._cfg(), OLD)
      and "runs" not in b, str(b))
check("... and the problem says it", [(x["code"], x["params"]["reason"]) for x in quality_problems()]
      == [("ollama_update_quality_unclear", "baseline_budget")], str(quality_problems()))
check("not tried again every round: no pass, no order before RETRY_S", rollout(t0 + 60) == [] and CALLS == [], str(ORDERS))
SLOW[0] = 0.0
state.CFG.ollama_update["quality_pass_budget_min"] = 15.0
check("the operator raises the budget: the baseline runs at once, then the canary is updated",
      rollout(t0 + 120) == [] and len(CALLS) == 2 * len(PROBES) and rollout(t0 + 180) == ["canary-node"], str(ORDERS))

e, n = setup()
state.CFG.ollama_update["quality_pass_budget_min"] = 0.001
SLOW[0] = 0.03
rollout()
SLOW[0] = 0.0
update_canary(e, n)   # updated by hand while the baseline is unclear
state.CFG.ollama_update["quality_pass_budget_min"] = 15.0
rollout()
check("an unfinished baseline and an update by hand: no_baseline, no pass, nothing holds",
      e["ollama_quality"]["state"] == "no_baseline" and CALLS == [] and quality_problems() == [], str(e.get("ollama_quality")))

e, n = setup()
rollout()
rollout()
update_canary(e, n)
state.CFG.ollama_update["quality_pass_budget_min"] = 0.001
SLOW[0] = 0.03
t0 = time.time()
rollout(t0)
SLOW[0] = 0.0
state.CFG.ollama_update["quality_pass_budget_min"] = 15.0
check("an after pass past its budget is tried again at once when the budget changes",
      e["ollama_quality"]["state"] == "unclear" and rollout(t0 + 60) == [] and e["ollama_quality"]["state"] == "done"
      and len(CALLS) == len(PROBES), str(e["ollama_quality"])[:200])

e, n = setup(NEW)   # the gate was switched on after the canary had the new version
rollout()
r = e["ollama_quality"]
check("no baseline: result no_baseline, no pass, clean, no problem", r["state"] == "no_baseline" and CALLS == []
      and quality_gate.clean(e, ollamaupdate._cfg(), NEW) and quality_problems() == [], str(r))
check("... and the follower is ordered", rollout(time.time() + 25 * 3600) == ["follower"], str(ORDERS))

e, n = setup()
e["policy"]["ollama_auto_update"] = False
check("a canary without auto-update gets no baseline", rollout() == [] and CALLS == [] and "ollama_quality_baseline" not in e)
e, n = setup()
n.openai_upstream = True
check("a canary whose tunnel reaches an OpenAI-compatible server gets no probes", rollout() == [] and CALLS == [])

state.CFG.ollama_update["quality"] = None
e, n = setup()
state.CFG.ollama_update["quality"] = None
check("gate off: the canary is updated at once, as in router 0.60", rollout() == ["canary-node"] and CALLS == [], str(ORDERS))
check("gate off: update status says so", ollamaupdate.status_view()["quality_gate"] == {"enabled": False})
state.CFG.ollama_update["quality"] = PROBESET

# 5e: review fixes
NEWER = "0.40.22"
LOSE4 = {f"a{i}": "silent" for i in range(4)}


def held_on_new():
    """Baseline under OLD, the canary on NEW, four tool probes lost: held."""
    e, n = setup()
    ollamaupdate.LATEST["version"] = NEW
    rollout()
    rollout()
    update_canary(e, n)
    BAD[NEW] = dict(LOSE4)
    rollout()
    return e, n


e, n = held_on_new()
check("(precondition) the canary holds on NEW", quality_gate.hold(e, ollamaupdate._cfg(), NEW) == [A])
ollamaupdate.LATEST["version"] = NEWER
BAD[NEWER] = dict(LOSE4)
check("a newer release while the canary runs a held version: no baseline under the held one, the canary is updated",
      rollout() == ["canary-node"] and CALLS == [] and e["ollama_quality_baseline"]["version"] == OLD, str(ORDERS))
update_canary(e, n, NEWER)
rollout()
r = e["ollama_quality"]
check("the regression stays in the newer release: compared with the version before the held one, it holds again",
      r["version"] == NEWER and r["baseline_version"] == OLD and r["models"][A]["hold"], str(r)[:300])
check("... the follower is not ordered and the problem names the newer release",
      rollout(time.time() + 48 * 3600) == [] and [(x["code"], x["params"]["version"]) for x in quality_problems()]
      == [("ollama_update_quality", NEWER)], str(quality_problems()))

e, n = held_on_new()
ollamaupdate.LATEST["version"] = NEWER
rollout()
update_canary(e, n, NEWER)
rollout()
check("a newer release that fixes it: compared with the version before the held one, done without a hold",
      e["ollama_quality"]["state"] == "done" and not quality_gate.hold(e, ollamaupdate._cfg(), NEWER)
      and rollout(time.time() + 25 * 3600) == ["follower"], str(e["ollama_quality"])[:300])

NEWEST = "0.40.23"
e, n = held_on_new()
ollamaupdate.LATEST["version"] = NEWER
BAD[NEWER] = dict(LOSE4)
BAD[NEWEST] = dict(LOSE4)
rollout()
update_canary(e, n, NEWER)
e["ollama_version_since"] = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time()))   # just updated: no pass yet
rollout()
ollamaupdate.LATEST["version"] = NEWEST
check("a release before the canary's version was judged: that version is no reference, no baseline under it, "
      "the canary is updated", rollout() == ["canary-node"] and CALLS == [] and e["ollama_quality_baseline"]["version"] == OLD,
      f"{ORDERS} {e['ollama_quality_baseline']['version']}")
update_canary(e, n, NEWEST)
rollout()
r = e["ollama_quality"]
check("... the release is compared with the last judged baseline, the regression holds it, the follower is not ordered",
      r["version"] == NEWEST and r["baseline_version"] == OLD and r["models"][A]["hold"]
      and rollout(time.time() + 25 * 3600) == [], str(r)[:300])

e, n = held_on_new()
state.CFG.ollama_update["quality"] = OTHERSET
ollamaupdate.LATEST["version"] = NEWER
check("probes changed while the canary runs a held version: no baseline under it, the canary stays",
      rollout() == [] and CALLS == [] and e["ollama_quality_baseline"]["version"] == OLD, str(ORDERS))
check("... problem ollama_update_quality_unclear with reason no_reference",
      [(x["code"], x["params"]["reason"]) for x in quality_problems()] == [("ollama_update_quality_unclear", "no_reference")],
      str(quality_problems()))
status, out = override({"version": NEW, "reason": "answers checked by hand"})
check("the operator overrides the running version: then it is the reference, its baseline runs, the canary is updated",
      status == 200 and rollout() == [] and len(CALLS) == 2 * len(OTHERSET["probes"])
      and e["ollama_quality_baseline"]["version"] == NEW and rollout() == ["canary-node"], f"{status} {ORDERS}")
state.CFG.ollama_update["quality"] = PROBESET
ollamaupdate.LATEST["version"] = NEW

e, n = held_on_new()
state.CFG.ollama_update["quality_min_lost"] = 5
check("the threshold raised after the comparison: 4 lost no longer hold, no problem, the canary is clean",
      quality_gate.hold(e, ollamaupdate._cfg(), NEW) == [] and quality_problems() == []
      and ollamaupdate.canary_clean(ollamaupdate._cfg(), NEW, time.time() + 25 * 3600))
state.CFG.ollama_update["quality_min_lost"] = 4

e, n = setup()
rollout()
rollout()
update_canary(e, n)
e["ollama_quality"] = {"version": NEW}
e["ollama_quality_override"] = "not a mapping"
check("a record broken by hand: no exception, no result, not clean, no override",
      quality_problems() == [] and quality_gate.hold(e, ollamaupdate._cfg(), NEW) == []
      and not ollamaupdate.canary_clean(ollamaupdate._cfg(), NEW, time.time() + 25 * 3600)
      and not quality_gate.overridden(e, NEW))
check("... the next round runs the pass again and writes a valid record",
      rollout() == [] and len(CALLS) == len(PROBES) and e["ollama_quality"]["state"] == "done", str(e["ollama_quality"])[:200])

e, n = setup()
e["ollama_quality_baseline"] = {"version": OLD, "digest": PROBESET["digest"], "state": "unclear", "reason": "budget",
                                "budget_s": 900.0, "t": "yesterday"}
check("a baseline record whose time is no number: no exception, it counts as none and runs again",
      rollout() == [] and len(CALLS) == 2 * len(PROBES) and e["ollama_quality_baseline"]["state"] == "done",
      str(e["ollama_quality_baseline"])[:200])
rollout()
update_canary(e, n)
e["ollama_quality"] = {"version": NEW, "state": "unclear", "reason": "budget", "budget_s": 900.0, "t": "yesterday",
                       "models": {}}
check("a result record whose time is no number: no exception, no result, the pass runs again",
      rollout() == [] and len(CALLS) == len(PROBES) and e["ollama_quality"]["state"] == "done", str(e["ollama_quality"])[:200])

e, n = setup()
e["ollama_update"] = {"version": NEW, "state": "downloading", "t": time.time()}
check("no pass while an Ollama update runs on the canary", rollout() == [] and CALLS == [] and "ollama_quality_baseline" not in e)
del e["ollama_update"]

e, n = setup()
state.CFG.prewarm_on_free = True
KEEP.clear()
PREWARMS.clear()
rollout()
check("probes are loaded with the keep_alive of a request on the free node",
      KEEP and set(KEEP) == {state.CFG.keep_alive.get("free", -1)}, str(set(KEEP)))
check("after the baseline the canary's rank-1 models are prewarmed again", PREWARMS == [("canary-node", "quality baseline")],
      str(PREWARMS))
state.CFG.prewarm_on_free = False
PREWARMS.clear()
rollout()
update_canary(e, n)
rollout()
check("without prewarm_on_free nothing is prewarmed", PREWARMS == [], str(PREWARMS))

# --- 7. Nothing of a prompt or an answer is kept
reg_text = json.dumps([x for x in state.REG.nodes.values()])
journal = json.dumps(state.DECISIONS, default=str)
check("log lines carry no prompt or answer", LOGS and not any(PROMPT in x or ANSWER in x for x in LOGS), str(LOGS[-3:]))
check("journal carries no prompt or answer", "ollama_quality" in journal and PROMPT not in journal and ANSWER not in journal)
check("registry carries no prompt or answer", PROMPT not in reg_text and ANSWER not in reg_text)
check("the route is registered on the control port",
      '"/admin/ollama-update/quality/override", ollamaupdate.handle_quality_override'
      in open(os.path.join(HERE, "..", "router", "skirnir_router", "app.py"), encoding="utf-8").read())

print(f"\n{'FAILED: ' + str(len(FAILS)) if FAILS else 'all checks passed'}")
sys.exit(1 if FAILS else 0)
