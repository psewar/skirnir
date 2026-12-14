#!/usr/bin/env python3
"""Self-test (router 0.69.0, ADR-0196, TM-07): each node reached over its agent's ollama_proxy can have its own token.

Before, the router sent its one heartbeat_token to every TLS node as X-Router-Token, and the same value opened the heartbeat
injection for every node: whoever read it in one node's agent configuration could call every other node's proxy and
inject heartbeats (TLS fingerprints included) for any node. `nodes.<name>.proxy_token_env` names an environment variable
with that node's own token. Checked here: the configuration accepts only a *_TOKEN name and only on an https node; nreq
sends the node's own token and never the shared one, refuses the node when its variable is not set, and keeps the shared
token for nodes without the key; /admin/state reports which token a node gets; the posture report names a node on the
shared token, a missing and a weak own token without printing any value; the heartbeat injection opens only with
heartbeat_token, never with a node's own token. Runs without network, agent or server. Synthetic values only."""
import copy
import os
import sys
import unittest
from unittest import mock

from aiohttp.test_utils import make_mocked_request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "router"))
from skirnir_router import auth, config, nodes, poll, posture, state  # noqa: E402
from skirnir_router.outcome import failed  # noqa: E402

EXAMPLE = os.path.join(HERE, "..", "router", "config.example.yaml")
SHARED = "synthetic-shared-heartbeat-token-0123456789abcdef"
OWN = "synthetic-own-node-proxy-token-fedcba9876543210"
ENV = "SKIRNIR_NODE_A_PROXY_TOKEN"
FP = "ab" * 32   # a fixed certificate fingerprint, so nreq does not wait for a heartbeat


def raw_config(nodes_spec, heartbeat_token=SHARED):
    raw = copy.deepcopy(config.load_yaml(EXAMPLE))
    raw["router"]["heartbeat_token"] = heartbeat_token
    raw["nodes"] = nodes_spec
    return raw


def parse(raw):
    cfg = config.Config.__new__(config.Config)
    return cfg, cfg.parse(copy.deepcopy(raw))


def tls_node(spec=None):
    return {"ollama": "https://192.0.2.60:11443", "ollama_tls_fingerprint": FP, **(spec or {})}


class Session:
    """Records what nreq hands to the HTTP session instead of sending it."""
    def __init__(self):
        self.calls = []

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        return "sent"


class ConfigurationAcceptsOnlyAUsableKey(unittest.TestCase):
    def test_a_token_name_on_an_https_node_is_accepted(self):
        _, result = parse(raw_config({"node-a": tls_node({"proxy_token_env": ENV})}))
        self.assertFalse(failed(result), getattr(result, "message", result))

    def test_rejected_names_and_nodes(self):
        cases = {
            "lowercase name": {"node-a": tls_node({"proxy_token_env": "skirnir_node_a_proxy_token"})},
            "name without _PROXY_TOKEN": {"node-a": tls_node({"proxy_token_env": "SKIRNIR_NODE_A_SECRET"})},
            "another secret of the router": {"node-a": tls_node({"proxy_token_env": "SKIRNIR_HINDSIGHT_TOKEN"})},
            "two nodes on one variable": {"node-0": tls_node({"proxy_token_env": ENV}),
                                          "node-a": tls_node({"proxy_token_env": ENV})},
            "a token value instead of a name": {"node-a": tls_node({"proxy_token_env": OWN})},
            "not a string": {"node-a": tls_node({"proxy_token_env": 7})},
            "plain http node": {"node-a": {"ollama": "http://192.0.2.60:11434", "proxy_token_env": ENV}},
            "tunnel-only node": {"node-a": {"proxy_token_env": ENV}},
        }
        for why, spec in cases.items():
            with self.subTest(why=why):
                _, result = parse(raw_config(spec))
                self.assertTrue(failed(result))
                self.assertIn("nodes.node-a.proxy_token_env", result.message)
                self.assertNotIn(OWN, result.message, "a misplaced token value is never echoed")


class NreqSendsTheNodesOwnToken(unittest.TestCase):
    def setUp(self):
        self.saved = state.CFG, state.SESSION
        cfg, result = parse(raw_config({}))
        assert not failed(result), getattr(result, "message", result)
        state.CFG = cfg
        state.SESSION = Session()

    def tearDown(self):
        state.CFG, state.SESSION = self.saved

    def headers(self, node):
        state.SESSION.calls.clear()
        nodes.nreq(node, "get", "/api/tags")
        return state.SESSION.calls[0][2]["headers"]

    def test_own_token_replaces_the_shared_one(self):
        node = nodes.Node("node-a", tls_node({"proxy_token_env": ENV}))
        with mock.patch.dict(os.environ, {ENV: OWN}):
            self.assertEqual(self.headers(node).get("X-Router-Token"), OWN)
            self.assertEqual(node.proxy_token_state(), "own")

    def test_unset_variable_refuses_the_node_instead_of_sending_the_shared_token(self):
        node = nodes.Node("node-a", tls_node({"proxy_token_env": ENV}))
        environ = {k: v for k, v in os.environ.items() if k != ENV}
        for env in (environ, {**environ, ENV: ""}):
            with self.subTest(set_but_empty=ENV in env), mock.patch.dict(os.environ, env, clear=True):
                # nreq stands in for the HTTP session's request and raises its ClientError, as for a missing fingerprint
                with self.assertRaises(nodes.NodeNotReady):
                    nodes.nreq(node, "get", "/api/tags")
                self.assertEqual(state.SESSION.calls, [], "nothing is sent, least of all the shared token")
                self.assertEqual(node.proxy_token_state(), "missing")

    def test_a_node_without_the_key_keeps_the_shared_token(self):
        node = nodes.Node("node-b", tls_node())
        self.assertEqual(self.headers(node).get("X-Router-Token"), SHARED)
        self.assertEqual(node.proxy_token_state(), "shared")
        state.CFG.heartbeat_token = ""
        self.assertNotIn("X-Router-Token", self.headers(node))
        self.assertEqual(node.proxy_token_state(), "none")

    def test_the_state_reports_which_token_a_node_gets(self):
        self.assertIsNone(nodes.Node("node-c", {}).snapshot(0)["proxy_token"], "a node behind the tunnel has none")
        with mock.patch.dict(os.environ, {ENV: OWN}):
            self.assertEqual(nodes.Node("node-a", tls_node({"proxy_token_env": ENV})).snapshot(0)["proxy_token"], "own")
        self.assertEqual(nodes.Node("node-b", tls_node()).snapshot(0)["proxy_token"], "shared")


class PostureNamesTheTokenANodeGets(unittest.TestCase):
    def findings(self, spec, environ, heartbeat_token=SHARED):
        cfg, result = parse(raw_config({"node-a": spec}, heartbeat_token))
        assert not failed(result), getattr(result, "message", result)
        return {f.code: f for f in posture.findings(cfg, environ)}

    def test_shared_missing_weak_and_good(self):
        found = self.findings(tls_node(), {})
        self.assertEqual(found["node_proxy_token_shared"].severity, "medium")
        self.assertEqual(found["node_proxy_token_shared"].risk, "TM-07")
        self.assertNotIn("node_proxy_token_shared", self.findings(tls_node(), {}, heartbeat_token=""))
        own = tls_node({"proxy_token_env": ENV})
        self.assertIn("node_proxy_token_missing", self.findings(own, {}))
        self.assertIn("node_proxy_token_weak", self.findings(own, {ENV: "short-token"}))
        self.assertIn("node_proxy_token_weak", self.findings(own, {ENV: "changeme"}))
        good = self.findings(own, {ENV: OWN})
        self.assertFalse({"node_proxy_token_shared", "node_proxy_token_missing", "node_proxy_token_weak"} & set(good))

    def test_no_token_value_in_any_finding(self):
        own = tls_node({"proxy_token_env": ENV})
        for spec, environ in ((tls_node(), {}), (own, {ENV: "short-token"}), (own, {})):
            for f in self.findings(spec, environ).values():
                self.assertNotIn(SHARED, f.line())
                self.assertNotIn("short-token", f.line())


class HeartbeatInjectionOpensOnlyWithTheHeartbeatToken(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.saved = state.CFG, state.NODES
        cfg, result = parse(raw_config({"node-a": tls_node({"proxy_token_env": ENV})}))
        assert not failed(result), getattr(result, "message", result)
        state.CFG = cfg
        state.NODES = {}

    def tearDown(self):
        state.CFG, state.NODES = self.saved

    async def status(self, token):
        headers = {} if token is None else {"X-Router-Token": token}
        request = make_mocked_request("POST", "/v1/heartbeat/unknown-node", headers=headers,
                                      match_info={"node": "unknown-node"})
        return (await poll.handle_heartbeat(request)).status

    async def test_rejected_tokens(self):
        with mock.patch.dict(os.environ, {ENV: OWN}):
            for why, token in (("node's own proxy token", OWN), ("no token", None), ("empty", ""),
                               ("prefix of the right one", SHARED[:-1]), ("longer", SHARED + "x"),
                               ("non-ASCII character", SHARED[:-1] + "ü")):
                with self.subTest(why=why):
                    self.assertEqual(await self.status(token), 401)

    def test_the_comparison_takes_any_text(self):
        # a header aiohttp decoded with surrogateescape can hold a character UTF-8 cannot encode; it must not raise
        self.assertFalse(auth.token_matches(SHARED[:-1] + "\udc80", SHARED))
        self.assertFalse(auth.token_matches(SHARED, ""), "an empty configured token matches nothing")
        self.assertFalse(auth.token_matches("", ""))
        self.assertTrue(auth.token_matches(SHARED, SHARED))

    async def test_the_heartbeat_token_passes_the_check(self):
        self.assertEqual(await self.status(SHARED), 404, "accepted, then the unknown node is reported")

    async def test_off_without_heartbeat_token(self):
        state.CFG.heartbeat_token = ""
        self.assertEqual(await self.status(""), 410)


if __name__ == "__main__":
    unittest.main(verbosity=2)
