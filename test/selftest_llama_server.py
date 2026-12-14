#!/usr/bin/env python3
"""Self-test (router 0.66.0 / agent 0.44.0, ADR-0187): llama-server in router mode loads and unloads models one by one.

The agent reports a llama-server in router mode as the fact OLLAMA `model_load_api: "llama-server"` and forwards
POST /models/load and POST /models/unload to it. For such a node the router unloads the big models one by one when the
node turns busy (busy_ok models and models with a request in flight stay), instead of holding the whole server; it
preloads with /models/load when the node is free, loads a model a request needs, and unloads everything for the admin
unload. A plain OpenAI-compatible node keeps the hold, and a node without the fact never gets a /models call.

Checks against a fake tunnel (hold orders) and a fake nreq that plays the node's llama-server and records every call.
Runs without network, agent or server."""
import asyncio
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "router"))
from skirnir_router import config, llama_server, nodes, openai_node, poll, state, unload  # noqa: E402
from skirnir_router.outcome import failed  # noqa: E402

FAILS = []
BIG, CODER, SMALL = "qwen3.6:35b-a3b", "qwen3-coder:30b", "granite4.2:8b"   # rank-1 models and a busy_ok model of the example


def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{info}]" if info else ""))
    if not cond:
        FAILS.append(name)


class FakeWS:
    def __init__(self):
        self.sent = []

    async def send_json(self, msg):
        self.sent.append(msg)


class FakeTunnel:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.ws = FakeWS()

    def name(self):
        return "fake"


class FakeResp:
    def __init__(self, status, body):
        self.status, self.body = status, body

    async def read(self):
        return b""

    async def json(self, content_type=None):
        return self.body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


# The node's llama-server: per node {model id: status value}. /models/load marks a model loaded and the agent reports it a
# moment later (its watcher); /models/unload?wait=1 answers once the model is gone.
SERVER = {}
CALLS = []          # (node, method, path, body)
REFUSE = set()      # paths the fake server answers with HTTP 400
STICKY = set()      # models a request loads again at once after each unload
ROUTER_MODE = {}    # node name -> the agent reports model_load_api


def fake_nreq(node, method, path, **kw):
    CALLS.append((node.name, method.upper(), path, kw.get("json")))
    models = SERVER.setdefault(node.name, {})
    if path == "/v1/models":
        return FakeResp(200, {"object": "list", "data": [{"id": m, "status": {"value": s}} for m, s in models.items()]})
    if path.split("?", 1)[0] in REFUSE:
        return FakeResp(400, {"error": "refused"})
    if path == llama_server.LOAD_PATH:
        if models.get(kw["json"]["model"]) != "unloaded":   # llama-server: "model is not found" / "already running"
            return FakeResp(400, {"error": {"message": "refused"}})
        models[kw["json"]["model"]] = "loaded"
        asyncio.get_running_loop().call_later(0.2, push, node)
        return FakeResp(200, {"success": True})
    if path == llama_server.UNLOAD_PATH:
        if kw["json"]["model"] not in STICKY:
            models[kw["json"]["model"]] = "unloaded"
        push(node)
        return FakeResp(200, {"success": True})
    return FakeResp(404, {"error": "not found"})


nodes.nreq = fake_nreq


def push(n, **extra):
    """The agent's OLLAMA report of the fake server's state."""
    models = SERVER.get(n.name, {})
    msg = {"up": True, "rev": 1, "tags": [{"name": m, "digest": f"openai:{m}", "size": 0} for m in models],
           "ps": [{"name": m, "digest": f"openai:{m}", "size": 0, "size_vram": 0} for m, s in models.items() if s == "loaded"]}
    if ROUTER_MODE.get(n.name):   # also with upstream_state or serving: the router must not trust it then (agent drops it)
        msg["model_load_api"] = "llama-server"
    msg.update(extra)
    poll.apply_ollama_push(n, msg, time.time())


def node(name, router_mode=True, releasable=False, loaded=(BIG, SMALL)):
    n = nodes.Node(name, {"upstream_api": "openai", "upstream_releasable": releasable, "vram_total_gib": 64})
    n.tunnel = FakeTunnel()
    n.state, n.hb_ts, n.foreign_since, n.free_at = "free", time.time(), None, time.time()
    SERVER[name] = {m: ("loaded" if m in loaded else "unloaded") for m in (BIG, CODER, SMALL)}
    ROUTER_MODE[name] = router_mode
    push(n)
    return n


def calls(n, prefix="/models"):
    return [(m, p, b) for nn, m, p, b in CALLS if nn == n.name and p.startswith(prefix)]


async def settle():
    for _ in range(10):
        await asyncio.sleep(0)


async def main():
    state.CFG = config.Config(os.path.join(HERE, "..", "router", "config.example.yaml"), use_overrides=False)
    state.CFG.prewarm_on_online = False
    state.CFG.unload_on_busy = True
    # the safety net runs once per interval: each busy check below starts from last_busy_unload 0, and the agent's report
    # after an unload does not start a second one
    state.CFG.unload_on_busy_interval_s = 3600
    poll.evaluate = lambda node, now: None   # the busy/free state machine is set by hand here
    check("instrument: granite is a busy_ok model of the example, qwen is not",
          SMALL in state.CFG.busy_ok_models and BIG not in state.CFG.busy_ok_models)

    # --- 1. the agent's fact ---
    n = node("llama-box")
    check("fact read: model_load_api llama-server -> loads single models, chat stays OpenAI",
          n.model_load_api == "llama-server" and n.loads_single_models and n.speaks_openai, n.model_load_api)
    check("router mode lists every model: installed all, loaded only status loaded",
          n.models >= {BIG, CODER, SMALL} and n.is_loaded(BIG) and n.is_loaded(SMALL) and not n.is_loaded(CODER))
    up = n.snapshot(time.time()).get("upstream") or {}
    check("/admin/state names it (upstream.model_load_api, the UI shows llama-server)", up.get("model_load_api") == "llama-server", str(up))
    push(n, model_load_api="something-else")
    check("rejected: an unknown model_load_api value counts as none", n.model_load_api == "" and not n.loads_single_models)
    ROUTER_MODE[n.name] = False
    push(n)
    check("rejected: without the fact (single-model mode, older agent) no single-model loading", not n.loads_single_models)
    ROUTER_MODE[n.name] = True
    push(n)
    push(n, upstream_state="held")
    check("rejected: a report of a held server that still carries the fact -> no single-model loading while held",
          n.upstream_state == "held" and not n.loads_single_models)
    push(n)
    push(n, serving="ollama")
    check("standby Ollama serving: an Ollama node meanwhile, no /models calls", not n.speaks_openai and not n.loads_single_models)
    push(n)
    t = n.tunnel
    n.tunnel = None
    check("rejected: no tunnel, nothing forwards /models/load", not n.loads_single_models)
    n.tunnel = t
    poll.apply_ollama_push(n, {"up": False, "error": "connection refused"}, time.time())
    check("upstream down: the fact goes with it", n.model_load_api == "" and n.state == "offline")
    n.state, n.hb_ts = "free", time.time()
    push(n)
    n.go_offline("test")
    check("node offline: the fact is cleared until the next report", n.model_load_api == "")
    n.state, n.hb_ts = "free", time.time()
    push(n)
    check("reported again: loads single models", n.loads_single_models)

    # --- 2. busy: unload the big models one by one, keep busy_ok, no hold ---
    CALLS.clear()
    n.state = "busy"
    check("busy_unloadable: the big model, not the busy_ok one", poll.busy_unloadable(n) == [BIG], str(poll.busy_unloadable(n)))
    poll.busy_unload_check(n, time.time())
    await settle()
    check("busy -> POST /models/unload?wait=1 {model: big}, nothing for the busy_ok model",
          calls(n) == [("POST", "/models/unload?wait=1", {"model": BIG})], str(calls(n)))
    check("busy -> no upstream-hold for a server that unloads single models", n.tunnel.ws.sent == [] and n.upstream_order == "",
          str(n.tunnel.ws.sent))
    check("after the unload: the busy_ok model stays loaded and serves", n.is_loaded(SMALL) and not n.is_loaded(BIG))

    m = node("llama-busy", loaded=(BIG, CODER, SMALL))
    m.state = "busy"
    m.inflight_models[CODER] = 1
    CALLS.clear()
    await poll.unload_big_models(m)
    check("a request in flight on a big model -> that one stays, the other big one goes",
          calls(m) == [("POST", "/models/unload?wait=1", {"model": BIG})] and m.is_loaded(CODER), str(calls(m)))
    m.inflight_models[CODER] = 0
    CALLS.clear()
    await poll.unload_big_models(m)
    check("the next check unloads it once the request has ended", calls(m) == [("POST", "/models/unload?wait=1", {"model": CODER})],
          str(calls(m)))
    check("still no hold", m.tunnel.ws.sent == [])

    q = node("llama-quiet")
    q.state = "busy"
    q.quiet_until, q.quiet_reason = time.time() + 60, "measurement"
    q.last_busy_unload = 0.0
    CALLS.clear()
    poll.busy_unload_check(q, time.time())
    await settle()
    check("quiet (a measurement): busy unloads nothing", calls(q) == [] and q.is_loaded(BIG))

    r = node("llama-refuse")
    r.state = "busy"
    REFUSE.add("/models/unload")
    CALLS.clear()
    done = await llama_server.unload_busy(r, openai_node.holdable(r))
    REFUSE.clear()
    check("rejected: the server refuses the unload -> logged, nothing counted as unloaded, no hold",
          done == [] and len(calls(r)) == 1 and r.tunnel.ws.sent == [], str(calls(r)))

    # --- 3. a plain OpenAI-compatible node keeps the hold and never gets /models calls ---
    p = node("strata-box", router_mode=False, releasable=True, loaded=(BIG,))
    p.state = "busy"
    CALLS.clear()
    poll.busy_unload_check(p, time.time())
    await settle()
    check("plain openai node busy -> upstream-hold as before", p.tunnel.ws.sent == [{"t": "upstream-hold"}], str(p.tunnel.ws.sent))
    check("plain openai node -> no /models call", calls(p) == [], str(calls(p)))
    s = node("statusless", router_mode=False, releasable=False, loaded=(BIG,))
    s.state = "busy"
    CALLS.clear()
    await poll.unload_big_models(s)
    check("openai node without the fact and without upstream_release -> nothing at all", calls(s) == [] and s.tunnel.ws.sent == [])

    # --- 4. prewarm: /models/load for the rank-1 models, within the budget ---
    w = node("llama-free", loaded=(SMALL,))
    CALLS.clear()
    await poll.prewarm(w, 0, "free", since=w.free_at)
    loads = [b["model"] for mm, pth, b in calls(w) if pth == "/models/load"]
    check("prewarm on a free node -> POST /models/load for the rank-1 models, one after the other",
          loads == [BIG, CODER], str(calls(w)))
    check("prewarm waited for the agent's report: both loaded afterwards", w.is_loaded(BIG) and w.is_loaded(CODER))
    check("prewarm sent no release and no Ollama call", w.tunnel.ws.sent == [] and calls(w, "/api") == [], str(w.tunnel.ws.sent))
    CALLS.clear()
    await poll.prewarm(w, 0, "free", since=w.free_at)
    check("prewarm with the rank-1 models loaded -> nothing to load", calls(w) == [], str(calls(w)))

    tight = node("llama-small-card", loaded=())
    tight.vram_total_gib = 28.0
    CALLS.clear()
    await poll.prewarm(tight, 0, "free", since=tight.free_at)
    loads = [b["model"] for mm, pth, b in calls(tight) if pth == "/models/load"]
    check("budget: on a 28 GiB card only the first rank-1 model fits (catalog needs, sizes 0 do not count)",
          loads == [BIG], str(loads))

    kept = node("llama-48", loaded=(SMALL,))
    kept.vram_total_gib = 48.0
    CALLS.clear()
    await poll.prewarm(kept, 0, "free", since=kept.free_at)
    loads = [b["model"] for mm, pth, b in calls(kept) if pth == "/models/load"]
    check("budget: a model the server keeps loaded besides the rank-1 models counts (no eviction on load): "
          "on 48 GiB with granite loaded only the first rank-1 model fits", loads == [BIG], str(loads))

    held = node("llama-held", router_mode=True, releasable=True, loaded=())
    push(held, upstream_state="held")
    CALLS.clear()
    await poll.prewarm(held, 0, "free", since=held.free_at)
    check("a held server (no fact while held) -> prewarm releases it as before, no /models call",
          held.tunnel.ws.sent == [{"t": "upstream-release"}] and calls(held) == [], f"{held.tunnel.ws.sent} {calls(held)}")

    plain = node("strata-free", router_mode=False, releasable=True, loaded=())
    CALLS.clear()
    await poll.prewarm(plain, 0, "free", since=plain.free_at)
    check("plain openai node free and running -> prewarm sends nothing (no /models/load)", calls(plain) == [] and plain.tunnel.ws.sent == [])

    # --- 5. a request for an unloaded model: /models/load and wait, no release ---
    c = node("llama-cold", loaded=(SMALL,))
    CALLS.clear()
    ok = await openai_node.ensure_loaded(c, CODER, timeout_s=5)
    check("request for an unloaded model -> /models/load, waits until the agent reports it loaded",
          ok and calls(c) == [("POST", "/models/load", {"model": CODER})] and c.tunnel.ws.sent == [], f"{ok} {calls(c)}")
    CALLS.clear()
    a, b = await asyncio.gather(openai_node.ensure_loaded(c, BIG, timeout_s=5), openai_node.ensure_loaded(c, BIG, timeout_s=5))
    check("two requests for the same cold model share one /models/load", a and b and len(calls(c)) == 1, str(calls(c)))
    REFUSE.add("/models/load")
    SERVER[c.name][CODER] = "unloaded"
    push(c)
    CALLS.clear()
    t0 = time.time()
    ok = await openai_node.ensure_loaded(c, CODER, timeout_s=5)
    REFUSE.clear()
    check("rejected: the server refuses the load -> False at once (next candidate)", not ok and time.time() - t0 < 1, f"{ok} {calls(c)}")
    SERVER[c.name][CODER] = "sleeping"   # --sleep-idle-seconds: memory freed, the process runs, the next request reloads it
    push(c)
    CALLS.clear()
    ok = await openai_node.ensure_loaded(c, CODER, timeout_s=5)
    check("request for a sleeping model -> no /models/load (the server refuses it for a running process), the request wakes it",
          ok and calls(c) == [], f"{ok} {calls(c)}")
    w2 = node("llama-sleepy", loaded=())
    SERVER[w2.name][BIG] = "sleeping"
    push(w2)
    CALLS.clear()
    await poll.prewarm(w2, 0, "free", since=w2.free_at)
    check("prewarm leaves a sleeping model asleep, loads the unloaded one",
          [b["model"] for mm, pth, b in calls(w2)] == [CODER], str(calls(w2)))
    SERVER[c.name][CODER] = "loading"   # another client's request had it autoloaded
    push(c)
    asyncio.get_running_loop().call_later(0.3, lambda: (SERVER[c.name].__setitem__(CODER, "loaded"), push(c)))
    CALLS.clear()
    ok = await openai_node.ensure_loaded(c, CODER, timeout_s=5)
    check("request for a model the server is loading -> waits for it, no second /models/load", ok and calls(c) == [],
          f"{ok} {calls(c)}")
    CALLS.clear()
    ok = await openai_node.ensure_loaded(c, "not-on-this-server", timeout_s=5)
    check("rejected: a model the server does not list -> False, no /models/load", not ok and calls(c) == [], f"{ok} {calls(c)}")
    SERVER[c.name]["half-downloaded"] = "downloading"
    CALLS.clear()
    ok = await openai_node.ensure_loaded(c, "half-downloaded", timeout_s=5)
    check("rejected: a model still downloading -> False, no /models/load", not ok and calls(c) == [], f"{ok} {calls(c)}")
    del SERVER[c.name]["half-downloaded"]
    plain_cold = node("strata-cold", router_mode=False, releasable=False, loaded=())
    CALLS.clear()
    ok = await openai_node.ensure_loaded(plain_cold, BIG, timeout_s=1)
    check("node without the fact: no /models/load for a request (as before: False without a release)",
          not ok and calls(plain_cold) == [], str(calls(plain_cold)))

    # --- 6. the admin unload (ADR-0149): through /models/unload?wait=1 per loaded model ---
    u = node("llama-admin", loaded=(BIG, SMALL))
    SERVER[u.name][CODER] = "sleeping"   # its process still runs: the admin unload ends it too
    now = time.time()
    check("admin unload: a llama-server node needs no runner fact", unload.refusal(u, now) is None, str(unload.refusal(u, now)))
    CALLS.clear()
    result = await unload.unload_and_wait(u, 5)
    check("admin unload: every loaded and sleeping model unloaded with wait=1, released once the server runs none",
          not failed(result) and result["released"] is True and result["unloaded"] == sorted([BIG, CODER, SMALL])
          and sorted(b["model"] for mm, pth, b in calls(u) if pth == "/models/unload?wait=1") == sorted([BIG, CODER, SMALL]),
          str(result))
    plain_admin = node("strata-admin", router_mode=False, releasable=True, loaded=(BIG,))
    check("rejected: a plain OpenAI-compatible node is still refused (it cannot unload a model)",
          "OpenAI" in (unload.refusal(plain_admin, time.time()) or {}).get("error", ""))

    clock = [1000.0]

    async def fast_sleep(s):
        clock[0] += s
        for k, v in SERVER[u.name].items():   # a model that was loading has finished meanwhile
            if v == "loading":
                SERVER[u.name][k] = "loaded"
    SERVER[u.name][CODER] = "loading"
    CALLS.clear()
    result = await unload.unload_and_wait(u, 5, clock=lambda: clock[0], sleep=fast_sleep)
    check("admin unload: a model still loading is unloaded once it is loaded, then released",
          not failed(result) and result["released"] is True and result["unloaded"] == [CODER]
          and [b["model"] for mm, pth, b in calls(u)] == [CODER], f"{result} {calls(u)}")
    SERVER[u.name][BIG] = "loaded"
    STICKY.add(BIG)   # a request loads it again at once after each unload
    result = await unload.unload_and_wait(u, 5, clock=lambda: clock[0], sleep=fast_sleep)
    STICKY.clear()
    check("a model loaded again during the wait -> 503-body timeout, released false, names the model",
          not failed(result) and result["released"] is False and result["reason"] == "timeout" and result["loaded"] == [BIG],
          str(result))
    REFUSE.add("/models/unload")
    result = await unload.unload_and_wait(u, 5, clock=lambda: clock[0], sleep=fast_sleep)
    REFUSE.clear()
    check("rejected: the server refuses an unload -> Problem 502, not released", failed(result) and result.status == 502, str(result))
    SERVER[u.name] = {}
    CALLS.clear()

    def broken_list(n, method, path, **kw):   # the server answers the listing with a body that is no model list
        CALLS.append((n.name, method.upper(), path, kw.get("json")))
        return FakeResp(200, {"object": "list"})
    nodes.nreq = broken_list
    result = await unload.unload_and_wait(u, 5, clock=lambda: clock[0], sleep=fast_sleep)
    nodes.nreq = fake_nreq
    check("rejected: a listing without a model list -> Problem 502, no unload sent",
          failed(result) and result.status == 502 and calls(u) == [], f"{result} {calls(u)}")


asyncio.run(main())
print(f"\n{'ALLE OK' if not FAILS else str(len(FAILS)) + ' FEHLER: ' + ', '.join(FAILS)}")
sys.exit(1 if FAILS else 0)
