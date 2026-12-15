#!/usr/bin/env python3
"""Self-test (ADR-0162, TM-07): the Ollama settings an agent reports, per node and in the posture report.

Ollama 0.40.21 took OLLAMA_NUM_PARALLEL=2 literally, gave each slot the full 196k context, doubled the KV cache and pushed a
27B model into system RAM. Agent 0.39.0 reports the values of a fixed list of variables from the environment it starts
its Ollama child with (heartbeat ollama_env); this test covers the router's side.

1. The heartbeat block is kept only with names from the list and short printable string values; anything else is
   dropped and named in implausible_fields like an implausible GPU number (ADR-0137). Absent = the agent cannot tell
   (None), {} = nothing set.
2. The node view shows the settings and the posture findings on them.
3. posture.node_findings: OLLAMA_NUM_PARALLEL above 1 on a node that has a local role tier with num_ctx of at least
   32768 is one info finding per node; not for 1, an unset or non-numeric value, small contexts, models the node does not
   have, or cloud tiers. The value is read as Ollama reads it (spaces and quotes do not count).
4. The router logs a new finding once, like the posture lines at its start, and says when it is gone.
Runs without router process, network and Ollama."""
import os
import sys
import time
import unittest
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "router"))
from skirnir_router import config, nodes, poll, posture, state  # noqa: E402

EXAMPLE = os.path.join(HERE, "..", "router", "config.example.yaml")
DENSE, SMALL, CLOUD = "synthetic-dense:27b", "synthetic-small:4b", "synthetic-cloud"
GPU_HB = {"gpu_util_pct": 0, "vram_total_mib": 32563, "vram_used_mib": 7200, "vram_free_mib": 25363}


def tier(model, ctx, cloud=None):
    t = {"model": model, "num_ctx": ctx, "busy_ok": False}
    if cloud:
        t["cloud"] = cloud
    return t


ROLES = {"chat:latest": {"name": "chat", "tiers": [tier(DENSE, 196608), tier(CLOUD, 200000, cloud="synthetic-provider")]},
         "assist:latest": {"name": "assist", "tiers": [tier(SMALL, 8192)]},
         "code:latest": {"name": "code", "tiers": [tier(DENSE, 65536)]}}
CFG = SimpleNamespace(roles=ROLES)


def facts(env, models=(DENSE, SMALL, CLOUD)):
    return {"synthetic-node": {"ollama_env": env, "models": set(models)}}


class HeartbeatBlock(unittest.TestCase):
    def setUp(self):
        state.CFG = config.Config(EXAMPLE, use_overrides=False)
        self.real_evaluate = poll.evaluate
        poll.evaluate = lambda node, now: None
        self.node = nodes.Node("synthetic-node", {"vram_total_gib": 31.8})

    def tearDown(self):
        poll.evaluate = self.real_evaluate

    def beat(self, **extra):
        poll.apply_heartbeat(self.node, {**GPU_HB, **extra}, time.time())

    def test_absent_means_unknown_and_empty_means_nothing_set(self):
        self.beat()
        self.assertEqual((self.node.ollama_env, self.node.snapshot(time.time())["ollama_env"]), (None, None))
        self.beat(ollama_env={})
        self.assertEqual((self.node.ollama_env, self.node.implausible_fields), ({}, []))

    def test_allowlisted_values_are_kept_and_shown(self):
        env = {"OLLAMA_NUM_PARALLEL": "2", "OLLAMA_KV_CACHE_TYPE": "q8_0", "OLLAMA_FLASH_ATTENTION": "1",
               "OLLAMA_CONTEXT_LENGTH": "8192"}
        self.beat(ollama_env=env)
        self.assertEqual((self.node.ollama_env, self.node.implausible_fields), (env, []))
        self.assertEqual(self.node.snapshot(time.time())["ollama_env"], env)

    def test_rejected_names_and_values_are_dropped_and_named(self):
        for bad in ({"OLLAMA_HOST": "127.0.0.1:11434"}, {"SYNTHETIC_TOKEN": "x"}, {"OLLAMA_NUM_PARALLEL": 2},
                    {"OLLAMA_NUM_PARALLEL": "2" * 65}, {"OLLAMA_KV_CACHE_TYPE": "q8_0\n"}, {"OLLAMA_KV_CACHE_TYPE": None}):
            with self.subTest(bad=bad):
                self.beat(ollama_env={"OLLAMA_FLASH_ATTENTION": "1", **bad})
                self.assertEqual(self.node.ollama_env, {"OLLAMA_FLASH_ATTENTION": "1"}, "the good value stays")
                self.assertEqual(self.node.implausible_fields, ["ollama_env"])
                self.assertIsNotNone(self.node.vram_total_reported_gib, "the rest of the heartbeat applied")
        for bad in ("OLLAMA_NUM_PARALLEL=2", ["OLLAMA_NUM_PARALLEL"], 2):
            with self.subTest(bad=bad):
                self.beat(ollama_env=bad)
                self.assertEqual((self.node.ollama_env, self.node.implausible_fields), (None, ["ollama_env"]))
        self.beat(ollama_env={"OLLAMA_NUM_PARALLEL": "1"})
        self.assertEqual(self.node.implausible_fields, [], "a good heartbeat clears the list")


class NodeFindings(unittest.TestCase):
    def test_parallel_slots_with_a_large_context(self):
        found = posture.node_findings(CFG, facts({"OLLAMA_NUM_PARALLEL": "2"}))
        self.assertEqual(len(found), 1, "one finding per node, not per tier")
        f = found[0]
        self.assertEqual((f.code, f.severity, f.risk), ("ollama_parallel_large_context", posture.INFO, "performance"))
        for part in ("synthetic-node", "OLLAMA_NUM_PARALLEL=2", "role chat", DENSE, "196608 tokens", "and 1 more tier(s)",
                     "2 times"):
            self.assertIn(part, f.text)
        self.assertIn("OLLAMA_NUM_PARALLEL=1", f.next_step)
        self.assertIn("ram_gib", f.next_step)
        self.assertNotIn(CLOUD, f.text, "a cloud tier is not on the node")

    def test_value_read_as_ollama_reads_it(self):
        for raw, parallel in (("2", 2), (" 4 ", 4), ('"2"', 2), ("'3'", 3), ("1", 1), ("", None), ("auto", None),
                              ("٢", None), ("-2", None), ("2.0", None), ("9999999", None)):
            with self.subTest(raw=raw):
                self.assertEqual(posture.ollama_num_parallel({"OLLAMA_NUM_PARALLEL": raw}), parallel)
        self.assertIsNone(posture.ollama_num_parallel(None))
        self.assertIsNone(posture.ollama_num_parallel({}))

    def test_rejected_cases_have_no_finding(self):
        cases = (("one slot", facts({"OLLAMA_NUM_PARALLEL": "1"})),
                 ("not set: Ollama's default, nothing claimed", facts({})),
                 ("agent cannot tell", facts(None)),
                 ("not a number", facts({"OLLAMA_NUM_PARALLEL": "auto"})),
                 ("only a small context on the node", facts({"OLLAMA_NUM_PARALLEL": "4"}, models=(SMALL,))),
                 ("the large tier's model is not on the node", facts({"OLLAMA_NUM_PARALLEL": "4"}, models=())),
                 ("a large context only in the cloud", facts({"OLLAMA_NUM_PARALLEL": "4"}, models=(CLOUD, SMALL))))
        for name, nodes_view in cases:
            with self.subTest(name):
                self.assertEqual(posture.node_findings(CFG, nodes_view), [])
        edge = SimpleNamespace(roles={"x:latest": {"name": "x", "tiers": [tier(DENSE, posture.LARGE_CONTEXT_TOKENS - 1)]}})
        self.assertEqual(posture.node_findings(edge, facts({"OLLAMA_NUM_PARALLEL": "2"})), [], "below the threshold")
        edge.roles["x:latest"]["tiers"][0]["num_ctx"] = posture.LARGE_CONTEXT_TOKENS
        self.assertEqual(len(posture.node_findings(edge, facts({"OLLAMA_NUM_PARALLEL": "2"}))), 1, "at the threshold")

    def test_the_start_and_cli_report_are_unchanged(self):
        cfg = config.Config(EXAMPLE, use_overrides=False)
        self.assertNotIn("ollama_parallel_large_context", {f.code for f in posture.findings(cfg, {})})


class RuntimeLog(unittest.TestCase):
    def setUp(self):
        self.previous = state.CFG
        state.CFG = config.Config(EXAMPLE, use_overrides=False)
        state.CFG.roles = ROLES
        self.real_evaluate = poll.evaluate
        poll.evaluate = lambda node, now: None
        self.node = nodes.Node("synthetic-node", {"vram_total_gib": 31.8})
        self.node.models = {DENSE, SMALL}

    def tearDown(self):
        poll.evaluate = self.real_evaluate
        state.CFG = self.previous

    def test_logged_once_shown_in_the_view_and_cleared(self):
        now = time.time()
        with self.assertLogs("router", "INFO") as logs:
            for i in range(3):
                poll.apply_heartbeat(self.node, {**GPU_HB, "ollama_env": {"OLLAMA_NUM_PARALLEL": "2"}}, now + i)
            poll.apply_heartbeat(self.node, {**GPU_HB, "ollama_env": {"OLLAMA_NUM_PARALLEL": "1"}}, now + 3)
        lines = [r for r in logs.output if "ollama_parallel_large_context" in r]
        self.assertEqual(len(lines), 1, logs.output)
        self.assertIn("WARNING:router:posture INFO   ollama_parallel_large_context (performance): node synthetic-node", lines[0])
        self.assertTrue(any("no finding on its Ollama settings or its tunnel any more" in r for r in logs.output), logs.output)
        self.assertEqual(self.node.snapshot(now)["posture"], [])
        poll.apply_heartbeat(self.node, {**GPU_HB, "ollama_env": {"OLLAMA_NUM_PARALLEL": "2"}}, now + 4)
        view = self.node.snapshot(now)["posture"]
        self.assertEqual([(p["code"], p["severity"], p["risk"]) for p in view],
                         [("ollama_parallel_large_context", "info", "performance")])
        self.assertTrue(view[0]["text"] and view[0]["next_step"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
