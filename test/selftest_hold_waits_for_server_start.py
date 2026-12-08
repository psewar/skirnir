#!/usr/bin/env python3
"""Self-test (router 0.59.0, ADR-0174): the router does not hold an OpenAI-compatible server while it is still starting.

Found on 2026-12-08 while checking whether a concrete model name of a held server is reachable. The agent keeps the held
server's models in its report (the tags it last saw the server answer with), so a role and a concrete name both release
it. One case lost them: a request for a model only the standby Ollama has held the server while it was still starting,
after an agent start without remembered models (no upstream.json yet). The agent had never seen the server's /v1/models
answer, so it reported the standby's models only, and neither a role nor a concrete name could reach the server again;
only prewarm or the night window released it. Now no hold goes out while the agent reports the server starting and
lists none of its models: openai_node.order refuses it, ensure_standby and the request path wait until the server has answered (the request path
within its admission deadline), and a request that waits in vain gets 503 server_starting. A start after a release,
which keeps listing the server's models, is held at once as before (review fix).

The agent is a stand-in that reports the way agent/ollamawatch.go does: a held server's tags are the ones it last saw.
Runs without network, agent or server."""
import asyncio
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "router"))
from skirnir_router import config, nodes, openai_node, poll, proxy, scheduler, state  # noqa: E402

FAILS = []
SERVER, STANDBY = "synthetic-moe-flash", "example-small:8b"
SERVER_TAG = {"name": SERVER, "model": SERVER, "size": 0, "digest": f"openai:{SERVER}", "details": {"format": "openai"}}
SERVER_PS = {"name": SERVER, "model": SERVER, "size": 0, "size_vram": 0, "digest": f"openai:{SERVER}"}
STANDBY_TAG = {"name": STANDBY, "model": STANDBY, "size": 5 << 30, "digest": "sha256:" + "ab" * 32}
STANDBY_TIER = {"model": STANDBY, "num_ctx": 8192, "busy_ok": False}
ROLE = {"name": "big", "exposed": "big:latest", "latency_first": True,
        "tiers": [{"model": SERVER, "num_ctx": 8192, "busy_ok": False}]}


def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{info}]" if info else ""))
    if not cond:
        FAILS.append(name)


state.CFG = config.Config(os.path.join(HERE, "..", "router", "config.example.yaml"), use_overrides=False)
state.CFG.mqtt = None
state.CFG.prewarm_on_online = False
state.CFG.expose_concrete = True
state.CFG.models[SERVER] = {"weights_gib": 0.0}
state.CFG.models[STANDBY] = {"weights_gib": 5.0, "kv_gib_per_1k": 0.01}
state.CFG.roles["big:latest"] = ROLE
state.spawn = lambda coro: coro.close()


def report(n, tags, ps=(), upstream_state="", serving=""):
    msg = {"up": True, "rev": 1, "tags": list(tags), "ps": list(ps)}
    if upstream_state:
        msg["upstream_state"] = upstream_state
    if serving:
        msg["serving"] = serving
    poll.apply_ollama_push(n, msg, time.time())


class FakeAgent:
    """The tunnel's control channel and the agent's OLLAMA reports, as agent/ollamawatch.go makes them: started without
    remembered models, the server is "starting" with no tags; once it answers, its tags are known; a hold keeps the tags it
    has seen (heldTags) next to the standby's."""

    def __init__(self):
        self.node, self.seen, self.sent = None, [], []

    def starting(self):
        report(self.node, self.seen, upstream_state=openai_node.STARTING)

    def answers(self):
        self.seen = [SERVER_TAG]
        report(self.node, self.seen, ps=[SERVER_PS])

    async def send_json(self, msg):
        self.sent.append(msg)
        if msg == {"t": "upstream-hold"}:   # SetHeld(true) + SetFallback: the standby serves, heldTags = what it saw
            report(self.node, [STANDBY_TAG] + self.seen, upstream_state=openai_node.HELD, serving=openai_node.SERVING_OLLAMA)


class FakeTunnel:
    def __init__(self, agent):
        self.lock = asyncio.Lock()
        self.ws = agent

    def name(self):
        return "fake"


def fresh_start(releasable=True):
    """A node whose agent has just started its server (no upstream.json yet): starting, no models known."""
    now = time.time()
    n = nodes.Node("gpu-desktop", {"vram_total_gib": 31.8, "upstream_api": "openai", "upstream_releasable": releasable,
                                   "upstream_fallback": True})
    agent = FakeAgent()
    agent.node, n.tunnel = n, FakeTunnel(agent)
    n.hb_ts, n.free_at = now, now
    n.gpu_util, n.vram_used_gib, n.vram_free_gib = 1, 2.0, 29.8
    n.standby_models = {STANDBY}
    agent.starting()
    n.state = "free"
    state.NODES = {n.name: n}
    return n, agent


def reachable(n, name):
    """Does a request for `name` (role or concrete) find node n as a candidate?"""
    role, tiers = scheduler.resolve_tiers(name, {})
    return role is not None and n in scheduler.candidates_for(tiers[0], None, time.time())[1]


async def main():
    # 1) The tool checks its precondition: no hold while the server is starting
    n, agent = fresh_start()
    check("setup: server starting, nothing known, the standby model needs a switch",
          n.upstream_state == openai_node.STARTING and not n.models and n.standby_switch(STANDBY))
    sent = await openai_node.order(n, "hold", "test")
    check("order('hold') while the server is starting -> False, nothing sent", sent is False and agent.sent == [], str(agent.sent))
    check("order('release') while starting is still sent (the agent ignores a repeat)",
          await openai_node.order(n, "release", "test") is True and agent.sent == [{"t": "upstream-release"}], str(agent.sent))
    agent.sent.clear()

    # 2) ensure_standby waits for the server to answer, and gives up in time without a hold
    t0 = time.time()
    ok = await openai_node.ensure_standby(n, STANDBY, timeout_s=0.6)
    check("ensure_standby: the server never answers within the timeout -> False, no hold",
          ok is False and agent.sent == [] and time.time() - t0 >= 0.6, f"{agent.sent} after {time.time() - t0:.2f} s")
    check("hold_waits_for: starting", openai_node.hold_waits_for(n) == openai_node.STARTING)

    # 3) ... and holds once it has answered: the agent then keeps the server's models while the standby serves
    n, agent = fresh_start()
    answered = []

    async def server_answers_later():
        await asyncio.sleep(0.6)
        agent.answers()
        answered.append(time.time())
    asyncio.get_running_loop().create_task(server_answers_later())
    ok = await openai_node.ensure_standby(n, STANDBY, timeout_s=10)
    check("ensure_standby: hold only after the server answered, then True once the standby serves",
          ok is True and agent.sent == [{"t": "upstream-hold"}] and answered, f"{agent.sent} answered={answered}")
    check("held with the standby serving: the server's model is still listed",
          n.upstream_serving == openai_node.SERVING_OLLAMA and SERVER in n.models and STANDBY in n.models, str(sorted(n.models)))
    check("a concrete name of the held server finds the node and releases it", reachable(n, SERVER) and n.releases_server_for(SERVER))
    check("a role whose tier is the server's model finds the node too", reachable(n, "big:latest"))
    check("a name the server does not have stays unknown", scheduler.resolve_tiers("not-there:1b", {}) == (None, None))

    # 4) The request path waits within the admission deadline and says why when the wait runs out
    n, agent = fresh_start()
    before = len(state.DECISIONS)
    t0 = time.time()
    why = await proxy.switch_wait(n, STANDBY_TIER, time.time() + 0.6, "big", "req-1", 1)
    check("request path: server still starting at the deadline -> verdict server_starting, Retry-After 30",
          why is not None and why["code"] == scheduler.SERVER_STARTING and why["retry_after_s"] == 30
          and time.time() - t0 >= 0.6, str(why))
    check("verdict: blocker names node, the request's tier and the wait, detail says the server is starting",
          why is not None and why["blockers"][0]["node"] == n.name and why["blockers"][0]["waited_s"] >= 0
          and why["blockers"][0]["tier"] == 1
          and "starting" in why["detail"] and n.name in why["detail"], str(why and why["detail"]))
    check("journal: wait_server_start with node, model and request id",
          any(e.get("event") == "wait_server_start" and e.get("node") == n.name and e.get("model") == STANDBY
              and e.get("request_id") == "req-1" for e in state.DECISIONS[before:]), str(state.DECISIONS[before:]))
    check("no hold was sent while waiting", agent.sent == [], str(agent.sent))

    n, agent = fresh_start()
    asyncio.get_running_loop().call_later(0.5, agent.answers)
    why = await proxy.switch_wait(n, STANDBY_TIER, time.time() + 10, "big", "req-2")
    check("request path: the server answers before the deadline -> go ahead (None)", why is None, str(why))
    check("request path without anything to wait for -> None at once",
          await proxy.switch_wait(n, STANDBY_TIER, time.time(), "big", "req-3") is None)

    # 5) Unchanged: running answers on the server still mean server_busy (ADR-0036)
    n.inflight_models[SERVER] += 1
    check("hold_waits_for: answering", openai_node.hold_waits_for(n) == openai_node.ANSWERING)
    why = await proxy.switch_wait(n, STANDBY_TIER, time.time() + 0.3, "big", "req-4", 2)
    check("request path: answers running until the deadline -> server_busy as before",
          why is not None and why["code"] == scheduler.SERVER_BUSY, str(why))
    check("server_busy: the blocker names the request's tier, not tier 0",
          why is not None and why["blockers"][0]["tier"] == 2, str(why and why["blockers"]))
    n.inflight_models[SERVER] -= 1

    # 6) The other hold paths. Both checks below also passed before ADR-0174: the busy safety net finds nothing loaded
    # on a starting server and the window check returns on any upstream_state, so neither reaches order(). What guards
    # them is order() itself, driven directly with their reasons at the end of this section.
    n, agent = fresh_start()
    n.state = "busy"
    await poll.unload_big_models(n)
    check("busy safety net (unchanged path): nothing loaded on a starting server -> no hold", agent.sent == [],
          str(agent.sent))
    n.state = "free"
    later = time.localtime(time.time() + 3600)   # a window that starts in an hour: now is outside it
    state.CFG.upstream_window = {"enabled": True, "window_start": f"{later.tm_hour:02d}:00",
                                 "window_end": f"{(later.tm_hour + 1) % 24:02d}:00", "timezone": "", "idle_hold_s": 0.0}
    check("setup: outside the window", not openai_node.server_allowed(n, time.time()))
    n.window_order_at = 0.0
    held = []
    state.spawn = lambda coro: held.append(coro)
    poll.upstream_window_check(n, time.time())
    for coro in held:
        await coro
    state.spawn = lambda coro: coro.close()
    check("night window outside its hours (unchanged path): no hold while starting", agent.sent == [], str(agent.sent))
    for reason in ("busy", "outside the night window"):
        check(f"order('hold', {reason!r}) itself refuses a starting server with unknown models",
              await openai_node.order(n, "hold", reason) is False and agent.sent == [], str(agent.sent))

    # 7) Rejected as before: a server the agent cannot stop
    n, agent = fresh_start(releasable=False)
    check("agent without upstream_release: no switch offered, order refused",
          not n.standby_switch(STANDBY) and await openai_node.order(n, "hold", "test") is False and agent.sent == [])
    # A held server (not starting) is not waited for
    n, agent = fresh_start()
    agent.answers()
    report(n, [SERVER_TAG], upstream_state=openai_node.HELD)
    check("held, not starting: nothing to wait for", openai_node.hold_waits_for(n) is None)

    # 8) After a release the agent keeps listing the server's models while it starts again: a hold is safe then and is
    #    not held up (review fix; before, every start blocked it, so a standby request waited for the whole load)
    n, agent = fresh_start()
    agent.answers()    # the server answered once: its models are known
    agent.starting()   # released again (SetHeld(false)): starting, the tags it saw stay listed
    check("setup: starting with the server's model listed", n.upstream_state == openai_node.STARTING and SERVER in n.models)
    check("hold_waits_for: nothing, the models are known", openai_node.hold_waits_for(n) is None)
    t0 = time.time()
    ok = await openai_node.ensure_standby(n, STANDBY, timeout_s=5)
    check("ensure_standby holds at once, and the server's model stays listed",
          ok is True and agent.sent == [{"t": "upstream-hold"}] and SERVER in n.models and time.time() - t0 < 2,
          f"{agent.sent} after {time.time() - t0:.2f} s")
    n, agent = fresh_start()
    agent.answers()
    agent.starting()
    check("request path: starting with known models -> go ahead at once",
          await proxy.switch_wait(n, STANDBY_TIER, time.time(), "big", "req-5") is None)
    check("order('hold') while starting with known models is sent",
          await openai_node.order(n, "hold", "test") is True and agent.sent == [{"t": "upstream-hold"}], str(agent.sent))

    # 9) A digest that is not a text counts as unknown (router 0.62.0; before, its "openai:" test raised AttributeError)
    n, agent = fresh_start()
    report(n, [{"name": SERVER, "digest": 5}, {"name": STANDBY, "digest": ["x"]}], upstream_state=openai_node.STARTING)
    check("a report with non-text digests: kept as unknown", n.digest_of == {SERVER: None, STANDBY: None}, str(n.digest_of))
    check("... hold_waits_for answers starting without an exception", openai_node.hold_waits_for(n) == openai_node.STARTING)
    check("... serves_openai and is_loaded answer without an exception",
          n.serves_openai(SERVER) in (True, False) and n.is_loaded(STANDBY) is False)


asyncio.run(main())
print(f"\n{len(FAILS)} failures: {FAILS}")
sys.exit(1 if FAILS else 0)
