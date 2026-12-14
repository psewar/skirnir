#!/usr/bin/env python3
"""Self-test (router 0.68.1): a node's deeply nested JSON is a node fault, not an exception that escapes the poll.

The router polls nodes that do not push their state (/api/tags, /api/ps, /api/version, /api/show) and parses the answers
with the json module, which raises RecursionError, not ValueError, for JSON nested deeper than it follows. poll.NODE_FAULTS
listed ValueError only, so such an answer escaped poll_node: the poll loop swallowed it (gather with return_exceptions),
the node never counted a miss and stayed online, and callers that await poll_node directly (wakers, measurements, the
proxy after a cold load) got the exception. llama_server.py lists RecursionError since router 0.66.0; poll.py now does
too. Runs without network, agent or server."""
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "router"))
from skirnir_router import config, nodes, poll, registry, state  # noqa: E402

DEPTH = 1_000_000   # far beyond what the json module follows on any supported Python (3.14 measures the C stack)
DEEP = "[" * DEPTH + "]" * DEPTH


class Answer:
    """An answer whose body is the node's deeply nested JSON, parsed like aiohttp's response.json()."""

    status = 200

    async def json(self, content_type=None):
        return json.loads(DEEP)


class Request:
    async def __aenter__(self):
        return Answer()

    async def __aexit__(self, *exc):
        return False


def ollama_node():
    spec = registry.node_spec_from_entry({"name": "deep-node", "facts": {}, "policy": {}})
    n = nodes.Node("deep-node", {**spec, "vram_total_gib": 24})
    n.tunnel = object()   # reached through its agent's tunnel; nodes.nreq is replaced below
    n.openai_upstream = False
    return n


class DeepJsonIsANodeFault(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        state.CFG = config.Config(os.path.join(HERE, "..", "router", "config.example.yaml"), use_overrides=False)
        state.CFG.mqtt = None
        self.real_nreq, self.real_spawn = nodes.nreq, state.spawn
        nodes.nreq = lambda node, method, path, **kw: Request()
        state.spawn = lambda coro: coro.close()

    def tearDown(self):
        nodes.nreq, state.spawn = self.real_nreq, self.real_spawn

    def test_the_instrument_raises_recursion_error(self):
        # Without this the test below would prove nothing: the json module must refuse DEEP on this interpreter.
        with self.assertRaises(RecursionError):
            json.loads(DEEP)
        self.assertIn(RecursionError, poll.NODE_FAULTS)

    async def test_poll_counts_a_miss(self):
        n = ollama_node()
        await poll.poll_node(n)   # before: RecursionError escaped here
        self.assertEqual(n.misses, 1)
        self.assertEqual(n.polled_ok, 0)

    async def test_poll_takes_the_node_offline_after_enough_misses(self):
        n = ollama_node()
        n.state = "free"
        for _ in range(state.CFG.offline_after):
            await poll.poll_node(n)
        self.assertEqual(n.state, "offline")

    async def test_version_and_capabilities_stay_unknown(self):
        n = ollama_node()
        before = n.ollama_version
        await poll.fetch_version(n)
        self.assertEqual(n.ollama_version, before)
        state.CAPS["deep:latest"] = ["completion"]
        await poll.fetch_caps(n, "deep:latest")
        self.assertNotIn("deep:latest", state.CAPS, "unknown capabilities are asked again")


if __name__ == "__main__":
    unittest.main()
