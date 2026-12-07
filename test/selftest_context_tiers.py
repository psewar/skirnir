#!/usr/bin/env python3
"""Self-test (router 0.50.0, ADR-0160): context-aware tier selection.

Until router 0.50.0 the scheduler chose a tier by node state alone and estimated the prompt only afterwards, for the tier
already chosen (context_check.before_request); after the answer it could merely log `context_truncated`. A role whose
first tier holds 196k tokens and whose fallbacks hold 16k-65k therefore sent a long conversation to a fallback whenever
the first model was busy, and Ollama cut the conversation's beginning without a word. With context fit (modes.context_fit,
per role context_fit) a tier whose context cannot hold the estimated prompt plus a reserve for the answer is skipped, and
a request no tier can hold is refused with 400 `context_too_large`. This test covers: the fitting tier is chosen; a
too-small tier is skipped (also when it is the warm one); no tier fits -> the explicit refusal in the Ollama, OpenAI and
Anthropic error forms, with journal event and metric; a 503 names the skipped tiers; images do not count; a cloud tier
with enough context stays eligible (and the client's num_ctx does not shrink it); the answer reserve; managed sessions and
embeddings are left alone; the default configuration changes nothing; invalid configuration is refused. Runs without
router process, network, agent or provider."""
import asyncio
import copy
import json
import os
import shutil
import sys
import tempfile
import time

import yaml
from aiohttp.test_utils import make_mocked_request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "router"))
from skirnir_router import cloud, config, context_check, nodes, proxy, request, scheduler, state  # noqa: E402
from skirnir_router.common import anthropic_error, ollama_error, openai_error  # noqa: E402
from skirnir_router.outcome import failed  # noqa: E402

FAILS = []
EXAMPLE = os.path.join(HERE, "..", "router", "config.example.yaml")


def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{info}]" if info else ""))
    if not cond:
        FAILS.append(name)


state.CFG = config.Config(EXAMPLE, use_overrides=False)
state.CFG.mqtt = None
state.spawn = lambda coro: coro.close()
BIG, MID, SMALL, CLOUD_MODEL = "example-long:35b", "example-mid:27b", "example-small:8b", "synthetic-cloud-long"
NEED = {BIG: 24.0, MID: 18.0, SMALL: 6.0}
state.CFG.need_gib = lambda model, ctx, node=None: NEED[model]   # VRAM sizing is not under test here
BIG_TIER = {"model": BIG, "num_ctx": 196608, "busy_ok": False}
MID_TIER = {"model": MID, "num_ctx": 65536, "busy_ok": False}
SMALL_TIER = {"model": SMALL, "num_ctx": 16384, "busy_ok": True}
CLOUD_TIER = {"model": CLOUD_MODEL, "num_ctx": 131072, "busy_ok": False, "cloud": "synthetic"}
TIERS = [BIG_TIER, MID_TIER, SMALL_TIER]
state.CLOUD = {"synthetic": cloud.CloudTarget("synthetic", {"kind": "openai", "base_url": "https://provider.invalid/"})}


def role(fit=True, tiers=TIERS):
    return {"name": "long", "exposed": "long:latest", "latency_first": True, "tiers": tiers, "context_fit": fit,
            "priority": "normal"}


class OpenRouting(request.Routing):
    """The cloud provider's own guards (key, budget, data class) are not under test here."""

    def tier_blocked(self, tier):
        return None


def text(tokens):
    """Text the estimate counts as exactly `tokens` tokens (no digits: ceil(bytes / 3.5))."""
    return "abcdefg" * (tokens // 2)


def chat(tokens, **extra):
    """A chat body whose estimate is `tokens` plus the message overhead."""
    return {"model": "long:latest", "messages": [{"role": "user", "content": text(tokens)}], **extra}


def node(name, models, loaded=(), st="free", game=False):
    now = time.time()
    n = nodes.Node(name, {"vram_total_gib": 32.0})
    n.state, n.hb_ts, n.free_at = st, now, now
    n.gpu_util, n.vram_total_gib, n.vram_used_gib, n.vram_free_gib = 5, 32.0, 2.0, 30.0
    n.models = set(models)
    n.loaded = {m: NEED[m] for m in loaded}
    if game:
        n.busy_reason, n.game = "game", {"name": "Example Game"}
    return n


def fleet(big_state="busy", small_warm=True):
    """gpu-big holds the 196k model (busy with a game unless stated), gpu-small the 65k and 16k ones, the 16k one warm."""
    big = node("gpu-big", {BIG}, st=big_state, game=big_state == "busy")
    small = node("gpu-small", {MID, SMALL}, loaded={SMALL} if small_warm else ())
    state.NODES = {big.name: big, small.name: small}
    return big, small


def routing(body, r, tiers, client_ctx=None, cls=request.Routing, path="/api/chat"):
    req = cls.fresh()
    req.priority = "normal"
    req.context_need = context_check.fit_need(body, path, r, tiers, client_ctx)
    return req


def choose(body, fit=True, tiers=TIERS, client_ctx=None, cls=request.Routing):
    r = role(fit, tiers)
    req = routing(body, r, tiers, client_ctx, cls)
    return scheduler.choose(r, tiers, client_ctx, time.time(), (), req), req


def picked(pick):
    return None if pick is None else (pick[0], pick[3].name)


def skipped_for_context(req):
    return [s["tier"] for s in req.skipped if s["reason"] == "context_too_large"]


def fit_counter(outcome):
    series = state.METRICS["counters"].get("skirnir_context_fit_total") or {}
    return series.get((("outcome", outcome), ("role", "long")), 0)


# --- 0) The instrument: without context fit a long prompt goes to the warm 16k tier (the silent truncation) ------------
fleet()
pick, req = choose(chat(30000), fit=False)
check("setup: context fit off - the warm 16k tier takes a 30k-token prompt (Ollama would cut it)",
      picked(pick) == (2, "gpu-small") and req.reason == "warm-first" and req.context_need is None, f"{picked(pick)} {req.reason}")
check("setup: the estimate reads the prompt as expected", context_check.estimate_body(chat(30000)) == 30004,
      str(context_check.estimate_body(chat(30000))))

# --- 1) The fitting tier is chosen, a too-small tier is skipped (also the warm one) ------------------------------------
pick, req = choose(chat(30000))
check("30k prompt, first model busy: the warm 16k tier is skipped, the 65k tier is chosen (cold)",
      picked(pick) == (1, "gpu-small") and skipped_for_context(req) == [2], f"{picked(pick)} {req.skipped}")
entry = next(s for s in req.skipped if s["tier"] == 2)
check("the skipped entry carries the fixed reason and the numbers", entry == {
    "tier": 2, "model": SMALL, "ctx": 16384, "reason": "context_too_large", "prompt_tokens": 30004, "reserve_tokens": 2048},
    str(entry))
fleet(big_state="free")
pick, req = choose(chat(30000))
check("30k prompt, first model free: the 196k tier, nothing skipped that ranks above it",
      picked(pick) == (0, "gpu-big") and skipped_for_context(req) == [2], f"{picked(pick)} {req.skipped}")
fleet()
pick, req = choose(chat(4000))
check("short prompt: no need measured, the warm 16k tier as before", picked(pick) == (2, "gpu-small") and req.context_need is None,
      f"{picked(pick)} {req.context_need}")
pick, req = choose(chat(14000))
check("14k prompt + 2048 reserve fits 16384 exactly: the warm 16k tier", picked(pick) == (2, "gpu-small") and not req.skipped,
      f"{picked(pick)} {req.skipped}")
pick, req = choose(chat(14400))
check("14.4k prompt + 2048 reserve does not fit 16384: the 65k tier", picked(pick) == (1, "gpu-small"), str(picked(pick)))

# --- 2) Only the busy big tier can hold it: no smaller tier, 503 names the skipped tiers -------------------------------
fleet()
pick, req = choose(chat(80000))
check("80k prompt, first model busy: no tier is picked (65k and 16k skipped)",
      pick is None and skipped_for_context(req) == [1, 2], f"{picked(pick)} {req.skipped}")
why = scheduler.unavailable(TIERS, None, time.time(), (), req.context_need)
codes = sorted((b["tier"], b["code"]) for b in why["blockers"])
check("503: the busy big tier decides the code (gpu_busy, Retry-After)", why["code"] == "gpu_busy" and why["retry_after_s"] == 30,
      f"{why['code']} {why['retry_after_s']}")
check("503 blockers: the big tier's node plus one context_too_large entry per skipped tier (node None)",
      codes == [(0, "gpu_busy"), (1, "context_too_large"), (2, "context_too_large")]
      and all(b["node"] is None for b in why["blockers"] if b["code"] == "context_too_large"), str(why["blockers"]))
check("503 detail names the skipped tiers and the numbers",
      f"{MID}@65536" in why["detail"] and f"{SMALL}@16384" in why["detail"] and "80004 tokens" in why["detail"], why["detail"])
check("view without need (availability, HA): unchanged, no context entries",
      all(b["code"] != "context_too_large" for b in scheduler.unavailable(TIERS, None, time.time())["blockers"]))
only_short = scheduler.unavailable(TIERS[1:], None, time.time(), (), req.context_need)
check("503 with only too-small tiers left: code context_too_large, no Retry-After",
      only_short["code"] == "context_too_large" and only_short["retry_after_s"] is None
      and "no tier with enough context" in only_short["detail"], f"{only_short['code']} {only_short['detail']}")

# probe_breakers reaches only tiers the selection judges: an expired open breaker on a too-small tier's node stays open
big, small = fleet()
small.breaker, small.breaker_until = "open", time.time() - 1
scheduler.probe_breakers(TIERS, time.time(), (), req)
check("probe_breakers: the node of the too-small tiers keeps its open breaker", small.breaker == "open", small.breaker)
acq = proxy._Acquire("long:latest", role(), TIERS, req, None)
check("waiting for loads and waking only for tiers that fit", acq.fitting == [BIG_TIER], str([t["model"] for t in acq.fitting]))

# --- 3) No tier fits: explicit refusal 400 context_too_large, journal and metric ---------------------------------------
fleet(big_state="free")
r = role()
req = routing(chat(250000), r, TIERS)
before = fit_counter("refused")
refusal = proxy._context_refusal("long:latest", r, TIERS, req)
check("250k prompt: refused with 400 before any node is chosen", failed(refusal) and refusal.status == 400, str(refusal))
check("refusal reason: fixed code, one blocker per tier, no Retry-After",
      refusal.why["code"] == "context_too_large" and refusal.why["retry_after_s"] is None
      and [b["tier"] for b in refusal.why["blockers"]] == [0, 1, 2], str(refusal.why))
check("refusal text names prompt, reserve and the largest context",
      "250004 tokens" in refusal.message and "2048 reserved" in refusal.message and "196608" in refusal.message, refusal.message)
event = next((e for e in reversed(state.DECISIONS) if e.get("event") == "context_too_large"), None)
check("journal: event context_too_large with the numbers", event is not None and event["prompt_tokens"] == 250004
      and event["largest_ctx"] == 196608 and event["role"] == "long", str(event))
check("metric: skirnir_context_fit_total{outcome=refused} counts it", fit_counter("refused") == before + 1)
check("metric: the journal event is counted in skirnir_events_total too",
      ((("event", "context_too_large"),) in (state.METRICS["counters"].get("skirnir_events_total") or {})))
req = routing(chat(250000), role(), TIERS, client_ctx=8192)
refusal = proxy._context_refusal("long:latest", role(), TIERS, req)
check("a client num_ctx below the tiers caps the local tiers and the message says so",
      failed(refusal) and "num_ctx 8192 caps the local tiers" in refusal.message and "8192" in refusal.message, refusal.message)
req = routing(chat(30000), role(), TIERS)
check("a prompt one tier can hold is not refused", proxy._context_refusal("long:latest", role(), TIERS, req) is None)


async def http(body, err, path="/api/chat"):
    """The whole request path up to the selection, as a client sees it."""
    raw = make_mocked_request("POST", path, headers={"Content-Type": "application/json"})
    resp = await proxy._route_inner(raw, path, copy.deepcopy(body), None, err)
    return resp.status, json.loads(resp.body)


state.CFG.roles["long:latest"] = role()
status, body = asyncio.run(http(chat(250000), ollama_error))
check("HTTP, Ollama form: 400 with code and blockers", status == 400 and body["code"] == "context_too_large"
      and len(body["blockers"]) == 3 and body["error"].startswith("prompt is too long"), f"{status} {body.get('code')}")
status, body = asyncio.run(http(chat(250000), openai_error))
check("HTTP, OpenAI form: 400 invalid_request_error, error.code context_too_large",
      status == 400 and body["error"]["code"] == "context_too_large" and body["error"]["type"] == "invalid_request_error",
      f"{status} {body}"[:200])
status, body = asyncio.run(http(chat(250000), anthropic_error))
check("HTTP, Anthropic form: 400 invalid_request_error (not 529: retrying does not help), error.skirnir.code",
      status == 400 and body["error"]["type"] == "invalid_request_error" and body["error"]["skirnir"]["code"] == "context_too_large",
      f"{status} {body}"[:200])

# --- 4) Images do not count; the reserve follows num_predict -----------------------------------------------------------
image = "iVBORw0KGgo" * 20000   # 220 kB of base64: as text it would be ~63k tokens
with_images = {"model": "long:latest", "messages": [{"role": "user", "content": text(1000), "images": [image, image]}]}
fleet()
pick, req = choose(with_images)
check("chat images do not count: short text with two large images stays on the warm 16k tier",
      picked(pick) == (2, "gpu-small") and req.context_need is None, str(picked(pick)))
gen = {"model": "long:latest", "prompt": text(1000), "images": [image]}
check("generate images do not count", context_check.fit_need(gen, "/api/generate", role(), TIERS, None) is None)
long_gen = context_check.fit_need({"model": "long:latest", "prompt": text(20000), "images": [image]}, "/api/generate", role(),
                                  TIERS, None)
check("a long generate prompt is measured by its text only", long_gen is not None and long_gen["prompt_tokens"] == 20000,
      str(long_gen))
fit = state.CFG.context_fit
check("reserve: no num_predict -> output_reserve_tokens", context_check.output_reserve({}, fit) == 2048)
check("reserve: num_predict 512 -> 512", context_check.output_reserve({"options": {"num_predict": 512}}, fit) == 512)
check("reserve: num_predict 32000 (Anthropic max_tokens) -> capped at max_output_reserve_tokens",
      context_check.output_reserve({"options": {"num_predict": 32000}}, fit) == 8192)
check("reserve: num_predict -1 / -2 / true -> output_reserve_tokens",
      [context_check.output_reserve({"options": {"num_predict": v}}, fit) for v in (-1, -2, True)] == [2048, 2048, 2048])
pick, req = choose(chat(12000, options={"num_predict": 6000}))
check("12k prompt + num_predict 6000 does not fit the 16k tier: the 65k tier", picked(pick) == (1, "gpu-small"), str(picked(pick)))

# --- 5) Cloud tiers: eligible with enough context, the client's num_ctx does not shrink them, skipped when too small ---
CLOUD_TIERS = [SMALL_TIER, CLOUD_TIER]
fleet()
pick, req = choose(chat(30000), tiers=CLOUD_TIERS, cls=OpenRouting)
check("30k prompt: the local 16k tier is skipped, the 131k cloud tier stays eligible and is chosen",
      pick is not None and pick[0] == 1 and pick[3].is_cloud and skipped_for_context(req) == [0], f"{pick and pick[0]} {req.skipped}")
pick, req = choose(chat(30000), tiers=CLOUD_TIERS, client_ctx=8192, cls=OpenRouting)
check("client num_ctx 8192: caps the local tier, not the cloud tier (it never receives num_ctx)",
      pick is not None and pick[0] == 1, f"{pick and pick[0]} {req.skipped}")
pick, req = choose(chat(4000), tiers=[CLOUD_TIER, SMALL_TIER], cls=OpenRouting)
check("short prompt: a cloud tier first in the list is chosen as before", pick is not None and pick[0] == 0 and not req.skipped)
small_cloud = dict(CLOUD_TIER, num_ctx=16384)
pick, req = choose(chat(30000), tiers=[small_cloud, MID_TIER], cls=OpenRouting)
check("a cloud tier too small for the prompt is skipped like a local one",
      picked(pick) == (1, "gpu-small") and skipped_for_context(req) == [0], f"{picked(pick)} {req.skipped}")
r = role(tiers=[SMALL_TIER, small_cloud])
req = routing(chat(30000), r, r["tiers"], cls=OpenRouting)
refusal = proxy._context_refusal("long:latest", r, r["tiers"], req)
check("cloud and local tiers all too small: refused", failed(refusal) and refusal.status == 400)


class NoCloud(request.Routing):
    """A request that may not use the cloud (data class, client): the cloud tier is blocked."""

    def tier_blocked(self, tier):
        return "data class personal" if tier.get("cloud") else None


r = role(tiers=CLOUD_TIERS)
req = routing(chat(30000), r, CLOUD_TIERS, cls=NoCloud)
refusal = proxy._context_refusal("long:latest", r, CLOUD_TIERS, req)
check("only a blocked cloud tier could hold it: refused for the context of the tiers it may use",
      failed(refusal) and refusal.status == 400 and [b["tier"] for b in refusal.why["blockers"]] == [0], str(refusal))

# --- 6) Left alone: off for the role, managed sessions, embeddings -----------------------------------------------------
check("context fit off for the role: no need", context_check.fit_need(chat(250000), "/api/chat", role(False), TIERS, None) is None)
check("managed session: the context manager fits it, no need",
      context_check.fit_need(chat(250000), "/api/chat", role(), TIERS, None, managed=True) is None)
check("embeddings: no prompt the estimate reads, no need",
      context_check.fit_need({"model": "long:latest", "input": text(250000)}, "/api/embed", role(), TIERS, None) is None)
check("a concrete model (no role, no context_fit key): no need",
      context_check.fit_need(chat(250000), "/api/chat", {"name": SMALL, "exposed": SMALL}, [SMALL_TIER], None) is None)

# --- 7) Configuration: default off everywhere, global switch with per-role override, invalid values refused ------------
state.CFG.roles.pop("long:latest")   # the synthetic role of the HTTP checks is no configured role
check("default: modes.context_fit off, reserves 2048 / 8192", state.CFG.context_fit == {
    "enabled": False, "output_reserve_tokens": 2048, "max_output_reserve_tokens": 8192}, str(state.CFG.context_fit))
check("default: every role of the example configuration has context fit off",
      not any(r["context_fit"] for r in state.CFG.roles.values() if r["name"] != "long"))
check("roles_as_config shows override and effective value",
      config.roles_as_config()["standard"]["context_fit"] is None and config.roles_as_config()["standard"]["context_fit_effective"] is False)

tmp = tempfile.mkdtemp(prefix="selftest_context_tiers_")
try:
    PATH = os.path.join(tmp, "config.yaml")
    BASE = config.load_yaml(EXAMPLE)

    def load(change):
        raw = copy.deepcopy(BASE)
        change(raw)
        with open(PATH, "w", encoding="utf-8") as f:
            yaml.safe_dump(raw, f, allow_unicode=True)
        return config.Config.load(PATH, use_overrides=False)

    def modes_fit(value):
        return lambda raw: raw["modes"].__setitem__("context_fit", value)

    cfg = load(lambda raw: raw["modes"].pop("context_fit"))
    check("without modes.context_fit the configuration loads, off", not failed(cfg) and cfg.context_fit["enabled"] is False)

    def global_on_code_off(raw):
        raw["modes"]["context_fit"] = {"enabled": True}
        raw["roles"]["code"]["context_fit"] = False

    cfg = load(global_on_code_off)
    check("global on, roles.code.context_fit false: on for the others, off for code",
          not failed(cfg) and cfg.roles["standard:latest"]["context_fit"] and not cfg.roles["code:latest"]["context_fit"])
    cfg = load(lambda raw: raw["roles"]["code"].__setitem__("context_fit", True))
    check("global off, roles.code.context_fit true: on for code only",
          not failed(cfg) and cfg.roles["code:latest"]["context_fit"] and not cfg.roles["standard:latest"]["context_fit"])
    for change, where in ((modes_fit({"enabled": "yes"}), "modes.context_fit.enabled"),
                          (modes_fit({"output_reserve_tokens": -1}), "modes.context_fit.output_reserve_tokens"),
                          (modes_fit({"max_output_reserve_tokens": 10 ** 7}), "modes.context_fit.max_output_reserve_tokens"),
                          (modes_fit({"output_reserve_tokens": "many"}), "modes.context_fit.output_reserve_tokens"),
                          (modes_fit({"enabled": True, "reserve": 1}), "modes.context_fit.reserve"),
                          (modes_fit(["on"]), "modes.context_fit"),
                          (lambda raw: raw["roles"]["code"].__setitem__("context_fit", "yes"), "roles.code.context_fit")):
        cfg = load(change)
        check(f"refused: {where}", failed(cfg) and cfg.status == 400 and where in cfg.message, getattr(cfg, "message", "loaded"))
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print(f"\n{len(FAILS)} FAIL" if FAILS else "\nall PASS")
sys.exit(1 if FAILS else 0)
