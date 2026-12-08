#!/usr/bin/env python3
"""Self-test (Router 0.53.0, ADR-0166; think_off since 0.54.0, ADR-0168): reasoning levels are carried through the router
instead of collapsing to on/off.
- Entry: native `think`, and on the OpenAI API `reasoning_effort` and its non-standard `think`, take false, true, "none"
  (= false) or a level (minimal, low, medium, high, xhigh); anything else is refused with 400 and a reason.
- Ollama node: a level reaches it as `think: <level>`; a level outside the model's `think_levels` (default low..xhigh)
  becomes the nearest one it takes, the lower one on a tie.
- OpenAI-compatible node and OpenAI cloud model: a level reaches it as `reasoning_effort` only where the catalog lists
  `think_levels`, or as a token budget under `think_budget.field`; without them nothing new is sent (true = default),
  `think: false` stays `none` on a node and `reasoning_off` on a cloud model (ADR-0098).
- Off on an OpenAI-compatible node: with `think_off: {field, value}` that field instead of `reasoning_effort: none`
  (e.g. chat_template_kwargs.enable_thinking: false); refused on a cloud model, for a router field or an odd value.
- The configuration check refuses unknown levels, both keys together, keys that would do nothing, a budget field the
  router writes itself and budgets outside 1..1 Mi tokens; PUT /admin/config keeps the keys for the check to judge.
- X-Skirnir-Think reports the value the serving target got.
Trigger: a test bench could not pin runs on a large mixture-of-experts server to a reasoning level, because every
reasoning_effort except none became think: true. Runs without router, network, Ollama or any inference server;
synthetic model names only."""
import asyncio
import json
import os
import shutil
import sys
import tempfile
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "router"))
from skirnir_router import proxy  # noqa: E402  (load order as in the router)
from skirnir_router import admin, cloud, config, openai_api, reasoning, request, state  # noqa: E402
from skirnir_router.outcome import failed  # noqa: E402

EXAMPLE = os.path.join(HERE, "..", "router", "config.example.yaml")
OLLAMA_PLAIN = "example-dense:8b"            # Ollama model without think_levels: Ollama's levels
OLLAMA_NARROW = "example-think:14b"          # Ollama model with think_levels [low, high]
NODE_PLAIN = "example-moe-plain"             # OpenAI-compatible node, no reasoning keys: nothing new is sent
NODE_LEVELS = "example-moe-levels"           # OpenAI-compatible node, think_levels [low, medium, high]
NODE_BUDGET = "example-moe-budget"           # OpenAI-compatible node, think_budget (flat field)
NODE_NESTED = "example-moe-nested"           # OpenAI-compatible node, think_budget one level deep
NODE_OFF = "example-moe-off"                 # OpenAI-compatible node, think_off chat_template_kwargs.enable_thinking
NODE_OFF_TEXT = "example-moe-off-text"       # OpenAI-compatible node, think_off as a flat field with a text value
GPT = "openai:gpt-5-mini"                    # example catalog: reasoning: true, no levels
CLOUD_LEVELS = "openai:example-levels"       # cloud model with think_levels
CLAUDE = "anthropic:claude-sonnet-4-5"       # example catalog: Anthropic provider
FAILS = []


def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{info}]" if info else ""))
    if not cond:
        FAILS.append(name)


def refused(p, *words):
    return failed(p) and p.status == 400 and all(w in p.message for w in words)


# --- entry: the native think -----------------------------------------------------------------------------------------
for value, expect in ((False, False), (True, True), ("none", False), *((lv, lv) for lv in reasoning.LEVELS), (None, None)):
    got = reasoning.parse(value)
    check(f"native think {value!r} -> {expect!r}", got is expect or got == expect, got)
for value, why in (("max", "a level the scale does not know"), ("High", "levels are lower case, as Ollama and OpenAI take them"),
                   ("", "an empty string"), ("false", "a string false is no boolean"), (1, "a number"), (0.5, "a fraction"),
                   (["high"], "a list"), ({"effort": "high"}, "an object")):
    p = reasoning.parse(value)
    check(f"rejected: native think {why}", refused(p, "think must be true, false or one of none, minimal, low, medium, high, xhigh"),
          getattr(p, "message", p))
p = reasoning.parse("x" * 500)
check("the 400 reason shows a long value shortened", refused(p) and len(p.message) < 200, getattr(p, "message", p))

body = {"model": "assist:latest", "messages": [{"role": "user", "content": "hi"}], "think": "high"}
r = request.parse(body, "/api/chat")
check("request.parse keeps a level and derives the thinking capability", not failed(r) and body["think"] == "high"
      and "thinking" in r.require, getattr(r, "require", r))
body = {"model": "assist:latest", "messages": [{"role": "user", "content": "hi"}], "think": "none"}
r = request.parse(body, "/api/chat")
check("request.parse turns none into false, no thinking capability", not failed(r) and body["think"] is False
      and "thinking" not in r.require, body)
body = {"model": "assist:latest", "messages": [{"role": "user", "content": "hi"}], "think": None}
r = request.parse(body, "/api/chat")
check("request.parse drops think: null (no wish)", not failed(r) and "think" not in body, body)
body = {"model": "assist:latest", "messages": [{"role": "user", "content": "hi"}], "think": "ultra"}
r = request.parse(body, "/api/chat")
check("rejected: request.parse refuses an unknown level with 400 before routing", refused(r, "'ultra'"), getattr(r, "message", r))

# --- entry: the OpenAI API ---------------------------------------------------------------------------------------------
cfg = config.Config.load(EXAMPLE, use_overrides=False)
check("example configuration loads", not failed(cfg), getattr(cfg, "message", ""))
state.CFG = cfg


def native(**fields):
    return openai_api.oa_chat_to_native({"model": "assist:latest", "messages": [{"role": "user", "content": "hi"}], **fields})


check("reasoning_effort none -> think false", native(reasoning_effort="none")["think"] is False)
for level in reasoning.LEVELS:
    check(f"reasoning_effort {level} -> think {level} (was think: true)", native(reasoning_effort=level)["think"] == level)
check("no reasoning_effort -> router.openai.default_think (false in the example)", native()["think"] is cfg.openai_default_think is False)
check("the non-standard think wins over reasoning_effort", native(think="low", reasoning_effort="high")["think"] == "low")
check("think: null counts as absent (reasoning_effort decides)", native(think=None, reasoning_effort="medium")["think"] == "medium")
for fields, why in (({"reasoning_effort": "max"}, "a level the scale does not know"),
                    ({"reasoning_effort": "HIGH"}, "upper case"),
                    ({"reasoning_effort": True}, "a boolean (the OpenAI API takes none for off)"),
                    ({"reasoning_effort": 3}, "a number"),
                    ({"think": "max"}, "the non-standard think with an unknown level")):
    p = native(**fields)
    name = "think" if "think" in fields else "reasoning_effort"
    check(f"rejected: {why}", refused(p, name, "none, minimal, low, medium, high, xhigh"), getattr(p, "message", p))
    if name == "reasoning_effort":
        check("... and the reason does not offer true or false, which reasoning_effort does not take",
              "true" not in p.message.split(", not ")[0], p.message)
p = openai_api.oa_think({"reasoning_effort": "max"})
check("rejected: /v1/completions uses the same check", refused(p, "reasoning_effort"), getattr(p, "message", p))

# --- catalog ----------------------------------------------------------------------------------------------------------
LOCAL = {"weights_gib": 9.0, "kv_gib_per_1k": 0.05}
EXTRA = {OLLAMA_PLAIN: dict(LOCAL), OLLAMA_NARROW: {**LOCAL, "think_levels": ["low", "high"]},
         NODE_PLAIN: dict(LOCAL), NODE_LEVELS: {**LOCAL, "think_levels": ["high", "low", "medium"]},
         NODE_BUDGET: {**LOCAL, "think_budget": {"field": "thinking_budget", "tokens": {"low": 1024, "high": 16384}}},
         NODE_NESTED: {**LOCAL, "think_budget": {"field": "chat_template_kwargs.thinking_budget", "tokens": {"medium": 4096}}},
         NODE_OFF: {**LOCAL, "think_off": {"field": "chat_template_kwargs.enable_thinking", "value": False},
                    "think_budget": {"field": "chat_template_kwargs.thinking_budget", "tokens": {"medium": 4096}}},
         NODE_OFF_TEXT: {**LOCAL, "think_off": {"field": "thinking_mode", "value": "off"}},
         CLOUD_LEVELS: {"cloud": "openai", "provider_model": "example-levels", "reasoning": True,
                        "think_levels": ["minimal", "low", "medium", "high"], "price_per_m": {"input": 0, "output": 0}}}
p = cfg.reload({"models": EXTRA})
check("think_levels, think_budget and think_off are accepted (local, node, cloud with reasoning: true)", p is None,
      getattr(p, "message", p))

CLOUD = {"cloud": "openai", "provider_model": "example-x", "reasoning": True, "price_per_m": {"input": 0, "output": 0}}
for entry, words, why in (
        ({**LOCAL, "think_levels": ["max"]}, ("think_levels", "'max'"), "an unknown level"),
        ({**LOCAL, "think_levels": ["High"]}, ("think_levels",), "an upper-case level"),
        ({**LOCAL, "think_levels": []}, ("think_levels", "non-empty"), "an empty list"),
        ({**LOCAL, "think_levels": "high"}, ("think_levels",), "a string instead of a list"),
        ({**LOCAL, "think_levels": ["low", "low"]}, ("twice",), "a level named twice"),
        ({**LOCAL, "think_levels": [True]}, ("think_levels",), "a boolean level"),
        ({**LOCAL, "think_levels": ["low"], "think_budget": {"field": "thinking_budget", "tokens": {"low": 1}}},
         ("exclude each other",), "think_levels and think_budget together"),
        ({**CLOUD, "reasoning": False, "think_levels": ["low"]}, ("reasoning: true",), "a cloud model without reasoning: true"),
        ({**CLOUD, "cloud": "anthropic", "think_levels": ["low"]}, ("kind openai",), "an Anthropic model (its adapter sends no level)"),
        ({**LOCAL, "think_budget": {"field": "max_tokens", "tokens": {"low": 1}}}, ("writes itself",), "a budget field the router writes"),
        ({**LOCAL, "think_budget": {"field": "model", "tokens": {"low": 1}}}, ("writes itself",), "the model field"),
        ({**LOCAL, "think_budget": {"field": "reasoning_effort.x", "tokens": {"low": 1}}}, ("writes itself",), "under a router field"),
        ({**LOCAL, "think_budget": {"field": "Thinking-Budget", "tokens": {"low": 1}}}, ("field",), "a field name with odd characters"),
        ({**LOCAL, "think_budget": {"field": "a.b.c", "tokens": {"low": 1}}}, ("one level deep",), "a field two levels deep"),
        ({**LOCAL, "think_budget": {"field": "thinking_budget", "tokens": {"max": 1}}}, ("'max'",), "a budget for an unknown level"),
        ({**LOCAL, "think_budget": {"field": "thinking_budget", "tokens": {"low": 0}}}, ("from 1 to",), "a budget of 0"),
        ({**LOCAL, "think_budget": {"field": "thinking_budget", "tokens": {"low": 2_000_000}}}, ("from 1 to",), "a budget above 1 Mi"),
        ({**LOCAL, "think_budget": {"field": "thinking_budget", "tokens": {"low": "1024"}}}, ("from 1 to",), "a budget as a string"),
        ({**LOCAL, "think_budget": {"field": "thinking_budget", "tokens": {"low": True}}}, ("from 1 to",), "a budget as a boolean"),
        ({**LOCAL, "think_budget": {"field": "thinking_budget", "tokens": {}}}, ("tokens",), "no budgets"),
        ({**LOCAL, "think_budget": {"field": "thinking_budget"}}, ("field (the request field) and tokens",), "a budget without tokens"),
        ({**LOCAL, "think_budget": {"field": "thinking_budget", "tokens": {"low": 1}, "unit": "tokens"}}, ("think_budget",),
         "an unknown key in the budget"),
        ({**CLOUD, "think_off": {"field": "enable_thinking", "value": False}}, ("think_off", "reasoning_off"),
         "think_off on a cloud model (it names its off value in reasoning_off)"),
        ({**LOCAL, "think_off": "enable_thinking"}, ("think_off", "mapping"), "think_off as a string (the schema refuses it)"),
        ({**LOCAL, "think_off": {"field": "enable_thinking"}}, ("field (the request field) and value",), "think_off without a value"),
        ({**LOCAL, "think_off": {"field": "enable_thinking", "value": False, "also": 1}}, ("think_off",),
         "an unknown key in think_off"),
        ({**LOCAL, "think_off": {"field": "reasoning_effort", "value": "none"}}, ("think_off.field", "writes itself"),
         "think_off on reasoning_effort (that is the default)"),
        ({**LOCAL, "think_off": {"field": "messages.x", "value": False}}, ("writes itself",), "think_off under a router field"),
        ({**LOCAL, "think_off": {"field": "a.b.c", "value": False}}, ("one level deep",), "think_off two levels deep"),
        ({**LOCAL, "think_off": {"field": "enable_thinking", "value": None}}, ("think_off.value",), "think_off value null"),
        ({**LOCAL, "think_off": {"field": "enable_thinking", "value": {"type": "disabled"}}}, ("think_off.value",),
         "think_off value an object"),
        ({**LOCAL, "think_off": {"field": "enable_thinking", "value": 0.5}}, ("think_off.value",), "think_off value a fraction"),
        ({**LOCAL, "think_off": {"field": "thinking_mode", "value": ""}}, ("think_off.value",), "think_off value empty"),
        ({**LOCAL, "think_off": {"field": "thinking_mode", "value": "x" * 65}}, ("think_off.value", "64"),
         "think_off value longer than 64 characters"),
        ({**LOCAL, "think_off": {"field": "thinking_mode", "value": "off\n"}}, ("think_off.value", "printable"),
         "think_off value with a control character")):
    p = cfg.reload({"models": {**EXTRA, "example-checked": entry}})
    check(f"rejected: {why}", refused(p, *words), getattr(p, "message", p))
check("a refused configuration changes nothing", "example-checked" not in cfg.models and cfg.models[OLLAMA_NARROW]["think_levels"] == ["low", "high"])
state.CFG = cfg

for raw in (dict(EXTRA[NODE_LEVELS]), dict(EXTRA[CLOUD_LEVELS])):
    models = admin._models_from({"example-put": raw})
    check(f"PUT /admin/config keeps think_levels as given ({'cloud' if raw.get('cloud') else 'local'})",
          not failed(models) and models["example-put"].get("think_levels") == raw["think_levels"], models)
models = admin._models_from({"example-put": dict(EXTRA[NODE_BUDGET])})
check("PUT /admin/config keeps think_budget as given", not failed(models) and models["example-put"].get("think_budget") == EXTRA[NODE_BUDGET]["think_budget"], models)
models = admin._models_from({"example-put": dict(EXTRA[NODE_OFF])})
check("PUT /admin/config keeps think_off as given", not failed(models) and models["example-put"].get("think_off") == EXTRA[NODE_OFF]["think_off"],
      models)
with tempfile.TemporaryDirectory() as tmp:   # the writer behind PUT /admin/config, on a copy so nothing real is touched
    shutil.copy(EXAMPLE, os.path.join(tmp, "config.yaml"))
    state.CFG = config.Config.load(os.path.join(tmp, "config.yaml"), use_overrides=True)
    bad = admin._models_from({"example-put": {**LOCAL, "think_levels": ["max"]}})
    p = config.write_overrides({"models": bad})
    check("rejected: PUT /admin/config with an unknown level is refused with 400 and writes nothing",
          refused(p, "think_levels") and not os.path.exists(state.CFG.overrides_path), getattr(p, "message", p))
state.CFG = cfg

# --- which level each target gets (proxy._backend_body) ----------------------------------------------------------------
class FakeNode:
    state = "free"
    is_cloud = False

    def __init__(self, openai=False):
        self.openai = openai

    def loaded_context(self, model):
        return None

    def serves_openai(self, model):
        return self.openai


OLLAMA, SERVER = FakeNode(), FakeNode(openai=True)
OPENAI_TARGET = cloud.CloudTarget("openai", {"kind": "openai", "base_url": "https://llm.example.org/v1"})
ANTHROPIC_TARGET = cloud.CloudTarget("anthropic", {"kind": "anthropic", "base_url": "https://llm.example.org"})
ROLE = {"name": "assist:latest", "exposed": "assist:latest", "options": {}, "tiers": []}


def think_for(model, node, think):
    out, _ = proxy._backend_body({"model": "assist:latest", "messages": [{"role": "user", "content": "hi"}], "think": think},
                                 ROLE, {"model": model, "num_ctx": 8192}, 8192, node)
    return out["think"]


for level, expect in (("minimal", "low"), ("low", "low"), ("medium", "medium"), ("high", "high"), ("xhigh", "xhigh")):
    check(f"Ollama node, no think_levels: {level} -> {expect}", think_for(OLLAMA_PLAIN, OLLAMA, level) == expect)
for level, expect in (("minimal", "low"), ("medium", "low"), ("xhigh", "high"), ("high", "high")):
    check(f"Ollama node, think_levels [low, high]: {level} -> {expect} (nearest, lower on a tie)",
          think_for(OLLAMA_NARROW, OLLAMA, level) == expect)
check("Ollama node: false and true stay as they are", think_for(OLLAMA_NARROW, OLLAMA, False) is False
      and think_for(OLLAMA_NARROW, OLLAMA, True) is True)
check("OpenAI-compatible node without levels: a level becomes true (server default, nothing new sent)",
      think_for(NODE_PLAIN, SERVER, "high") is True)
check("OpenAI-compatible node with think_levels: xhigh -> high", think_for(NODE_LEVELS, SERVER, "xhigh") == "high")
check("OpenAI-compatible node with think_budget: medium -> low (nearest budget, lower on a tie)",
      think_for(NODE_BUDGET, SERVER, "medium") == "low")
check("the same model on an Ollama node takes Ollama's levels (think_budget is for the OpenAI API)",
      think_for(NODE_BUDGET, OLLAMA, "medium") == "medium")
check("the same model on an Ollama node keeps think false native (think_off is for the OpenAI API)",
      think_for(NODE_OFF, OLLAMA, False) is False)
check("OpenAI cloud model without levels: true", think_for(GPT, OPENAI_TARGET, "high") is True)
check("OpenAI cloud model with think_levels: minimal stays minimal", think_for(CLOUD_LEVELS, OPENAI_TARGET, "minimal") == "minimal")
check("Anthropic cloud model: true (its adapter sends no level)", think_for(CLAUDE, ANTHROPIC_TARGET, "high") is True)
check("helper: effective of a non-level is the value itself", reasoning.effective(None, ()) is None and reasoning.effective(False, ()) is False)


# --- what an OpenAI-compatible node and a cloud provider receive ---------------------------------------------------------
class FakeResponse:
    status = 200

    async def read(self):
        return json.dumps({"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}], "usage": {}}).encode()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def node_sent(model, think):
    seen = {}

    def post(req):
        seen.update(req)
        return FakeResponse()
    body = {"messages": [{"role": "user", "content": "hi"}]}
    if think is not None:
        body["think"] = think
    asyncio.run(cloud.openai_exchange(post, "/api/chat", body, model, model, False, local_server=True))
    return seen


REASONING_KEYS = ("reasoning_effort", "thinking_budget", "chat_template_kwargs", "thinking_mode")


def reasoning_of(sent):
    return {k: sent[k] for k in REASONING_KEYS if k in sent}


check("node without levels: a level sends nothing new", reasoning_of(node_sent(NODE_PLAIN, "high")) == {})
check("node without levels: false -> reasoning_effort none (router 0.10.0)", reasoning_of(node_sent(NODE_PLAIN, False)) == {"reasoning_effort": "none"})
check("node: true and no think send nothing", reasoning_of(node_sent(NODE_LEVELS, True)) == {} and reasoning_of(node_sent(NODE_LEVELS, None)) == {})
check("node with think_levels: high -> reasoning_effort high", reasoning_of(node_sent(NODE_LEVELS, "high")) == {"reasoning_effort": "high"})
check("node with think_levels: xhigh -> reasoning_effort high (the adapter maps too)",
      reasoning_of(node_sent(NODE_LEVELS, "xhigh")) == {"reasoning_effort": "high"})
check("node with think_budget: high -> thinking_budget 16384, no reasoning_effort",
      reasoning_of(node_sent(NODE_BUDGET, "high")) == {"thinking_budget": 16384})
check("node with think_budget: false still -> reasoning_effort none", reasoning_of(node_sent(NODE_BUDGET, False)) == {"reasoning_effort": "none"})
check("node with a nested budget field: any level -> chat_template_kwargs.thinking_budget 4096",
      reasoning_of(node_sent(NODE_NESTED, "xhigh")) == {"chat_template_kwargs": {"thinking_budget": 4096}})
check("node with think_off: false -> chat_template_kwargs.enable_thinking false, no reasoning_effort (ADR-0168)",
      reasoning_of(node_sent(NODE_OFF, False)) == {"chat_template_kwargs": {"enable_thinking": False}})
check("node with think_off: a level still -> its budget, not the off field",
      reasoning_of(node_sent(NODE_OFF, "high")) == {"chat_template_kwargs": {"thinking_budget": 4096}})
check("node with think_off: true and no think send nothing",
      reasoning_of(node_sent(NODE_OFF, True)) == {} and reasoning_of(node_sent(NODE_OFF, None)) == {})
check("node with a flat think_off and a text value: false -> thinking_mode off",
      reasoning_of(node_sent(NODE_OFF_TEXT, False)) == {"thinking_mode": "off"})
sent = node_sent(NODE_OFF, False)
check("node with think_off: the request is otherwise unchanged (model, messages, no max_tokens without num_predict)",
      sent.get("model") == NODE_OFF and sent.get("messages") and "max_tokens" not in sent, sorted(sent))


def node_sent_options(options):
    seen = {}

    def post(req):
        seen.update(req)
        return FakeResponse()
    asyncio.run(cloud.openai_exchange(post, "/api/chat", {"messages": [{"role": "user", "content": "hi"}], "options": options},
                                      NODE_LEVELS, NODE_LEVELS, False, local_server=True))
    return seen


ctx_sent = node_sent_options({"num_ctx": 65536, "num_predict": 64})
check("ADR-0167: a request's num_ctx does not reach an OpenAI-compatible node (no context field at all)",
      not any(k in ctx_sent for k in ("num_ctx", "n_ctx", "context_length", "max_model_len", "options"))
      and ctx_sent.get("max_tokens") == 64, ctx_sent)


class Session:
    """Stands in for state.SESSION: records each provider request."""

    def __init__(self):
        self.sent = []

    def post(self, url, json=None, headers=None, timeout=None, allow_redirects=True):
        self.sent.append(json)
        return FakeResponse()


async def cloud_sent(model, think):
    state.SESSION = Session()
    body = {"messages": [{"role": "user", "content": "hi"}], "think": think}
    await cloud.run(OPENAI_TARGET, "/api/chat", body, model, False)
    return state.SESSION.sent[-1]


check("cloud gpt-5-mini (no levels): high sends nothing (unchanged)", reasoning_of(asyncio.run(cloud_sent(GPT, "high"))) == {})
check("cloud gpt-5-mini: false -> reasoning_effort minimal (ADR-0098, unchanged)",
      reasoning_of(asyncio.run(cloud_sent(GPT, False))) == {"reasoning_effort": "minimal"})
sent = asyncio.run(cloud_sent(CLOUD_LEVELS, "medium"))
check("cloud model with think_levels: medium -> reasoning_effort medium, under the provider's model name",
      reasoning_of(sent) == {"reasoning_effort": "medium"} and sent["model"] == "example-levels", sent)
check("cloud model with think_levels: xhigh -> high", reasoning_of(asyncio.run(cloud_sent(CLOUD_LEVELS, "xhigh"))) == {"reasoning_effort": "high"})

# --- the answer reports what the target got ------------------------------------------------------------------------------
base = {"request_id": "r-1", "node": "node-a", "model": OLLAMA_PLAIN, "tier": 0, "warm": True}
check("X-Skirnir-Think shows a level", request.headers_for({**base, "think": "high"}).get("X-Skirnir-Think") == "high")
check("X-Skirnir-Think shows false and true", request.headers_for({**base, "think": False}).get("X-Skirnir-Think") == "false"
      and request.headers_for({**base, "think": True}).get("X-Skirnir-Think") == "true")
check("no think in the request -> no X-Skirnir-Think", "X-Skirnir-Think" not in request.headers_for(base))
check("instrument: the fake nodes stand in for both node kinds", not OLLAMA.serves_openai("x") and SERVER.serves_openai("x")
      and reasoning.target_api(SERVER, "x") == "openai" and reasoning.target_api(OLLAMA, "x") == "ollama"
      and reasoning.target_api(SimpleNamespace(is_cloud=True, spec={"kind": "anthropic"}), "x") == "anthropic")

print(f"\n{'ALL OK' if not FAILS else str(len(FAILS)) + ' FAILED: ' + ', '.join(FAILS)}")
sys.exit(1 if FAILS else 0)
