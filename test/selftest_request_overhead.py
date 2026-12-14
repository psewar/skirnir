#!/usr/bin/env python3
"""Self-test (router 0.73.2, ADR-0204): less work per request, the same behaviour; the classifier follows no redirect.

1. The privacy check's classifier (privacy.classify, the cloud-path gate of TM-05) keeps one long-lived HTTP session
   instead of opening a session and connector for every checked request. Fail closed stays: an error status, nonsense,
   a late answer, an unreachable endpoint and a session closed underneath all yield (None, None), so the request stays
   local. The session is closed at shutdown by the API app's cleanup context.
2. The MQTT "status changed" mark is a flag (state.mqtt_dirty / mqtt_take_dirty) instead of a list that every busy,
   free, wol, ... event appended to; without an MQTT publisher nothing cleared it, so it grew for the router's whole
   life. The publisher still publishes on the pass after a change and otherwise at its interval.
3. The idempotency map (ops.IDEM) is kept in the order of its timestamps, so pruning stops at the first entry that stays
   instead of reading and sorting the whole map on every request. Expiry, the size bound and replay are unchanged.

Runs without router and network: the classifier is a local aiohttp server on a free loopback port."""
import asyncio
import os
import re
import socket
import sys
import unittest
from types import SimpleNamespace

from aiohttp import web
from aiohttp.test_utils import TestServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROUTER = os.path.join(HERE, "..", "router")
sys.path.insert(0, ROUTER)
from skirnir_router import app as router_app, config, ha, ops, privacy, state  # noqa: E402
from skirnir_router.outcome import failed  # noqa: E402


def free_port():
    """A loopback port nothing listens on (bound once, then released)."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def unreachable_cfg():
    # a short timeout: Windows retries a refused loopback connection for about two seconds
    return classifier_cfg(f"http://127.0.0.1:{free_port()}", timeout_s=0.5)


def classifier_cfg(endpoint, timeout_s=2.0):
    cfg = privacy.parse_privacy_config({"enabled": True, "endpoint": endpoint, "timeout_s": timeout_s})
    assert not failed(cfg), cfg.message
    return cfg


class ClassifierSession(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.answer = lambda: web.json_response({"personal": 0.1, "threshold": 0.5})
        self.peers = []

        async def handle(request):
            self.peers.append(request.transport.get_extra_info("peername"))
            reply = self.answer()
            return await reply if asyncio.iscoroutine(reply) else reply

        api = web.Application()
        api.router.add_post("/privacy", handle)
        self.server = TestServer(api, host="127.0.0.1")
        await self.server.start_server()
        self.cfg = classifier_cfg(str(self.server.make_url("")).rstrip("/"))

    async def asyncTearDown(self):
        await privacy.TRANSPORT.close()
        await self.server.close()

    async def test_two_calls_reuse_one_session_and_connection(self):
        made = []
        original = privacy.ClientSession

        def counting_session(*args, **kwargs):
            made.append(1)
            return original(*args, **kwargs)

        privacy.ClientSession = counting_session
        try:
            first = await privacy.classify(["Wie wird das Wetter morgen?"], self.cfg)
            session = privacy.TRANSPORT.http
            second = await privacy.classify(["Erklär mir die Fotosynthese."], self.cfg)
        finally:
            privacy.ClientSession = original
        self.assertEqual((first, second), ((0.1, 0.5), (0.1, 0.5)))
        self.assertEqual(len(made), 1, "every call opened its own session")
        self.assertIs(privacy.TRANSPORT.http, session)
        # the test server keeps connections alive: the second call comes over the first call's connection
        self.assertEqual(len(self.peers), 2)
        self.assertEqual(self.peers[0], self.peers[1])

    async def test_failures_still_yield_none(self):
        cases = {
            "error status": lambda: web.json_response({"personal": 0.1, "threshold": 0.5}, status=500),
            "not JSON": lambda: web.Response(text="nope"),
            "not an object": lambda: web.json_response([0.1, 0.5]),
            "probability out of range": lambda: web.json_response({"personal": 1.5, "threshold": 0.5}),
            "threshold missing": lambda: web.json_response({"personal": 0.1}),
        }
        for name, answer in cases.items():
            with self.subTest(name):
                self.answer = answer
                self.assertEqual(await privacy.classify(["Wie wird das Wetter?"], self.cfg), (None, None))

    async def test_a_redirect_is_not_followed(self):
        # A 307/308 keeps the method and body: following it would send the user's text to another host. The answer
        # counts as unusable, so the request stays local, and the other host never sees the text.
        seen = []

        async def elsewhere(request):
            seen.append(await request.text())
            return web.json_response({"personal": 0.0, "threshold": 0.5})

        other = web.Application()
        other.router.add_post("/privacy", elsewhere)
        async with TestServer(other, host="127.0.0.1") as target:
            for status in (301, 302, 303, 307, 308):
                with self.subTest(status=status):
                    location = str(target.make_url("/privacy"))
                    self.answer = lambda status=status, location=location: web.Response(status=status, headers={"Location": location})
                    self.assertEqual(await privacy.classify(["Meine Adresse ist Musterweg 1."], self.cfg), (None, None))
        self.assertEqual(seen, [], "the classifier followed a redirect and sent the text elsewhere")

    async def test_late_answer_yields_none(self):
        async def late():
            await asyncio.sleep(1.0)
            return web.json_response({"personal": 0.1, "threshold": 0.5})
        self.answer = late
        cfg = classifier_cfg(self.cfg.endpoint, timeout_s=0.2)
        self.assertEqual(await privacy.classify(["Wie wird das Wetter?"], cfg), (None, None))
        # the per-call timeout is cfg.timeout_s, not a value fixed in the session: a longer one gets the answer
        self.assertEqual(await privacy.classify(["Wie wird das Wetter?"], classifier_cfg(self.cfg.endpoint, timeout_s=3)),
                         (0.1, 0.5))

    async def test_unreachable_endpoint_yields_none_and_check_keeps_local(self):
        cfg = unreachable_cfg()
        self.assertEqual(await privacy.classify(["Wie wird das Wetter?"], cfg), (None, None))
        verdict = await privacy.check({"messages": [{"role": "user", "content": "Wie wird das Wetter?"}]}, cfg)
        self.assertEqual((verdict.allowed, verdict.result, verdict.by), (False, "unavailable", "classifier"))
        self.assertIsNone(verdict.body)

    async def test_closed_session_never_raises(self):
        self.assertEqual(await privacy.classify(["Wie wird das Wetter?"], self.cfg), (0.1, 0.5))
        await privacy.TRANSPORT.http.close()   # closed underneath, not through TRANSPORT.close
        unreachable = unreachable_cfg()
        self.assertEqual(await privacy.classify(["Wie wird das Wetter?"], unreachable), (None, None))
        await privacy.TRANSPORT.http.close()
        self.assertEqual(await privacy.classify(["Wie wird das Wetter?"], self.cfg), (0.1, 0.5))
        self.assertFalse(privacy.TRANSPORT.http.closed)

    async def test_reload_with_another_endpoint_needs_no_new_session(self):
        await privacy.classify(["Wie wird das Wetter?"], self.cfg)
        session = privacy.TRANSPORT.http
        async def personal(request):
            return web.json_response({"personal": 0.9, "threshold": 0.4})

        other = web.Application()
        other.router.add_post("/privacy", personal)
        async with TestServer(other, host="127.0.0.1") as second:
            moved = classifier_cfg(str(second.make_url("")).rstrip("/"))
            self.assertEqual(await privacy.classify(["Wie wird das Wetter?"], moved), (0.9, 0.4))
        self.assertIs(privacy.TRANSPORT.http, session)

    async def test_cleanup_context_closes_the_session(self):
        await privacy.classify(["Wie wird das Wetter?"], self.cfg)
        session = privacy.TRANSPORT.http
        host = web.Application()
        host.cleanup_ctx.append(privacy.lifecycle)
        server = TestServer(host, host="127.0.0.1")
        await server.start_server()
        await server.close()
        self.assertTrue(session.closed)
        self.assertIsNone(privacy.TRANSPORT.http)


class ClassifierWiring(unittest.TestCase):
    def test_api_app_closes_the_classifier_session(self):
        state.CFG = config.Config(os.path.join(ROUTER, "config.example.yaml"), use_overrides=False)
        api, _ = router_app.build_apps()
        self.assertIn(privacy.lifecycle, list(api.cleanup_ctx))


class MqttDirtyMark(unittest.TestCase):
    def setUp(self):
        state.DECISIONS_FILE = None
        state.mqtt_take_dirty()

    def test_many_events_without_mqtt_stay_one_value(self):
        self.assertIsNone(state.HA_PUB)
        for i in range(20000):
            state.remember({"event": ("busy", "free", "wol", "no_node", "context_truncated")[i % 5], "node": "node-a"})
            state.mqtt_dirty()
        self.assertIs(state.MQTT_DIRTY, True)
        self.assertTrue(state.mqtt_take_dirty())
        self.assertFalse(state.mqtt_take_dirty())
        self.assertIs(state.MQTT_DIRTY, False)

    def test_other_events_do_not_mark(self):
        state.remember({"event": "route", "node": "node-a"})
        self.assertFalse(state.mqtt_take_dirty())

    def test_router_code_marks_only_through_the_helpers(self):
        # A module that still appended to or cleared the former list would fail at runtime on the flag.
        offenders = []
        package = os.path.join(ROUTER, "skirnir_router")
        for folder, _, files in os.walk(package):
            for name in files:
                path = os.path.join(folder, name)
                if not name.endswith(".py") or os.path.samefile(path, os.path.join(package, "state.py")):
                    continue
                with open(path, encoding="utf-8") as fh:
                    if re.search(r"\bMQTT_DIRTY\b", fh.read()):
                        offenders.append(os.path.relpath(path, package))
        self.assertEqual(offenders, [], "use state.mqtt_dirty() and state.mqtt_take_dirty()")


class MqttPublisherPasses(unittest.IsolatedAsyncioTestCase):
    async def test_publishes_after_a_change_and_at_its_interval(self):
        state.mqtt_take_dirty()
        pub = ha.HAPublisher({"host": "mqtt.example.org", "interval_s": 60})
        clock = [0.0]
        published = []
        pub.publish_state = lambda: published.append(clock[0])
        # (clock at the pass, change marked before it): first pass publishes (nothing published yet), a marked change
        # publishes on the next pass, an unmarked pass inside the interval does not, the interval publishes again
        steps = [(1000.0, False), (1001.0, False), (1002.0, True), (1003.0, False), (1061.0, False), (1062.0, True)]
        parked = asyncio.Event()

        async def one_pass(_seconds):
            if not steps:
                parked.set()
                await asyncio.Event().wait()   # parked until the test cancels the loop, as the router does at shutdown
            clock[0], marked = steps.pop(0)
            if marked:
                state.mqtt_dirty()

        saved = ha.asyncio, ha.time
        ha.asyncio, ha.time = SimpleNamespace(sleep=one_pass), SimpleNamespace(time=lambda: clock[0])
        try:
            task = asyncio.ensure_future(pub.loop())
            await asyncio.wait_for(parked.wait(), 5)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        finally:
            ha.asyncio, ha.time = saved
        self.assertEqual(published, [1000.0, 1002.0, 1062.0])
        self.assertIs(state.MQTT_DIRTY, False)


class CountedEntry(dict):
    """An idempotency entry that counts how often pruning reads it."""
    reads = 0

    def __getitem__(self, key):
        CountedEntry.reads += 1
        return super().__getitem__(key)

    def get(self, key, default=None):
        CountedEntry.reads += 1
        return super().get(key, default)


class IdempotencyMap(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        asyncio.get_running_loop().set_debug(False)   # debug mode records a stack per future: slow over 550 reservations
        state.CFG = SimpleNamespace(idempotency_ttl_s=60, request_timeout_s=1)
        ops.IDEM.clear()
        self.clock = [100.0]
        self.saved_time = ops.time
        ops.time = SimpleNamespace(monotonic=lambda: self.clock[0], time=lambda: self.clock[0])

    async def asyncTearDown(self):
        ops.time = self.saved_time
        ops.IDEM.clear()

    async def answered(self, key, text="{}"):
        self.assertIsNone(await ops.idem_wait(key))
        ops.idem_finish(key, web.Response(status=200, text=text, content_type="application/json"))

    async def test_replay_and_expiry(self):
        await self.answered("k", '{"n": 1}')
        self.clock[0] += 59
        hit = await ops.idem_wait("k")
        self.assertIsNotNone(hit)
        replay = ops.idem_replay(hit)
        self.assertEqual((replay.status, replay.body, replay.headers.get("X-Skirnir-Idempotent-Replay")),
                         (200, b'{"n": 1}', "1"))
        self.clock[0] += 2   # 61 s after the answer: expired, the next request with the key runs again
        self.assertIsNone(await ops.idem_wait("k"))
        self.assertIsNotNone(ops.IDEM["k"]["fut"])
        ops.idem_abort("k")

    async def test_expired_entries_are_dropped_behind_a_running_request(self):
        self.assertIsNone(await ops.idem_wait("running"))   # oldest entry, still in flight
        for key in ("a", "b", "c"):
            self.clock[0] += 1
            await self.answered(key)
        self.clock[0] += 30
        await self.answered("fresh")
        self.clock[0] += 31   # a, b, c are older than 60 s now; fresh is not
        self.assertIsNone(await ops.idem_wait("next"))
        self.assertEqual(list(ops.IDEM), ["running", "fresh", "next"])
        ops.idem_abort("running")
        ops.idem_abort("next")

    async def test_size_bound_keeps_the_newest_and_running_requests(self):
        self.assertIsNone(await ops.idem_wait("running"))
        largest = 0
        for n in range(ops.IDEM_MAX + 50):
            self.clock[0] += 0.01
            await self.answered(f"k{n}")
            largest = max(largest, len(ops.IDEM))
        self.assertLessEqual(largest, ops.IDEM_MAX + 1)   # pruned before each reservation, as before
        self.assertIn("running", ops.IDEM)
        self.assertNotIn("k0", ops.IDEM)
        self.assertIsNotNone(await ops.idem_wait(f"k{ops.IDEM_MAX + 49}"))   # the newest answer still replays
        ops._prune(self.clock[0])
        self.assertLessEqual(len(ops.IDEM), ops.IDEM_MAX)
        ops.idem_abort("running")

    async def test_a_later_answer_moves_its_key_behind_older_ones(self):
        self.assertIsNone(await ops.idem_wait("slow"))   # reserved first, answered last
        self.clock[0] += 1
        await self.answered("quick")
        self.clock[0] += 50
        ops.idem_finish("slow", web.Response(status=200, text="{}", content_type="application/json"))
        self.clock[0] += 20   # quick is 70 s old, slow 20 s
        ops._prune(self.clock[0])
        self.assertEqual(list(ops.IDEM), ["slow"])

    async def test_pruning_reads_only_the_front(self):
        for n in range(400):
            ops.IDEM[f"k{n}"] = CountedEntry(t=self.clock[0] + n * 0.01, body=b"{}", status=200)
        CountedEntry.reads = 0
        ops._prune(self.clock[0] + 10)
        self.assertEqual(len(ops.IDEM), 400)
        self.assertLessEqual(CountedEntry.reads, 4, "pruning read the whole map")


if __name__ == "__main__":
    unittest.main(verbosity=2)
