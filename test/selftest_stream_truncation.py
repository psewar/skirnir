#!/usr/bin/env python3
"""Self-test: a relayed stream that ends before its final chunk is an error (ADR-0201, router 0.72.0).

Until router 0.71 a node whose NDJSON stream ended without its `"done": true` chunk still got the client format's clean
tail (`data: [DONE]`, `message_stop`, nothing for Ollama) and the outcome "ok"; a connection that failed in the middle of
the body ended the handler with an exception; and the cloud/OpenAI-compatible generators appended a final chunk even when
the provider's SSE simply stopped. Now the stream's end is a fact: Ollama's done chunk, or the provider's own end marker.
Checked here:

* the read boundary (`stream_end.guarded`): a network fault while reading becomes a StreamCut value (dropped / timeout),
  also through the agent tunnel; a fault of the consumer is not swallowed;
* the generators (`cloud.openai_exchange`, the Anthropic adapter): without `[DONE]`/`finish_reason` or
  `message_stop`/`stop_reason` the last item is a StreamCut instead of the final chunk; a finish_reason without `[DONE]`
  still completes; nothing is read after Anthropic's message_stop;
* the router app against a synthetic Ollama upstream on loopback: a stream without done and a dropped connection end
  with the error event of the Ollama, OpenAI, Anthropic and Responses formats, outcome error, journal `stream_cut`, the
  node's breaker counts it; a complete stream, a drop after the done chunk, and Ollama's own error line stay as before;
* the cloud path: a cut after the first chunk ends with the error event, a cut before it goes to the next candidate.

No router process, network or agent needed."""
import asyncio
import hashlib
import json
import os
import sys
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import ClientConnectionError, ClientPayloadError, ClientSession, web
from aiohttp.test_utils import TestClient, TestServer

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "router"))
from skirnir_router import app, cloud, config, nodes, ops, proxy, state, stream_end, tunnel  # noqa: E402

BASE = os.path.join(os.path.dirname(__file__), "..", "router", "config.example.yaml")
NODE = "synthetic-worker"

CHUNK = b'{"model": "example-model", "message": {"role": "assistant", "content": "Synthetic part"}, "done": false}\n'
DONE = (b'{"model": "example-model", "message": {"role": "assistant", "content": ""}, "done": true, "done_reason": "stop", '
        b'"prompt_eval_count": 3, "eval_count": 2}\n')
ERRLINE = b'{"error": "synthetic parser failure"}\n'
CUT_TEXT = "ended the stream before its final chunk"
DROP_TEXT = "connection lost before the final chunk"


# --- the read boundary ----------------------------------------------------------------------------------------------

async def collect(source):
    return [item async for item in stream_end.guarded(source)]


async def items(values, fault=None):
    for value in values:
        yield value
    if fault is not None:
        raise fault


class BoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_clean_end_passes_everything_through(self):
        self.assertEqual(await collect(items([1, 2, 3])), [1, 2, 3])

    async def test_a_network_fault_becomes_the_last_item(self):
        got = await collect(items([b"a\n"], ClientPayloadError("synthetic payload not completed")))
        self.assertEqual(got[0], b"a\n")
        cut = got[-1]
        self.assertIsInstance(cut, stream_end.StreamCut)
        self.assertEqual((cut.status, cut.kind, cut.fault, cut.message), (502, stream_end.DROPPED, "ClientPayloadError", DROP_TEXT))
        self.assertNotIn("synthetic payload", cut.message, "the client text is fixed, never the exception's text")

    async def test_a_timeout_is_its_own_kind(self):
        cut = (await collect(items([], asyncio.TimeoutError())))[-1]
        self.assertEqual((cut.kind, cut.message), (stream_end.TIMEOUT, "timed out before the final chunk"))
        self.assertEqual(stream_end.incomplete().kind, stream_end.INCOMPLETE)
        self.assertEqual(stream_end.KINDS, (stream_end.INCOMPLETE, stream_end.DROPPED, stream_end.TIMEOUT))

    async def test_a_fault_of_the_consumer_is_not_swallowed(self):
        # a write to a client that went away happens in the consumer's loop body: genuine exception, stays the caller's
        with self.assertRaises(ConnectionResetError):
            async for _item in stream_end.guarded(items([1, 2])):
                raise ConnectionResetError("synthetic client gone")

    async def test_a_broken_tunnel_stream_is_a_cut(self):
        tun = SimpleNamespace(name=lambda: "synthetic-tunnel", streams={})
        resp = tunnel.TunnelResponse(tun, 1, None)
        for frame in ((tunnel.TUN_DATA, CHUNK), (tunnel.TUN_ERR, b"synthetic upstream gone")):
            resp.q.put_nowait(frame)
        got = await collect(resp.content)
        self.assertEqual(got[0], CHUNK)
        self.assertEqual((got[-1].kind, got[-1].fault), (stream_end.DROPPED, "ClientError"))
        ended = tunnel.TunnelResponse(tun, 2, None)
        for frame in ((tunnel.TUN_DATA, CHUNK), (tunnel.TUN_END, b"")):
            ended.q.put_nowait(frame)
        self.assertEqual(await collect(ended.content), [CHUNK], "END is a plain end: whether it was complete says the content")


# --- the generators of the translated backends ----------------------------------------------------------------------

def sse(*events, done=False, named=False):
    out = b""
    for ev in events:
        if named:
            out += b"event: " + ev["type"].encode() + b"\n"
        out += b"data: " + json.dumps(ev).encode() + b"\n\n"
    return out + (b"data: [DONE]\n\n" if done else b"")


class Content:
    def __init__(self, raw, fault=None):
        self.raw, self.fault = raw, fault

    async def iter_any(self):
        for i in range(0, len(self.raw), 13):   # split mid-line, as a network read can
            yield self.raw[i:i + 13]
        if self.fault is not None:
            raise self.fault


class Response:
    status = 200

    def __init__(self, raw, fault=None):
        self.content = Content(raw, fault)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class Session:
    """Stands in for state.SESSION (the Anthropic adapter posts through it)."""
    def __init__(self, raw, fault=None):
        self.raw, self.fault = raw, fault

    def post(self, url, json=None, headers=None, timeout=None, allow_redirects=True):
        return Response(self.raw, self.fault)


def openai_piece(text, finish=None):
    return {"choices": [{"index": 0, "delta": {"content": text}, "finish_reason": finish}]}


ANTHROPIC_TARGET = SimpleNamespace(provider="synthetic", api_key="synthetic-key",
                                   spec={"kind": "anthropic", "base_url": "https://llm.example.org"})
ANTHROPIC_START = [{"type": "message_start", "message": {"usage": {"input_tokens": 3}}},
                   {"type": "content_block_start", "index": 0, "content_block": {"type": "text"}},
                   {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Synthetic part"}}]
ANTHROPIC_DELTA = {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 2}}


class GeneratorTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.previous = state.CFG, state.SESSION
        state.CFG = config.Config(BASE, use_overrides=False)

    async def asyncTearDown(self):
        state.CFG, state.SESSION = self.previous

    async def openai(self, raw, fault=None):
        _info, chunks = await cloud.openai_exchange(lambda req: Response(raw, fault), "/api/chat",
                                                    {"messages": [{"role": "user", "content": "Synthetic question"}]},
                                                    "example-model", "example-model", True)
        return await collect(chunks)

    async def anthropic(self, raw, fault=None):
        state.SESSION = Session(raw, fault)
        _info, chunks = await cloud.run(ANTHROPIC_TARGET, "/api/chat", {"messages": [{"role": "user", "content": "Synthetic question"}]},
                                        "synthetic:example-model", True)
        return await collect(chunks)

    def assert_final(self, got):
        self.assertTrue(got[-1].get("done"), got[-1])
        self.assertFalse(any(isinstance(g, stream_end.StreamCut) for g in got))

    def assert_cut(self, got, kind):
        self.assertIsInstance(got[-1], stream_end.StreamCut, got[-1])
        self.assertEqual(got[-1].kind, kind)
        self.assertFalse(any(isinstance(g, dict) and g.get("done") for g in got), "no final chunk for a cut stream")

    async def test_openai_without_done_or_finish_reason_is_cut(self):
        got = await self.openai(sse(openai_piece("Synthetic "), openai_piece("part")))
        self.assertEqual([g["message"]["content"] for g in got[:-1]], ["Synthetic ", "part"], "the pieces still flow")
        self.assert_cut(got, stream_end.INCOMPLETE)

    async def test_openai_complete_variants_end_with_the_final_chunk(self):
        self.assert_final(await self.openai(sse(openai_piece("Synthetic"), openai_piece("", "stop"), done=True)))
        self.assert_final(await self.openai(sse(openai_piece("Synthetic"), openai_piece("", "stop"))))   # no [DONE]
        self.assert_final(await self.openai(sse(openai_piece("Synthetic"), done=True)))   # [DONE], no finish_reason

    async def test_openai_network_faults_mid_body(self):
        self.assert_cut(await self.openai(sse(openai_piece("Synthetic")), ClientPayloadError("synthetic")), stream_end.DROPPED)
        self.assert_cut(await self.openai(sse(openai_piece("Synthetic")), asyncio.TimeoutError()), stream_end.TIMEOUT)
        # a fault after finish_reason, before [DONE], is still a fault: what was lost cannot be known
        self.assert_cut(await self.openai(sse(openai_piece("x", "stop")), ClientPayloadError("synthetic")), stream_end.DROPPED)

    async def test_anthropic_without_message_stop_or_stop_reason_is_cut(self):
        self.assert_cut(await self.anthropic(sse(*ANTHROPIC_START, named=True)), stream_end.INCOMPLETE)

    async def test_anthropic_complete_and_nothing_read_after_message_stop(self):
        got = await self.anthropic(sse(*ANTHROPIC_START, ANTHROPIC_DELTA, {"type": "message_stop"}, named=True))
        self.assert_final(got)
        self.assertEqual(got[-1]["eval_count"], 2)
        self.assert_final(await self.anthropic(sse(*ANTHROPIC_START, ANTHROPIC_DELTA, named=True)))   # stop_reason, no stop event
        after_stop = await self.anthropic(sse(*ANTHROPIC_START, ANTHROPIC_DELTA, {"type": "message_stop"}, named=True),
                                          ClientPayloadError("synthetic fault after the last event"))
        self.assert_final(after_stop)

    async def test_anthropic_network_fault_mid_body(self):
        self.assert_cut(await self.anthropic(sse(*ANTHROPIC_START, named=True), ClientPayloadError("synthetic")), stream_end.DROPPED)


# --- the router app against a synthetic Ollama upstream -------------------------------------------------------------

class WireHarness(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.previous = state.CFG, state.CLIENT_AUTH_MODE, state.SESSION
        state.CLIENT_AUTH_MODE = None
        cfg = config.Config(BASE, use_overrides=False)
        cfg.client_auth = {"mode": "observe", "audit_log": None, "clients": {"client-a": {
            "token_sha256": hashlib.sha256(b"client-a").hexdigest(), "data_class": "personal", "models": True}}}
        cfg.responses_enabled = True
        state.CFG = cfg
        self.mode = "complete"
        upstream = web.Application()
        upstream.router.add_post("/api/chat", self.inference)
        self.upstream = TestServer(upstream)
        await self.upstream.start_server()
        self.node = nodes.Node(NODE, {"ollama": str(self.upstream.make_url("/"))})
        self.node.state = "free"
        self.node.loaded = {"example-model": 1}
        self.tier = {"model": "example-model", "num_ctx": 8192, "busy_ok": False}
        self.role = {"name": "example", "exposed": "example:latest", "tiers": [self.tier]}
        cfg.roles = {"example": self.role}
        self.outcomes = Mock()
        self.patches = [patch.object(proxy.scheduler, "resolve_tiers", return_value=(self.role, [self.tier])),
                        patch.object(proxy._Acquire, "next_candidate", AsyncMock(return_value=(0, self.tier, 8192, self.node))),
                        patch.object(ops, "maybe_shadow"), patch.object(proxy.fallback_observation, "begin", return_value=None),
                        patch.object(proxy.fallback_observation, "finish"), patch.object(proxy.poll, "poll_node", AsyncMock()),
                        patch.object(proxy.metrics, "observe_request", self.outcomes)]
        for p in self.patches:
            p.start()
        state.SESSION = ClientSession()
        api, _ = app.build_apps()
        self.client = TestClient(TestServer(api))
        await self.client.start_server()
        self.journal_from = len(state.DECISIONS)

    async def asyncTearDown(self):
        await self.client.close()
        await state.SESSION.close()
        await self.upstream.close()
        for p in reversed(self.patches):
            p.stop()
        state.CFG, state.CLIENT_AUTH_MODE, state.SESSION = self.previous

    async def inference(self, request):
        await request.read()
        if self.mode == "complete":
            return web.Response(body=CHUNK + DONE, content_type="application/x-ndjson")
        if self.mode == "no_done":
            return web.Response(body=CHUNK + CHUNK, content_type="application/x-ndjson")
        if self.mode == "error_line":
            return web.Response(body=CHUNK + ERRLINE, content_type="application/x-ndjson")
        # "drop", "done_then_drop": the connection closes in the middle of the chunked body
        resp = web.StreamResponse(headers={"Content-Type": "application/x-ndjson"})
        resp.enable_chunked_encoding()
        await resp.prepare(request)
        await resp.write(CHUNK + (DONE if self.mode == "done_then_drop" else b""))
        request.transport.close()   # flushes what was written, then closes: no terminating chunk follows
        return resp

    async def post(self, path):
        body = {"model": "example:latest", "stream": True}
        if path == "/v1/responses":
            body["input"] = "Synthetic question"
        else:
            body["messages"] = [{"role": "user", "content": "Synthetic question"}]
        if path == "/v1/messages":
            body["max_tokens"] = 256
        r = await self.client.post(path, json=body, headers={"Authorization": "Bearer client-a"})
        return r.status, await r.read()

    async def outcome(self):
        """The outcome the relay reported (metrics.observe_request), once its bookkeeping ran after the last byte."""
        deadline = time.monotonic() + 5
        while not self.outcomes.called and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        self.assertTrue(self.outcomes.called, "the relay finished")
        return self.outcomes.call_args.args[1]

    def journal(self, event):
        return [e for e in state.DECISIONS[self.journal_from:] if e.get("event") == event]


PATHS = ("/api/chat", "/v1/chat/completions", "/v1/messages", "/v1/responses")


class CutWireTests(WireHarness):
    def assert_error_event(self, path, data, text):
        """The format's error event with `text`, and none of its success tail."""
        if path == "/api/chat":
            last = json.loads(data.splitlines()[-1])
            self.assertEqual(last, {"error": f"upstream {NODE}: {text}"}, "Ollama's own form of an error mid-stream")
            self.assertNotIn(b'"done": true', data)
        elif path == "/v1/chat/completions":
            self.assertIn(b'"code": "upstream_error"', data)
            self.assertIn(text.encode(), data)
            self.assertNotIn(b"data: [DONE]", data)
            self.assertNotIn(b'"finish_reason": "stop"', data)
        elif path == "/v1/messages":
            self.assertIn(b"event: error", data)
            self.assertIn(text.encode(), data)
            self.assertNotIn(b"message_stop", data)
        else:
            self.assertIn(b"response.failed", data)
            self.assertIn(text.encode(), data)
            self.assertNotIn(b"response.completed", data)

    async def test_stream_without_done_is_an_error_in_every_format(self):
        self.mode = "no_done"
        for path in PATHS:
            with self.subTest(path=path):
                self.outcomes.reset_mock()
                self.journal_from = len(state.DECISIONS)
                self.node.breaker_reset()   # three failures open it (example configuration): one path at a time
                status, data = await self.post(path)
                self.assertEqual(status, 200, "the stream was open already")
                self.assert_error_event(path, data, CUT_TEXT)
                self.assertEqual(await self.outcome(), "error")
                cut = self.journal("stream_cut")
                self.assertEqual([(e["node"], e["reason"], e["fault"]) for e in cut], [(NODE, "incomplete", "")])
                self.assertEqual(len(self.node.breaker_fails), 1, "a node that stops sending counts for the breaker")

    async def test_dropped_connection_mid_body_is_an_error(self):
        self.mode = "drop"
        for path in ("/api/chat", "/v1/chat/completions", "/v1/messages"):
            with self.subTest(path=path):
                self.outcomes.reset_mock()
                self.journal_from = len(state.DECISIONS)
                self.node.breaker_reset()
                status, data = await self.post(path)
                self.assertEqual(status, 200)
                self.assert_error_event(path, data, DROP_TEXT)
                self.assertEqual(len(self.node.breaker_fails), 1)
                self.assertEqual(await self.outcome(), "error")
                self.assertEqual([(e["reason"], e["fault"]) for e in self.journal("stream_cut")], [("dropped", "ClientPayloadError")])


class CompleteWireTests(WireHarness):
    async def test_a_complete_stream_ends_cleanly_in_every_format(self):
        tails = {"/api/chat": b'"done": true', "/v1/chat/completions": b"data: [DONE]\n\n", "/v1/messages": b"message_stop",
                 "/v1/responses": b"response.completed"}
        errors = {"/api/chat": b'{"error"', "/v1/chat/completions": b'"code": "upstream_error"', "/v1/messages": b"event: error",
                  "/v1/responses": b"response.failed"}
        for path in PATHS:
            with self.subTest(path=path):
                self.outcomes.reset_mock()
                self.journal_from = len(state.DECISIONS)
                status, data = await self.post(path)
                self.assertEqual(status, 200)
                self.assertIn(tails[path], data)
                self.assertNotIn(errors[path], data)
                self.assertEqual(await self.outcome(), "ok")
                self.assertEqual(self.journal("stream_cut"), [])
                self.assertEqual(self.node.breaker_fails, [])

    async def test_native_complete_stream_is_unchanged(self):
        status, data = await self.post("/api/chat")
        self.assertEqual(data, (CHUNK + DONE).replace(b"example-model", b"example:latest"), "no head, no tail, verbatim")

    async def test_a_drop_after_the_done_chunk_loses_nothing(self):
        self.mode = "done_then_drop"
        status, data = await self.post("/api/chat")
        self.assertEqual(data, (CHUNK + DONE).replace(b"example-model", b"example:latest"))
        self.assertEqual(await self.outcome(), "ok")
        self.assertEqual(self.journal("stream_cut"), [])

    async def test_ollamas_error_line_stays_one_error_and_no_breaker_case(self):
        self.mode = "error_line"
        status, data = await self.post("/api/chat")
        self.assertTrue(data.endswith(ERRLINE), "the error line verbatim, nothing added after it")
        self.assertEqual(data.count(b'"error"'), 1)
        self.assertEqual(await self.outcome(), "error")
        self.assertEqual(len(self.journal("stream_error")), 1)
        self.assertEqual(self.journal("stream_cut"), [], "Ollama's error line is its last line, not a cut")
        self.assertEqual(self.node.breaker_fails, [], "the model's output was broken, the node works")


# --- the cloud path (also the OpenAI-compatible node's) -------------------------------------------------------------

def piece(text):
    return {"model": "example-model", "message": {"role": "assistant", "content": text}, "done": False}


FINAL = {"model": "example-model", "message": {"role": "assistant", "content": ""}, "done": True, "done_reason": "stop",
         "prompt_eval_count": 3, "eval_count": 2}


class CloudWireTests(WireHarness):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.tier["cloud"] = "synthetic"
        state.CFG.cloud.update(enabled=True, max_cloud_data_class="personal")   # the client's class may go to the cloud
        self.target = cloud.CloudTarget("synthetic", {"kind": "openai", "base_url": "https://llm.example.org/v1"})
        proxy._Acquire.next_candidate.return_value = (0, self.tier, 8192, self.target)

    async def via_cloud(self, chunks, path="/api/chat"):
        with patch.object(cloud, "provider_block_reason", return_value=None), \
             patch.object(cloud, "run", AsyncMock(return_value=({"p_tok": 3, "c_tok": 2}, chunks))):
            return await self.post(path)

    async def test_a_cut_after_the_first_chunk_ends_with_the_error_event(self):
        status, data = await self.via_cloud(items([piece("Synthetic part"), stream_end.incomplete()]))
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data.splitlines()[-1]), {"error": f"upstream cloud:synthetic: {CUT_TEXT}"})
        self.assertEqual(await self.outcome(), "error")
        self.assertEqual([e["reason"] for e in self.journal("stream_cut")], ["incomplete"])
        self.assertEqual(len(self.target.breaker_fails), 1)

    async def test_a_network_fault_after_the_first_chunk_ends_with_the_error_event(self):
        status, data = await self.via_cloud(items([piece("Synthetic part")], ClientPayloadError("synthetic")),
                                            "/v1/chat/completions")
        self.assertIn(DROP_TEXT.encode(), data)
        self.assertNotIn(b"data: [DONE]", data)
        self.assertEqual(await self.outcome(), "error")

    async def test_a_cut_before_the_first_chunk_goes_to_the_next_candidate(self):
        # The provider's request is sent on the generator's first read: a failed connection surfaces there.
        for label, chunks in (("connect", items([], ClientConnectionError("synthetic refused"))),
                              ("empty", items([stream_end.incomplete()]))):
            with self.subTest(label):
                self.outcomes.reset_mock()
                proxy._Acquire.next_candidate.side_effect = [(0, self.tier, 8192, self.target),
                                                             proxy.Refusal(503, "synthetic: no candidate left")]
                fails = len(self.target.breaker_fails)
                status, data = await self.via_cloud(chunks)
                proxy._Acquire.next_candidate.side_effect = None
                self.assertEqual(status, 503, "nothing reached the client: the route loop took the next candidate")
                self.assertEqual(json.loads(data), {"error": "synthetic: no candidate left"})
                self.assertEqual(await self.outcome(), "error")
                self.assertEqual(len(self.target.breaker_fails), fails + 1)

    async def test_a_complete_cloud_stream_ends_cleanly(self):
        status, data = await self.via_cloud(items([piece("Synthetic part"), dict(FINAL)]), "/v1/chat/completions")
        self.assertTrue(data.endswith(b"data: [DONE]\n\n"))
        self.assertEqual(await self.outcome(), "ok")
        self.assertEqual(self.target.breaker_fails, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
