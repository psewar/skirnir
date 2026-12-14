#!/usr/bin/env python3
"""ADR-0198, ADR-0199 (TM-10): reviewed shared skills of a skills scope.

Validation of a proposed SKILL.md (accepted subset, each refusal), the configuration (off by default, refusals at parse
and load time), the SQLite migration, and the whole path through the router's HTTP API, the MCP endpoint and
tools/memory_review.py with a real session store: SQLite always (a file in a temporary folder), PostgreSQL when
SKIRNIR_TEST_SESSION_DSN points to a disposable database. The memory backend is the synthetic loopback Hindsight of
selftest_memory; a skill never reaches it (`self.calls` stays empty). No network, synthetic values only.
    python test/selftest_memory_skills.py
"""
import asyncio
import copy
import hashlib
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID, uuid4

from selftest_memory import BASE, MemoryHarness, PROJECT, policy
from store_engines import POSTGRES_ONLY, PostgresEngine, SqliteEngine, prepare
from skirnir_router import config, context_ops, memory, memory_mcp, memory_skills, session_api, skills, sqlite_migrations, state
from skirnir_router.context_config import ContextConfig
from skirnir_router.memory_config import HindsightConfig
from skirnir_router.outcome import failed
from skirnir_router.session_config import SessionConfig
from skirnir_router.shared_config import parse_scopes

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))
import memory_review as review_tool  # noqa: E402

TEAM, OTHER = "example-skills", "other-skills"
SKILLS, OTHER_PROJECT = "skills-project", "other-skills-project"
MODERN, META = memory_mcp.MODERN, memory_mcp.META_VERSION
BODY = "# Run the checks\n\n1. Run the linter.\n2. Run the self-tests.\n"


def skill(name="run-checks", description="Run the project's checks before opening a pull request.", extra="", body=BODY):
    return f"---\nname: {name}\ndescription: {description}\n{extra}---\n{body}"


def scope(**extra):
    base = {"data_class": "personal", "allow_cloud": False, "writers": ("client-a", "client-b"), "review": True,
            "reviewers": ("client-owned",), "review_expire_days": 14, "review_max_held": 100, "kind": "skills",
            "skill_max_bytes": 16384, "skills_max": 100}
    return {**base, **extra}


class ValidationTests(unittest.TestCase):
    def test_a_minimal_and_a_full_skill_are_accepted_exactly_as_sent(self):
        text = skill()
        parsed = skills.parse(text, 16384)
        self.assertFalse(failed(parsed), getattr(parsed, "message", parsed))
        self.assertEqual((parsed.name, parsed.description, parsed.content), ("run-checks", "Run the project's checks before "
                                                                              "opening a pull request.", text))
        self.assertEqual((parsed.digest, parsed.size), (hashlib.sha256(text.encode()).hexdigest(), len(text.encode())))
        full = ("---\n# a comment is visible text\nname: release-notes-2\ndescription: >-\n  Write release notes from the\n"
                "  changelog row.\nlicense: Apache-2.0\ncompatibility: Needs git and Python 3.11.\nmetadata:\n"
                "  author: example-team\n  version: \"1.0\"\n---\n## Steps\n\n\tIndented with a tab: ok.\nUmlaut: Übersicht.\n")
        parsed = skills.parse(full, 16384)
        self.assertFalse(failed(parsed), getattr(parsed, "message", parsed))
        self.assertEqual(parsed.description, "Write release notes from the changelog row.")
        # A value other parsers could read as a boolean or number is accepted once quoted; visible escapes too.
        parsed = skills.parse(skill(name='"y"', description='"Say \\"yes\\" in quotes:\\tthen go."'), 16384)
        self.assertFalse(failed(parsed), getattr(parsed, "message", parsed))
        self.assertEqual((parsed.name, parsed.description), ("y", 'Say "yes" in quotes:\tthen go.'))

    def test_every_rule_refuses_with_its_reason(self):
        cases = {
            "not a skill": ("", "nonempty"),
            "no front matter": ("# Title\n\nbody\n", "start with a front matter"),
            "unterminated": ("---\nname: x\ndescription: y\nbody\n", "must end with a line ---"),
            "CRLF": (skill().replace("\n", "\r\n"), "LF"),
            "CR in the body": (skill(body="one\rtwo\n"), "LF"),
            "bidirectional override": (skill(body="Run " + chr(0x202E) + "sihT\n"), "U+202E"),
            "zero-width space": (skill(description="Run" + chr(0x200B) + " checks"), "U+200B"),
            "tag character": (skill(body="Hidden " + chr(0xE0041) + "\n"), "U+E0041"),
            "BOM": (chr(0xFEFF) + skill(), "U+FEFF"),
            "control character": (skill(body="bell " + chr(7) + "\n"), "U+0007"),
            "private use": (skill(body="glyph " + chr(0xE000) + "\n"), "U+E000"),
            "line separator": (skill(body="one" + chr(0x2028) + "two\n"), "U+2028"),
            "lone surrogate": (skill(body="half " + chr(0xD800) + "\n"), "valid Unicode"),
            "empty body": (skill(body="\n  \n"), "body is empty"),
            "missing name": ("---\ndescription: Do it.\n---\nbody\n", "needs name"),
            "missing description": ("---\nname: x\n---\nbody\n", "needs description"),
            "uppercase name": (skill(name="Run-Checks"), "lowercase"),
            "leading hyphen": (skill(name="-run"), "lowercase"),
            "double hyphen": (skill(name="run--checks"), "lowercase"),
            "long name": (skill(name="a" * 65), "1 to 64"),
            "blank description": (skill(description="' '"), "blank"),
            "long description": (skill(description="d" * 1025), "1 to 1024"),
            "boolean description": (skill(description="yes"), "must be a string"),
            "number description": (skill(description="12"), "must be a string"),
            "date description": (skill(description="2026-01-02"), "must be a string"),
            "list description": (skill(description="\n  - one"), "plain block YAML"),
            "flow mapping": (skill(description="{a: b}"), "plain block YAML"),
            "duplicate key": ("---\nname: x\nname: y\ndescription: z\n---\nbody\n", "repeats the key"),
            "anchor and alias": ("---\nname: &n x\ndescription: *n\n---\nbody\n", "plain block YAML"),
            "tag": (skill(description="!!str y"), "plain block YAML"),
            "further document": ("---\nname: x\ndescription: y\n...\n---\nbody\n", "plain block YAML"),
            "invalid YAML": ("---\nname: x\ndescription: 'open\n---\nbody\n", "not valid YAML"),
            "allowed-tools": (skill(extra="allowed-tools: Bash(git:*) Read\n"), "allowed-tools is refused"),
            "unknown key": (skill(extra="model: example-model\n"), "is not accepted"),
            "nested metadata": (skill(extra="metadata:\n  a:\n    b: c\n"), "nests deeper"),
            "metadata value no string": (skill(extra="metadata:\n  a: 1\n"), "metadata values must be strings"),
            "too much metadata": (skill(extra="metadata:\n" + "".join(f"  k{i}: v\n" for i in range(33))), "more than 32"),
            "long compatibility": (skill(extra="compatibility: " + "c" * 501 + "\n"), "1 to 500"),
            "front matter too large": (skill(extra="license: " + "l" * 400 + "\n" + "".join(f"# {'c' * 70}\n" for _ in range(60))),
                                       "front matter exceeds"),
            # The raw text passes the character rule, but a double-quoted scalar decodes its escapes (security review).
            "escaped bidirectional override": (skill(description='"safe \\u202Eevil"'), "after YAML escapes (U+202E)"),
            "escaped terminal escape": (skill(description='"x\\x1b[2Jy"'), "after YAML escapes (U+001B)"),
            "escaped tag character": (skill(description='"a\\U000E0041b"'), "after YAML escapes (U+E0041)"),
            "escaped line separator": (skill(description='"one\\Ltwo"'), "after YAML escapes (U+2028)"),
            "escaped CR": (skill(description='"one\\rtwo"'), "after YAML escapes (U+000D)"),
            "escaped NUL in metadata": (skill(extra='metadata:\n  k: "v\\x00"\n'), "metadata value contains"),
            "escaped zero-width space in a key": (skill(extra='metadata:\n  "k\\u200b": v\n'), "metadata key contains"),
            # Default-ignorable code points outside the refused categories.
            "variation selector": (skill(body="ok " + chr(0xFE0F) + "\n"), "U+FE0F"),
            "variation selector supplement": (skill(body="ok " + chr(0xE0100) + "\n"), "U+E0100"),
            "combining grapheme joiner": (skill(description="x" + chr(0x34F) + "y"), "U+034F"),
            "Hangul filler": (skill(description="x" + chr(0x3164) + "y"), "U+3164"),
            "blank Braille pattern": (skill(body="gap " + chr(0x2800) + "\n"), "U+2800"),
            # Plain values PyYAML reads as text but other YAML parsers as a boolean or number.
            "name y": (skill(name="y"), "write it in quotes"),
            "name 1e3": (skill(name="1e3"), "write it in quotes"),
            "name 0o17": (skill(name="0o17"), "write it in quotes"),
            "license n": (skill(extra="license: n\n"), "write it in quotes"),
            "metadata value 1e3": (skill(extra="metadata:\n  build: 1e3\n"), "write it in quotes"),
            "metadata key y": (skill(extra="metadata:\n  y: v\n"), "write it in quotes"),
        }
        for label, (text, reason) in cases.items():
            with self.subTest(case=label):
                result = skills.parse(text, 65536)
                self.assertTrue(failed(result), label)
                self.assertEqual(result.status, 400)
                self.assertIn(reason, result.message)

    def test_size_is_bounded_in_bytes(self):
        text = skill(body="ü" * 600 + "\n")   # 600 characters, 1200 bytes of body
        self.assertFalse(failed(skills.parse(text, 2048)))
        refused = skills.parse(text, 1024)
        self.assertEqual((refused.status, "skill_max_bytes" in refused.message), (413, True))


class ConfigTests(unittest.TestCase):
    def test_kind_skills_is_explicit_reviewed_and_bounded(self):
        base = {"data_class": "personal", "writers": ["example-writer"]}
        parsed = parse_scopes({TEAM: base}, ["personal"])[TEAM]
        self.assertEqual(parsed["kind"], "facts")   # off by default: existing scopes unchanged
        self.assertNotIn("skills_max", parsed)
        parsed = parse_scopes({TEAM: {**base, "kind": "skills", "review": True, "reviewers": ["example-reviewer"]}}, ["personal"])[TEAM]
        self.assertEqual((parsed["kind"], parsed["skill_max_bytes"], parsed["skills_max"]), ("skills", 16384, 100))
        refused = ({"kind": "skill"}, {"kind": "skills"}, {"kind": "skills", "review": False},
                   {"kind": "skills", "review": True, "reviewers": ["r"], "allow_cloud": True},
                   {"skill_max_bytes": 2048}, {"review": True, "reviewers": ["r"], "skills_max": 5},
                   {"kind": "skills", "review": True, "reviewers": ["r"], "skill_max_bytes": 1023},
                   {"kind": "skills", "review": True, "reviewers": ["r"], "skill_max_bytes": 65537},
                   {"kind": "skills", "review": True, "reviewers": ["r"], "skills_max": 0},
                   {"kind": "skills", "review": True, "reviewers": ["r"], "skills_max": 1001},
                   {"kind": "skills", "review": True, "reviewers": ["r"], "skills_max": True})
        for extra in refused:
            with self.subTest(extra=extra):
                self.assertTrue(failed(parse_scopes({TEAM: {**base, **extra}}, ["personal"])))

    def test_loading_needs_memory_and_the_store_and_refuses_fact_options_on_skills_projects(self):
        raw = copy.deepcopy(config.load_yaml(BASE))
        writer, reviewer = policy(), policy(write=False)
        writer["projects"][SKILLS] = {"scope": TEAM, "data_class": "personal", "read": True, "write": True}
        reviewer["projects"][SKILLS] = {"scope": TEAM, "data_class": "personal", "read": True}
        raw["router"]["client_auth"] = {"clients": {"example-writer": {"memory": writer}, "example-reviewer": {"memory": reviewer}}}
        raw["router"]["memory_scopes"] = {TEAM: {"data_class": "personal", "kind": "skills", "writers": ["example-writer"],
                                                 "review": True, "reviewers": ["example-reviewer"]}}

        def load(memory_on=True, store_on=True, change=None):
            data = copy.deepcopy(raw)
            data["router"]["hindsight"] = {"enabled": memory_on}   # no outbox: a skills scope does not need it
            data["router"]["session_store"] = {"enabled": store_on, "dsn_env": "SKIRNIR_SESSION_DSN"}
            if change:
                change(data["router"]["client_auth"]["clients"])
            self.assertEqual(config.validate_schema(data), [])
            return config.Config.__new__(config.Config).parse(data)

        self.assertFalse(failed(result := load()), getattr(result, "message", result))
        for memory_on, store_on in ((False, True), (True, False)):
            with self.subTest(memory=memory_on, store=store_on):
                result = load(memory_on, store_on)
                self.assertTrue(failed(result))
                self.assertIn("kind skills needs", result.message)

        def grant(**options):
            return lambda clients: clients["example-writer"]["memory"]["projects"][SKILLS].update(options)

        def recall_with_skills(clients):
            clients["example-writer"]["memory"]["projects"][PROJECT]["recall_with"] = [SKILLS]

        def default_skills(clients):
            clients["example-writer"]["memory"]["default_project"] = SKILLS

        for label, change, reason in (("delete", grant(delete=True), "refused there"),
                                      ("recall_into_tools", grant(recall_into_tools=True), "refused there"),
                                      ("allow_cloud", grant(allow_cloud=True), "refused there"),
                                      ("recall_with from it", grant(recall_with=[PROJECT]), "refused there"),
                                      ("recall_with to it", recall_with_skills, "cannot name a project bound to a skills scope"),
                                      ("default_project", default_skills, "default_project cannot be")):
            with self.subTest(label=label):
                result = load(change=change)
                self.assertTrue(failed(result), label)
                self.assertIn(reason, result.message)


class SqliteMigrationTests(unittest.TestCase):
    def test_migration_3_keeps_rows_and_adds_the_skills_table(self):
        folder = tempfile.mkdtemp(prefix="skirnir-skills-migration-")
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        db = sqlite3.connect(os.path.join(folder, "sessions.db"), isolation_level=None)
        self.addCleanup(db.close)
        db.execute("BEGIN IMMEDIATE")
        with patch.object(sqlite_migrations, "MIGRATIONS", sqlite_migrations.MIGRATIONS[:2]):
            self.assertIsNone(sqlite_migrations.migrate(db))
        db.execute("""INSERT INTO memory_outbox(operation_id,owner,project,scope,fingerprint,payload,state,available_at,created_at,updated_at)
                      VALUES('a','example-owner','p','{}','f','{"content":"Synthetic"}','awaiting_review',1,1,1)""")
        db.execute("COMMIT")
        db.execute("BEGIN IMMEDIATE")
        self.assertIsNone(sqlite_migrations.migrate(db))
        db.execute("COMMIT")
        self.assertEqual(db.execute("SELECT owner,state FROM memory_outbox").fetchall(), [("example-owner", "awaiting_review")])
        self.assertEqual(db.execute("SELECT MAX(version) FROM schema_version").fetchone()[0], 3)
        insert = """INSERT INTO memory_skills(id,scope_key,shared_scope,name,version,state,description,body,digest,size,proposer,project,
                    created_at,updated_at) VALUES(?,'k','s','n',1,?,?,?,'d',1,'example-owner','p',1,1)"""
        db.execute(insert, ("one", "proposed", "Synthetic", "text"))
        for row in (("two", "approved", "Synthetic", None), ("three", "rejected", None, "text"), ("four", "unknown", None, None)):
            with self.subTest(row=row), self.assertRaises(sqlite3.IntegrityError):   # text exists exactly while it is served or open
                db.execute(insert, row)


class SkillsHttpContract:
    """client-a and client-b write the skills scope, client-owned reviews it, client-reader only reads it."""

    async def asyncSetUp(self):
        prepare(self)
        await super().asyncSetUp()
        self.real = await self.engine.open(SessionConfig(enabled=True))
        self.client.server.app[session_api.STORE_KEY] = self.real
        self.service.cfg = state.CFG.hindsight = replace(self.service.cfg, mcp_enabled=True)
        state.CFG.memory_scopes = {TEAM: scope()}
        clients = state.CFG.client_auth["clients"]
        for name in ("client-a", "client-b"):
            clients[name]["memory"]["projects"][SKILLS] = {"scope": TEAM, "data_class": "personal", "read": True, "write": True}
        reviewer = policy(owner="client", write=False)
        reviewer.update(strategy="manual")
        reviewer["projects"][SKILLS] = {"scope": TEAM, "data_class": "personal", "read": True, "write": False}
        clients["client-owned"]["memory"] = reviewer
        reader = policy(write=False)
        reader["projects"][SKILLS] = {"scope": TEAM, "data_class": "personal", "read": True, "write": False}
        clients["client-reader"] = {"token_sha256": hashlib.sha256(b"client-reader").hexdigest(), "memory": reader, "models": True}

    async def asyncTearDown(self):
        async with self.real.connection() as conn:
            await conn.execute("DELETE FROM skirnir_sessions.memory_skills WHERE shared_scope=ANY($1::text[])", [TEAM, OTHER])
        await super().asyncTearDown()
        await self.real.close()

    async def post(self, path, payload=None, token="client-a"):
        response = await self.client.post(memory_skills.PREFIX + path, json=payload, headers={"Authorization": "Bearer " + token})
        return response.status, await response.json()

    async def propose(self, text=None, token="client-a", project=SKILLS):
        return await self.post("/propose", {"project": project, "content": skill() if text is None else text}, token)

    async def listed(self, token="client-reader", project=SKILLS):
        return await self.post("/list", {"project": project}, token)

    async def get(self, name="run-checks", token="client-reader", project=SKILLS):
        return await self.post("/get", {"project": project, "name": name}, token)

    async def review(self, token="client-owned", project=SKILLS):
        return await self.post("/review", {"project": project}, token)

    async def decide(self, skill_id, decision, token="client-owned"):
        return await self.post(f"/{skill_id}/{decision}", {}, token)

    async def status_of(self, skill_id, token="client-a"):
        response = await self.client.get(memory_skills.PREFIX + "/" + skill_id, headers={"Authorization": "Bearer " + token})
        return response.status, await response.json()

    async def row(self, skill_id):
        async with self.real.connection() as conn:
            return await conn.fetchrow("SELECT * FROM skirnir_sessions.memory_skills WHERE id=$1", UUID(skill_id))

    async def published(self, text=None, token="client-a"):
        status, value = await self.propose(text, token)
        self.assertEqual(status, 202, value)
        status, decided = await self.decide(value["id"], "approve")
        self.assertEqual((status, decided["state"]), (200, "approved"), decided)
        return value["id"]

    async def rpc(self, method, params=None, token="client-reader"):
        params = dict(params or {})
        params["_meta"] = {META: MODERN}
        headers = {"Authorization": "Bearer " + token, "MCP-Protocol-Version": MODERN, "Mcp-Method": method}
        if method == "tools/call":
            headers["Mcp-Name"] = params["name"]
        response = await self.client.post(memory_mcp.PATH, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                                          headers=headers)
        return response.status, await response.json()

    async def tool(self, name, arguments, token="client-reader"):
        status, answer = await self.rpc("tools/call", {"name": name, "arguments": arguments}, token)
        self.assertEqual(status, 200, answer)
        return answer["result"]["isError"], [part["text"] for part in answer["result"]["content"]]

    async def tools(self, token):
        status, answer = await self.rpc("tools/list", token=token)
        self.assertEqual(status, 200, answer)
        return {tool["name"]: tool for tool in answer["result"]["tools"]}

    async def test_an_unreviewed_skill_is_served_nowhere_until_approved(self):
        text = skill()
        status, value = await self.propose(text)
        self.assertEqual((status, value["state"], value["version"], value["name"]), (202, "proposed", 1, "run-checks"))
        self.assertEqual(await self.listed(), (200, {"project": SKILLS, "skills": [], "withheld": [], "total": 0, "limit": 50,
                                                      "offset": 0, "notice": memory_skills.NOTICE}))
        self.assertEqual((await self.get())[0], 404)
        self.assertEqual((await self.get(token="client-a"))[0], 404)   # also not to its own proposer
        error, texts = await self.tool("skill_list", {})
        self.assertEqual((error, texts), (False, [f"project {SKILLS}: 0 of 0 approved skills"]))
        error, texts = await self.tool("skill_get", {"name": "run-checks"})
        self.assertTrue(error)
        self.assertEqual(texts, ["Refused: skill not found."])
        self.assertEqual((await self.status_of(value["id"]))[1]["state"], "proposed")   # its proposer sees the state as a fact
        self.assertEqual((await self.status_of(value["id"], "client-b"))[0], 404)       # another writer does not see it
        status, page = await self.review()
        self.assertEqual(status, 200)
        [item] = page["items"]
        self.assertEqual((item["id"], item["proposed_by"], item["content"], item["replaces"], item["proposer_project"]),
                         (value["id"], "client-a", text, None, SKILLS))
        status, decided = await self.decide(value["id"], "approve")
        self.assertEqual((status, decided), (200, {"id": value["id"], "state": "approved"}))
        status, listing = await self.listed()
        self.assertEqual((status, listing["total"]), (200, 1))
        [entry] = listing["skills"]
        digest = "sha256:" + hashlib.sha256(text.encode()).hexdigest()
        self.assertEqual((entry["name"], entry["version"], entry["digest"], entry["proposed_by"], entry["approved_by"]),
                         ("run-checks", 1, digest, "client-a", "client-owned"))
        self.assertNotIn("content", entry)
        status, fetched = await self.get()
        self.assertEqual((status, fetched["skill"]["content"], fetched["skill"]["digest"]), (200, text, digest))
        self.assertTrue(fetched["skill"]["approved_at"] and fetched["skill"]["proposed_at"])
        error, texts = await self.tool("skill_get", {"name": "run-checks"})
        self.assertFalse(error)
        self.assertEqual(texts[1], text)   # verbatim, nothing escaped or added
        self.assertIn("approved by client-owned", texts[0])
        self.assertIn(digest, texts[0])
        self.assertIn("grants no permission", texts[0])
        error, texts = await self.tool("skill_list", {})
        self.assertEqual(json.loads(texts[1])[0]["name"], "run-checks")
        self.assertEqual(self.calls, [])   # nothing reached the memory backend
        self.assertEqual(await self.real.skill_counts(), {TEAM: {"proposed": 0, "approved": 1}})

    async def test_only_another_reviewer_of_the_scope_approves(self):
        status, value = await self.propose()
        skill_id = value["id"]
        for token in ("client-a", "client-b", "client-reader"):   # its proposer, another writer, a reader
            for decision in ("approve", "reject"):
                with self.subTest(token=token, decision=decision):
                    self.assertEqual((await self.decide(skill_id, decision, token))[0], 404)
            self.assertEqual((await self.review(token))[0], 403)
        # A reviewer of another skills scope, with a read grant there only.
        state.CFG.memory_scopes[OTHER] = scope(writers=(), reviewers=("client-reader",))
        state.CFG.client_auth["clients"]["client-reader"]["memory"]["projects"][OTHER_PROJECT] = {
            "scope": OTHER, "data_class": "personal", "read": True, "write": False}
        self.assertEqual((await self.decide(skill_id, "approve", "client-reader"))[0], 404)
        self.assertEqual((await self.review("client-reader", OTHER_PROJECT))[1]["items"], [])
        self.assertEqual((await self.decide(str(uuid4()), "approve"))[0], 404)
        self.assertEqual((await self.post(f"/{skill_id}/approve", {}, "client-unknown"))[0], 401)
        self.assertEqual((await self.post("/not-an-id/approve", {}))[0], 400)
        # Four eyes: a reviewer that proposed cannot approve its own proposal, also not as the only reviewer.
        state.CFG.memory_scopes[TEAM] = scope(writers=("client-a", "client-b", "client-owned"))
        state.CFG.client_auth["clients"]["client-owned"]["memory"]["projects"][SKILLS]["write"] = True
        status, own = await self.propose(skill(name="own-skill"), "client-owned")
        self.assertEqual((status, own["state"]), (202, "proposed"))   # a reviewer's proposal waits too: no bypass
        status, refused = await self.decide(own["id"], "approve")
        self.assertEqual((status, refused["error"]["kind"]), (403, "self_approval"))
        state.CFG.memory_scopes[TEAM] = scope(writers=("client-a", "client-b", "client-owned"), reviewers=("client-owned", "client-b"))
        self.assertEqual((await self.decide(own["id"], "approve", "client-b"))[1]["state"], "approved")
        self.assertEqual((await self.row(skill_id))["state"], "proposed")
        self.assertEqual([s["name"] for s in (await self.listed())[1]["skills"]], ["own-skill"])

    async def test_oversized_invalid_and_filtered_proposals_are_refused(self):
        cases = ((skill().replace("\n", "\r\n"), 400, "LF"), (skill(extra="allowed-tools: Bash\n"), 400, "allowed-tools"),
                 (skill(name="Bad_Name"), 400, "lowercase"), ("---\nname: x\n---\nbody\n", 400, "needs description"),
                 (skill(body="Write to someone@example.org about it.\n"), 403, None), ([1], 400, "nonempty"))
        for text, status, reason in cases:
            with self.subTest(text=str(text)[:40]):
                got, value = await self.propose(text)
                self.assertEqual(got, status, value)
                if reason:
                    self.assertIn(reason, value["error"]["reason"])
                else:
                    self.assertEqual(value["error"], {"message": "skill access or content policy denied", "type": "skill_error"})
        state.CFG.memory_scopes[TEAM] = scope(skill_max_bytes=1024)
        status, value = await self.propose(skill(body="x" * 1100 + "\n"))
        self.assertEqual((status, value["error"]["message"]), (413, "skill exceeds limit"))
        self.assertEqual((await self.propose(token="client-reader"))[0], 403)   # a reader is no writer
        error, texts = await self.tool("skill_propose", {"content": skill(extra="allowed-tools: Bash\n")}, "client-a")
        self.assertTrue(error)
        self.assertIn("allowed-tools is refused", texts[0])
        self.assertEqual((await self.review())[1]["items"], [])
        self.assertEqual(await self.real.skill_counts(), {})

    async def test_a_withdrawn_skill_is_gone(self):
        skill_id = await self.published()
        self.assertEqual((await self.get())[0], 200)
        status, value = await self.decide(skill_id, "withdraw", "client-a")   # its proposer cannot withdraw it once published
        self.assertEqual((status, value["error"]["kind"]), (403, "published"))
        status, value = await self.decide(skill_id, "withdraw")
        self.assertEqual((status, value["state"]), (200, "withdrawn"))
        self.assertEqual((await self.listed())[1]["skills"], [])
        self.assertEqual((await self.get())[0], 404)
        row = await self.row(skill_id)
        self.assertEqual((row["state"], row["body"], row["description"], row["closed_by"]), ("withdrawn", None, None, "client-owned"))
        self.assertIsNotNone(row["approved_at"])   # kept, without text, as the record of what was served
        status, value = await self.decide(skill_id, "withdraw")
        self.assertEqual((status, value["error"]["kind"], value["state"]), (409, "not_open", "withdrawn"))
        # Its proposer withdraws its own open proposal; nothing older takes the name's place.
        status, value = await self.propose(skill(description="A second text."))
        self.assertEqual((status, value["version"]), (202, 2))
        self.assertEqual((await self.decide(value["id"], "withdraw", "client-a"))[1]["state"], "withdrawn")
        self.assertEqual((await self.get())[0], 404)
        # A served skill that the content filter refuses later is withheld, named only.
        await self.published(skill(name="later-filtered", body="Mention the synthetic-secret-term in step one.\n"))
        self.service.cfg = state.CFG.hindsight = replace(self.service.cfg, deny_terms=("synthetic-secret-term",))
        self.assertEqual((await self.get("later-filtered"))[0], 403)
        self.assertEqual((await self.listed())[1]["skills"][0]["name"], "later-filtered")   # its description still passes

    async def test_an_update_supersedes_only_once_approved(self):
        first = await self.published()
        update = skill(description="Run the checks, then the end-to-end suite.")
        status, value = await self.propose(update)
        self.assertEqual((status, value["version"], value["state"]), (202, 2, "proposed"))
        self.assertEqual((await self.get())[1]["skill"]["version"], 1)   # readers keep the approved version meanwhile
        self.assertEqual((await self.propose(update))[1]["id"], value["id"])   # the same text again is the same proposal
        status, refused = await self.propose(skill(description="A competing text."), "client-b")
        self.assertEqual((status, refused["error"]["kind"]), (409, "proposal_open"))
        self.assertEqual((await self.review())[1]["items"][0]["replaces"]["id"], first)
        status, decided = await self.decide(value["id"], "approve")
        self.assertEqual((status, decided["superseded"]), (200, first))
        fetched = (await self.get())[1]["skill"]
        self.assertEqual((fetched["version"], fetched["content"]), (2, update))
        row = await self.row(first)
        self.assertEqual((row["state"], row["body"]), ("superseded", None))
        status, same = await self.propose(update, "client-b")   # the published text proposed again creates nothing
        self.assertEqual((status, same["state"], same["id"]), (200, "approved", value["id"]))

    async def test_scopes_are_isolated_from_each_other_and_from_facts(self):
        state.CFG.memory_scopes[OTHER] = scope(writers=("client-b",), reviewers=("client-reader",))
        clients = state.CFG.client_auth["clients"]
        clients["client-b"]["memory"]["projects"][OTHER_PROJECT] = {"scope": OTHER, "data_class": "personal", "read": True, "write": True}
        clients["client-reader"]["memory"]["projects"][OTHER_PROJECT] = {"scope": OTHER, "data_class": "personal", "read": True}
        status, other = await self.propose(skill(description="The other scope's text."), "client-b", OTHER_PROJECT)
        self.assertEqual((await self.decide(other["id"], "approve", "client-reader"))[1]["state"], "approved")
        await self.published()   # the same name in TEAM is a skill of its own
        self.assertEqual((await self.get(project=OTHER_PROJECT))[1]["skill"]["description"], "The other scope's text.")
        self.assertEqual((await self.get())[1]["skill"]["description"], "Run the project's checks before opening a pull request.")
        self.assertEqual((await self.listed("client-a", OTHER_PROJECT))[0], 403)   # no grant on the other scope
        self.assertEqual((await self.review("client-owned", OTHER_PROJECT))[0], 403)
        self.assertEqual((await self.decide(other["id"], "withdraw"))[0], 404)   # TEAM's reviewer decides nothing in OTHER
        # A skills project is refused on every fact path, a fact project on every skills path.
        for path, payload in (("/recall", {"project": SKILLS, "query": "Synthetic"}),
                              ("/retain", {"project": SKILLS, "event_id": "e1", "content": "Synthetic", "confirmed": True})):
            response = await self.client.post(memory.PREFIX + path, json=payload, headers={"Authorization": "Bearer client-a"})
            self.assertEqual(response.status, 403, path)
        self.assertEqual((await self.listed("client-a", PROJECT))[0], 403)
        self.assertEqual((await self.propose(token="client-a", project=PROJECT))[0], 403)
        listed = await self.tools("client-a")
        self.assertEqual(listed["memory_recall"]["inputSchema"]["properties"]["project"]["enum"], [PROJECT])
        self.assertEqual(listed["skill_list"]["inputSchema"]["properties"]["project"]["enum"], [SKILLS])
        self.assertEqual([s.project for s in memory_mcp.grants_of("client-a", self.service).retain], [PROJECT])
        self.assertEqual(self.calls, [])

    async def test_expiry_revocation_and_bounds(self):
        status, value = await self.propose()
        async with self.real.connection() as conn:
            await conn.execute("UPDATE skirnir_sessions.memory_skills SET expires_at=clock_timestamp() WHERE id=$1", UUID(value["id"]))
        await context_ops.maintain_skills(self.real)
        row = await self.row(value["id"])
        self.assertEqual((row["state"], row["body"], row["description"]), ("expired", None, None))
        self.assertEqual((await self.status_of(value["id"]))[1]["state"], "expired")   # its proposer can still read the outcome
        async with self.real.connection() as conn:
            await conn.execute("UPDATE skirnir_sessions.memory_skills SET expires_at=clock_timestamp() WHERE id=$1", UUID(value["id"]))
        await context_ops.maintain_skills(self.real)
        self.assertIsNone(await self.row(value["id"]))   # deleted one review window after it closed
        # A proposer that lost its right before approval: revoked, nothing published.
        status, value = await self.propose()
        state.CFG.memory_scopes[TEAM] = scope(writers=("client-b",))
        status, decided = await self.decide(value["id"], "approve")
        self.assertEqual((status, decided["state"]), (200, "revoked"))
        self.assertEqual((await self.get())[0], 404)
        # Open proposals per writer, approved skills per scope.
        state.CFG.memory_scopes[TEAM] = scope(review_max_held=1, skills_max=1)
        self.assertEqual((await self.propose(skill(name="first")))[0], 202)
        status, refused = await self.propose(skill(name="second"))
        self.assertEqual((status, refused["error"]["kind"]), (429, "review_backlog_full"))
        status, other = await self.propose(skill(name="second"), "client-b")   # another writer is not affected
        self.assertEqual(status, 202)
        first = (await self.review())[1]["items"][0]["id"]
        self.assertEqual((await self.decide(first, "approve"))[1]["state"], "approved")
        status, refused = await self.decide(other["id"], "approve")
        self.assertEqual((status, refused["error"]["kind"]), (409, "skills_full"))
        status, refused = await self.propose(skill(name="third"))
        self.assertEqual((status, refused["error"]["kind"]), (409, "skills_full"))
        self.assertEqual((await self.propose(skill(name="first", description="An update is allowed.")))[0], 202)

    async def test_races_deadlines_offsets_and_escapes_found_in_review(self):
        # A proposer's withdraw that raced its approval: the store checks the proposer's narrower right under its lock.
        skill_id = await self.published()
        row = await self.row(skill_id)
        raced = await self.real.skill_decide(UUID(skill_id), row["scope_key"], "withdraw", "client-a", 0, ("proposed",))
        self.assertEqual((failed(raced), getattr(raced, "kind", None)), (True, "not_open"))
        self.assertEqual(((await self.row(skill_id))["state"], (await self.get())[0]), ("approved", 200))
        # A proposal past its review deadline is not approved, even before maintenance expired it.
        status, value = await self.propose(skill(name="late"))
        async with self.real.connection() as conn:
            await conn.execute("UPDATE skirnir_sessions.memory_skills SET expires_at=clock_timestamp() WHERE id=$1", UUID(value["id"]))
        status, refused = await self.decide(value["id"], "approve")
        self.assertEqual((status, refused["error"]["kind"]), (409, "not_open"))
        self.assertEqual(((await self.row(value["id"]))["state"], (await self.get("late"))[0]), ("proposed", 404))
        # Offsets are bounded (a huge one overflowed SQLite's integer into a server error).
        for path, token in (("/list", "client-reader"), ("/review", "client-owned")):
            status, refused = await self.post(path, {"project": SKILLS, "offset": 10 ** 30}, token)
            self.assertEqual((status, "offset 0..100000" in refused["error"]["reason"]), (400, True), path)
        error, texts = await self.tool("skill_list", {"offset": 10 ** 30})
        self.assertTrue(error)
        self.assertIn("offset must be a whole number from 0 to 100000", texts[0])
        # An escape in a double-quoted value is checked as the value it decodes to.
        status, refused = await self.propose(skill(name="escaped", description='"safe \\u202Eevil"'))
        self.assertEqual((status, "after YAML escapes (U+202E)" in refused["error"]["reason"]), (400, True))
        # The review tool shows a hidden character instead of sending it to the terminal.
        self.assertEqual(review_tool.visible("a" + chr(0x1B) + "[2Jb" + chr(0x202E) + "c\n\td"), "a<U+001B>[2Jb<U+202E>c\n\td")
        # /admin/context counts skills while a skills scope exists, and asks the store nothing otherwise.
        with patch.object(state.CFG, "session_store", SessionConfig(enabled=True)):
            await context_ops.poll(self.client.server.app)
            self.assertEqual(context_ops.snapshot()["skills"], {TEAM: {"proposed": 1, "approved": 1}})
            state.CFG.memory_scopes = {}
            with patch.object(self.real, "skill_counts", side_effect=AssertionError("asked without a skills scope")):
                await context_ops.poll(self.client.server.app)
            self.assertEqual(context_ops.snapshot()["skills"], {})
        self.assertEqual(self.calls, [])

    async def test_the_status_poll_takes_a_configuration_without_memory_scopes(self):
        # A minimal configuration (as the ordered-shutdown test builds one) has no memory_scopes attribute at all; the
        # poll reads it as the rest of the router does, with getattr (CI found an AttributeError here on PostgreSQL).
        previous = state.CFG
        state.CFG = SimpleNamespace(session_store=SessionConfig(enabled=True), context_manager=ContextConfig(),
                                    hindsight=HindsightConfig())
        try:
            await context_ops.poll({session_api.STORE_KEY: self.real})
        finally:
            state.CFG = previous
        self.assertEqual(context_ops.snapshot()["skills"], {})

    async def test_a_proposal_survives_a_restart(self):
        status, value = await self.propose()
        await self.real.close()
        self.real = await self.engine.open(SessionConfig(enabled=True))
        self.client.server.app[session_api.STORE_KEY] = self.real
        self.assertEqual((await self.status_of(value["id"]))[1]["state"], "proposed")
        self.assertEqual((await self.decide(value["id"], "approve"))[1]["state"], "approved")

    async def test_mcp_offers_listing_fetch_and_proposal_but_no_decision(self):
        self.assertEqual(set(await self.tools("client-reader")) & {"skill_list", "skill_get", "skill_propose"}, {"skill_list", "skill_get"})
        offered = await self.tools("client-a")
        self.assertTrue({"skill_list", "skill_get", "skill_propose"} <= set(offered))
        self.assertEqual(offered["skill_propose"]["inputSchema"]["properties"]["content"]["maxLength"], 16384)
        self.assertFalse(any(name.startswith("skill_") and name not in ("skill_list", "skill_get", "skill_propose")
                             for name in await self.tools("client-owned")))
        error, texts = await self.tool("skill_propose", {"content": skill()}, "client-a")
        self.assertFalse(error)
        self.assertTrue(texts[0].startswith("Pending review: skill run-checks version 1"))
        status, answer = await self.rpc("tools/call", {"name": "skill_approve", "arguments": {}}, "client-owned")
        self.assertEqual(answer["error"]["code"], -32602)   # no such tool: review stays outside any model loop
        self.assertEqual((await self.listed())[1]["skills"], [])

    async def test_the_review_tool_lists_shows_and_approves(self):
        status, value = await self.propose()
        environ = {"SKIRNIR_REVIEW_URL": str(self.client.make_url("")).rstrip("/"), "SKIRNIR_REVIEW_TOKEN": "client-owned"}

        def run(*argv):
            out = io.StringIO()
            return review_tool.main(list(argv), environ, out), out.getvalue()

        code, text = await asyncio.to_thread(run, "skills", "--project", SKILLS)
        self.assertEqual(code, 0, text)
        self.assertIn(value["id"], text)
        self.assertIn("run-checks version 1", text)
        code, text = await asyncio.to_thread(run, "skill-show", "--project", SKILLS, value["id"])
        self.assertEqual(code, 0, text)
        self.assertTrue(text.endswith(skill()), text)
        environ["SKIRNIR_REVIEW_TOKEN"] = "client-a"
        code, text = await asyncio.to_thread(run, "skill-approve", value["id"])
        self.assertEqual((code, "HTTP 404" in text), (1, True), text)   # a writer cannot publish its own proposal
        environ["SKIRNIR_REVIEW_TOKEN"] = "client-owned"
        code, text = await asyncio.to_thread(run, "skill-approve", value["id"])
        self.assertEqual((code, text.strip()), (0, f"{value['id']}: approved"))
        self.assertEqual((await self.get())[0], 200)


@POSTGRES_ONLY
class SkillsHttpPostgresTests(SkillsHttpContract, MemoryHarness):
    engine_class = PostgresEngine


class SkillsHttpSqliteTests(SkillsHttpContract, MemoryHarness):
    engine_class = SqliteEngine


if __name__ == "__main__":
    unittest.main()
