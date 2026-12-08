#!/usr/bin/env python3
"""Self-test (router 0.60.0, ADR-0175): node affinity derived from the conversation's prefix when no session id is sent.

Until router 0.60.0 a conversation stayed on the warm node, whose prompt cache holds its start, only when the client sent
`routing.session_id`. With `prefix_affinity` on for a role, a chat without it is remembered under a keyed hash (HMAC with a
random key per process) of the client's identity and the messages up to and including the first user message. This test
covers: which requests get a key and which do not (switch off, explicit session id, managed session, no client identity,
not a chat, no user message), that later turns of a conversation give the same key and a changed system prompt, another
first message or another client a different one; the table's expiry and bound; the selection (the warm node of the
conversation serves the tier the selection chose, never another tier, never a busy, cold or excluded node); through the
whole request path the same prefix goes to the same warm node, another client gets no affinity from it, the switch off
changes nothing, an explicit session id wins, the answer retry's tier and a cloud tier are not remembered, concrete models
take no part; no content and no hash in logs, headers, body or journal; the configuration (default off, per-role override,
invalid values refused, web UI key). Runs without router process, network, agent or provider."""
import asyncio
import base64
import copy
import json
import logging
import os
import shutil
import sys
import tempfile
import time

import yaml
from aiohttp.test_utils import make_mocked_request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "router"))
from skirnir_router import admin, cloud, config, metrics, nodes, perf, proxy, request, scheduler, settings, state  # noqa: E402
from skirnir_router.common import ollama_error  # noqa: E402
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
BIG, SMALL, CLOUD_MODEL = "example-big:27b", "example-small:8b", "synthetic-cloud-chat"
NEED = {BIG: 18.0, SMALL: 6.0}
state.CFG.need_gib = lambda model, ctx, node=None: NEED[model]   # VRAM sizing is not under test here
BIG_TIER = {"model": BIG, "num_ctx": 32768, "busy_ok": False}
SMALL_TIER = {"model": SMALL, "num_ctx": 8192, "busy_ok": True}
CLOUD_TIER = {"model": CLOUD_MODEL, "num_ctx": 131072, "busy_ok": False, "cloud": "synthetic"}
state.CLOUD = {"synthetic": cloud.CloudTarget("synthetic", {"kind": "openai", "base_url": "https://provider.invalid/"})}
MARKER = "SYNTHETIC-PREFIX-MARKER-41"   # stands for conversation content; must never show up outside the request itself
SYSTEM = {"role": "system", "content": f"You are a test assistant. {MARKER}"}
FIRST = {"role": "user", "content": f"Plan the example garden. {MARKER}"}
TURN1 = [SYSTEM, FIRST]
TURN2 = [SYSTEM, FIRST, {"role": "assistant", "content": "Sure."}, {"role": "user", "content": "And the paths?"}]

# --- Node and provider fakes ---------------------------------------------------------------------------------------------

CALLS = []


class Upstream:
    def __init__(self, payload):
        self.status = 200
        self.data = json.dumps(payload).encode()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def read(self):
        return self.data

    async def text(self):
        return self.data.decode()


def chat_answer(content):
    return {"model": "upstream", "created_at": "2026-12-08T00:00:00Z", "message": {"role": "assistant", "content": content},
            "done": True, "done_reason": "stop", "total_duration": 2_000_000_000, "load_duration": 0,
            "prompt_eval_count": 12, "prompt_eval_duration": 100_000_000, "eval_count": 40, "eval_duration": 1_000_000_000}


ANSWERS = {}


async def fake_nreq(node, method, path, **kw):
    CALLS.append((node.name, kw["json"]["model"]))
    return Upstream(copy.deepcopy(ANSWERS.get(kw["json"]["model"], chat_answer("Hello"))))


async def fake_cloud_run(target, path, out, model, stream):
    CALLS.append((target.name, model))
    return {"p_tok": 12, "c_tok": 40}, chat_answer("Hello from the cloud")


nodes.nreq = fake_nreq
cloud.run = fake_cloud_run
cloud.request_block_reason = lambda req, body, client: None   # the cloud guards are not under test here
cloud.provider_block_reason = lambda tier, req=None: None


def node(name, weight, loaded=(BIG, SMALL)):
    now = time.time()
    n = nodes.Node(name, {"vram_total_gib": 48.0})
    n.state, n.hb_ts, n.free_at = "free", now, now
    n.gpu_util, n.vram_total_gib, n.vram_used_gib, n.vram_free_gib = 5, 48.0, 2.0, 46.0
    n.models = {BIG, SMALL}
    n.loaded = {m: NEED[m] for m in loaded}
    n.weight = weight
    return n


def fleet(a_weight=2, b_weight=1):
    """Two nodes with both models loaded; the higher weight wins the selection's rank."""
    a, b = node("gpu-a", a_weight), node("gpu-b", b_weight)
    state.NODES = {a.name: a, b.name: b}
    for target in state.CLOUD.values():
        target.breaker, target.failures = "closed", []
    return a, b


def use_role(prefix=True, tiers=(BIG_TIER, SMALL_TIER), retry=False):
    r = {"name": "chat", "exposed": "chat:latest", "latency_first": True, "tiers": list(tiers), "context_fit": False,
         "answer_retry": retry, "prefix_affinity": prefix, "priority": "normal"}
    state.CFG.roles["chat:latest"] = r
    return r


def chat(messages, **extra):
    return {"model": "chat:latest", "messages": copy.deepcopy(messages), "stream": False, **extra}


def routing(session_id=None, sess=None):
    r = request.Routing.fresh()
    r.session_id, r.session = session_id, sess
    return r


# --- 1) Which requests get a key ------------------------------------------------------------------------------------------
ROLE = use_role()
K = request.prefix_key
key1 = K(chat(TURN1), "/api/chat", ROLE, "agent-a", routing())
check("a chat to a role with prefix affinity on gets a key: its client and a 32-byte digest",
      isinstance(key1, request.PrefixKey) and key1.client == "agent-a" and isinstance(key1.digest, bytes) and len(key1.digest) == 32)
check("the key's repr leaves the hash out", key1.digest.hex() not in repr(key1) and repr(key1.digest) not in repr(key1)
      and "agent-a" in repr(key1), repr(key1))
check("the next turn of the same conversation gives the same key", K(chat(TURN2), "/api/chat", ROLE, "agent-a", routing()) == key1)
check("the same request again gives the same key (deterministic within the process)",
      K(chat(TURN1), "/api/chat", ROLE, "agent-a", routing()) == key1)
reordered = [{"content": SYSTEM["content"], "role": "system"}, {"content": FIRST["content"], "role": "user"}]
check("the order of the fields in a message does not matter", K(chat(reordered), "/api/chat", ROLE, "agent-a", routing()) == key1)
key_b = K(chat(TURN1), "/api/chat", ROLE, "agent-b", routing())
check("another client with the same prefix gets its own table and another hash",
      key_b is not None and key_b.client == "agent-b" and key_b.digest != key1.digest)


def digest(messages, client="agent-a"):
    k = K(chat(messages), "/api/chat", ROLE, client, routing())
    return None if k is None else k.digest


changed_system = [{"role": "system", "content": "You are a different assistant."}, FIRST]
check("a changed system prompt is a new conversation", digest(changed_system) not in (key1.digest, None))
other_first = [SYSTEM, {"role": "user", "content": "Something else."}]
check("another first user message is a new conversation", digest(other_first) not in (key1.digest, None))
no_system = [FIRST, {"role": "assistant", "content": "Sure."}]
check("without a system message the first user message alone is the prefix", digest(no_system) == digest([FIRST]))
check("a client name that is a prefix of the content cannot collide (client and messages are separate JSON values)",
      digest([{"role": "user", "content": "x"}], "a") != digest([{"role": "user", "content": "x"}], "a\""))
surrogate = [{"role": "user", "content": "\ud800 lone surrogate"}]
check("a lone surrogate in the content is hashed, not refused", isinstance(digest(surrogate), bytes))
check("no key: the role has prefix affinity off", K(chat(TURN1), "/api/chat", dict(ROLE, prefix_affinity=False), "agent-a", routing()) is None)
check("no key: a concrete model (no role, no switch)", K(chat(TURN1), "/api/chat", {"name": BIG, "exposed": BIG}, "agent-a", routing()) is None)
check("no key: an explicit session id wins", K(chat(TURN1), "/api/chat", ROLE, "agent-a", routing(session_id="conv-1")) is None)
check("no key: a managed session", K(chat(TURN1), "/api/chat", ROLE, "agent-a", routing(sess={"id": "s"})) is None)
check("no key: no client identity (anonymous requests cannot be kept apart)", K(chat(TURN1), "/api/chat", ROLE, None, routing()) is None)
check("no key: /api/generate has no conversation",
      K({"model": "chat:latest", "prompt": "Hi"}, "/api/generate", ROLE, "agent-a", routing()) is None)
check("no key: embeddings", K({"model": "chat:latest", "input": "Hi"}, "/api/embed", ROLE, "agent-a", routing()) is None)
check("no key: no user message", K(chat([SYSTEM]), "/api/chat", ROLE, "agent-a", routing()) is None)
check("no key: messages not a list", K({"model": "chat:latest", "messages": "Hi"}, "/api/chat", ROLE, "agent-a", routing()) is None)
check("no key: no messages at all (Ollama's load call)", K({"model": "chat:latest"}, "/api/chat", ROLE, "agent-a", routing()) is None)

# --- 2) The tables: one per client, expiry like the sessions, bounded, oldest first ----------------------------------------
state.PREFIX_AFFINITY.clear()
request.remember_prefix(key1, "gpu-a", BIG)
entry = state.PREFIX_AFFINITY.get("agent-a", {}).get(key1.digest) or {}
check("remembered in the client's table: node and model, nothing else", request.prefix_affinity(key1) is not None
      and set(entry) == {"node", "model", "t"} and entry["node"] == "gpu-a", str(entry))
check("another client's key finds nothing there", request.prefix_affinity(key_b) is None
      and request.prefix_affinity(request.PrefixKey("agent-b", key1.digest)) is None)
request.remember_prefix(None, "gpu-a", BIG)
check("no key: nothing remembered", request.prefix_count() == 1)
check("lookup without a key: None", request.prefix_affinity(None) is None)
entry["t"] = time.time() - state.CFG.session_ttl_s - 1
check("expired after router.session_affinity_ttl_s, and dropped on lookup",
      request.prefix_affinity(key1) is None and key1.digest not in state.PREFIX_AFFINITY.get("agent-a", {}))
state.PREFIX_AFFINITY.clear()
old = time.time() - state.CFG.session_ttl_s - 5
state.PREFIX_AFFINITY.update({"agent-a": {b"old-1": {"node": "gpu-a", "model": BIG, "t": old}},
                              "agent-c": {b"old-2": {"node": "gpu-a", "model": BIG, "t": old},
                                          b"old-3": {"node": "gpu-a", "model": BIG, "t": old}}})
request.remember_prefix(key1, "gpu-b", BIG)
check("remembering drops expired entries of every client, and a table left empty",
      state.PREFIX_AFFINITY == {"agent-a": {key1.digest: state.PREFIX_AFFINITY["agent-a"][key1.digest]}},
      str({c: len(t) for c, t in state.PREFIX_AFFINITY.items()}))
state.PREFIX_AFFINITY["agent-c"] = {b"stale": {"node": "gpu-a", "model": BIG, "t": old}}
check("the count leaves expired entries out and drops them, without a new remember (router 0.62.0)",
      request.prefix_count() == 1 and "agent-c" not in state.PREFIX_AFFINITY, str(state.PREFIX_AFFINITY.keys()))
real_max = request.PREFIX_MAX
request.PREFIX_MAX = 3
state.PREFIX_AFFINITY.clear()


def remember(client, name, node_name="gpu-a"):
    request.remember_prefix(request.PrefixKey(client, name), node_name, BIG)


for k in (b"k1", b"k2", b"k3"):
    remember("agent-a", k)
remember("agent-b", b"b1")
remember("agent-a", b"k1", "gpu-b")   # used again: moves to the end
remember("agent-a", b"k4")
check("bounded per client: above the limit the client's least recently used entry goes",
      list(state.PREFIX_AFFINITY["agent-a"]) == [b"k3", b"k1", b"k4"], str(list(state.PREFIX_AFFINITY["agent-a"])))
for i in range(10):
    remember("agent-a", f"flood-{i}".encode())
check("rejected: one client's many conversations never push out another client's entry",
      list(state.PREFIX_AFFINITY["agent-b"]) == [b"b1"] and len(state.PREFIX_AFFINITY["agent-a"]) == 3)
check("the count covers every client", request.prefix_count() == 4)
request.PREFIX_MAX = real_max
check("the bound is 1000 entries per client", request.PREFIX_MAX == 1000)

# --- 3) The selection ------------------------------------------------------------------------------------------------------
TIERS = [BIG_TIER, SMALL_TIER]


def choose(key, exclude=(), tiers=TIERS):
    req = routing()
    req.prefix_key = key
    return scheduler.choose(ROLE, tiers, None, time.time(), exclude, req), req


state.PREFIX_AFFINITY.clear()
a, b = fleet()
pick, req = choose(key1)
check("without a remembered node the selection is unchanged (gpu-a, higher weight)", pick[3] is a and req.reason == "warm-first",
      f"{pick[3].name} {req.reason}")
request.remember_prefix(key1, "gpu-b", BIG)
pick, req = choose(key1)
check("remembered gpu-b with the model warm and a free slot: gpu-b serves the same tier, reason affinity",
      pick[0] == 0 and pick[3] is b and req.reason == "affinity", f"{pick[0]} {pick[3].name} {req.reason}")
pick, req = choose(None)
check("another conversation (no entry) still goes by the selection", pick[3] is a and req.reason == "warm-first")
b.inflight = b.effective_max_inflight()
pick, req = choose(key1)
check("rejected: the warm node is busy (no free slot) -> the selection's own node, no waiting for the cache",
      pick[3] is a and req.reason != "affinity", f"{pick[3].name} {req.reason}")
b.inflight = 0
b.loaded = {SMALL: NEED[SMALL]}
pick, req = choose(key1)
check("rejected: the model is no longer warm on the remembered node -> the selection decides", pick[3] is a and req.reason != "affinity",
      f"{pick[3].name} {req.reason}")
b.loaded = {BIG: NEED[BIG], SMALL: NEED[SMALL]}
pick, req = choose(key1, exclude=("gpu-b",))
check("rejected: the remembered node was already tried for this request", pick[3] is a and req.reason != "affinity")
b.state = "offline"
pick, req = choose(key1)
check("rejected: the remembered node is no candidate (offline)", pick[3] is a and req.reason != "affinity")
a, b = fleet()
state.PREFIX_AFFINITY.clear()
request.remember_prefix(key1, "gpu-b", SMALL)
pick, req = choose(key1)
check("the tier never changes: remembered on the small model, the selection's big tier stays (gpu-a)",
      pick[0] == 0 and pick[1]["model"] == BIG and pick[3] is a and req.reason == "warm-first", f"{pick[0]} {pick[3].name} {req.reason}")
state.SESSIONS["conv-x"] = {"node": "gpu-b", "model": SMALL, "t": time.time()}
sreq = routing(session_id="conv-x")
spick = scheduler.choose(ROLE, TIERS, None, time.time(), (), sreq)
check("(unlike an explicit session id, which follows its model to the later tier)", spick[0] == 1 and spick[3] is b
      and sreq.reason == "affinity", f"{spick[0]} {spick[3].name}")
state.SESSIONS.pop("conv-x")
a.loaded = {SMALL: NEED[SMALL]}
b.loaded = {SMALL: NEED[SMALL]}
pick, req = choose(key1)
check("the tier the selection chose holds the remembered model: its warm node serves (small tier, gpu-b)",
      pick[0] == 1 and pick[3] is b and req.reason == "affinity", f"{pick[0]} {pick[3].name} {req.reason}")
a, b = fleet()
ctx_req = routing()
ctx_req.prefix_key = key1
ctx_req.context_need = {"prompt_tokens": 20000, "reserve_tokens": 1000, "client_ctx": None}
state.PREFIX_AFFINITY.clear()
request.remember_prefix(key1, "gpu-b", SMALL)
cpick = scheduler.choose(ROLE, TIERS, None, time.time(), (), ctx_req)
check("context fit: a tier too small for the prompt stays out even when the conversation was there",
      cpick[0] == 0 and cpick[1]["model"] == BIG, f"{cpick[0]}")
check("a selection without a request (views: /metrics, HA) is unchanged", scheduler.choose(ROLE, TIERS, None, time.time()) is not None)

# Review fixes: the remembered node never forces a reload, and never wins against the selection's own signals
a, b = fleet()
state.PREFIX_AFFINITY.clear()
request.remember_prefix(key1, "gpu-b", BIG)
for lc, takes in ((8192, False), (16384, False), (65536, False), (32768, True)):
    b.loaded_context = (lambda value: (lambda model: value if model == BIG else None))(lc)
    pick, req = choose(key1)
    out, sent_ctx = proxy._backend_body(chat(TURN2), ROLE, pick[1], pick[2], pick[3])
    if takes:
        check(f"loaded with {lc} on gpu-b, the tier asks {BIG_TIER['num_ctx']}: gpu-b serves without a reload "
              f"(num_ctx {sent_ctx})", pick[3] is b and req.reason == "affinity" and sent_ctx == lc, f"{pick[3].name} {sent_ctx}")
    else:
        check(f"rejected: loaded with {lc} on gpu-b, the tier asks {BIG_TIER['num_ctx']}: a reload -> the selection's node",
              pick[3] is a and req.reason != "affinity", f"{pick[3].name} {req.reason}")
del b.loaded_context
guard = dict(state.CFG.gpu_guard)
state.CFG.gpu_guard["enabled"] = True
for gs in ("high_load", "throttled"):
    b.guard_state = (lambda value: (lambda: value))(gs)
    pick, req = choose(key1)
    check(f"rejected: the GPU guard reports {gs} on the remembered node -> the selection's node",
          pick[3] is a and req.reason != "affinity", f"{pick[3].name} {req.reason}")
del b.guard_state
state.CFG.gpu_guard.clear()
state.CFG.gpu_guard.update(guard)
b.breaker = "half_open"
pick, req = choose(key1)
check("rejected: the breaker probes the remembered node -> the selection's node", pick[3] is a and req.reason != "affinity",
      f"{pick[3].name} {req.reason}")
b.breaker = "closed"
real_error_rate = perf.error_rate
perf.error_rate = lambda model, name: 0.25 if name == "gpu-b" else 0.0
pick, req = choose(key1)
perf.error_rate = real_error_rate
check("rejected: the model failed on the remembered node recently -> the selection's node",
      pick[3] is a and req.reason != "affinity", f"{pick[3].name} {req.reason}")
pick, req = choose(key1)
check("all clear again: the remembered node serves", pick[3] is b and req.reason == "affinity", f"{pick[3].name} {req.reason}")

# --- 4) Through the whole request path -----------------------------------------------------------------------------------
LOGS = []


class Capture(logging.Handler):
    def emit(self, record):
        LOGS.append(record.getMessage() + " " + repr(record.args))


ROUTER_LOG = logging.getLogger("router")
ROUTER_LOG.addHandler(Capture(level=logging.DEBUG))
ROUTER_LOG.setLevel(logging.DEBUG)
OUTPUTS = []   # every header and body the client got


async def http(body, client="agent-a"):
    raw = make_mocked_request("POST", "/api/chat", headers={"Content-Type": "application/json"})
    if client is not None:
        raw["client"] = client
    return await proxy._route_inner(raw, "/api/chat", copy.deepcopy(body), None, ollama_error)


def send(body, client="agent-a"):
    CALLS.clear()
    resp = asyncio.run(http(body, client))
    OUTPUTS.append(json.dumps(dict(resp.headers)) + resp.body.decode("utf-8", "replace"))
    rid = resp.headers.get("X-Skirnir-Request-Id")
    events = [e for e in state.DECISIONS if e.get("request_id") == rid]
    return resp, json.loads(resp.body), list(CALLS), events


def entries():
    return [e for table in state.PREFIX_AFFINITY.values() for e in table.values()]


def route_event(events):
    found = [e for e in events if e.get("event") == "route"]
    return found[-1] if found else {}


use_role()
state.PREFIX_AFFINITY.clear()
fleet(a_weight=2, b_weight=1)
resp, body, calls, events = send(chat(TURN1, routing={}))
check("turn 1: the selection's node (gpu-a)", calls == [("gpu-a", BIG)] and resp.status == 200, str(calls))
check("turn 1: the routing block says the affinity was derived, nothing more", body["routing"].get("affinity") == "prefix"
      and body["routing"]["reason"] == "warm-first", str(body["routing"]))
check("turn 1: the journal's route entry says it too", route_event(events).get("affinity") == "prefix", str(route_event(events)))
check("turn 1: one entry remembered: gpu-a with the big model", request.prefix_count() == 1 and entries()[0]["node"] == "gpu-a")
fleet(a_weight=1, b_weight=2)   # now the selection alone would pick gpu-b
resp, body, calls, events = send(chat(TURN2, routing={}))
check("turn 2: the same prefix goes to the same warm node (gpu-a), although gpu-b ranks higher now",
      calls == [("gpu-a", BIG)] and body["routing"]["reason"] == "affinity" and body["routing"]["affinity"] == "prefix",
      f"{calls} {body['routing'].get('reason')}")
check("turn 2: candidates still show the ranking (gpu-b first)", [c["node"] for c in body["routing"]["candidates"]] == ["gpu-b", "gpu-a"],
      str(body["routing"]["candidates"]))
resp, body, calls, events = send(chat(TURN2, routing={}), client="agent-b")
check("another client with the same conversation gets no affinity from it (gpu-b by rank)",
      calls == [("gpu-b", BIG)] and body["routing"]["reason"] == "warm-first", f"{calls} {body['routing'].get('reason')}")
check("... and is remembered apart, in its own table", request.prefix_count() == 2 and sorted(state.PREFIX_AFFINITY) == ["agent-a", "agent-b"])
resp, body, calls, events = send(chat(TURN2), client=None)
check("no client identity: no affinity, selection as before", calls == [("gpu-b", BIG)] and route_event(events).get("affinity") is None
      and request.prefix_count() == 2, f"{calls}")
resp, body, calls, events = send(chat(TURN2))
check("a client that sends no routing block gets an unchanged body (no routing block), still kept on gpu-a",
      "routing" not in body and calls == [("gpu-a", BIG)], f"{calls}")

state.SESSIONS["conv-2"] = {"node": "gpu-b", "model": BIG, "t": time.time()}
fleet(a_weight=2, b_weight=1)
resp, body, calls, events = send(chat(TURN2, routing={"session_id": "conv-2"}))
check("an explicit session_id wins: its node (gpu-b) serves, no derived affinity", calls == [("gpu-b", BIG)]
      and body["routing"]["reason"] == "affinity" and "affinity" not in body["routing"]
      and body["routing"]["session_id"] == "conv-2", f"{calls} {body['routing']}")
check("... and the prefix entry is not touched by it", sorted(e["node"] for e in entries()) == ["gpu-a", "gpu-b"])
state.SESSIONS.pop("conv-2")

use_role(prefix=False)
state.PREFIX_AFFINITY.clear()
fleet(a_weight=2, b_weight=1)
send(chat(TURN1, routing={}))
fleet(a_weight=1, b_weight=2)
resp, body, calls, events = send(chat(TURN2, routing={}))
check("switch off: nothing changes - turn 2 goes by rank (gpu-b), no affinity field, nothing remembered",
      calls == [("gpu-b", BIG)] and body["routing"]["reason"] == "warm-first" and "affinity" not in body["routing"]
      and route_event(events).get("affinity") is None and state.PREFIX_AFFINITY == {}, f"{calls} {body['routing']}")

use_role(retry=True)
state.PREFIX_AFFINITY.clear()
fleet(a_weight=2, b_weight=1)
ANSWERS[BIG] = chat_answer("")   # an empty answer: the retry asks the small tier once (ADR-0169)
resp, body, calls, events = send(chat(TURN1, routing={}))
del ANSWERS[BIG]
check("answer retry: the empty big answer is retried on the small tier", calls == [("gpu-a", BIG), ("gpu-a", SMALL)]
      and body["routing"].get("retry") == "empty", str(calls))
check("answer retry: the retry's one-off tier is not remembered; the conversation stays with the big model on gpu-a",
      [(e["node"], e["model"]) for e in entries()] == [("gpu-a", BIG)], str(entries()))

use_role(tiers=(CLOUD_TIER,))
state.PREFIX_AFFINITY.clear()
resp, body, calls, events = send(chat(TURN1, routing={}))
check("a cloud tier serves, but nothing is remembered (no prompt cache of ours to keep)",
      calls == [(state.CLOUD["synthetic"].name, CLOUD_MODEL)] and state.PREFIX_AFFINITY == {}, f"{calls} {request.prefix_count()}")

use_role()
state.CFG.expose_concrete = True
state.CFG.prefix_affinity = True
real_auth = getattr(state.CFG, "client_auth", None)
state.CFG.client_auth = {"mode": "observe", "clients": {"agent-a": {"models": True}}, "audit_log": None}   # concrete grant
state.PREFIX_AFFINITY.clear()
resp, body, calls, events = send({**chat(TURN1, routing={}), "model": BIG})
check("a concrete model takes no part, also with the global switch on", resp.status == 200 and "affinity" not in body["routing"]
      and state.PREFIX_AFFINITY == {}, f"{resp.status} {body.get('routing', body)}")
state.CFG.client_auth = real_auth
state.CFG.prefix_affinity = False
state.CFG.expose_concrete = False

# --- 5) No content and no hash outside the request ------------------------------------------------------------------------
use_role()
state.PREFIX_AFFINITY.clear()
fleet()
send(chat(TURN1, routing={}))
send(chat(TURN2, routing={}))
keys = [d for table in state.PREFIX_AFFINITY.values() for d in table]
forms = set()
for k in keys:
    forms |= {k.hex(), k.hex().upper(), base64.b64encode(k).decode(), base64.urlsafe_b64encode(k).decode().rstrip("="), repr(k)}
    forms |= {k.hex()[:16], k.hex()[-16:]}   # a truncated form would leak just the same
journal = json.dumps(state.DECISIONS, default=str)
log_text = "\n".join(LOGS)
metric_text = repr(state.METRICS) + metrics.render()   # stored series and the /metrics page with its gauges
check("/metrics shows the table's size as a gauge", f"skirnir_prefix_affinities {len(keys)}" in metric_text
      or f"skirnir_prefix_affinities {float(len(keys))}" in metric_text,
      [line for line in metrics.render().splitlines() if "prefix" in line])
check("there were route log lines and journal entries to look at", "route /api/chat" in log_text and '"event": "route"' in journal)
for where, text in (("logs", log_text), ("journal", journal), ("headers and bodies", "\n".join(OUTPUTS)), ("metrics", metric_text)):
    check(f"no hash in the {where}", not any(f in text for f in forms))
for where, text in (("logs", log_text), ("journal", journal), ("metrics", metric_text)):
    check(f"no message content in the {where}", MARKER not in text)
table_text = repr(state.PREFIX_AFFINITY)
check("the table holds no content: only digests, node, model and time", MARKER not in table_text
      and all(isinstance(k, bytes) and len(k) == 32 for k in keys)
      and all(set(e) == {"node", "model", "t"} for e in entries()) and set(state.PREFIX_AFFINITY) == {"agent-a"})
check("the routing record of a request does not carry the key", all(
    "prefix_key" not in json.dumps(e, default=str) for e in state.DECISIONS))
check("/admin/state shows a count only", "prefix_affinities" in open(admin.__file__, encoding="utf-8").read())

# --- 6) Configuration: default off, global switch with per-role override, invalid values refused --------------------------
state.CFG.roles.pop("chat:latest")   # the synthetic role is no configured role
check("default: modes.prefix_affinity off", state.CFG.prefix_affinity is False)
check("default: every role of the example configuration has prefix affinity off",
      not any(r["prefix_affinity"] for r in state.CFG.roles.values()))
shown = config.roles_as_config()["standard"]
check("roles_as_config shows override and effective value",
      shown["prefix_affinity"] is None and shown["prefix_affinity_effective"] is False)
check("web UI: modes.prefix_affinity is editable, a boolean, default off",
      settings.EDITABLE["modes.prefix_affinity"]["type"] == "bool" and settings.EDITABLE["modes.prefix_affinity"]["default"] is False)
kept = admin._roles_from({"chat": {"tiers": [BIG_TIER], "prefix_affinity": True}})
check("PUT /admin/config keeps a role's prefix_affinity", kept["chat"].get("prefix_affinity") is True, str(kept))

tmp = tempfile.mkdtemp(prefix="selftest_prefix_affinity_")
try:
    PATH = os.path.join(tmp, "config.yaml")
    BASE = config.load_yaml(EXAMPLE)

    def load(change):
        raw = copy.deepcopy(BASE)
        change(raw)
        with open(PATH, "w", encoding="utf-8") as f:
            yaml.safe_dump(raw, f, allow_unicode=True)
        return config.Config.load(PATH, use_overrides=False)

    cfg = load(lambda raw: raw["modes"].pop("prefix_affinity"))
    check("without modes.prefix_affinity the configuration loads, off", not failed(cfg) and cfg.prefix_affinity is False)

    def global_on_code_off(raw):
        raw["modes"]["prefix_affinity"] = True
        raw["roles"]["code"]["prefix_affinity"] = False

    cfg = load(global_on_code_off)
    check("global on, roles.code.prefix_affinity false: on for the others, off for code",
          not failed(cfg) and cfg.roles["standard:latest"]["prefix_affinity"] and not cfg.roles["code:latest"]["prefix_affinity"])
    cfg = load(lambda raw: raw["roles"]["code"].__setitem__("prefix_affinity", True))
    check("global off, roles.code.prefix_affinity true: on for code only",
          not failed(cfg) and cfg.roles["code:latest"]["prefix_affinity"] and not cfg.roles["standard:latest"]["prefix_affinity"])
    for change, where in ((lambda raw: raw["modes"].__setitem__("prefix_affinity", "yes"), "modes.prefix_affinity"),
                          (lambda raw: raw["modes"].__setitem__("prefix_affinity", {"enabled": True}), "modes.prefix_affinity"),
                          (lambda raw: raw["roles"]["code"].__setitem__("prefix_affinity", 1), "roles.code.prefix_affinity")):
        cfg = load(change)
        check(f"refused: {where}", failed(cfg) and cfg.status == 400 and where in cfg.message, getattr(cfg, "message", "loaded"))
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print(f"\n{len(FAILS)} FAIL" if FAILS else "\nall PASS")
sys.exit(1 if FAILS else 0)
