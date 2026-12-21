#!/usr/bin/env python3
"""Self-test (router 0.79.0, ADR-0219): a breaker per (node, model) beside the node's breaker.

Until router 0.79.0 every failure before the first byte counted for the node's breaker, and a request whose attempt failed
left the whole node out. One model that answered every request of one shape with HTTP 500 thus opened the node's breaker,
and every role on the node got 503 (node_failing), although the node and its other models were healthy. Now:

1. Whose failure: an error status the node's server answers with belongs to the model, except 502, 503 and 504 (a
   gateway or a server unavailable as a whole); a connection failure, a timeout or a lost tunnel belongs to the node.
2. A model failure counts for that model's breaker on the node; the node's breaker stays closed; journal event
   `model_breaker` with node, model, state and reason.
3. Failures of two or more models within the window with no good answer of the node between them count for the node's
   breaker, each once; a good answer of the node in between, or a failure outside the window, keeps them apart.
4. Through the whole request path: a 500 of the first tier moves to the next tier on the same node in the same request; once
   the model's breaker is open, requests go to that next tier at once; a role with no other tier gets 503 model_failing; a
   502 or a connection failure leaves the node out and counts for its breaker as before.
5. half_open: one probe of the model, a good answer closes it; the probe penalty in the score; probe_breakers moves a
   model's breaker only while the node's breaker lets requests through.
6. The views: the node snapshot's model_breakers, the problem model_failing, the event counter; a node coming online
   again starts without old failures; a cloud provider keeps one breaker.
Runs without router process, network, agent or provider."""
import asyncio
import copy
import json
import os
import sys
import time

from aiohttp import ClientConnectionError
from aiohttp.test_utils import make_mocked_request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "router"))
from skirnir_router import cloud, config, metrics, nodes, problems, proxy, scheduler, state  # noqa: E402
from skirnir_router.common import ollama_error  # noqa: E402

FAILS = []
EXAMPLE = os.path.join(HERE, "..", "router", "config.example.yaml")


def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{info}]" if info else ""))
    if not cond:
        FAILS.append(name)


state.CFG = config.Config(EXAMPLE, use_overrides=False)
state.CFG.mqtt = None
state.spawn = lambda coro: coro.close()
CFG = state.CFG.breaker
check("the example configuration's breaker: 3 failures in 60 s, open 30 s",
      (CFG["failures"], CFG["window_s"], CFG["open_s"]) == (3, 60, 30), str(CFG))
BIG, MID, SMALL = "example-big:27b", "example-mid:14b", "example-small:8b"
NEED = {BIG: 18.0, MID: 10.0, SMALL: 6.0}
state.CFG.need_gib = lambda model, ctx, node=None: NEED[model]   # VRAM sizing is not under test here
BIG_TIER = {"model": BIG, "num_ctx": 32768, "busy_ok": False}
MID_TIER = {"model": MID, "num_ctx": 16384, "busy_ok": False}
SMALL_TIER = {"model": SMALL, "num_ctx": 8192, "busy_ok": True}
TIERS = [BIG_TIER, MID_TIER, SMALL_TIER]

# --- Fakes: the node answers by model from ANSWERS; CUT raises a connection failure (the node or the way to it) --------
CALLS = []
ANSWERS = {}
CUT = "cut"


class Upstream:
    def __init__(self, status, payload):
        self.status = status
        self.data = json.dumps(payload).encode()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def read(self):
        return self.data

    async def text(self):
        return self.data.decode()


async def fake_nreq(node, method, path, **kw):
    model = kw["json"]["model"]
    CALLS.append((node.name, model))
    status, payload = ANSWERS[(node.name, model)]
    if status == CUT:
        raise ClientConnectionError("synthetic: connection refused")   # exception-ok: the fake node's network fault
    return Upstream(status, copy.deepcopy(payload))


nodes.nreq = fake_nreq


def answer(text):
    return (200, {"model": "upstream", "created_at": "2026-12-21T00:00:00Z", "message": {"role": "assistant", "content": text},
                  "done": True, "done_reason": "stop", "total_duration": 1_000_000_000, "load_duration": 0,
                  "prompt_eval_count": 5, "prompt_eval_duration": 1_000_000, "eval_count": 5, "eval_duration": 100_000_000})


SHAPE_ERROR = (500, {"error": "synthetic: the model rejects this request shape"})


def node(name, models):
    now = time.time()
    n = nodes.Node(name, {"vram_total_gib": 48.0})
    n.state, n.hb_ts, n.free_at = "free", now, now
    n.gpu_util, n.vram_total_gib, n.vram_used_gib, n.vram_free_gib = 5, 48.0, 2.0, 46.0
    n.models = set(models)
    n.loaded = {m: NEED[m] for m in models}
    return n


def fleet():
    """gpu-a holds the big and the mid model (both loaded), gpu-b the small one."""
    a = node("gpu-a", {BIG, MID})
    b = node("gpu-b", {SMALL})
    state.NODES = {a.name: a, b.name: b}
    state.DECISIONS.clear()
    return a, b


def use_role(tiers=TIERS):
    r = {"name": "chat", "exposed": "chat:latest", "latency_first": True, "tiers": list(tiers), "context_fit": False,
         "priority": "normal"}
    state.CFG.roles["chat:latest"] = r
    return r


async def http(body):
    raw = make_mocked_request("POST", "/api/chat", headers={"Content-Type": "application/json"})
    return await proxy._route_inner(raw, "/api/chat", copy.deepcopy(body), None, ollama_error)


def send(answers):
    """One request to the role with these answers: (status, body, calls)."""
    ANSWERS.clear()
    ANSWERS.update(answers)
    CALLS.clear()
    resp = asyncio.run(http({"model": "chat:latest", "messages": [{"role": "user", "content": "Hello"}], "stream": False}))
    return resp.status, json.loads(resp.body), list(CALLS)


def events(kind):
    return [e for e in reversed(state.DECISIONS) if e.get("event") == kind]


def subset(entry, **want):
    return isinstance(entry, dict) and all(entry.get(k) == v for k, v in want.items())


# --- 1) Whose failure ----------------------------------------------------------------------------------------------------
check("failure_scope: 500 and every other error status of the server -> the model",
      all(nodes.failure_scope(s) == nodes.MODEL for s in (500, 505, 507, 404)))
check("failure_scope: 502, 503, 504 speak for the whole server -> the node",
      all(nodes.failure_scope(s) == nodes.NODE for s in (502, 503, 504)))

# --- 2) A model failure counts for the model's breaker on the node -------------------------------------------------------
a, b = fleet()
t0 = 1000.0
for i in range(3):
    a.failed(BIG, t0 + i, "HTTP 500", nodes.MODEL)
mb = a.model_breaker(BIG)
check("three failures of one model -> its breaker on the node is open", mb is not None and mb.breaker == "open", mb and mb.breaker)
check("... the node's breaker stays closed and counts nothing", a.breaker == "closed" and a.breaker_fails == [], str(a.breaker_fails))
check("... the node's other model has no breaker", a.model_breaker(MID) is None)
ev = events("model_breaker")
check("... journal: model_breaker open with node, model and the router's reason",
      ev and subset(ev[0], node="gpu-a", model=BIG, state="open", reason="HTTP 500"), str(ev[:1]))
check("... no node breaker event", events("breaker") == [], str(events("breaker")))
now = t0 + 3
check("assess: the model is out on the node (model_failing, breaker open)",
      scheduler.assess(a, BIG_TIER, 32768, now) == (scheduler.MODEL_FAILING, {"breaker": "open"}))
check("assess: the node's next tier is no blocker", scheduler.assess(a, MID_TIER, 16384, now) == (None, {}))
a, b = fleet()
a.failed(BIG, t0, "HTTP 500", nodes.MODEL)
a.failed(BIG, t0 + 1, "HTTP 500", nodes.MODEL)
check("two failures -> still closed, two counted", a.model_breaker(BIG).breaker == "closed" and len(a.model_breaker(BIG).breaker_fails) == 2)
a.answered(BIG)
check("a good answer of the model clears its count", a.model_breaker(BIG).breaker_fails == [])
a.failed(BIG, t0, "connect: ClientConnectionError", nodes.NODE)
check("a node failure counts for the node's breaker, not the model's",
      len(a.breaker_fails) == 1 and a.model_breaker(BIG).breaker_fails == [], str((a.breaker_fails, a.model_breaker(BIG).breaker_fails)))

# --- 3) Failures of several models count for the node --------------------------------------------------------------------
a, b = fleet()
first = a.failed(BIG, t0, "HTTP 500", nodes.MODEL)
second = a.failed(MID, t0 + 1, "HTTP 500", nodes.MODEL)
check("two models fail without a good answer between -> the node's breaker counts both", a.breaker_fails == [t0, t0 + 1], str(a.breaker_fails))
check("... failed() reports the first as the model's, the second as the node's (the request leaves the node out)",
      (first, second) == (nodes.MODEL, nodes.NODE), str((first, second)))
check("... a node failure is reported as the node's", b.failed(SMALL, t0, "connect: TimeoutError", nodes.NODE) == nodes.NODE)
a.failed(BIG, t0 + 2, "HTTP 500", nodes.MODEL)
check("... a third failure counts once more -> the node's breaker opens (3 in the window)", a.breaker == "open", a.breaker)
ev = events("breaker")
check("... journal: breaker open names the model count", ev and subset(ev[0], node="gpu-a", state="open")
      and ev[0]["reason"] == "HTTP 500; 2 models failing", str(ev[:1]))
a, b = fleet()
a.failed(BIG, t0, "HTTP 500", nodes.MODEL)
a.failed(BIG, t0 + 1, "HTTP 500", nodes.MODEL)
a.answered(MID)
a.failed(SMALL, t0 + 2, "HTTP 500", nodes.MODEL)
check("a good answer of the node between the failures keeps them apart: the node's breaker counts nothing",
      a.breaker == "closed" and a.breaker_fails == [], str(a.breaker_fails))
a, b = fleet()
a.failed(BIG, t0, "HTTP 500", nodes.MODEL)
a.failed(MID, t0 + CFG["window_s"] + 1, "HTTP 500", nodes.MODEL)
check("a failure outside the window does not add up with a later one of another model", a.breaker_fails == [], str(a.breaker_fails))

# --- 4) Through the whole request path -----------------------------------------------------------------------------------
use_role()
a, b = fleet()
night = {("gpu-a", BIG): SHAPE_ERROR, ("gpu-a", MID): answer("from mid"), ("gpu-b", SMALL): answer("from small")}
status, body, calls = send(night)
check("a 500 of the first tier -> the next tier on the same node answers in the same request",
      status == 200 and calls == [("gpu-a", BIG), ("gpu-a", MID)] and body["message"]["content"] == "from mid", str((status, calls)))
check("... the node's breaker counts nothing, the model's one failure", a.breaker_fails == [] and len(a.model_breaker(BIG).breaker_fails) == 1)
for _ in range(2):
    send(night)
check("after three such requests the model's breaker is open, the node's closed",
      a.model_breaker(BIG).breaker == "open" and a.breaker == "closed", str((a.model_breaker(BIG).breaker, a.breaker)))
status, body, calls = send(night)
check("... then the role takes the next tier on the same node at once", status == 200 and calls == [("gpu-a", MID)], str(calls))
use_role([BIG_TIER])
status, body, calls = send(night)
check("a role with no other tier -> 503 model_failing with the model's blocker, not node_failing",
      status == 503 and calls == [] and "is failing on gpu-a" in body["error"], str((status, body)))
use_role()

a, b = fleet()
gateway = {**night, ("gpu-a", BIG): (502, {"error": "synthetic gateway"})}
status, body, calls = send(gateway)
check("a 502 of the first tier -> the node is left out, the other node answers",
      status == 200 and calls == [("gpu-a", BIG), ("gpu-b", SMALL)], str(calls))
check("... and it counts for the node's breaker", len(a.breaker_fails) == 1 and a.model_breaker(BIG) is None, str(a.breaker_fails))
a, b = fleet()
cut = {**night, ("gpu-a", BIG): (CUT, None)}
for _ in range(3):
    status, body, calls = send(cut)
check("a connection failure -> the node is left out (other node answers), three open the node's breaker",
      status == 200 and calls == [("gpu-a", BIG), ("gpu-b", SMALL)] and a.breaker == "open", str((calls, a.breaker)))
status, body, calls = send(cut)
check("... the node's breaker keeps all its models out (node_failing)", calls == [("gpu-b", SMALL)], str(calls))

a, b = fleet()
both = {**night, ("gpu-a", MID): SHAPE_ERROR}
status, body, calls = send(both)
check("two models of one node fail in one request -> both tried, the other node answers",
      status == 200 and calls == [("gpu-a", BIG), ("gpu-a", MID), ("gpu-b", SMALL)], str(calls))
check("... the node's breaker counts both failures", len(a.breaker_fails) == 2, str(a.breaker_fails))
status, body, calls = send(both)
check("... the next such request opens the node's breaker", a.breaker == "open", a.breaker)
a, b = fleet()
a.models.add(SMALL)
a.loaded[SMALL] = NEED[SMALL]
status, body, calls = send({**both, ("gpu-a", SMALL): answer("small on a")})
check("once the node's breaker counted a failure, the request leaves the node out, not only the model",
      status == 200 and calls == [("gpu-a", BIG), ("gpu-a", MID), ("gpu-b", SMALL)], str(calls))

# --- 5) half_open: one probe of the model --------------------------------------------------------------------------------
a, b = fleet()
for _ in range(3):
    a.failed(BIG, time.time(), "HTTP 500", nodes.MODEL)
mb = a.model_breaker(BIG)
mb.breaker_until = time.time() - 1
check("an expired open model breaker lets one request through (pure view)", a.model_breaker_allows(BIG, time.time()))
a.breaker, a.breaker_until = "open", time.time() + 30
scheduler.probe_breakers([BIG_TIER], time.time())
check("probe_breakers leaves the model's breaker open while the node's breaker is open", mb.breaker == "open", mb.breaker)
a.breaker, a.breaker_until = "closed", 0.0
scheduler.probe_breakers([BIG_TIER], time.time())
check("probe_breakers moves it to half_open once the node lets requests through", mb.breaker == "half_open", mb.breaker)
check("... journal: model_breaker half_open", subset(events("model_breaker")[0], model=BIG, state="half_open"))
a.inflight_models[MID] = 1
check("half_open: a request of another model on the node does not block the probe", a.model_breaker_allows(BIG, time.time()))
a.inflight_models[BIG] = 1
check("half_open: one probe of the model only", not a.model_breaker_allows(BIG, time.time()))
a.inflight_models[BIG] = a.inflight_models[MID] = 0
penalty = state.CFG.score["half_open"]
state.PERF.clear()   # the requests above left error rates for these models; only the probe penalty is under test here
check("the probing model gets the probe penalty in the score, the node's other model not",
      round(scheduler.score(a, MID) - scheduler.score(a, BIG), 3) == penalty, str((scheduler.score(a, BIG), scheduler.score(a, MID), penalty)))
status, body, calls = send(night | {("gpu-a", BIG): answer("from big")})
check("a good probe answer closes the model's breaker", status == 200 and calls == [("gpu-a", BIG)] and mb.breaker == "closed",
      str((calls, mb.breaker)))
check("... journal: model_breaker closed", subset(events("model_breaker")[0], model=BIG, state="closed"))

# --- 6) Views ------------------------------------------------------------------------------------------------------------
a, b = fleet()
for _ in range(3):
    a.failed(BIG, time.time(), "HTTP 500", nodes.MODEL)
snap = a.snapshot(time.time())
check("node snapshot: model_breakers lists the model whose breaker is not closed, the node's breaker apart",
      list(snap["model_breakers"]) == [BIG] and snap["model_breakers"][BIG]["state"] == "open"
      and 0 < snap["model_breakers"][BIG]["open_s"] <= 30 and snap["breaker"] == "closed", str(snap["model_breakers"]))
recs = [r for r in problems.compute(time.time()) if r["code"] == "model_failing"]
check("problem model_failing for the model on the node (warning, model as subject)",
      [(r["node"], r["subject"], r["severity"], r["params"]["breaker"], r["params"]["reason"]) for r in recs]
      == [("gpu-a", BIG, "warning", "open", "HTTP 500")], str(recs))
series = state.METRICS["counters"].get("skirnir_events_total") or {}
check("event counter skirnir_events_total{event=model_breaker} without a model label",
      series.get((("event", "model_breaker"), ("node", "gpu-a"), ("state", "open")), 0) >= 1,
      str([k for k in series if ("event", "model_breaker") in k][:3]))
a.breaker_reset()
check("a node coming online again starts without old model failures", a.model_breakers == {} and a.model_fails == [])
target = cloud.CloudTarget("synthetic", {"kind": "openai", "base_url": "https://provider.invalid/"})
target.failed(BIG, time.time(), "HTTP 500", nodes.MODEL)
check("a cloud provider keeps one breaker: a model failure counts for it", len(target.breaker_fails) == 1)
target.answered(BIG)
check("... and a good answer closes it", target.breaker_fails == [] and target.breaker == "closed")
_ = metrics   # the counter above is filled through state.remember

print()
print(f"{len(FAILS)} failures" if FAILS else "all checks passed")
sys.exit(1 if FAILS else 0)
