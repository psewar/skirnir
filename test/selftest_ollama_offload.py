#!/usr/bin/env python3
"""Self-test (ADR-0160, TM-07): where a loaded model's memory is, per model and on the answer.

A model that Ollama places partly in system RAM runs those layers on the CPU: on the test bench a 27B model with 5 GiB in
RAM generated 41 instead of about 150 tokens per second, the run looked normal, and only /api/ps showed it.

1. /api/ps numbers pass the heartbeat's plausibility rules (ADR-0137) before the router uses them: size and size_vram
   finite and from 0 to 4 TiB, size_vram at most 256 MiB above size, context_length a whole number up to 16 Mi tokens.
   A value outside is unknown, listed as ps.<field> in the node's implausible_fields and logged at most every ten
   minutes; the rest of the report applies, and a wrong type no longer stops it half-way.
2. The node view lists each loaded model's size_gib, vram_gib and ram_gib (size - size_vram); ram_gib is None when a
   size is unknown.
3. The answer carries X-Skirnir-Offload: <GiB> when its local model is partly in system RAM per the router's latest
   /api/ps view at the moment the node answers - also after a cold load whose report arrives during the load - on every
   front door; not when the model fits the card, for a rounding difference, on a node without a GPU, or when the view
   does not have the model.
Runs without router process, network beyond loopback and Ollama."""
import hashlib
import json
import os
import sys
import time
import unittest
from unittest.mock import AsyncMock, patch

from aiohttp import ClientSession, web
from aiohttp.test_utils import TestClient, TestServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "router"))
from skirnir_router import app, config, nodes, ops, poll, proxy, state  # noqa: E402
from skirnir_router.common import GIB  # noqa: E402

EXAMPLE = os.path.join(HERE, "..", "router", "config.example.yaml")
MODEL = "synthetic-dense:27b"
MIB = 1 << 20
TIB = 1 << 40
TAG = {"name": MODEL, "digest": "sha256:aa", "size": 17 * GIB}


def ps(size_gib, vram_gib, **extra):
    return {"name": MODEL, "digest": "sha256:aa", "size": int(size_gib * GIB), "size_vram": int(vram_gib * GIB),
            "context_length": 196608, **extra}


def setup_config():
    state.CFG = config.Config(EXAMPLE, use_overrides=False)
    state.CFG.prewarm_on_online = False


class PlausiblePs(unittest.TestCase):
    def test_a_plausible_entry_is_kept(self):
        p = poll.plausible_ps(ps(19.5, 14.5))
        self.assertEqual((p["size"], p["size_vram"], p["context_length"], p["dropped"]),
                         (int(19.5 * GIB), int(14.5 * GIB), 196608, []))
        self.assertEqual(poll.ps_memory(p), {"size_gib": 19.5, "vram_gib": 14.5, "ram_gib": 5.0})

    def test_sizes_outside_the_heartbeat_range_are_unknown(self):
        for bad in (-1, float("nan"), float("inf"), "19 GiB", True, [1], 4 * TIB + 1):
            with self.subTest(bad=bad):
                p = poll.plausible_ps({"name": MODEL, "size": bad, "size_vram": bad})
                self.assertEqual((p["size"], p["size_vram"]), (None, None))
                self.assertEqual(p["dropped"], ["size", "size_vram"])
                self.assertEqual(poll.ps_memory(p)["ram_gib"], None)
                self.assertEqual(poll.ram_spill_gib({"name": MODEL, "size": bad, "size_vram": bad}), 0.0)
        self.assertEqual(poll.plausible_ps({"name": MODEL, "size": 4 * TIB, "size_vram": 0})["dropped"], [], "the edge counts")

    def test_more_in_vram_than_in_all_gives_room_and_is_dropped(self):
        p = poll.plausible_ps({"name": MODEL, "size": 10 * GIB, "size_vram": 10 * GIB + 257 * MIB})
        self.assertEqual((p["size"], p["size_vram"], p["dropped"]), (10 * GIB, None, ["size_vram"]))
        p = poll.plausible_ps({"name": MODEL, "size": 10 * GIB, "size_vram": 10 * GIB + 200 * MIB})
        self.assertEqual((p["dropped"], poll.ps_memory(p)["ram_gib"]), ([], 0.0), "rounding slack: kept, nothing in RAM")

    def test_context_length(self):
        for raw, kept in ((8192, 8192), (8192.0, 8192), (0, None), (None, None)):
            with self.subTest(raw=raw):
                p = poll.plausible_ps({"name": MODEL, "context_length": raw})
                self.assertEqual((p["context_length"], p["dropped"]), (kept, []))
        for bad in (-1, 1.5, "8192", True, (1 << 24) + 1):
            with self.subTest(bad=bad):
                p = poll.plausible_ps({"name": MODEL, "context_length": bad})
                self.assertEqual((p["context_length"], p["dropped"]), (None, ["context_length"]))


class NodeView(unittest.TestCase):
    def setUp(self):
        setup_config()
        self.real_evaluate = poll.evaluate
        poll.evaluate = lambda node, now: None
        state.CAPS[MODEL] = ["completion"]
        self.node = nodes.Node("synthetic-node", {"vram_total_gib": 24.0})
        state.NODES = {self.node.name: self.node}

    def tearDown(self):
        poll.evaluate = self.real_evaluate
        state.NODES = {}

    def push(self, entries, now, rev=1):
        poll.apply_ollama_push(self.node, {"up": True, "rev": rev, "tags": [TAG], "ps": entries}, now)

    def test_loaded_memory_per_model(self):
        now = time.time()
        self.push([ps(19.5, 14.5), {"name": "synthetic-small:4b", "digest": "sha256:bb", "size": 3 * GIB, "size_vram": 3 * GIB}], now)
        view = self.node.snapshot(now)
        self.assertEqual(view["loaded_memory"], {
            MODEL: {"size_gib": 19.5, "vram_gib": 14.5, "ram_gib": 5.0},
            "synthetic-small:4b": {"size_gib": 3.0, "vram_gib": 3.0, "ram_gib": 0.0}})
        self.assertEqual(view["ram_spill_gib"], {MODEL: 5.0}, "the existing per-node fact is unchanged")
        self.assertEqual(view["implausible_fields"], [])
        self.assertEqual(json.loads(json.dumps(view))["loaded_memory"][MODEL]["ram_gib"], 5.0, "serialisable")

    def test_an_entry_without_sizes_has_unknown_ram(self):
        now = time.time()
        self.push([{"name": MODEL, "digest": "sha256:aa", "size_vram": 20 * GIB}], now)
        self.assertEqual(self.node.snapshot(now)["loaded_memory"][MODEL], {"size_gib": None, "vram_gib": 20.0, "ram_gib": None})
        self.assertEqual(self.node.snapshot(now)["implausible_fields"], [], "absent is not implausible")

    def test_rejected_values_are_unknown_named_logged_once_and_the_rest_applies(self):
        now = time.time()
        bad = ps(19.5, 14.5)
        bad["size_vram"] = 5 * TIB   # a lie that would give the node room in its budget
        bad["context_length"] = "196608"
        with self.assertLogs("router", "WARNING") as logs:
            self.push([bad], now)
            self.push([bad], now + 60, rev=2)   # within ten minutes: no second line
        self.assertEqual(len([r for r in logs.output if "/api/ps values out of range" in r]), 1, logs.output)
        self.assertIn(MODEL, logs.output[0])
        view = self.node.snapshot(now)
        self.assertEqual(view["implausible_fields"], ["ps.context_length", "ps.size_vram"])
        self.assertEqual(self.node.loaded[MODEL], 0.0, "an implausible size_vram does not count as Ollama's memory")
        self.assertEqual(self.node.loaded_context(MODEL), None)
        self.assertEqual(view["loaded_memory"][MODEL], {"size_gib": 19.5, "vram_gib": None, "ram_gib": None})
        self.assertEqual((self.node.models, self.node.state), ({MODEL}, "free"), "the rest of the report applied")
        self.push([ps(19.5, 14.5)], now + 120, rev=3)
        self.assertEqual(self.node.snapshot(now)["implausible_fields"], [], "a plausible report clears the list")

    def test_a_wrong_type_no_longer_stops_the_report(self):
        now = time.time()
        self.push([{"name": MODEL, "digest": "sha256:aa", "size": "big", "size_vram": "big"}], now)
        self.assertEqual((self.node.loaded, self.node.state), ({MODEL: 0.0}, "free"))
        bad = ps(19.5, 14.5, digest=["sha256:aa"])   # a list is no dictionary key: it raised before router 0.50.0
        self.push([bad], now + 1, rev=2)
        self.assertEqual(self.node.snapshot(now)["implausible_fields"], ["ps.digest"])
        self.assertEqual(self.node.loaded_context(MODEL), 196608, "the digest from /api/tags stands in")
        self.assertEqual(self.node.snapshot(now)["loaded_memory"][MODEL]["ram_gib"], 5.0)

    def test_heartbeat_list_and_ps_list_are_shown_together(self):
        now = time.time()
        bad = ps(19.5, 14.5)
        bad["size"] = -1
        self.push([bad], now)
        poll.apply_heartbeat(self.node, {"gpu_util_pct": 400, "vram_total_mib": 24576, "vram_used_mib": 1000,
                                         "vram_free_mib": 23000}, now)
        self.assertEqual(self.node.snapshot(now)["implausible_fields"], ["gpu_util_pct", "ps.size"])

    def test_offline_clears_the_view(self):
        now = time.time()
        self.push([ps(19.5, 14.5)], now)
        self.node.go_offline("test")
        self.assertEqual(self.node.snapshot(now)["loaded_memory"], {})

    def test_a_node_without_gpu_has_the_whole_model_in_main_memory_and_no_offload(self):
        cpu = nodes.Node("synthetic-cpu", {"gpu_present": False})
        poll.apply_ollama_push(cpu, {"up": True, "rev": 1, "tags": [TAG], "ps": [ps(8.0, 0.0)]}, time.time())
        self.assertEqual(cpu.snapshot(time.time())["loaded_memory"][MODEL]["ram_gib"], 8.0, "the fact itself")
        self.assertEqual((cpu.ram_spill, cpu.offload_gib(MODEL)), ({}, None), "by design, not a slowdown")


class OffloadHeader(unittest.IsolatedAsyncioTestCase):
    """Requests through the router's real API app to a stand-in Ollama; routing is fixed to one node."""

    async def asyncSetUp(self):
        self.previous = state.CFG, state.CLIENT_AUTH_MODE, state.SESSION, dict(state.NODES)
        setup_config()
        state.CLIENT_AUTH_MODE = None
        state.CFG.client_auth = {"mode": "observe", "audit_log": None, "clients": {"synthetic-client": {
            "token_sha256": hashlib.sha256(b"synthetic-client").hexdigest(), "models": True}}}
        self.real_evaluate = poll.evaluate
        poll.evaluate = lambda node, now: None
        state.CAPS[MODEL] = ["completion"]
        upstream = web.Application()
        upstream.router.add_post("/api/chat", self.inference)
        self.upstream = TestServer(upstream)
        await self.upstream.start_server()
        self.node = nodes.Node("synthetic-node", {"ollama": str(self.upstream.make_url("/")).rstrip("/"), "vram_total_gib": 24.0})
        state.NODES = {self.node.name: self.node}
        self.tier = {"model": MODEL, "num_ctx": 8192, "busy_ok": False}
        self.role = {"name": "example", "exposed": "example:latest", "tiers": [self.tier]}
        self.during_load = None   # a report the stand-in delivers while it "loads" (agent push during a cold load)
        self.patches = [patch.object(proxy.scheduler, "resolve_tiers", return_value=(self.role, [self.tier])),
                        patch.object(proxy._Acquire, "next_candidate", AsyncMock(return_value=(0, self.tier, 8192, self.node))),
                        patch.object(ops, "maybe_shadow"), patch.object(proxy.fallback_observation, "begin", return_value=None),
                        patch.object(proxy.fallback_observation, "finish"), patch.object(proxy.poll, "poll_node", AsyncMock())]
        for p in self.patches:
            p.start()
        state.SESSION = ClientSession()
        api, _ = app.build_apps()
        self.client = TestClient(TestServer(api))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        await state.SESSION.close()
        await self.upstream.close()
        for p in reversed(self.patches):
            p.stop()
        poll.evaluate = self.real_evaluate
        state.CFG, state.CLIENT_AUTH_MODE, state.SESSION = self.previous[:3]
        state.NODES = self.previous[3]

    async def inference(self, request):
        data = await request.json()
        if self.during_load is not None:
            poll.apply_ollama_push(self.node, {"up": True, "rev": 9, "tags": [TAG], "ps": self.during_load}, time.time())
        message = {"role": "assistant", "content": "Synthetic answer"}
        if not data.get("stream"):
            return web.json_response({"model": MODEL, "message": message, "done": True})
        chunks = [{"model": MODEL, "message": message, "done": False}, {"model": MODEL, "message": {"role": "assistant", "content": ""}, "done": True}]
        return web.Response(body="".join(json.dumps(j) + "\n" for j in chunks), content_type="application/x-ndjson")

    def loaded(self, entries):
        poll.apply_ollama_push(self.node, {"up": True, "rev": 1, "tags": [TAG], "ps": entries}, time.time())

    async def ask(self, path="/api/chat", stream=False):
        body = {"model": "example:latest", "messages": [{"role": "user", "content": "Synthetic question"}], "stream": stream}
        if path == "/v1/messages":
            body["max_tokens"] = 64
        r = await self.client.post(path, json=body, headers={"Authorization": "Bearer synthetic-client"})
        text = await r.text()
        self.assertEqual(r.status, 200, text)
        self.assertEqual(r.headers.get("X-Skirnir-Model"), MODEL)
        return r.headers

    async def test_partly_in_system_ram_on_every_front_door(self):
        self.loaded([ps(19.5, 14.48)])
        for path in ("/api/chat", "/v1/chat/completions", "/v1/messages"):
            for stream in (False, True):
                with self.subTest(path=path, stream=stream):
                    headers = await self.ask(path, stream)
                    self.assertEqual(headers.get("X-Skirnir-Offload"), "5.02")
                    self.assertEqual((headers.get("X-Skirnir-Node"), headers.get("X-Skirnir-Tier")), ("synthetic-node", "0"))

    async def test_rejected_cases_carry_no_header(self):
        cases = (("fits the card", [ps(17.7, 17.7)]),
                 ("rounding difference", [ps(17.73, 17.70)]),
                 ("another model is the one in RAM", [{**ps(19.5, 14.5), "name": "synthetic-other:8b", "digest": "sha256:cc"}]),
                 ("sizes not plausible", [{**ps(19.5, 14.5), "size_vram": 5 * TIB}]))
        for name, entries in cases:
            with self.subTest(name):
                self.loaded(entries)
                self.assertNotIn("X-Skirnir-Offload", await self.ask())
        self.node.gpu_present = False   # ADR-0102: the whole model is in main memory by design
        self.loaded([ps(19.5, 0.0)])
        self.assertNotIn("X-Skirnir-Offload", await self.ask(stream=True))

    async def test_a_cold_load_uses_the_report_that_arrives_while_it_loads(self):
        self.loaded([])
        self.during_load = [ps(19.5, 14.48)]
        for stream in (False, True):
            with self.subTest(stream=stream):
                self.loaded([])
                self.assertEqual((await self.ask(stream=stream)).get("X-Skirnir-Offload"), "5.02")


if __name__ == "__main__":
    unittest.main(verbosity=2)
