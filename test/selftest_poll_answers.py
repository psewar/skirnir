#!/usr/bin/env python3
"""Self-test (router 0.68.2, ADR-0195): the router's poll of a node counts an answer by its HTTP status.

The poll read the JSON of every answer as Ollama's model list. A node at its request limit (agent 0.44.2, ADR-0191)
answers 503 with {"error": {"reason": "request_limit_on_node"}}; that body has no "models", so the node's models vanished
until the next poll and requests for them got 503 "no node has this model". Now a 503 keeps the node's last state and is
no miss (the node is there, only busy); any other status that is not 2xx, and a 2xx answer that is not a JSON object, is a
miss toward offline like a network fault, and no exception escapes the poll. Runs without network, agent or server."""
import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "router"))
from skirnir_router import config, nodes, poll, registry, state  # noqa: E402

MODEL = "synthetic-model:8b"
TAGS = {"models": [{"name": MODEL, "model": MODEL, "size": 5 << 30, "digest": "sha256:aa"}]}
PS = {"models": [{"name": MODEL, "model": MODEL, "size": 5 << 30, "size_vram": 5 << 30, "digest": "sha256:aa"}]}
LIMIT = {"error": {"reason": "request_limit_on_node"}}
V1_MODELS = {"object": "list", "data": [{"id": MODEL, "object": "model"}]}


class Answer:
    def __init__(self, status, body):
        self.status, self.body = status, body

    async def json(self, content_type=None):
        return self.body


class Request:
    def __init__(self, answer, seen, path):
        self.answer, self.seen, self.path = answer, seen, path

    async def __aenter__(self):
        self.seen.append(self.path)
        return self.answer

    async def __aexit__(self, *exc):
        return False


def node(name="poll-node", openai=False):
    spec = registry.node_spec_from_entry({"name": name, "facts": {"upstream_api": "openai"} if openai else {}, "policy": {}})
    n = nodes.Node(name, {**spec, "vram_total_gib": 24})
    n.tunnel = object()   # reached through its agent's tunnel; nodes.nreq is replaced below
    return n


class PollAnswersByStatus(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        state.CFG = config.Config(os.path.join(HERE, "..", "router", "config.example.yaml"), use_overrides=False)
        state.CFG.mqtt = None
        state.CFG.prewarm_on_online = False
        self.real = nodes.nreq, state.spawn, poll.evaluate
        self.answers, self.seen = {}, []
        nodes.nreq = lambda n, method, path, **kw: Request(Answer(*self.answers[path]), self.seen, path)
        state.spawn = lambda coro: coro.close()
        poll.evaluate = lambda n, now: None

    def tearDown(self):
        nodes.nreq, state.spawn, poll.evaluate = self.real

    async def known(self, n):
        """The node after one good poll: its model installed and loaded."""
        self.answers = {"/api/tags": (200, TAGS), "/api/ps": (200, PS), "/api/version": (200, {"version": "0.0.1"})}
        await poll.poll_node(n)
        self.assertEqual(n.models, {MODEL})
        self.assertTrue(n.is_loaded(MODEL))
        self.assertEqual(n.misses, 0)
        self.seen.clear()

    async def test_503_on_the_model_list_keeps_the_nodes_models(self):
        n = node()
        await self.known(n)
        self.answers["/api/tags"] = (503, LIMIT)
        for _ in range(state.CFG.offline_after + 1):
            await poll.poll_node(n)
        self.assertEqual(n.models, {MODEL}, "before: the refusal was read as a list without models")
        self.assertTrue(n.is_loaded(MODEL))
        self.assertEqual(n.misses, 0, "a node at its limit is there, it is no miss")
        self.assertNotEqual(n.state, "offline")
        self.assertEqual(self.seen.count("/api/ps"), 0, "after a 503 the poll asks nothing more")

    async def test_503_on_the_loaded_list_keeps_the_loaded_models(self):
        n = node()
        await self.known(n)
        self.answers["/api/ps"] = (503, LIMIT)
        await poll.poll_node(n)
        self.assertTrue(n.is_loaded(MODEL), "before: the loaded model was dropped")
        self.assertEqual(n.misses, 0)

    async def test_503_from_an_openai_compatible_server_keeps_its_models(self):
        n = node("openai-node", openai=True)
        self.answers = {"/v1/models": (200, V1_MODELS)}
        await poll.poll_node(n)
        self.assertEqual(n.models, {MODEL})
        self.answers["/v1/models"] = (503, LIMIT)
        await poll.poll_node(n)
        self.assertEqual(n.models, {MODEL})
        self.assertEqual(n.misses, 0)

    async def test_another_error_status_is_a_miss_toward_offline(self):
        n = node()
        await self.known(n)
        n.state = "free"
        self.answers["/api/tags"] = (500, {"error": "synthetic upstream failure"})
        await poll.poll_node(n)
        self.assertEqual(n.misses, 1)
        self.assertEqual(n.models, {MODEL}, "a miss adopts nothing; offline is decided by the miss count")
        for _ in range(state.CFG.offline_after - 1):
            await poll.poll_node(n)
        self.assertEqual(n.state, "offline")

    async def test_a_2xx_answer_that_is_not_an_object_is_a_miss_not_an_exception(self):
        for body in ([1, 2, 3], "text", None, 7):
            with self.subTest(body=body):
                n = node()
                await self.known(n)
                self.answers["/api/tags"] = (200, body)
                await poll.poll_node(n)   # before: AttributeError escaped for a list or a text
                self.assertEqual(n.misses, 1)
                self.assertEqual(n.models, {MODEL})

    async def test_entries_that_are_not_ollamas_are_dropped(self):
        n = node()
        self.answers = {"/api/tags": (200, {"models": [TAGS["models"][0], "junk", {"no": "name"}, 5]}),
                        "/api/ps": (200, {"models": {"not": "a list"}}), "/api/version": (200, {})}
        await poll.poll_node(n)   # before: TypeError on the entries escaped
        self.assertEqual(n.models, {MODEL})
        self.assertFalse(n.is_loaded(MODEL))
        self.assertEqual(n.misses, 0)

    async def test_a_good_answer_after_misses_resets_them(self):
        n = node()
        self.answers = {"/api/tags": (500, {}), "/api/ps": (200, PS)}
        await poll.poll_node(n)
        self.assertEqual(n.misses, 1)
        before = time.time()
        await self.known(n)
        self.assertGreaterEqual(n.polled_ok, before)


if __name__ == "__main__":
    unittest.main()
