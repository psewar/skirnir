#!/usr/bin/env python3
"""Self-test (ADR-0170, TM-07): the declared profile of a node's OpenAI-compatible server reaches the answer.

The same server can run with an expert budget or with all experts, another context or cache type; no answer and no
endpoint says which. An agent (>= 0.40.0) with tunnel.upstream_profile reports what the operator declared - a label, the
values of listed start arguments and a keyed digest - in the heartbeat field upstream_profile. Covered here:

1. poll.note_upstream_profile keeps the label, each argument and the digest only when they follow the agent's rules and
   drops the rest, named "upstream_profile" in implausible_fields: a secret-looking, overlong, non-printable or path-like
   value, a name that is not an option or names a secret, a path or an address, more than 16 arguments, a digest that is
   not 16 hex characters, an unknown field, a wrong type. An absent block is unknown (None), not {}.
2. The node view in /admin/state shows upstream_profile.
3. An answer of the node's OpenAI-compatible server carries X-Skirnir-Upstream-Profile (compact JSON, sorted keys) on
   every front door, unary and streamed, and the routing block has the same object; an Ollama node, the standby Ollama of
   an OpenAI node and a node without a (valid) profile give neither.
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

EXAMPLE = os.path.join(HERE, "..", "router", "config.example.yaml")
MODEL = "synthetic-moe:30b"
PROFILE = {"label": "experts-12", "args": {"--cache-type-k": None, "--flash-attn": "", "--n-cpu-moe": "12"},
           "digest": "3f2a9c1b7d4e5f60"}
HEADER = '{"args":{"--cache-type-k":null,"--flash-attn":"","--n-cpu-moe":"12"},"digest":"3f2a9c1b7d4e5f60","label":"experts-12"}'


def setup_config():
    state.CFG = config.Config(EXAMPLE, use_overrides=False)
    state.CFG.prewarm_on_online = False


class NoteUpstreamProfile(unittest.TestCase):
    def setUp(self):
        self.node = nodes.Node("synthetic-node", {"vram_total_gib": 24.0})

    def note(self, profile):
        return poll.note_upstream_profile(self.node, {"upstream_profile": profile})

    def test_a_valid_profile_is_kept_whole(self):
        self.assertEqual(self.note(PROFILE), [])
        self.assertEqual(self.node.upstream_profile, PROFILE)
        self.assertEqual(self.note({"digest": "0123456789abcdef"}), [])
        self.assertEqual(self.node.upstream_profile, {"digest": "0123456789abcdef"})

    def test_an_absent_block_is_unknown_not_empty(self):
        self.note(PROFILE)
        self.assertEqual(poll.note_upstream_profile(self.node, {}), [])
        self.assertIsNone(self.node.upstream_profile)

    def test_rejected_values_are_dropped_and_the_rest_stays(self):
        cases = {
            "secret-looking value": {"--alias": "sk-" + "abcdefgh" * 4},
            "hex token": {"--alias": "a" * 40},
            "overlong value": {"--alias": "a." * 33},
            "non-printable value": {"--alias": "experts\t12"},
            "non-ASCII value": {"--alias": "experts\u200b12"},
            "path value": {"--alias": "/synthetic/models/x.gguf"},
            "windows path value": {"--alias": "C:\\models\\x"},
            "URL value": {"--alias": "http://192.0.2.1:8080"},
            "space in value": {"--alias": "all experts"},
            "quote in value": {"--alias": 'say"hi'},
            "value of a wrong type": {"--alias": 12},
            "not an option name": {"ctx-size": "8192"},
            "overlong name": {"--" + "x" * 47: "1"},
            "secret name": {"--api-key": "x"},
            "token name": {"--hf-token": "x"},
            "path name": {"--model-path": "x"},
            "address name": {"--host": "0"},
            "file name": {"--log-file": "x"},
        }
        for what, bad in cases.items():
            with self.subTest(what):
                dropped = self.note({**PROFILE, "args": {**PROFILE["args"], **bad}})
                self.assertEqual(dropped, ["upstream_profile"])
                self.assertEqual(self.node.upstream_profile, PROFILE, "the valid parts stay, the bad argument is gone")

    def test_rejected_parts_and_types(self):
        too_many = {f"--synthetic-{chr(97 + i)}": "1" for i in range(poll.PROFILE_MAX_ARGS + 1)}
        cases = {
            "secret-looking label": ({"label": "x" * 30}, {}),
            "overlong label": ({"label": "a-" * 33}, {}),
            "empty label": ({"label": ""}, {}),
            "label of a wrong type": ({"label": 12}, {}),
            "args of a wrong type": ({"args": ["--n-cpu-moe", "12"]}, {}),
            "too many args": ({"args": too_many}, {}),
            "digest too short": ({"digest": "abc"}, {}),
            "digest upper case": ({"digest": "3F2A9C1B7D4E5F60"}, {}),
            "digest of a wrong type": ({"digest": 12}, {}),
            "unknown field": ({"label": "experts-12", "argv": ["--api-key", "x"]}, {"label": "experts-12"}),
        }
        for what, (bad, kept) in cases.items():
            with self.subTest(what):
                self.assertEqual(self.note(bad), ["upstream_profile"])
                self.assertEqual(self.node.upstream_profile, kept)
        for bad in ("experts-12", ["experts-12"], 12, True):
            with self.subTest(bad=bad):
                self.assertEqual(self.note(bad), ["upstream_profile"])
                self.assertIsNone(self.node.upstream_profile, "not an object: unknown")

    def test_the_rules_match_the_agents(self):
        for ok in ("12", "-1", "", "q8_0", "qwen3moe.expert_used_count=int:12", "24,24", "0.95", "on", "Qwen3-30B-A3B-Instruct-2507"):
            self.assertTrue(poll.profile_value_ok(ok), ok)
        for ok in ("-c", "-ngl", "--n-cpu-moe", "--ctx-size", "--direct-io", "--override-kv", "--keep"):
            self.assertTrue(poll.profile_name_ok(ok), ok)
        for bad in ("--api-key", "--apikey", "--password", "--ssl-keyfile", "--ssl-certfile", "--auth", "--hostname",
                    "--base-url", "--model-dir", "--log-file", "--cookie", "-", "--", "---x", "--1"):
            self.assertFalse(poll.profile_name_ok(bad), bad)

    def test_the_heartbeat_applies_it_and_names_a_drop(self):
        setup_config()
        poll.apply_heartbeat(self.node, {"upstream_profile": {**PROFILE, "label": "x" * 30}}, time.time())
        self.assertEqual(self.node.implausible_fields, ["upstream_profile"])
        self.assertEqual(self.node.upstream_profile, {k: v for k, v in PROFILE.items() if k != "label"})
        poll.apply_heartbeat(self.node, {"upstream_profile": PROFILE}, time.time())
        self.assertEqual((self.node.implausible_fields, self.node.upstream_profile), ([], PROFILE))


class NodeView(unittest.TestCase):
    def test_the_view_shows_the_profile_or_null(self):
        setup_config()
        node = nodes.Node("synthetic-node", {"vram_total_gib": 24.0})
        self.assertIsNone(node.snapshot(time.time())["upstream_profile"])
        poll.note_upstream_profile(node, {"upstream_profile": PROFILE})
        view = node.snapshot(time.time())["upstream_profile"]
        self.assertEqual(view, PROFILE)
        view["args"]["--n-cpu-moe"] = "0"
        self.assertEqual(node.upstream_profile["args"]["--n-cpu-moe"], "12", "the view is a copy")


class ProfileHeader(unittest.IsolatedAsyncioTestCase):
    """Requests through the router's real API app to a stand-in server; routing is fixed to one node."""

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
        upstream.router.add_post("/v1/chat/completions", self.openai_chat)
        upstream.router.add_post("/api/chat", self.ollama_chat)
        self.upstream = TestServer(upstream)
        await self.upstream.start_server()
        url = str(self.upstream.make_url("/")).rstrip("/")
        self.node = nodes.Node("synthetic-node", {"ollama": url, "upstream_api": "openai", "vram_total_gib": 24.0})
        self.node.models.add(MODEL)
        self.node.loaded[MODEL] = 0.0
        self.node.digest_of[MODEL] = f"openai:{MODEL}"
        poll.note_upstream_profile(self.node, {"upstream_profile": PROFILE})
        state.NODES = {self.node.name: self.node}
        self.paths = []
        self.tier = {"model": MODEL, "num_ctx": 8192, "busy_ok": False}
        self.role = {"name": "example", "exposed": "example:latest", "tiers": [self.tier]}
        self.patches = [patch.object(proxy.scheduler, "resolve_tiers", return_value=(self.role, [self.tier])),
                        patch.object(proxy._Acquire, "next_candidate", AsyncMock(side_effect=lambda *a, **k: (0, self.tier, 8192, self.node))),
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

    async def openai_chat(self, request):
        body = await request.json()
        self.paths.append(request.path)
        if not body.get("stream"):
            return web.json_response({"choices": [{"message": {"role": "assistant", "content": "Synthetic answer"}, "finish_reason": "stop"}],
                                      "usage": {"prompt_tokens": 5, "completion_tokens": 2}})
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)
        for ev in ({"choices": [{"delta": {"role": "assistant", "content": "Synthetic"}}]},
                   {"choices": [{"delta": {"content": " answer"}, "finish_reason": "stop"}]},
                   {"choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 2}}):
            await resp.write(b"data: " + json.dumps(ev).encode() + b"\n\n")
        await resp.write(b"data: [DONE]\n\n")
        await resp.write_eof()
        return resp

    async def ollama_chat(self, request):
        data = await request.json()
        self.paths.append(request.path)
        message = {"role": "assistant", "content": "Synthetic answer"}
        if not data.get("stream"):
            return web.json_response({"model": MODEL, "message": message, "done": True})
        chunks = [{"model": MODEL, "message": message, "done": False}, {"model": MODEL, "message": {"role": "assistant", "content": ""}, "done": True}]
        return web.Response(body="".join(json.dumps(j) + "\n" for j in chunks), content_type="application/x-ndjson")

    async def ask(self, path="/api/chat", stream=False, routing=False):
        body = {"model": "example:latest", "messages": [{"role": "user", "content": "Synthetic question"}], "stream": stream}
        if path == "/v1/messages":
            body["max_tokens"] = 64
        if routing:
            body["routing"] = {}
        r = await self.client.post(path, json=body, headers={"Authorization": "Bearer synthetic-client"})
        text = await r.text()
        self.assertEqual(r.status, 200, text)
        self.assertEqual(r.headers.get("X-Skirnir-Model"), MODEL)
        return r.headers, text

    async def test_every_front_door_unary_and_streamed(self):
        for path in ("/api/chat", "/v1/chat/completions", "/v1/messages"):
            for stream in (False, True):
                with self.subTest(path=path, stream=stream):
                    headers, _ = await self.ask(path, stream)
                    self.assertEqual(headers.get("X-Skirnir-Upstream-Profile"), HEADER)
                    self.assertEqual(json.loads(headers["X-Skirnir-Upstream-Profile"]), PROFILE)
                    self.assertEqual(self.paths[-1], "/v1/chat/completions", "the answer came from the OpenAI-compatible server")

    async def test_the_routing_block_carries_the_same_object(self):
        _, text = await self.ask(routing=True)
        self.assertEqual(json.loads(text)["routing"]["upstream_profile"], PROFILE)
        _, text = await self.ask(path="/v1/chat/completions", routing=True)
        self.assertEqual(json.loads(text)["routing"]["upstream_profile"], PROFILE)
        _, text = await self.ask(stream=True, routing=True)
        done = [json.loads(line) for line in text.splitlines() if line.strip()][-1]
        self.assertEqual(done["routing"]["upstream_profile"], PROFILE)

    async def test_rejected_cases_carry_neither(self):
        cases = {"no profile reported": None, "nothing of it valid": {}}
        for what, profile in cases.items():
            with self.subTest(what):
                self.node.upstream_profile = profile
                for stream in (False, True):
                    headers, text = await self.ask(stream=stream, routing=True)
                    self.assertNotIn("X-Skirnir-Upstream-Profile", headers)
                    self.assertNotIn("upstream_profile", text)
        # an Ollama node: the profile is about an OpenAI-compatible server, never about Ollama
        self.node.upstream_profile = PROFILE
        self.node.openai_upstream = False
        headers, text = await self.ask(routing=True)
        self.assertEqual(self.paths[-1], "/api/chat")
        self.assertNotIn("X-Skirnir-Upstream-Profile", headers)
        self.assertNotIn("upstream_profile", text)
        # the standby Ollama of an OpenAI node answers: not the profiled server
        self.node.openai_upstream = True
        self.node.upstream_serving = nodes.openai_node_serving_ollama
        self.node.digest_of[MODEL] = "sha256:aa"
        for stream in (False, True):
            headers, _ = await self.ask(stream=stream)
            self.assertEqual(self.paths[-1], "/api/chat")
            self.assertNotIn("X-Skirnir-Upstream-Profile", headers)


if __name__ == "__main__":
    unittest.main(verbosity=2)
