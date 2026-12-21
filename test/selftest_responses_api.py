#!/usr/bin/env python3
"""Self-test (router 0.68.0, ADR-0189): the OpenAI Responses API (POST /v1/responses).

Agent tools that speak only the Responses API (Codex CLI with wire_api = "responses", client.responses.create in the
OpenAI SDKs) reach the router's pipeline through a translation to the native /api/chat request, as the Anthropic and
OpenAI chat paths do. This test covers the translation (text, instructions, developer items, a tool-call round trip,
images, reasoning, text.format, sampling, metadata), the response object (output items, usage, an answer cut by the
token limit), the event stream (order, sequence numbers, thinking, tool calls, a stream without its final chunk, an
error inside the stream) and the refused cases: stored state (previous_response_id, conversation, background, prompt,
item_reference), tools the server would run, malformed input. Over the real API app with a fake node (no router
process, no network beyond the in-process loopback test server, no agent): the route off by default answers as before,
no credentials, a client without inference, a role not granted, a concrete model without model rights, and the accepted
cases with what the node received. Synthetic values only."""
import copy
import hashlib
import json
import os
import sys
import time
import unittest

from aiohttp.test_utils import TestClient, TestServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "router"))
from skirnir_router import app, auth, config, nodes, state  # noqa: E402
from skirnir_router import responses_api as R  # noqa: E402
from skirnir_router.outcome import failed  # noqa: E402

EXAMPLE = os.path.join(HERE, "..", "router", "config.example.yaml")
MODEL = "synthetic-chat:8b"
ROLE = "agent-chat:latest"
TOOLS = [{"type": "function", "name": "read_file", "description": "Read a file", "strict": True,
          "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}]


def body(**extra):
    return {"model": ROLE, "input": "Hello", **extra}


def translated(b, default_think=False):
    out = R.translate(b, default_think)
    assert not failed(out), out
    return out


def events(raw):
    """SSE bytes -> [event objects]; every frame is an `event:` line naming the data's type and one `data:` line."""
    out = []
    for frame in raw.decode().split("\n\n"):
        if not frame.strip():
            continue
        lines = frame.split("\n")
        assert len(lines) == 2 and lines[0].startswith("event: ") and lines[1].startswith("data: "), frame
        data = json.loads(lines[1][6:])
        assert data["type"] == lines[0][7:], frame
        out.append(data)
    return out


def part(**msg):
    return {"model": ROLE, "done": False, "message": {"role": "assistant", "content": "", **msg}}


def final(done_reason="stop", **msg):
    return {"model": ROLE, "done": True, "done_reason": done_reason, "prompt_eval_count": 50, "eval_count": 9,
            "message": {"role": "assistant", "content": "", **msg}}


class TranslationTests(unittest.TestCase):
    def test_text_instructions_and_options(self):
        native, echo = translated(body(instructions="Answer briefly.", max_output_tokens=256, temperature=0.2, top_p=0.9,
                                       metadata={"ticket": "synthetic-1"}, store=True))
        self.assertEqual(native["messages"], [{"role": "system", "content": "Answer briefly."},
                                              {"role": "user", "content": "Hello"}])
        self.assertEqual(native["options"], {"num_predict": 256, "temperature": 0.2, "top_p": 0.9})
        self.assertIs(native["stream"], False)
        self.assertIs(native["think"], False, "no reasoning: router.openai.default_think (false by default)")
        self.assertNotIn("metadata", native, "metadata is echoed, never sent to the model")
        self.assertNotIn("synthetic-1", json.dumps(native))
        self.assertEqual((echo["metadata"], echo["store"], echo["instructions"]), ({"ticket": "synthetic-1"}, False, "Answer briefly."),
                         "store true is accepted and treated as false: nothing is stored")

    def test_message_items_and_developer_instructions(self):
        native, _ = translated(body(instructions="Rules.", input=[
            {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "Base instructions"}]},
            {"role": "user", "content": [{"type": "input_text", "text": "a"}, {"type": "input_text", "text": "b"}]},
            {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Done.", "annotations": []}]},
            {"type": "message", "role": "system", "content": "Later hint"},
            {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "opaque"},
            {"role": "user", "content": "Next"}]))
        self.assertEqual(native["messages"], [
            {"role": "system", "content": "Rules.\n\nBase instructions"},
            {"role": "user", "content": "a\n\nb"},
            {"role": "assistant", "content": "Done."},
            {"role": "system", "content": "Later hint"},
            {"role": "user", "content": "Next"}],
            "one leading system message; a later one stays in place; reasoning items are not sent back")
        self.assertNotIn("opaque", json.dumps(native))

    def test_tool_call_round_trip(self):
        native, _ = translated(body(tools=TOOLS, input=[
            {"role": "user", "content": "Read a.txt and b.txt"},
            {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Reading."}]},
            {"type": "function_call", "call_id": "call_a", "name": "read_file", "arguments": "{\"path\": \"a.txt\"}"},
            {"type": "function_call", "call_id": "call_b", "name": "read_file", "arguments": "{\"path\": \"b.txt\"}"},
            {"type": "function_call_output", "call_id": "call_a", "output": "content A"},
            {"type": "function_call_output", "call_id": "call_b", "output": [{"type": "input_text", "text": "content B"}]},
            {"type": "function_call", "call_id": "call_c", "name": "read_file", "arguments": "{\"path\": \"c.txt\"}"},
            {"type": "function_call_output", "call_id": "call_c", "output": "content C"}]))
        self.assertEqual(native["messages"], [
            {"role": "user", "content": "Read a.txt and b.txt"},
            {"role": "assistant", "content": "Reading.", "tool_calls": [
                {"id": "call_a", "function": {"name": "read_file", "arguments": {"path": "a.txt"}}},
                {"id": "call_b", "function": {"name": "read_file", "arguments": {"path": "b.txt"}}}]},
            {"role": "tool", "content": "content A", "tool_name": "read_file", "tool_call_id": "call_a"},
            {"role": "tool", "content": "content B", "tool_name": "read_file", "tool_call_id": "call_b"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "call_c", "function": {"name": "read_file", "arguments": {"path": "c.txt"}}}]},
            {"role": "tool", "content": "content C", "tool_name": "read_file", "tool_call_id": "call_c"}])
        self.assertEqual(native["tools"], [{"type": "function", "function": {
            "name": "read_file", "description": "Read a file", "parameters": TOOLS[0]["parameters"]}}])
        managed, _ = translated(body(routing={"session": {"id": "x"}}, input=[
            {"type": "function_call_output", "call_id": "call_a", "output": "x"}]))
        self.assertEqual(managed["messages"][0].get("tool_call_id"), "call_a", "a managed session keeps the call reference too")
        self.assertEqual(managed["routing"], {"session": {"id": "x"}}, "the routing block passes as on the other paths")

    def test_images_only_as_data_urls(self):
        native, _ = translated(body(input=[{"role": "user", "content": [
            {"type": "input_text", "text": "What is this?"},
            {"type": "input_image", "detail": "auto", "image_url": "data:image/png;base64,iVBORw0K"}]}]))
        self.assertEqual(native["messages"], [{"role": "user", "content": "What is this?", "images": ["iVBORw0K"]}])
        for image in ({"type": "input_image", "image_url": "https://example.org/a.png"},
                      {"type": "input_image", "file_id": "file_1"},
                      {"type": "input_image", "image_url": "data:image/png,raw"}):
            problem = R.translate(body(input=[{"role": "user", "content": [image]}]))
            self.assertEqual((problem.status, problem.kind, problem.param), (400, R.UNSUPPORTED_CONTENT, "input[0].content[0]"))
        problem = R.translate(body(input=[{"role": "assistant", "content": [
            {"type": "input_image", "image_url": "data:image/png;base64,AAAA"}]}]))
        self.assertEqual(problem.kind, R.UNSUPPORTED_CONTENT, "images only in user input and tool output")

    def test_tool_choice_and_parallel_calls(self):
        native, _ = translated(body(tools=TOOLS, tool_choice="none"))
        self.assertNotIn("tools", native)
        native, _ = translated(body(tools=TOOLS, tool_choice="required"))
        self.assertEqual(native["messages"][0], {"role": "system", "content": R.HINT_ANY_TOOL})
        native, _ = translated(body(tools=TOOLS, tool_choice={"type": "function", "name": "read_file"}, instructions="Go."))
        self.assertEqual(native["messages"][0]["content"], "Go.\n\nYou must answer with a call to the tool `read_file`.")
        native, _ = translated(body(tools=TOOLS, parallel_tool_calls=False))
        self.assertEqual(native["messages"][0], {"role": "system", "content": R.HINT_ONE_TOOL})
        native, _ = translated(body(tool_choice="required", parallel_tool_calls=False))
        self.assertEqual(native["messages"], [{"role": "user", "content": "Hello"}], "no tools: no hint")
        problem = R.translate(body(tools=TOOLS, tool_choice={"type": "web_search"}))
        self.assertEqual((problem.kind, problem.param), (R.UNSUPPORTED_TOOL_CHOICE, "tool_choice"))

    def test_reasoning_effort_follows_the_one_scale(self):
        self.assertEqual(translated(body(reasoning={"effort": "high", "summary": "auto"}))[0]["think"], "high")
        self.assertIs(translated(body(reasoning={"effort": "none"}))[0]["think"], False)
        self.assertIs(translated(body(reasoning={"summary": "auto"}), default_think=True)[0]["think"], True,
                      "no effort: the configured default")
        self.assertNotIn("think", translated(body(), default_think=None)[0], "default null: Ollama decides")
        for bad in ("max", "High", True, 3):
            problem = R.translate(body(reasoning={"effort": bad}))
            self.assertEqual((problem.status, problem.kind, problem.param), (400, R.INVALID_VALUE, "reasoning.effort"), bad)

    def test_text_format(self):
        schema = {"type": "object", "properties": {"x": {"type": "integer"}}}
        self.assertEqual(translated(body(text={"format": {"type": "json_schema", "name": "s", "schema": schema,
                                                          "strict": True}}))[0]["format"], schema)
        self.assertEqual(translated(body(text={"format": {"type": "json_object"}}))[0]["format"], "json")
        self.assertNotIn("format", translated(body(text={"format": {"type": "text"}, "verbosity": "low"}))[0])
        self.assertEqual(R.translate(body(text={"format": {"type": "json_schema"}})).param, "text.format.schema")

    def test_unknown_fields_do_not_interfere(self):
        # what Codex CLI sends besides the fields above (codex-rs ResponsesApiRequest)
        native, echo = translated(body(include=["reasoning.encrypted_content"], prompt_cache_key="k", service_tier="auto",
                                       client_metadata={"a": "b"}, stream_options={"include_obfuscation": False},
                                       truncation="auto", user="synthetic-user", stream=True, store=False))
        self.assertEqual(set(native), {"model", "messages", "stream", "options", "think"})
        self.assertIs(native["stream"], True)
        self.assertEqual((echo["tool_choice"], echo["parallel_tool_calls"], echo["tools"]), ("auto", True, []))

    def test_stored_state_and_server_tools_are_refused(self):
        cases = [({"previous_response_id": "resp_1"}, R.UNSUPPORTED_PARAMETER, "previous_response_id"),
                 ({"conversation": "conv_1"}, R.UNSUPPORTED_PARAMETER, "conversation"),
                 ({"prompt": {"id": "pmpt_1"}}, R.UNSUPPORTED_PARAMETER, "prompt"),
                 ({"context_management": [{"type": "compaction"}]}, R.UNSUPPORTED_PARAMETER, "context_management"),
                 ({"background": True}, R.UNSUPPORTED_PARAMETER, "background"),
                 ({"tools": TOOLS + [{"type": "web_search"}]}, R.UNSUPPORTED_TOOL_TYPE, "tools[1].type"),
                 ({"tools": [{"type": "custom", "name": "apply_patch"}]}, R.UNSUPPORTED_TOOL_TYPE, "tools[0].type"),
                 ({"tools": [{"type": "mcp", "server_label": "x"}]}, R.UNSUPPORTED_TOOL_TYPE, "tools[0].type"),
                 ({"input": [{"type": "item_reference", "id": "msg_1"}]}, R.UNSUPPORTED_INPUT_ITEM, "input[0].type"),
                 ({"input": [{"type": "web_search_call", "id": "ws_1"}]}, R.UNSUPPORTED_INPUT_ITEM, "input[0].type")]
        for extra, kind, param in cases:
            with self.subTest(param=param):
                problem = R.translate(body(**extra))
                self.assertTrue(failed(problem))
                self.assertEqual((problem.status, problem.kind, problem.param), (400, kind, param))
        self.assertFalse(failed(R.translate(body(background=False, previous_response_id=None))), "false and null pass")
        a, b = R.translate(body(previous_response_id="resp_1")), R.translate(body(previous_response_id="resp_other"))
        self.assertEqual(a.message, b.message, "the message is fixed, the client's value is not echoed")

    def test_malformed_input_is_refused(self):
        cases = [({"model": None}, "model"), ({"model": 5}, "model"), ({"input": None}, "input"), ({"input": []}, "input"),
                 ({"input": ""}, "input"), ({"input": 5}, "input"), ({"input": ["text"]}, "input[0]"),
                 ({"input": [{"role": "tool", "content": "x"}]}, "input[0].role"),
                 ({"input": [{"role": "user", "content": 5}]}, "input[0].content"),
                 ({"input": [{"role": "user", "content": [{"type": "input_text"}]}]}, "input[0].content[0]"),
                 ({"input": [{"role": "user", "content": [{"type": "input_file", "file_id": "f"}]}]}, "input[0].content[0]"),
                 ({"input": [{"type": "function_call", "name": "f", "arguments": "{}"}]}, "input[0].call_id"),
                 ({"input": [{"type": "function_call", "call_id": "c", "arguments": "{}"}]}, "input[0].name"),
                 ({"input": [{"type": "function_call_output", "call_id": "c"}]}, "input[0].output"),
                 ({"tools": "read_file"}, "tools"), ({"tools": [{"type": "function"}]}, "tools[0].name"),
                 ({"tools": [{"type": "function", "name": "f", "parameters": "x"}]}, "tools[0].parameters"),
                 ({"instructions": ["x"]}, "instructions"), ({"stream": "yes"}, "stream"), ({"store": 1}, "store"),
                 ({"max_output_tokens": 0}, "max_output_tokens"), ({"max_output_tokens": True}, "max_output_tokens"),
                 ({"max_output_tokens": 1.5}, "max_output_tokens"), ({"temperature": 3}, "temperature"),
                 ({"temperature": float("nan")}, "temperature"), ({"top_p": "0.5"}, "top_p"),
                 ({"reasoning": "high"}, "reasoning"), ({"text": {"format": {"type": "xml"}}}, "text.format.type"),
                 ({"metadata": {"k": 1}}, "metadata"), ({"metadata": {f"k{i}": "v" for i in range(17)}}, "metadata"),
                 ({"parallel_tool_calls": "no"}, "parallel_tool_calls")]
        for extra, param in cases:
            with self.subTest(param=param, extra=extra):
                problem = R.translate({**body(), **extra})
                self.assertTrue(failed(problem), extra)
                self.assertEqual((problem.status, problem.param), (400, param))


class ShapeTests(unittest.TestCase):
    def shape(self, **echo_fields):
        _native, echo = translated(body(**echo_fields))
        s = R.ResponsesShape(ROLE, echo)
        s.bind("r-42", ROLE)
        return s

    def test_response_object(self):
        j = final(thinking="Hm.", content="I will read it.", tool_calls=[
            {"function": {"name": "read_file", "arguments": {"path": "a.txt"}}},
            {"id": "call_node", "function": {"name": "read_file", "arguments": "{\"path\": \"b.txt\"}"}}])
        r = json.loads(self.shape(tools=TOOLS, metadata={"m": "1"}).complete(j))
        self.assertEqual((r["id"], r["object"], r["status"], r["model"]), ("resp_r-42", "response", "completed", ROLE))
        self.assertEqual([o["type"] for o in r["output"]], ["reasoning", "message", "function_call", "function_call"])
        self.assertEqual(r["output"][0]["content"], [{"type": "reasoning_text", "text": "Hm."}])
        self.assertEqual(r["output"][1]["content"][0]["text"], "I will read it.")
        self.assertEqual((r["output"][1]["role"], r["output"][1]["status"]), ("assistant", "completed"))
        calls = r["output"][2:]
        self.assertEqual([json.loads(c["arguments"]) for c in calls], [{"path": "a.txt"}, {"path": "b.txt"}],
                         "arguments as JSON text")
        self.assertTrue(calls[0]["call_id"].startswith("call_") and calls[0]["call_id"] != calls[1]["call_id"])
        self.assertEqual(calls[1]["call_id"], "call_node", "a call id from the node is kept")
        self.assertEqual(r["usage"], {"input_tokens": 50, "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0},
                                      "output_tokens": 9, "output_tokens_details": {"reasoning_tokens": 0}, "total_tokens": 59})
        self.assertEqual((r["metadata"], r["store"], r["previous_response_id"], r["tools"]), ({"m": "1"}, False, None, TOOLS))
        self.assertIsInstance(r["created_at"], int)
        self.assertNotIn("routing", r, "the routing block only when the client sent one")
        r = json.loads(self.shape().complete({**final(content="x"), "routing": {"node": "n"}}))
        self.assertEqual(r["routing"], {"node": "n"})

    def test_cut_and_empty_answers(self):
        r = json.loads(self.shape().complete(final(done_reason="length", content="Half")))
        self.assertEqual((r["status"], r["incomplete_details"], r["output"][0]["status"]),
                         ("incomplete", {"reason": "max_output_tokens"}, "incomplete"))
        r = json.loads(self.shape().complete(final()))
        self.assertEqual((r["status"], r["output"]), ("completed", []))

    def stream(self, chunks, shape=None):
        s = shape or self.shape()
        evs = events(s.head() + b"".join(s.chunk(c) for c in chunks) + s.tail())
        self.assertEqual([e["sequence_number"] for e in evs], list(range(len(evs))), "sequence numbers 0, 1, 2, ...")
        return evs

    def test_text_stream_order(self):
        evs = self.stream([part(content="Hal"), part(content="lo"), final()])
        self.assertEqual([e["type"] for e in evs], [
            "response.created", "response.in_progress", "response.output_item.added", "response.content_part.added",
            "response.output_text.delta", "response.output_text.delta", "response.output_text.done",
            "response.content_part.done", "response.output_item.done", "response.completed"])
        self.assertEqual((evs[0]["response"]["status"], evs[0]["response"]["output"], evs[0]["response"]["id"]),
                         ("in_progress", [], "resp_r-42"))
        added = evs[2]
        self.assertEqual((added["output_index"], added["item"]["type"], added["item"]["status"], added["item"]["content"]),
                         (0, "message", "in_progress", []))
        item_id = added["item"]["id"]
        self.assertTrue(all(e["item_id"] == item_id for e in evs[3:8]))
        self.assertEqual("".join(e["delta"] for e in evs if e["type"] == "response.output_text.delta"), "Hallo")
        self.assertEqual(evs[6]["text"], "Hallo")
        self.assertEqual(evs[8]["item"]["content"][0]["text"], "Hallo")
        done = evs[-1]["response"]
        self.assertEqual((done["status"], done["usage"]["total_tokens"], len(done["output"])), ("completed", 59, 1))

    def test_thinking_then_text_then_tool_calls(self):
        calls = [{"function": {"name": "read_file", "arguments": {"path": "a.txt"}}},
                 {"function": {"name": "read_file", "arguments": {"path": "b.txt"}}}]
        evs = self.stream([part(thinking="First "), part(thinking="think."), part(content="Reading."), part(tool_calls=calls),
                           final()])
        self.assertEqual([e["type"] for e in evs], [
            "response.created", "response.in_progress",
            "response.output_item.added", "response.content_part.added", "response.reasoning_text.delta",
            "response.reasoning_text.delta", "response.reasoning_text.done", "response.content_part.done",
            "response.output_item.done",
            "response.output_item.added", "response.content_part.added", "response.output_text.delta",
            "response.output_text.done", "response.content_part.done", "response.output_item.done",
            "response.output_item.added", "response.function_call_arguments.delta", "response.function_call_arguments.done",
            "response.output_item.done",
            "response.output_item.added", "response.function_call_arguments.delta", "response.function_call_arguments.done",
            "response.output_item.done", "response.completed"])
        indices = [e["output_index"] for e in evs if e["type"] == "response.output_item.added"]
        self.assertEqual(indices, [0, 1, 2, 3], "items one after another")
        fc_added = [e["item"] for e in evs if e["type"] == "response.output_item.added" and e["item"]["type"] == "function_call"]
        self.assertTrue(all(i["arguments"] == "" and i["status"] == "in_progress" for i in fc_added))
        args = [json.loads(e["arguments"]) for e in evs if e["type"] == "response.function_call_arguments.done"]
        self.assertEqual(args, [{"path": "a.txt"}, {"path": "b.txt"}])
        output = evs[-1]["response"]["output"]
        self.assertEqual([o["type"] for o in output], ["reasoning", "message", "function_call", "function_call"])
        self.assertEqual(output[0]["content"][0]["text"], "First think.")
        self.assertEqual(output[2]["call_id"], fc_added[0]["call_id"], "the same call id in the stream and the final object")

    def test_only_a_tool_call_in_the_final_chunk(self):
        evs = self.stream([final(tool_calls=[{"function": {"name": "read_file", "arguments": {"path": "a.txt"}}}])])
        self.assertEqual([e["type"] for e in evs][2:], ["response.output_item.added", "response.function_call_arguments.delta",
                                                        "response.function_call_arguments.done", "response.output_item.done",
                                                        "response.completed"])

    def test_cut_stream_ends_incomplete(self):
        evs = self.stream([part(content="Half"), final(done_reason="length")])
        self.assertEqual(evs[-1]["type"], "response.incomplete")
        self.assertEqual(evs[-1]["response"]["incomplete_details"], {"reason": "max_output_tokens"})
        self.assertEqual(evs[-2]["item"]["status"], "incomplete")

    def test_failures_inside_the_stream(self):
        evs = self.stream([part(content="cut")])
        self.assertEqual([e["type"] for e in evs][-2:], ["error", "response.failed"],
                         "a stream without its final chunk fails instead of looking complete")
        failed_resp = evs[-1]["response"]
        self.assertEqual((failed_resp["status"], failed_resp["error"]["code"]), ("failed", "server_error"))
        self.assertEqual(failed_resp["output"][0]["status"], "incomplete")
        s = self.shape()
        why = {"code": "gpu_busy", "retry_after_s": 30, "blockers": [{"node": "n", "code": "gpu_busy"}]}
        raw = s.head() + s.chunk(part(content="x")) + s.stream_error(503, "no node available", why) + s.tail()
        evs = events(raw)
        self.assertEqual([e["type"] for e in evs][-2:], ["error", "response.failed"], "nothing after the failure")
        self.assertEqual(evs[-1]["response"]["error"]["skirnir"]["code"], "gpu_busy")
        limited = events(R.ResponsesShape(ROLE, {}).stream_error(429, "slow down"))
        self.assertEqual([(e["type"], e.get("code")) for e in limited], [("error", "rate_limit_exceeded"), ("response.failed", None)])
        self.assertEqual(limited[1]["response"]["error"], {"code": "rate_limit_exceeded", "message": "slow down"})

    def test_shape_facts(self):
        s = self.shape()
        self.assertEqual((s.name, s.stream_content_type, s.reports_abort_in_stream, s.keepalive_s, s.verbatim),
                         ("responses", "text/event-stream", True, 0, False))
        r = s.error(400, "x")
        self.assertEqual(json.loads(r.body)["error"]["message"], "x")


# --- Over the real API app -----------------------------------------------------------------------------------------

CALLS = []      # native bodies the fake node received
ANSWERS = []    # what the fake node answers, in order: a native object (unary) or a list of chunks (stream)


def token(name):
    return f"synthetic-{name}-token"


class Lines:
    def __init__(self, lines):
        self.lines = lines

    def __aiter__(self):
        return self._each()

    async def _each(self):
        for line in self.lines:
            yield line


class Upstream:
    def __init__(self, answer):
        self.status = 200
        self.data = json.dumps(answer).encode() if isinstance(answer, dict) else b""
        self.content = Lines([json.dumps(c).encode() + b"\n" for c in answer] if isinstance(answer, list) else [])

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def read(self):
        return self.data

    async def text(self):
        return self.data.decode()


async def fake_nreq(node, method, path, **kw):
    CALLS.append((path, copy.deepcopy(kw["json"])))
    return Upstream(ANSWERS.pop(0))


class ApiTests(unittest.IsolatedAsyncioTestCase):
    enabled = True

    async def asyncSetUp(self):
        self.previous = (state.CFG, state.CLIENT_AUTH_MODE, dict(state.NODES), nodes.nreq, state.spawn, auth.audit)
        cfg = config.Config(EXAMPLE, use_overrides=False)
        cfg.mqtt = None
        cfg.responses_enabled = self.enabled
        cfg.expose_concrete = True
        cfg.need_gib = lambda model, ctx, node=None: 6.0   # VRAM sizing is not under test here
        cfg.roles[ROLE] = {"name": "agent-chat", "exposed": ROLE, "latency_first": True, "priority": "normal",
                           "context_fit": False, "answer_retry": False,
                           "tiers": [{"model": MODEL, "num_ctx": 8192, "busy_ok": True}]}
        clients = {"agent": {"roles": ["agent-chat"], "models": False},
                   "other-role": {"roles": ["standard"], "models": False},
                   "no-inference": {"inference": False, "rerank": True}}
        for name, c in clients.items():
            c["token_sha256"] = hashlib.sha256(token(name).encode()).hexdigest()
        cfg.client_auth = {"mode": "enforce", "audit_log": None, "clients": clients}
        state.CFG, state.CLIENT_AUTH_MODE = cfg, None
        now = time.time()
        n = nodes.Node("synthetic-node", {"vram_total_gib": 48.0})
        n.state, n.hb_ts, n.free_at = "free", now, now
        n.gpu_util, n.vram_total_gib, n.vram_used_gib, n.vram_free_gib = 5, 48.0, 8.0, 40.0
        n.models, n.loaded = {MODEL}, {MODEL: 6.0}
        state.NODES.clear()
        state.NODES[n.name] = n
        nodes.nreq = fake_nreq
        state.spawn = lambda coro: coro.close()
        self.audited = []
        auth.audit = lambda event, **fields: self.audited.append(event)
        CALLS.clear()
        ANSWERS.clear()
        api, _ctl = app.build_apps()
        self.api = TestClient(TestServer(api))
        await self.api.start_server()

    async def asyncTearDown(self):
        await self.api.close()
        state.CFG, state.CLIENT_AUTH_MODE = self.previous[0], self.previous[1]
        state.NODES.clear()
        state.NODES.update(self.previous[2])
        nodes.nreq, state.spawn, auth.audit = self.previous[3], self.previous[4], self.previous[5]

    async def post(self, payload, client="agent", path="/v1/responses"):
        headers = {"Authorization": "Bearer " + token(client)} if client else {}
        return await self.api.post(path, json=payload, headers=headers)


class DisabledTests(ApiTests):
    enabled = False

    async def test_off_by_default_answers_as_before(self):
        self.assertIs(config.Config(EXAMPLE, use_overrides=False).responses_enabled, False, "the example keeps it off")
        r = await self.post(body())
        self.assertEqual(r.status, 404)
        self.assertEqual((await r.json())["error"]["message"], "POST /v1/responses is not supported by the router",
                         "the /v1 catch-all as before the route existed")
        self.assertEqual(CALLS, [])


class EnabledTests(ApiTests):
    async def refused(self, r, status, code=None, param=None):
        self.assertEqual(r.status, status, await r.text())
        e = (await r.json())["error"]
        if code is not None:
            self.assertEqual((e["code"], e["param"]), (code, param))
        self.assertEqual(CALLS, [], "nothing reached the node")
        return e

    async def test_identity_and_grants_apply(self):
        await self.refused(await self.post(body(), client=None), 401)
        e = await self.refused(await self.post(body(), client="no-inference"), 403)
        self.assertEqual(e["code"], "inference_disabled")
        await self.refused(await self.post(body(), client="other-role"), 403)
        await self.refused(await self.post(body(model=MODEL)), 403)
        self.assertIn("forbidden", self.audited)
        await self.refused(await self.api.get("/v1/responses/resp_1"), 401, None)

    async def test_refused_requests(self):
        await self.refused(await self.post(body(previous_response_id="resp_1")), 400, R.UNSUPPORTED_PARAMETER,
                           "previous_response_id")
        await self.refused(await self.post(body(tools=[{"type": "web_search"}])), 400, R.UNSUPPORTED_TOOL_TYPE,
                           "tools[0].type")
        await self.refused(await self.post(body(input=5)), 400, R.INVALID_VALUE, "input")
        r = await self.api.post("/v1/responses", data=b"{not json", headers={"Authorization": "Bearer " + token("agent"),
                                                                            "Content-Type": "application/json"})
        await self.refused(r, 400, R.INVALID_JSON, None)
        await self.refused(await self.post(body(model="unknown-role:latest")), 404)
        r = await self.api.get("/v1/responses/resp_1", headers={"Authorization": "Bearer " + token("agent")})
        await self.refused(r, 404, R.UNSUPPORTED_ENDPOINT, None)

    async def test_text_in_and_out(self):
        ANSWERS.append(final(content="Hi there."))
        r = await self.post(body(instructions="Be brief.", max_output_tokens=64))
        self.assertEqual(r.status, 200, await r.text())
        out = await r.json()
        path, native = CALLS[0]
        self.assertEqual(path, "/api/chat")
        self.assertEqual(native["model"], MODEL)
        self.assertEqual(native["messages"], [{"role": "system", "content": "Be brief."}, {"role": "user", "content": "Hello"}])
        self.assertEqual(native["options"]["num_predict"], 64)
        self.assertEqual(native["options"]["num_ctx"], 8192, "the tier's context, as on every path")
        self.assertEqual(out["id"], "resp_" + r.headers["X-Skirnir-Request-Id"])
        self.assertEqual((out["model"], out["status"], out["output"][0]["content"][0]["text"]), (ROLE, "completed", "Hi there."))
        self.assertEqual(out["usage"]["total_tokens"], 59)
        self.assertEqual(r.headers["X-Skirnir-Node"], "synthetic-node")
        route = [e for e in state.DECISIONS if e.get("request_id") == r.headers["X-Skirnir-Request-Id"] and e["event"] == "route"]
        self.assertEqual(route[0]["via"], "responses", "the journal names the format")

    async def test_tool_call_round_trip(self):
        ANSWERS.append(final(tool_calls=[{"function": {"name": "read_file", "arguments": {"path": "a.txt"}}}]))
        r = await self.post(body(tools=TOOLS, input="Read a.txt"))
        out = await r.json()
        call = out["output"][0]
        self.assertEqual((call["type"], call["name"], json.loads(call["arguments"])), ("function_call", "read_file", {"path": "a.txt"}))
        self.assertEqual(CALLS[0][1]["tools"][0]["function"]["name"], "read_file")
        ANSWERS.append(final(content="A says hello."))
        r = await self.post(body(tools=TOOLS, input=[
            {"role": "user", "content": "Read a.txt"},
            {"type": "function_call", "call_id": call["call_id"], "name": call["name"], "arguments": call["arguments"]},
            {"type": "function_call_output", "call_id": call["call_id"], "output": "hello"}]))
        self.assertEqual(r.status, 200, await r.text())
        self.assertEqual((await r.json())["output"][0]["content"][0]["text"], "A says hello.")
        self.assertEqual(CALLS[1][1]["messages"][1:], [
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": call["call_id"], "function": {"name": "read_file", "arguments": {"path": "a.txt"}}}]},
            {"role": "tool", "content": "hello", "tool_name": "read_file", "tool_call_id": call["call_id"]}])

    async def test_streaming(self):
        ANSWERS.append([part(content="Hal"), part(content="lo"), final()])
        r = await self.post(body(stream=True))
        self.assertEqual(r.status, 200)
        self.assertTrue(r.headers["Content-Type"].startswith("text/event-stream"))
        evs = events(await r.read())
        self.assertIs(CALLS[0][1]["stream"], True)
        self.assertEqual([e["sequence_number"] for e in evs], list(range(len(evs))))
        self.assertEqual((evs[0]["type"], evs[-1]["type"]), ("response.created", "response.completed"))
        self.assertEqual(evs[0]["response"]["id"], "resp_" + r.headers["X-Skirnir-Request-Id"])
        self.assertEqual("".join(e["delta"] for e in evs if e["type"] == "response.output_text.delta"), "Hallo")
        self.assertEqual(evs[-1]["response"]["usage"]["output_tokens"], 9)


if __name__ == "__main__":
    unittest.main(verbosity=1)
