#!/usr/bin/env python3
"""ADR-0188 (TM-09, TM-10): the memory's MCP endpoint POST /v1/skirnir/mcp on the API port.

Configuration and posture; the JSON-RPC and Streamable HTTP rules of both protocol eras (2026-07-28 without handshake,
2025-06-18/2025-11-25 with an optional initialize); tools/list filtered by the client's grants; recall, retain and share
through the REST API's own functions, with every refusal (no identity, no grant, a reader of one scope asking for
another, a non-writer sharing, the content filter, a wrong Origin, malformed messages) and a write into a reviewed shared
scope that waits for its reviewer (SQLite session store in a temporary folder). The memory backend is the synthetic
loopback Hindsight of selftest_memory, which records every call (`self.calls`). No network, synthetic values only.
    python test/selftest_memory_mcp.py
"""
import asyncio
import base64
import copy
import json
import unittest
from dataclasses import replace
from uuid import UUID

from selftest_memory import BASE, MemoryHarness, PROJECT, policy, realistic_fact
import selftest_interoperability as shared_fixture
from selftest_interoperability import SHARED
from store_engines import SqliteEngine, prepare
from skirnir_router import config, memory, memory_mcp, memory_outbox, posture, state
from skirnir_router.memory_config import HindsightConfig, parse_hindsight
from skirnir_router.outcome import failed
from skirnir_router.session_config import SessionConfig

TEAM = "example-team"
MODERN, META = memory_mcp.MODERN, memory_mcp.META_VERSION


class ConfigTests(unittest.TestCase):
    def test_off_by_default_strict_and_only_with_memory(self):
        default = parse_hindsight(None)
        self.assertEqual((default.mcp_enabled, default.mcp_origins), (False, ()))
        ok = parse_hindsight({"enabled": True, "mcp_enabled": True,
                              "mcp_origins": ["https://app.example.org", "http://127.0.0.1:8080", "http://[::1]:3000"]})
        self.assertFalse(failed(ok), getattr(ok, "message", ok))
        self.assertEqual(ok.mcp_origins, ("https://app.example.org", "http://127.0.0.1:8080", "http://[::1]:3000"))
        refused = ({"enabled": True, "mcp_enabled": "yes"}, {"mcp_enabled": True},   # without memory it could only answer 404
                   {"mcp_origins": "https://app.example.org"}, {"mcp_origins": ["https://App.example.org"]},
                   {"mcp_origins": ["https://app.example.org/"]}, {"mcp_origins": ["ftp://app.example.org"]},
                   {"mcp_origins": ["null"]}, {"mcp_origins": [""]}, {"mcp_origins": ["https://a.example.org"] * 2},
                   {"mcp_origins": [f"https://h{i}.example.org" for i in range(17)]}, {"mcp_origins": [1]})
        for raw in refused:
            with self.subTest(raw=raw):
                self.assertTrue(failed(parse_hindsight(raw)))

    def test_the_schema_takes_the_keys_and_the_example_configuration_keeps_them_off(self):
        raw = copy.deepcopy(config.load_yaml(BASE))
        self.assertEqual((raw["router"]["hindsight"]["mcp_enabled"], raw["router"]["hindsight"]["mcp_origins"]), (False, []))
        raw["router"]["hindsight"].update(enabled=True, mcp_enabled=True, mcp_origins=["https://app.example.org"])
        self.assertEqual(config.validate_schema(raw), [])
        raw["router"]["hindsight"]["mcp_origin"] = []
        self.assertEqual(len(config.validate_schema(raw)), 1)

    def test_posture_names_shared_scopes_writable_through_mcp_without_review(self):
        cfg = config.Config(BASE, use_overrides=False)
        cfg.memory_scopes = {
            "open-team": {"data_class": "personal", "allow_cloud": False, "writers": ("client-a",), "review": False},
            "reviewed-team": {"data_class": "personal", "allow_cloud": False, "writers": ("client-a",), "review": True,
                              "reviewers": ("client-b",)},
            "read-only-team": {"data_class": "personal", "allow_cloud": False, "writers": (), "review": False}}

        def codes(**hindsight):
            cfg.hindsight = HindsightConfig(**hindsight)
            return [f for f in posture.findings(cfg, {}) if f.code == "memory_mcp_unreviewed_scope"]

        found = codes(enabled=True, mcp_enabled=True)
        self.assertEqual([(f.severity, f.risk) for f in found], [(posture.MEDIUM, "TM-10")])
        self.assertIn("open-team", found[0].text)
        self.assertEqual(codes(enabled=True), [])   # the endpoint is off: nothing reaches the scope through it


class McpHarness(MemoryHarness):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.mcp(mcp_enabled=True)

    def mcp(self, **changes):
        self.service.cfg = state.CFG.hindsight = replace(self.service.cfg, **changes)

    async def post(self, body, token="client-a", headers=None, raw=None):
        sent = {"Authorization": "Bearer " + token} if token else {}
        sent.update(headers or {})
        if raw is not None:
            return await self.client.post(memory_mcp.PATH, data=raw, headers=sent)
        return await self.client.post(memory_mcp.PATH, json=body, headers=sent)

    async def rpc(self, method, params=None, token="client-a", modern=False, headers=None, ident=1):
        """(HTTP status, answer) of one request; modern: with _meta and the request headers of revision 2026-07-28."""
        params, sent = dict(params or {}), dict(headers or {})
        if modern:
            params["_meta"] = {META: MODERN, "io.modelcontextprotocol/clientInfo": {"name": "example-client", "version": "1.0.0"},
                               "io.modelcontextprotocol/clientCapabilities": {}}
            sent.setdefault("MCP-Protocol-Version", MODERN)
            sent.setdefault("Mcp-Method", method)
            if method == "tools/call":
                sent.setdefault("Mcp-Name", params["name"])
        message = {"jsonrpc": "2.0", "id": ident, "method": method, **({"params": params} if params else {})}
        response = await self.post(message, token, sent)
        return response.status, await response.json()

    async def call(self, name, arguments, token="client-a", modern=False):
        status, answer = await self.rpc("tools/call", {"name": name, "arguments": arguments}, token, modern)
        self.assertEqual(status, 200, answer)
        return answer["result"]

    async def listed(self, token="client-a"):
        status, answer = await self.rpc("tools/list", token=token)
        self.assertEqual(status, 200, answer)
        return {tool["name"]: tool for tool in answer["result"]["tools"]}

    def text(self, result):
        return "\n".join(part["text"] for part in result["content"])


class McpProtocolTests(McpHarness):
    async def test_off_means_404(self):
        self.mcp(mcp_enabled=False)
        for method in ("post", "get"):
            with self.subTest(method=method):
                response = await getattr(self.client, method)(memory_mcp.PATH, json={}, headers={"Authorization": "Bearer client-a"})
                self.assertEqual(response.status, 404)
                self.assertEqual((await response.json())["error"]["message"], "memory MCP endpoint disabled")
        # Memory itself off (a changed memory setting waits for a restart): the REST API's answer, as a state
        self.mcp(mcp_enabled=True)
        state.CFG.hindsight = replace(state.CFG.hindsight, timeout_s=0.3)
        status, answer = await self.rpc("tools/list")
        self.assertEqual((status, answer["error"]["message"]), (404, "memory is disabled (backend changes require restart)"))
        self.assertEqual(self.calls, [])

    async def test_initialize_is_answered_but_never_required(self):
        status, answer = await self.rpc("tools/list")   # a fresh client, no handshake
        self.assertEqual(status, 200, answer)
        status, answer = await self.rpc("tools/list", modern=True)
        self.assertEqual(status, 200, answer)
        self.assertEqual(answer["result"]["resultType"], "complete")
        for requested, offered in (("2025-06-18", "2025-06-18"), ("2025-11-25", "2025-11-25"), ("2024-11-05", "2025-11-25")):
            with self.subTest(requested=requested):
                response = await self.post({"jsonrpc": "2.0", "id": "init", "method": "initialize", "params": {
                    "protocolVersion": requested, "capabilities": {}, "clientInfo": {"name": "example-client", "version": "1"}}})
                answer = await response.json()
                self.assertEqual(response.status, 200, answer)
                self.assertEqual(answer["id"], "init")
                result = answer["result"]
                self.assertEqual((result["protocolVersion"], result["serverInfo"]["name"]), (offered, "skirnir-memory"))
                self.assertIn("tools", result["capabilities"])
                self.assertNotIn("Mcp-Session-Id", response.headers)   # stateless: no session is ever issued
        status, answer = await self.rpc("initialize", {"capabilities": {}})
        self.assertEqual((status, answer["error"]["code"]), (200, -32602))

    async def test_discover_ping_and_notifications(self):
        status, answer = await self.rpc("server/discover", modern=True)
        self.assertEqual(status, 200, answer)
        result = answer["result"]
        self.assertEqual(result["supportedVersions"], [MODERN, "2025-11-25", "2025-06-18"])
        self.assertEqual((result["cacheScope"], result["_meta"]["io.modelcontextprotocol/serverInfo"]["name"]),
                         ("private", "skirnir-memory"))
        status, answer = await self.rpc("ping")
        self.assertEqual((status, answer["id"], set(answer["result"]) - {"resultType", "_meta"}), (200, 1, set()))
        for message in ({"jsonrpc": "2.0", "method": "notifications/initialized"},
                        {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 1}}):
            with self.subTest(message=message["method"]):
                response = await self.post(message, headers={"Mcp-Session-Id": "example-session"})
                self.assertEqual((response.status, await response.read()), (202, b""))
                self.assertNotIn("Mcp-Session-Id", response.headers)
        response = await self.post({"jsonrpc": "2.0", "method": "notifications/initialized"},
                                   headers={"MCP-Protocol-Version": "1900-01-01"})
        self.assertEqual(response.status, 400)   # a notification the server cannot accept gets an HTTP error

    async def test_get_and_delete_get_405_without_a_stream_or_session(self):
        for method in ("get", "delete"):
            with self.subTest(method=method):
                response = await getattr(self.client, method)(memory_mcp.PATH, headers={"Authorization": "Bearer client-a"})
                self.assertEqual((response.status, response.headers.get("Allow")), (405, "POST"))
                self.assertNotEqual(response.content_type, "text/event-stream")

    async def test_a_browser_origin_is_refused_unless_configured(self):
        for origin in ("https://attacker.example", "null", "http://127.0.0.1:8080", ""):
            with self.subTest(origin=origin):
                status, answer = await self.rpc("tools/list", headers={"Origin": origin})
                self.assertEqual((status, answer["id"], answer["error"]["code"]), (403, None, -32600))
                status, _ = await self.rpc("tools/call", {"name": "memory_retain", "arguments": {"content": "Synthetic fact"}},
                                           headers={"Origin": origin})
                self.assertEqual(status, 403)
        self.mcp(mcp_origins=("https://app.example.org",))
        status, _ = await self.rpc("tools/list", headers={"Origin": "https://app.example.org"})
        self.assertEqual(status, 200)
        status, _ = await self.rpc("tools/list", headers={"Origin": "https://app.example.org.attacker.example"})
        self.assertEqual(status, 403)
        await self.service.queue.join()
        self.assertEqual(self.calls, [], "a refused origin never reaches the memory")

    async def test_identity_and_access_are_refused_as_on_rest_recall(self):
        for token, status in ((None, 401), ("wrong", 401), ("client-owned", 403)):
            with self.subTest(token=token):
                rest = await self.call_rest(token)
                response = await self.post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, token=token)
                self.assertEqual((rest.status, response.status), (status, status))
                if status == 401:
                    self.assertEqual(response.headers["WWW-Authenticate"], rest.headers["WWW-Authenticate"])
                self.assertEqual(await response.json(), await rest.json())
        state.CFG.client_auth["clients"]["client-a"]["ip"] = ["127.0.0.1"]   # an address alone never opens memory
        self.assertEqual((await self.post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, token=None)).status, 401)
        state.CFG.client_auth["mode"], state.CLIENT_AUTH_MODE = "enforce", None
        for method in ("post", "get"):
            response = await getattr(self.client, method)(memory_mcp.PATH, json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
            self.assertEqual(response.status, 401)
        self.assertEqual(self.calls, [])

    async def call_rest(self, token):
        headers = {"Authorization": "Bearer " + token} if token else {}
        return await self.client.post(memory.PREFIX + "/recall", json={"project": PROJECT, "query": "Synthetic"}, headers=headers)

    async def test_malformed_messages_get_jsonrpc_errors(self):
        cases = ((b"{not json", 400, -32700), (b'[{"jsonrpc": "2.0", "id": 1, "method": "ping"}]', 400, -32600), (b"[]", 400, -32600),
                 (b"5", 400, -32600), (b'{"id": 1, "method": "ping"}', 400, -32600), (b'{"jsonrpc": "1.0", "id": 1, "method": "ping"}', 400, -32600),
                 (b'{"jsonrpc": "2.0", "id": null, "method": "ping"}', 400, -32600), (b'{"jsonrpc": "2.0", "id": true, "method": "ping"}', 400, -32600),
                 (b'{"jsonrpc": "2.0", "id": 1.5, "method": "ping"}', 400, -32600), (b'{"jsonrpc": "2.0", "id": 1, "method": 7}', 400, -32600),
                 (b'{"jsonrpc": "2.0", "id": 1, "method": "ping", "params": []}', 400, -32600),
                 (b'{"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {"_meta": 1}}', 400, -32600),
                 (b'{"jsonrpc": "2.0", "id": 1, "method": "ping", "extra": 1}', 400, -32600),
                 (b'{"jsonrpc": "2.0", "id": 1, "result": {}}', 400, -32600), (b'"\\ud800"', 400, -32600), (b"NaN", 400, -32700))
        for raw, status, code in cases:
            with self.subTest(raw=raw):
                response = await self.post(None, raw=raw, headers={"Content-Type": "application/json"})
                answer = await response.json()
                self.assertEqual((response.status, answer["error"]["code"], answer["jsonrpc"]), (status, code, "2.0"))
        response = await self.post(None, raw=b'{"jsonrpc": "2.0", "id": 1, "method": "ping"}', headers={"Content-Type": "text/plain"})
        self.assertEqual(response.status, 415)
        response = await self.post(None, raw=b" " * (1024 * 1024 + 1), headers={"Content-Type": "application/json"})
        self.assertEqual(response.status, 413)
        status, answer = await self.rpc("resources/list", ident="seven")
        self.assertEqual((status, answer["id"], answer["error"]["code"]), (404, "seven", -32601))
        for params, message in (({"name": "memory_unknown"}, "Unknown tool"), ({"name": 5}, "Unknown tool"),
                                ({"name": "memory_recall", "arguments": []}, "arguments must be an object")):
            with self.subTest(params=params):
                status, answer = await self.rpc("tools/call", params)
                self.assertEqual((status, answer["error"]["code"]), (200, -32602))
                self.assertIn(message, answer["error"]["message"])
        status, answer = await self.rpc("tools/list", {"cursor": "page-2"})
        self.assertEqual((status, answer["error"]["code"]), (200, -32602))
        self.assertEqual(self.calls, [])

    async def test_protocol_version_and_request_headers(self):
        status, answer = await self.rpc("tools/list", headers={"MCP-Protocol-Version": "1900-01-01"})
        self.assertEqual((status, answer["error"]["code"]), (400, -32022))
        self.assertEqual(answer["error"]["data"]["supported"], [MODERN, "2025-11-25", "2025-06-18"])
        status, answer = await self.rpc("tools/list", {"_meta": {META: "1900-01-01"}}, headers={"MCP-Protocol-Version": MODERN})
        self.assertEqual((status, answer["error"]["code"]), (400, -32022))
        mismatches = (({"Mcp-Method": "tools/call"}, "tools/list", None), ({"Mcp-Method": None}, "tools/list", None),
                      ({"MCP-Protocol-Version": "2025-11-25"}, "tools/list", None),
                      ({"Mcp-Name": None}, "tools/call", {"name": "memory_recall", "arguments": {"query": "Synthetic"}}),
                      ({"Mcp-Name": "memory_retain"}, "tools/call", {"name": "memory_recall", "arguments": {"query": "Synthetic"}}),
                      ({"Mcp-Name": "=?base64?" + base64.b64encode(b"memory_retain").decode() + "?="}, "tools/call",
                       {"name": "memory_recall", "arguments": {"query": "Synthetic"}}),
                      ({"Mcp-Name": "=?base64?bWVtb3J5X3JlY2FsbA?="}, "tools/call",   # unpadded: not decoded, so no match
                       {"name": "memory_recall", "arguments": {"query": "Synthetic"}}))
        for changed, method, params in mismatches:
            with self.subTest(changed=changed):
                message = {"jsonrpc": "2.0", "id": 1, "method": method, "params": {**(params or {}), "_meta": {META: MODERN}}}
                sent = {"MCP-Protocol-Version": MODERN, "Mcp-Method": method, **({"Mcp-Name": params["name"]} if params else {})}
                for name, value in changed.items():   # None: the header is left out
                    if value is None:
                        sent.pop(name)
                    else:
                        sent[name] = value
                response = await self.post(message, headers=sent)
                answer = await response.json()
                self.assertEqual((response.status, answer["error"]["code"]), (400, -32020), answer)
        # The header without _meta, and a legacy request with a header that disagrees with the body
        status, answer = await self.rpc("tools/list", headers={"MCP-Protocol-Version": MODERN, "Mcp-Method": "tools/list"})
        self.assertEqual((status, answer["error"]["code"]), (400, -32020))
        status, answer = await self.rpc("tools/list", headers={"MCP-Protocol-Version": "2025-06-18", "Mcp-Method": "ping"})
        self.assertEqual((status, answer["error"]["code"]), (400, -32020))
        # Accepted: a base64-encoded Mcp-Name that decodes to the tool name, and a legacy header without the others
        encoded = "=?base64?" + base64.b64encode(b"memory_recall").decode() + "?="
        status, answer = await self.rpc("tools/call", {"name": "memory_recall", "arguments": {"query": "Synthetic"}}, modern=True,
                                        headers={"Mcp-Name": encoded})
        self.assertEqual(status, 200, answer)
        self.assertFalse(answer["result"]["isError"], answer)
        status, answer = await self.rpc("tools/list", headers={"MCP-Protocol-Version": "2025-06-18"})
        self.assertEqual(status, 200, answer)


class McpToolTests(McpHarness):
    async def test_tools_list_follows_the_grants(self):
        tools = await self.listed()
        self.assertEqual(list(tools), ["memory_recall", "memory_retain"])   # a private project read and written, no shared scope
        for tool in tools.values():
            self.assertFalse(tool["inputSchema"]["additionalProperties"])
            self.assertEqual(tool["inputSchema"]["properties"]["project"]["enum"], [PROJECT])
        self.assertEqual(tools["memory_recall"]["inputSchema"]["required"], ["query"])   # one project: implied
        self.assertTrue(tools["memory_recall"]["annotations"]["readOnlyHint"])
        shared_fixture.SharedGatewayTests.shared(self)
        tools = await self.listed()
        self.assertEqual(list(tools), ["memory_recall", "memory_retain", "memory_share"])
        self.assertEqual(tools["memory_recall"]["inputSchema"]["properties"]["project"]["enum"], sorted([PROJECT, SHARED]))
        self.assertEqual(tools["memory_recall"]["inputSchema"]["required"], ["query", "project"])
        self.assertEqual(tools["memory_retain"]["inputSchema"]["properties"]["project"]["enum"], [PROJECT])
        self.assertEqual(tools["memory_share"]["inputSchema"]["properties"]["project"]["enum"], [SHARED])
        self.assertIn("no names of people", tools["memory_share"]["description"])
        self.assertIn("others recall it once stored", tools["memory_share"]["description"])
        # A reader of the shared scope that is not one of its writers gets no share tool
        state.CFG.memory_scopes[TEAM]["writers"] = ("client-b",)
        self.assertEqual(list(await self.listed()), ["memory_recall", "memory_retain"])
        self.assertEqual(list(await self.listed("client-b")), ["memory_recall", "memory_retain", "memory_share"])
        # Read only, then retention off: recall alone
        state.CFG.client_auth["clients"]["client-a"]["memory"] = policy(write=False)
        self.assertEqual(list(await self.listed()), ["memory_recall"])
        self.mcp(retention_enabled=False)
        self.assertEqual(list(await self.listed("client-b")), ["memory_recall"])
        self.assertEqual(await self.listed(), await self.listed())   # the same order every time

    async def test_recall_returns_bounded_untrusted_facts_with_their_state(self):
        for modern in (False, True):
            with self.subTest(modern=modern):
                result = await self.call("memory_recall", {"query": "Synthetic question"}, modern=modern)
                self.assertFalse(result["isError"], result)
                state_line, facts = (part["text"] for part in result["content"])
                self.assertIn("memory_state available, 1 facts", state_line)
                self.assertTrue(facts.startswith(memory.NOTICE), facts)
                self.assertIn("source-1", facts)
        bank, sent, _ = self.calls[-1]
        self.assertEqual(sent["query"], "Synthetic question")
        self.assertTrue(bank.startswith("skirnir-") and "client" not in bank)
        # The same byte budget as REST recall: the rendered block stays within recall_max_bytes
        self.results = [{"id": f"source-{i}", "text": "Synthetic long fact " + "x" * 900} for i in range(10)]
        result = await self.call("memory_recall", {"query": "Synthetic question"})
        rest = await (await self.client.post(memory.PREFIX + "/recall", json={"project": PROJECT, "query": "Synthetic question"},
                                             headers={"Authorization": "Bearer client-a"})).json()
        state_line, facts = (part["text"] for part in result["content"])
        self.assertLessEqual(len(facts.encode()), self.service.cfg.recall_max_bytes)
        self.assertEqual(facts, memory.packed(rest["items"]))
        self.assertIn(f"trimmed {rest['trimmed']}, duplicates 0, limited_by bytes", state_line)
        # Hindsight's dates and an observation's proof_count reach the tool's answer too (ADR-0202)
        self.results = [realistic_fact("obs-1", "Synthetic observation.", "observation", source_fact_ids=["a", "b"], proof_count=2)]
        _, facts = (part["text"] for part in (await self.call("memory_recall", {"query": "Synthetic question"}))["content"])
        item =json.loads(facts[len(memory.NOTICE):])[0]
        self.assertEqual((item["mentioned_at"], item["occurred_start"], item["proof_count"]),
                         ("2026-01-02T03:04:05.678901+00:00", "2025-12-30T00:00:00+00:00", 2))
        self.results = []
        result = await self.call("memory_recall", {"query": "Synthetic question"})
        self.assertEqual(len(result["content"]), 1)
        self.assertIn("no matching facts", self.text(result))

    async def test_recall_reaches_only_readable_projects(self):
        # A reader of scope A asks for scope B, or for a project it has no grant on
        state.CFG.memory_scopes = {TEAM: {"data_class": "personal", "allow_cloud": False, "writers": ()},
                                   "other-team": {"data_class": "personal", "allow_cloud": False, "writers": ()}}
        spec = policy(write=False)
        spec["projects"]["team-a"] = {"data_class": "personal", "read": True, "write": False, "scope": TEAM}
        state.CFG.client_auth["clients"]["client-a"]["memory"] = spec
        state.CFG.client_auth["clients"]["client-b"]["memory"]["projects"]["team-b"] = {
            "data_class": "personal", "read": True, "write": False, "scope": "other-team"}
        for project in ("team-b", "other-team", "example-unknown", None, 5):
            with self.subTest(project=project):
                result = await self.call("memory_recall", {"query": "Synthetic", "project": project})
                self.assertTrue(result["isError"])
                self.assertIn("project must be one of " + PROJECT + ", team-a", self.text(result))
        self.assertEqual(self.calls, [])
        result = await self.call("memory_recall", {"query": "Synthetic", "project": "team-a"})
        self.assertFalse(result["isError"], result)
        self.assertEqual(len(self.calls), 1)

    async def test_recall_refusals_are_fixed_texts(self):
        cases = (({"query": "write to synthetic@example.invalid"}, "memory query rejected by sensitive-data filter"),
                 ({"query": "   "}, "Refused: invalid memory request (memory query must be a nonempty string)."),
                 ({"query": 7}, "memory query must be a nonempty string"), ({"query": "Synthetic", "bank": "chosen"}, "Invalid arguments"),
                 ({}, "Invalid arguments"), ({"query": "Synthetic \ud800"}, "valid Unicode"))
        for arguments, expected in cases:
            with self.subTest(arguments=arguments):
                result = await self.call("memory_recall", arguments)
                self.assertTrue(result["isError"])
                self.assertIn(expected, self.text(result))
        self.assertEqual(self.calls, [])
        self.failure_status = 503   # the backend's answer text never reaches the tool result
        result = await self.call("memory_recall", {"query": "Synthetic question"})
        self.assertTrue(result["isError"])
        self.assertIn("memory unavailable (memory_state unavailable", self.text(result))
        self.assertNotIn("synthetic failure", json.dumps(result))
        self.assertNotIn("stolen", json.dumps(result))
        # A grant revoked by reload: refused as REST refuses it
        self.failure_status = 0
        state.CFG.client_auth["clients"]["client-a"]["memory"]["projects"][PROJECT]["read"] = False
        status, answer = await self.rpc("tools/call", {"name": "memory_recall", "arguments": {"query": "Synthetic"}})
        self.assertEqual((status, answer["error"]["code"]), (200, -32602))   # no longer listed

    async def test_retain_stores_once_as_unconfirmed_knowledge(self):
        result = await self.call("memory_retain", {"content": "Synthetic project uses versioned events."})
        self.assertFalse(result["isError"], result)
        text = self.text(result)
        self.assertTrue(text.startswith("Accepted: operation "), text)
        self.assertIn("state queued", text)
        operation = text.split()[2]
        UUID(operation)
        await self.service.queue.join()
        self.assertEqual(list(self.operations), [operation])
        item = self.operations[operation]["items"][0]
        self.assertEqual(item["content"], "Synthetic project uses versioned events.")
        metadata = item["metadata"]
        self.assertEqual((metadata["kind"], metadata["confirmed"], metadata["origin_client"]), ("assistant_derivation", "false", "client-a"))
        self.assertEqual(json.loads(metadata["source_refs"]), ["mcp:memory_retain"])
        again = await self.call("memory_retain", {"content": "Synthetic project uses versioned events.", "project": PROJECT})
        self.assertEqual(self.text(again).split()[2], operation)   # the same content is the same operation

    async def test_retain_refusals_never_echo_the_content(self):
        secret = "synthetic@example.invalid"
        cases = (({"content": "Mail " + secret}, "Refused: memory access or content policy denied."),
                 ({"content": "x" * (self.service.cfg.max_content_bytes + 1)}, "(retention content is empty or too large)"),
                 ({"content": " "}, "(retention content is empty or too large)"), ({"content": 5}, "valid Unicode"),
                 ({"content": "Synthetic \udfff"}, "valid Unicode"), ({"content": "Synthetic", "project": "example-unknown"}, "project must be one of"),
                 ({"content": "Synthetic", "confirmed": True}, "Invalid arguments"))
        for arguments, expected in cases:
            with self.subTest(arguments=str(arguments)[:60]):
                result = await self.call("memory_retain", arguments)
                self.assertTrue(result["isError"])
                self.assertIn(expected, self.text(result))
                self.assertNotIn(secret, json.dumps(result))
        await self.service.queue.join()
        self.assertEqual(self.calls, [])
        # No write grant: the tool is not offered, a call is an unknown tool
        state.CFG.client_auth["clients"]["client-a"]["memory"]["projects"][PROJECT]["write"] = False
        status, answer = await self.rpc("tools/call", {"name": "memory_retain", "arguments": {"content": "Synthetic"}})
        self.assertEqual((status, answer["error"]["code"]), (200, -32602))

    async def test_share_writes_the_shared_scope_and_only_its_writers_may(self):
        shared_fixture.SharedGatewayTests.shared(self)
        result = await self.call("memory_share", {"content": "Synthetic lesson: pin versions before an upgrade."})
        self.assertFalse(result["isError"], result)
        self.assertIn("clients that read this scope recall it", self.text(result))
        await self.service.queue.join()
        shared_bank = self.calls[-1][0]
        self.assertEqual(json.loads(self.calls[-1][1]["items"][0]["metadata"]["source_refs"]), ["mcp:memory_share"])
        # client-b reads the lesson from the same shared bank
        result = await self.call("memory_recall", {"query": "Synthetic lesson", "project": SHARED}, token="client-b")
        self.assertFalse(result["isError"], result)
        self.assertEqual(self.calls[-1][0], shared_bank)
        # The tools never cross: retain does not write a shared scope, share does not write a private project
        for name, project in (("memory_retain", SHARED), ("memory_share", PROJECT)):
            with self.subTest(name=name):
                result = await self.call(name, {"content": "Synthetic", "project": project})
                self.assertTrue(result["isError"])
                self.assertIn("project must be one of", self.text(result))
        # A non-writer cannot share: not offered, refused as an unknown tool, nothing reaches the memory
        calls = len(self.calls)
        state.CFG.memory_scopes[TEAM]["writers"] = ("client-b",)
        status, answer = await self.rpc("tools/call", {"name": "memory_share", "arguments": {"content": "Synthetic", "project": SHARED}})
        self.assertEqual((status, answer["error"]["code"]), (200, -32602))
        await self.service.queue.join()
        self.assertEqual(len(self.calls), calls)


class McpReviewTests(McpHarness):
    """A write into a reviewed shared scope waits for its reviewer; no tool reviews (ADR-0145, ADR-0188)."""
    engine_class = SqliteEngine

    async def asyncSetUp(self):
        prepare(self)
        await super().asyncSetUp()
        shared_fixture.SharedGatewayTests.shared(self)
        self.service.worker.cancel()
        await asyncio.gather(self.service.worker, return_exceptions=True)
        self.service.worker = None
        self.real = await self.engine.open(SessionConfig(enabled=True))
        self.service.outbox = self.real
        self.mcp(outbox_enabled=True)
        state.CFG.memory_scopes[TEAM].update(review=True, reviewers=("client-owned",), review_expire_days=14, review_max_held=100)
        reviewer = policy(owner="client", write=False)
        reviewer.update(strategy="manual")
        reviewer["projects"][SHARED] = {"scope": TEAM, "data_class": "personal", "read": True, "write": False}
        state.CFG.client_auth["clients"]["client-owned"]["memory"] = reviewer

    async def asyncTearDown(self):
        await super().asyncTearDown()
        await self.real.close()

    async def test_a_shared_lesson_waits_for_the_reviewer(self):
        tools = await self.listed()
        self.assertIn("a reviewer approves each lesson", tools["memory_share"]["description"])
        result = await self.call("memory_share", {"content": "Synthetic lesson: check the schema before a reload."})
        self.assertFalse(result["isError"], result)
        text = self.text(result)
        self.assertTrue(text.startswith("Pending review: operation "), text)
        operation = text.split()[3]
        row = await self.real.outbox_get("client-a", UUID(operation))
        self.assertEqual(row["state"], "awaiting_review")
        self.assertFalse(await memory_outbox.step(self.service))   # the worker never delivers a held write
        self.assertEqual(self.operations, {})
        # A reviewer's tools offer no review: approving stays outside the model loop
        self.assertFalse([name for name in await self.listed("client-owned") if "review" in name])
        response = await self.client.post(memory.PREFIX + f"/operations/{operation}/approve", json={},
                                          headers={"Authorization": "Bearer client-owned"})
        self.assertEqual((response.status, (await response.json())["state"]), (200, "pending"))
        self.assertTrue(await memory_outbox.step(self.service))
        self.assertEqual(len(self.operations), 1)
        # A private retain of the same writer is not held
        result = await self.call("memory_retain", {"content": "Synthetic private fact."})
        self.assertIn("state pending", self.text(result))

    async def test_a_rejected_lesson_is_not_stored_again(self):
        content = "Synthetic lesson that a reviewer rejects."
        operation = self.text(await self.call("memory_share", {"content": content})).split()[3]
        response = await self.client.post(memory.PREFIX + f"/operations/{operation}/reject", json={},
                                          headers={"Authorization": "Bearer client-owned"})
        self.assertEqual(response.status, 200)
        result = await self.call("memory_share", {"content": content})
        self.assertTrue(result["isError"])
        self.assertIn(f"operation {operation} with this content already ended as rejected", self.text(result))
        self.assertNotIn(content, json.dumps(result))
        self.assertEqual(self.operations, {})


class McpRouteTests(McpHarness):
    async def test_the_route_is_registered_before_the_v1_catch_all(self):
        state.CFG.openai_enabled = True   # the OpenAI catch-all /v1/{rest} must not take the MCP path
        from skirnir_router import app
        api, _ = app.build_apps()
        resources = [r.resource.canonical for r in api.router.routes() if r.resource is not None]
        self.assertLess(resources.index(memory_mcp.PATH), resources.index("/v1/{rest}"))
        for method in ("get", "put", "patch"):   # every method stays with the MCP handler
            with self.subTest(method=method):
                response = await self.client.request(method.upper(), memory_mcp.PATH, headers={"Authorization": "Bearer client-a"})
                self.assertEqual(response.status, 405)


if __name__ == "__main__":
    unittest.main()
