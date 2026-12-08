#!/usr/bin/env python3
"""Self-test (router 0.55.0, ADR-0169): a failed answer is retried once on a later tier.

Until router 0.55.0 the router moved to the next candidate only when a node failed before the first byte. An answer with
status 200 went to the client as it was, even when it was empty (a model that thinks without showing it spent the token
limit on thinking and Ollama dropped the thinking text), only a thinking trace, or a tool call written as text the tool
call rescue could not extract. With `answer_retry` on for a role, such an answer that is not streamed is retried once on
a later tier with another model. This test covers: the verdict for each code and for the answers it leaves alone; through
the whole request path an empty answer, a bare thinking trace and a lost tool call are retried on the later tier (on the
same node too) with headers, routing block, skipped tiers, journal and metric; /api/generate; a call the rescue lifts is
no failure; a failing retry is not retried again; a node error on the retry moves on to the next later tier; no later tier
and a retry ending in an error give back the first answer; the OpenAI form gets the retried answer translated; a cloud
tier as the retry and as the first answer; streamed requests, embeddings, concrete models, memory retain and the default
configuration are left alone; the per-role override and invalid values. Since router 0.56.0 (ADR-0171) also the format
check (section 10): the schema subset, keywords that change what a known rule covers, the bounds on depth, steps and
parsing, a cut answer, an Anthropic tier that never got the format, and the /v1 response_format. Runs without router
process, network, agent or provider."""
import asyncio
import copy
import json
import os
import shutil
import sys
import tempfile
import time

import yaml
from aiohttp import ClientPayloadError
from aiohttp.test_utils import make_mocked_request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "router"))
from skirnir_router import answer_check, cloud, config, memory, nodes, openai_api, proxy, request, schema_check, state  # noqa: E402
from skirnir_router.common import ollama_error, openai_error  # noqa: E402
from skirnir_router.openai_api import OpenAIChatShape  # noqa: E402
from skirnir_router.outcome import failed  # noqa: E402

FAILS = []
EXAMPLE = os.path.join(HERE, "..", "router", "config.example.yaml")


def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{info}]" if info else ""))
    if not cond:
        FAILS.append(name)


state.CFG = config.Config(EXAMPLE, use_overrides=False)
state.CFG.mqtt = None
state.spawn = lambda coro: coro.close()
BIG, MID, SMALL, CLOUD_MODEL = "example-big:27b", "example-mid:14b", "example-small:8b", "synthetic-cloud-chat"
NEED = {BIG: 18.0, MID: 10.0, SMALL: 6.0}
state.CFG.need_gib = lambda model, ctx, node=None: NEED[model]   # VRAM sizing is not under test here
BIG_TIER = {"model": BIG, "num_ctx": 32768, "busy_ok": False}
MID_TIER = {"model": MID, "num_ctx": 16384, "busy_ok": False}
SMALL_TIER = {"model": SMALL, "num_ctx": 8192, "busy_ok": True}
CLOUD_TIER = {"model": CLOUD_MODEL, "num_ctx": 131072, "busy_ok": False, "cloud": "synthetic"}
TIERS = [BIG_TIER, MID_TIER, SMALL_TIER]
state.CLOUD = {"synthetic": cloud.CloudTarget("synthetic", {"kind": "openai", "base_url": "https://provider.invalid/"})}
CLOUD_NAME = state.CLOUD["synthetic"].name   # the provider as a routing target ("cloud:synthetic")
TOOLS = [{"type": "function", "function": {"name": "set_light", "description": "Switch a light",
                                           "parameters": {"type": "object", "properties": {"room": {"type": "string"}}}}}]


# --- The node and provider fakes: every call is recorded, the answer comes from ANSWERS by model ----------------------

CALLS = []
ANSWERS = {}   # model -> (status, native answer); the answer ABORT cuts the connection while the body is read
ABORT = "abort"


class Upstream:
    def __init__(self, status, payload):
        self.status = status
        self.abort = payload == ABORT
        self.data = json.dumps(payload).encode()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def read(self):
        if self.abort:
            raise ClientPayloadError("connection closed mid-body")
        return self.data

    async def text(self):
        return self.data.decode()


async def fake_nreq(node, method, path, **kw):
    CALLS.append((node.name, kw["json"]["model"], path))
    status, payload = ANSWERS[kw["json"]["model"]]
    return Upstream(status, copy.deepcopy(payload))


async def fake_cloud_run(target, path, out, model, stream):
    CALLS.append((target.name, model, path))
    return {"p_tok": 12, "c_tok": 40}, copy.deepcopy(ANSWERS[model][1])


nodes.nreq = fake_nreq
cloud.run = fake_cloud_run
cloud.request_block_reason = lambda req, body, client: None   # the cloud guards (key, budget, data class) are not under
cloud.provider_block_reason = lambda tier, req=None: None     # test here


def chat_answer(content="", thinking=None, tool_calls=None, done_reason="stop"):
    msg = {"role": "assistant", "content": content}
    if thinking is not None:
        msg["thinking"] = thinking
    if tool_calls is not None:
        msg["tool_calls"] = tool_calls
    return {"model": "upstream", "created_at": "2026-12-08T00:00:00Z", "message": msg, "done": True,
            "done_reason": done_reason, "total_duration": 2_000_000_000, "load_duration": 0, "prompt_eval_count": 12,
            "prompt_eval_duration": 100_000_000, "eval_count": 40, "eval_duration": 1_000_000_000}


def generate_answer(response="", thinking=None, done_reason="stop"):
    j = {k: v for k, v in chat_answer(done_reason=done_reason).items() if k != "message"}
    j["response"] = response
    if thinking is not None:
        j["thinking"] = thinking
    return j


def node(name, models, loaded=()):
    now = time.time()
    n = nodes.Node(name, {"vram_total_gib": 48.0})
    n.state, n.hb_ts, n.free_at = "free", now, now
    n.gpu_util, n.vram_total_gib, n.vram_used_gib, n.vram_free_gib = 5, 48.0, 2.0, 46.0
    n.models = set(models)
    n.loaded = {m: NEED[m] for m in loaded}
    return n


def fleet():
    """gpu-a holds the big and the mid model (both loaded), gpu-b the small one."""
    a = node("gpu-a", {BIG, MID}, loaded={BIG, MID})
    b = node("gpu-b", {SMALL}, loaded={SMALL})
    state.NODES = {a.name: a, b.name: b}
    for target in state.CLOUD.values():
        target.breaker, target.failures = "closed", []
    return a, b


def use_role(retry=True, tiers=TIERS, latency_first=True):
    r = {"name": "chat", "exposed": "chat:latest", "latency_first": latency_first, "tiers": list(tiers),
         "answer_retry": retry, "context_fit": False, "priority": "normal"}
    state.CFG.roles["chat:latest"] = r
    return r


def chat(**extra):
    return {"model": "chat:latest", "messages": [{"role": "user", "content": "Hello"}], "stream": False, **extra}


async def http(body, shape=None, err=ollama_error, path="/api/chat"):
    """The whole request path from the parsed body to the client's response."""
    raw = make_mocked_request("POST", path, headers={"Content-Type": "application/json"})
    return await proxy._route_inner(raw, path, copy.deepcopy(body), shape, err)


def send(body, answers, **kw):
    """Fresh fleet, the given answers, one request: (response, decoded body, calls, journal entries of the request)."""
    fleet()
    ANSWERS.clear()
    ANSWERS.update(answers)
    CALLS.clear()
    resp = asyncio.run(http(body, **kw))
    rid = resp.headers.get("X-Skirnir-Request-Id")
    events = [e for e in state.DECISIONS if e.get("request_id") == rid]
    return resp, json.loads(resp.body), list(CALLS), events


def retry_counter(reason, result):
    series = state.METRICS["counters"].get("skirnir_answer_retry_total") or {}
    return series.get((("reason", reason), ("result", result), ("role", "chat")), 0)


def retry_event(events):
    found = [e for e in events if e.get("event") == "answer_retry"]
    return found[0] if len(found) == 1 else found


def subset(entry, **want):
    return isinstance(entry, dict) and all(entry.get(k) == v for k, v in want.items())


GOOD = {BIG: (200, chat_answer("Hello from big")), MID: (200, chat_answer("Hello from mid")),
        SMALL: (200, chat_answer("Hello from small"))}

# --- 0) The verdict ------------------------------------------------------------------------------------------------------
V = answer_check.verdict
CHAT = chat()
check("verdict: a text answer is good", V("/api/chat", CHAT, chat_answer("Hi")) is None)
check("verdict: empty text -> empty", V("/api/chat", CHAT, chat_answer("")) == answer_check.EMPTY)
check("verdict: whitespace only -> empty", V("/api/chat", CHAT, chat_answer(" \n\t ")) == answer_check.EMPTY)
check("verdict: no content key -> empty", V("/api/chat", CHAT, {"message": {"role": "assistant"}, "done": True}) == answer_check.EMPTY)
check("verdict: empty text with thinking -> thinking_only",
      V("/api/chat", CHAT, chat_answer("", thinking="Let me think.")) == answer_check.THINKING_ONLY)
check("verdict: empty text with blank thinking -> empty", V("/api/chat", CHAT, chat_answer("", thinking="  ")) == answer_check.EMPTY)
check("verdict: thinking and text -> good", V("/api/chat", CHAT, chat_answer("Hi", thinking="Let me think.")) is None)
CALL = [{"function": {"name": "set_light", "arguments": {"room": "kitchen"}}}]
check("verdict: a tool call without text is good", V("/api/chat", CHAT, chat_answer("", tool_calls=CALL)) is None)
check("verdict: lost tool call -> toolcall_lost", V("/api/chat", CHAT, chat_answer("<tool>x</tool>"), lost=True) == answer_check.TOOLCALL_LOST)
check("verdict: a tool call in tool_calls is never lost", V("/api/chat", CHAT, chat_answer("", tool_calls=CALL), lost=True) is None)
GEN = {"model": "chat:latest", "prompt": "Hello", "stream": False}
check("verdict: generate with text is good", V("/api/generate", GEN, generate_answer("Hi")) is None)
check("verdict: generate empty -> empty", V("/api/generate", GEN, generate_answer("")) == answer_check.EMPTY)
check("verdict: generate thinking only -> thinking_only",
      V("/api/generate", GEN, generate_answer("", thinking="Hmm.")) == answer_check.THINKING_ONLY)
check("left alone: a chat without messages (Ollama's load call)",
      V("/api/chat", {"model": "chat:latest", "messages": []}, chat_answer("", done_reason="load")) is None)
check("left alone: a generate without prompt (load call)", V("/api/generate", {"model": "chat:latest"}, generate_answer("")) is None)
check("left alone: done_reason load", V("/api/chat", CHAT, chat_answer("", done_reason="load")) is None)
check("left alone: done_reason unload", V("/api/chat", CHAT, chat_answer("", done_reason="unload")) is None)
check("left alone: num_predict 0", V("/api/chat", chat(options={"num_predict": 0}), chat_answer("")) is None)
check("judged: num_predict false is no limit of 0", V("/api/chat", chat(options={"num_predict": False}), chat_answer("")) == answer_check.EMPTY)
check("judged: done_reason length (the hidden thinking used the limit)",
      V("/api/chat", CHAT, chat_answer("", done_reason="length")) == answer_check.EMPTY)
check("left alone: embeddings", V("/api/embed", {"model": "chat:latest", "input": "x"}, {"embeddings": []}) is None)
check("left alone: not a dict", V("/api/chat", CHAT, ["x"]) is None)
check("left alone: a chat answer without message", V("/api/chat", CHAT, {"done": True}) is None)

# --- 1) Default off: the empty answer goes back as before -------------------------------------------------------------
use_role(retry=False)
resp, body, calls, events = send(chat(), {**GOOD, BIG: (200, chat_answer(""))})
check("role off: one call, the empty answer goes back as before", calls == [("gpu-a", BIG, "/api/chat")]
      and resp.status == 200 and body["message"]["content"] == "", f"{calls} {resp.status}")
check("role off: no verdict, no retry header, no journal event", "X-Skirnir-Answer-Check" not in resp.headers
      and "X-Skirnir-Retry" not in resp.headers and retry_event(events) == [], str(dict(resp.headers)))

# --- 2) An empty answer is retried on the later tier, on the same node -------------------------------------------------
use_role()
before = retry_counter("empty", "retried")
resp, body, calls, events = send(chat(routing={}), {**GOOD, BIG: (200, chat_answer(""))})
check("empty answer: the first model, then the later tier's model on the same node (healthy, eligible again)",
      calls == [("gpu-a", BIG, "/api/chat"), ("gpu-a", MID, "/api/chat")], str(calls))
check("the client gets the later model's answer", resp.status == 200 and body["message"]["content"] == "Hello from mid"
      and body["model"] == "chat:latest", f"{resp.status} {body.get('message')}")
check("header X-Skirnir-Retry names the failed answer's code; model and tier are the retry's",
      resp.headers.get("X-Skirnir-Retry") == "empty" and resp.headers["X-Skirnir-Model"] == MID
      and resp.headers["X-Skirnir-Tier"] == "1" and "X-Skirnir-Answer-Check" not in resp.headers, str(dict(resp.headers)))
routing = body.get("routing") or {}
check("routing block: retry, and the failed tier skipped with reason answer_retry",
      routing.get("retry") == "empty" and "answer_check" not in routing
      and {"tier": 0, "model": BIG, "ctx": 32768, "reason": answer_check.SKIPPED} in routing.get("skipped", []), str(routing))
routes = [e for e in events if e.get("event") == "route"]
check("journal: two route events, the second marked as the retry", len(routes) == 2 and "retry" not in routes[0]
      and routes[1].get("retry") == "empty" and routes[1]["model"] == MID, str(routes))
check("journal: one answer_retry event with the failed and the serving tier", subset(
    retry_event(events), reason="empty", result="retried", tier=0, model=BIG, node="gpu-a", retry_tier=1, retry_model=MID,
    retry_node="gpu-a", role="chat"), str(retry_event(events)))
check("metric: skirnir_answer_retry_total{reason=empty, result=retried}", retry_counter("empty", "retried") == before + 1)
check("metric: the journal event is counted in skirnir_events_total too",
      any(dict(k).get("event") == "answer_retry" for k in state.METRICS["counters"].get("skirnir_events_total") or {}))

# --- 3) Only thinking, a lost tool call, /api/generate ------------------------------------------------------------------
resp, body, calls, events = send(chat(), {**GOOD, BIG: (200, chat_answer("", thinking="I should greet."))})
check("thinking only: retried, X-Skirnir-Retry thinking_only", len(calls) == 2 and body["message"]["content"] == "Hello from mid"
      and resp.headers.get("X-Skirnir-Retry") == "thinking_only"
      and subset(retry_event(events), reason="thinking_only", result="retried"), f"{calls} {dict(resp.headers)}")
lost = chat_answer('<tool>call unknown_tool {"room": "kitchen"}</tool>')
mid_call = chat_answer("", tool_calls=CALL)
resp, body, calls, events = send(chat(tools=TOOLS), {**GOOD, BIG: (200, lost), MID: (200, mid_call)})
check("lost tool call: retried, the later model's tool call reaches the client",
      len(calls) == 2 and body["message"].get("tool_calls") == CALL and resp.headers.get("X-Skirnir-Retry") == "toolcall_lost",
      f"{calls} {body.get('message')}")
check("lost tool call: the existing toolcall_lost event stays", any(e.get("event") == "toolcall_lost" for e in events))
lifted = chat_answer('{"name": "set_light", "arguments": {"room": "kitchen"}}')
resp, body, calls, events = send(chat(tools=TOOLS), {**GOOD, BIG: (200, lifted)})
check("a call the rescue lifts is no failure: one call, the rescued call goes back",
      calls == [("gpu-a", BIG, "/api/chat")] and (body["message"].get("tool_calls") or [{}])[0].get("function", {}).get("name") == "set_light"
      and "X-Skirnir-Retry" not in resp.headers, f"{calls} {body.get('message')}")
gen_answers = {BIG: (200, generate_answer("")), MID: (200, generate_answer("Hello from mid")), SMALL: (200, generate_answer("x"))}
resp, body, calls, events = send({"model": "chat:latest", "prompt": "Hello", "stream": False}, gen_answers, path="/api/generate")
check("/api/generate: an empty response is retried too", calls == [("gpu-a", BIG, "/api/generate"), ("gpu-a", MID, "/api/generate")]
      and body["response"] == "Hello from mid" and resp.headers.get("X-Skirnir-Retry") == "empty", f"{calls} {body}")

# --- 4) The retry fails too: its answer goes back, no second retry -------------------------------------------------------
before = retry_counter("empty", "bad_again")
resp, body, calls, events = send(chat(), {**GOOD, BIG: (200, chat_answer("")), MID: (200, chat_answer("", thinking="Hmm."))})
check("retry fails too: two calls only (no second retry to the small tier)", len(calls) == 2, str(calls))
check("retry fails too: its answer goes back with both facts",
      body["message"]["content"] == "" and body["message"].get("thinking") == "Hmm."
      and resp.headers.get("X-Skirnir-Retry") == "empty" and resp.headers.get("X-Skirnir-Answer-Check") == "thinking_only",
      str(dict(resp.headers)))
check("retry fails too: result bad_again in journal and metric", subset(retry_event(events), result="bad_again")
      and retry_counter("empty", "bad_again") == before + 1, str(retry_event(events)))

# --- 5) A node error on the retry moves on to the next later tier --------------------------------------------------------
resp, body, calls, events = send(chat(), {**GOOD, BIG: (200, chat_answer("")), MID: (500, {"error": "runner crashed"})})
check("retry's node fails before the first byte: the next later tier answers",
      calls == [("gpu-a", BIG, "/api/chat"), ("gpu-a", MID, "/api/chat"), ("gpu-b", SMALL, "/api/chat")]
      and body["message"]["content"] == "Hello from small", str(calls))
check("... and the journal names the tier that served the retry", subset(
    retry_event(events), result="retried", retry_model=SMALL, retry_node="gpu-b", retry_tier=2), str(retry_event(events)))

# --- 6) The first answer goes back: no later tier, the retry ends in an error -------------------------------------------
use_role(tiers=[BIG_TIER, dict(BIG_TIER, num_ctx=16384)])
before = retry_counter("empty", "no_tier")
resp, body, calls, events = send(chat(), {**GOOD, BIG: (200, chat_answer(""))})
check("no later tier with another model: one call, the first answer goes back", calls == [("gpu-a", BIG, "/api/chat")]
      and resp.status == 200 and body["message"]["content"] == "", f"{calls} {resp.status}")
check("... with its verdict and without a retry header", resp.headers.get("X-Skirnir-Answer-Check") == "empty"
      and "X-Skirnir-Retry" not in resp.headers, str(dict(resp.headers)))
check("... result no_tier in journal and metric", subset(retry_event(events), result="no_tier", model=BIG)
      and "retry_model" not in retry_event(events) and retry_counter("empty", "no_tier") == before + 1, str(retry_event(events)))
use_role()
before = retry_counter("empty", "retry_failed")
resp, body, calls, events = send(chat(), {**GOOD, BIG: (200, chat_answer("")), MID: (400, {"error": "invalid option"})})
check("the retry ends in an error status: the first answer goes back, not the error",
      len(calls) == 2 and resp.status == 200 and body["message"]["content"] == ""
      and resp.headers["X-Skirnir-Model"] == BIG and resp.headers.get("X-Skirnir-Answer-Check") == "empty", f"{calls} {resp.status}")
check("... result retry_failed in journal and metric", subset(retry_event(events), result="retry_failed", retry_model=MID)
      and retry_counter("empty", "retry_failed") == before + 1, str(retry_event(events)))
resp, body, calls, events = send(chat(), {**GOOD, BIG: (200, chat_answer("")), MID: (200, ABORT)})
check("the retry's connection breaks while its body is read: the first answer goes back, not a 502",
      len(calls) == 2 and resp.status == 200 and body["message"]["content"] == "" and resp.headers["X-Skirnir-Model"] == BIG
      and subset(retry_event(events), result="retry_failed"), f"{calls} {resp.status}")
use_role(retry=False)
fleet()
ANSWERS.clear()
ANSWERS.update({**GOOD, BIG: (200, ABORT)})
try:
    asyncio.run(http(chat()))
    aborted = "returned"
except proxy.web.HTTPBadGateway:  # exception-ok: the unchanged path outside a retry ends the handler with aiohttp's 502
    aborted = "502"
check("outside a retry a broken body still ends with aiohttp's 502 as before", aborted == "502", aborted)
use_role()

# --- 7) The OpenAI form and cloud tiers ----------------------------------------------------------------------------------
resp, body, calls, events = send(chat(), {**GOOD, BIG: (200, chat_answer(""))}, shape=OpenAIChatShape(False), err=openai_error)
check("OpenAI form: the retried answer is translated", len(calls) == 2
      and body["choices"][0]["message"]["content"] == "Hello from mid" and resp.headers.get("X-Skirnir-Retry") == "empty",
      str(body)[:200])
use_role(tiers=[BIG_TIER, CLOUD_TIER])
resp, body, calls, events = send(chat(), {**GOOD, BIG: (200, chat_answer("")), CLOUD_MODEL: (200, chat_answer("Hello from the cloud"))})
check("a cloud tier as the retry", calls == [("gpu-a", BIG, "/api/chat"), (CLOUD_NAME, CLOUD_MODEL, "/api/chat")]
      and body["message"]["content"] == "Hello from the cloud" and resp.headers.get("X-Skirnir-Retry") == "empty", str(calls))
use_role(tiers=[CLOUD_TIER, SMALL_TIER], latency_first=False)
resp, body, calls, events = send(chat(), {**GOOD, CLOUD_MODEL: (200, chat_answer(""))})
check("an empty cloud answer is judged and retried on the local tier",
      calls == [(CLOUD_NAME, CLOUD_MODEL, "/api/chat"), ("gpu-b", SMALL, "/api/chat")]
      and body["message"]["content"] == "Hello from small" and subset(retry_event(events), node=CLOUD_NAME, retry_node="gpu-b"),
      str(calls))
# Rejected cases at the cloud boundary (B6): a retry takes no path the first attempt could not take
use_role(tiers=[BIG_TIER, CLOUD_TIER])
open_request, open_provider = cloud.request_block_reason, cloud.provider_block_reason
cloud.request_block_reason = lambda req, body, client: "data class personal is not allowed in the cloud"
resp, body, calls, events = send(chat(), {**GOOD, BIG: (200, chat_answer("")), CLOUD_MODEL: (200, chat_answer("leaked"))})
check("rejected: a request kept local by its data class is not retried on the cloud tier",
      calls == [("gpu-a", BIG, "/api/chat")] and body["message"]["content"] == "" and subset(retry_event(events), result="no_tier"),
      f"{calls} {retry_event(events)}")
cloud.request_block_reason = open_request
cloud.provider_block_reason = lambda tier, req=None: "cloud provider synthetic: monthly budget exhausted"
resp, body, calls, events = send(chat(), {**GOOD, BIG: (200, chat_answer("")), CLOUD_MODEL: (200, chat_answer("leaked"))})
check("rejected: a provider the guards block (budget) is not reached by a retry",
      calls == [("gpu-a", BIG, "/api/chat")] and subset(retry_event(events), result="no_tier"), f"{calls} {retry_event(events)}")
cloud.provider_block_reason = open_provider
use_role(tiers=[BIG_TIER, MID_TIER])
fleet()
state.NODES["gpu-a"].models = {BIG}           # the later model only on a sleeping node: a retry wakes nothing
sleeping = node("gpu-c", {MID})
sleeping.state = "offline"
state.NODES["gpu-c"] = sleeping
woken = []
real_wakeable, proxy.scheduler.wakeable_for = proxy.scheduler.wakeable_for, lambda tiers: (woken.append(tiers), sleeping)[1]
ANSWERS.clear()
ANSWERS.update({**GOOD, BIG: (200, chat_answer(""))})
CALLS.clear()
resp = asyncio.run(http(chat()))
proxy.scheduler.wakeable_for = real_wakeable
check("rejected: a retry wakes no node (the first answer goes back instead)",
      woken == [] and CALLS == [("gpu-a", BIG, "/api/chat")] and json.loads(resp.body)["message"]["content"] == "",
      f"woken={len(woken)} {CALLS}")

# --- 8) Left alone: streamed, embeddings, concrete models, memory retain ------------------------------------------------
use_role()


def relay(r, body, path="/api/chat", req=None):
    raw = make_mocked_request("POST", path, headers={"Content-Type": "application/json"})
    a, _b = fleet()
    return proxy._Relay(raw, path, body, r, BIG_TIER, 32768, a, 0, None, req or request.Routing.fresh())


ROLE = state.CFG.roles["chat:latest"]
check("relay: a role request that is not streamed is judged", relay(ROLE, chat()).check_answer is True)
check("relay: a streamed request is not judged", relay(ROLE, chat(stream=True)).check_answer is False)
check("relay: a request without stream key streams (Ollama's default), not judged",
      relay(ROLE, {k: v for k, v in chat().items() if k != "stream"}).check_answer is False)
check("relay: embeddings are not judged", relay(ROLE, {"model": "chat:latest", "input": "x"}, "/api/embed").check_answer is False)
check("relay: role off is not judged", relay(dict(ROLE, answer_retry=False), chat()).check_answer is False)
check("relay: a concrete model is not judged", relay({"name": BIG, "exposed": BIG, "answer_retry": True}, chat()).check_answer is False)


class NoCapture:
    def __init__(self, request_, req, body):
        pass


real_capture, memory.Capture = memory.Capture, NoCapture
req = request.Routing.fresh()
req.memory = {"retain": True, "recall": False, "event_id": "evt-1"}
check("relay: an answer memory retains is not judged (it would be persisted twice)", relay(ROLE, chat(), req=req).check_answer is False)
memory.Capture = real_capture
state.CFG.expose_concrete = True
state.CFG.answer_retry = True
resp, body, calls, events = send({**chat(), "model": BIG}, {**GOOD, BIG: (200, chat_answer(""))})
check("HTTP: a request for a concrete model is not retried, also with the global switch on",
      calls == [("gpu-a", BIG, "/api/chat")] and "X-Skirnir-Answer-Check" not in resp.headers, f"{calls} {resp.status}")
state.CFG.answer_retry = False

# --- 10) Structured answers (router 0.56.0, ADR-0171) --------------------------------------------------------------------
SC = schema_check.verdict
PERSON = {"type": "object", "required": ["name", "age"], "additionalProperties": False,
          "properties": {"name": {"type": "string", "minLength": 1}, "age": {"type": "integer", "minimum": 0},
                         "tags": {"type": "array", "items": {"type": "string"}, "maxItems": 3},
                         "kind": {"enum": ["a", "b"]}}}
for text, want in (('{"name": "Ada", "age": 36}', "ok"), ('{"name": "Ada", "age": 36.0}', "ok"),
                   ('{"name": "Ada", "age": 36, "tags": ["x"], "kind": "a"}', "ok"),
                   ('{"name": "Ada"}', "mismatch"), ('{"name": "Ada", "age": "36"}', "mismatch"),
                   ('{"name": "Ada", "age": 36.5}', "mismatch"), ('{"name": "Ada", "age": -1}', "mismatch"),
                   ('{"name": "", "age": 1}', "mismatch"), ('{"name": "Ada", "age": 1, "extra": 1}', "mismatch"),
                   ('{"name": "Ada", "age": 1, "tags": [1]}', "mismatch"),
                   ('{"name": "Ada", "age": 1, "tags": ["a", "b", "c", "d"]}', "mismatch"),
                   ('{"name": "Ada", "age": 1, "kind": "c"}', "mismatch"), ('{"name": "Ada", "age": true}', "mismatch"),
                   ('[1, 2]', "mismatch"), ('Sure! {"name": "Ada", "age": 36}', "mismatch"),
                   ('```json\n{"name": "Ada", "age": 36}\n```', "mismatch"), ('{"name": "Ada", "age": NaN}', "mismatch")):
    check(f"schema: {text[:40]!r} -> {want}", SC(PERSON, text) == want, SC(PERSON, text))
check("format json: any JSON is good, other text is not",
      SC("json", '[1, "x"]') == "ok" and SC("json", '"plain"') == "ok" and SC("json", "plain") == "mismatch")
for schema, text in (({"type": "string", "pattern": "^x"}, '"y"'), ({"type": "string", "format": "email"}, '"y"'),
                     ({"$ref": "#/$defs/x", "$defs": {"x": {"type": "integer"}}}, '"y"'), ({"not": {"type": "string"}}, '"y"'),
                     ({"type": "strange"}, '"y"'), ({"type": "string", "minLength": "3"}, '"y"'), (True, "1"),
                     ({"oneOf": [{"type": "string"}, {"minLength": 1}]}, '"y"')):
    check(f"not judged, so not failed: {json.dumps(schema)[:50]}", SC(schema, text) == "ok", SC(schema, text))
check("schema false fails every value", SC({"properties": {"a": False}}, '{"a": 1}') == "mismatch")
check("a bound that is an integer beyond the float range is not judged (no OverflowError)",
      SC({"type": "number", "minimum": 10 ** 400}, "5") == "ok" and SC({"maximum": -(10 ** 400)}, "5") == "ok")
check("anyOf: failed only when no option holds", SC({"anyOf": [{"type": "string"}, {"type": "integer"}]}, "1") == "ok"
      and SC({"anyOf": [{"type": "string"}, {"type": "integer"}]}, "1.5") == "mismatch")
check("allOf: failed when one part fails", SC({"allOf": [{"type": "integer"}, {"maximum": 3}]}, "4") == "mismatch")
check("const and enum compare JSON values (1 is 1.0, true is not 1)",
      SC({"const": 1}, "1.0") == "ok" and SC({"enum": [1]}, "true") == "mismatch")
deep = {"type": "array"}
for _ in range(40):
    deep = {"type": "array", "items": deep}
check("too deep a schema is not judged (bounded walk)", SC(deep, "[" * 41 + "1" + "]" * 41) == "unknown")
wide = {"anyOf": [{"anyOf": [{"anyOf": [{"type": "string"}] * 30}] * 30}] * 30}
check("too many steps are not judged (bounded walk)", SC(wide, "1") == "unknown")
check("an answer too long to parse is not judged", SC("json", " " * (schema_check.MAX_TEXT + 1)) == "unknown")
# Review follow-up of ADR-0171: JSON the parser cannot read in full is not judged (it may well be JSON) ...
# How deep json.loads follows depends on the version: Python 3.12 stops before 3000 levels, Python 3.15 (the router
# image) parses 3000 and stops before 100,000, as its limit is the C stack. A million levels (2 MB of text, under
# MAX_TEXT) is past both.
DEEP = 1_000_000
check("nesting deeper than the parser follows is not judged, balanced or not (no crash)",
      SC("json", "[" * DEEP + "]" * DEEP) == "unknown" and SC("json", "[" * DEEP) == "unknown",
      f'{SC("json", "[" * DEEP + "]" * DEEP)} {SC("json", "[" * DEEP)}')
check("nesting the parser follows is judged by the walk, which stops at its depth: valid JSON, not failed",
      SC("json", "[" * 3000 + "]" * 3000) in ("ok", "unknown")
      and SC({"type": "array"}, "[" * 3000 + "]" * 3000) in ("ok", "unknown"), SC("json", "[" * 3000 + "]" * 3000))
LONG_INT = "9" * (sys.get_int_max_str_digits() + 1)
check("an integer longer than Python converts is JSON, not judged",
      SC("json", '{"n": ' + LONG_INT + "}") == "unknown" and SC({"type": "object"}, '{"n": -' + LONG_INT + "}") == "unknown",
      SC("json", '{"n": ' + LONG_INT + "}"))
check("an integer at the conversion limit is judged as usual", SC({"type": "integer"}, LONG_INT[1:]) == "ok"
      and SC({"type": "integer"}, "-" + LONG_INT[1:]) == "ok" and SC({"type": "string"}, LONG_INT[1:]) == "mismatch")
check("a number past the float range (1e400) is not judged", SC({"type": "integer"}, "1e400") == "unknown"
      and SC({"items": {"maximum": 1}}, "[1e400]") == "unknown", SC({"type": "integer"}, "1e400"))
# ... a keyword it does not judge changes what a known rule covers ...
for schema, text, want in (
        ({"type": "array", "prefixItems": [{"type": "string"}, {"type": "integer"}], "items": False}, '["a", 1]', "ok"),
        ({"type": "array", "prefixItems": [{"type": "string"}, {"type": "integer"}], "items": False}, '["a", 1, 2]', "mismatch"),
        ({"prefixItems": [{"type": "string"}], "items": {"type": "integer"}}, '["a", 1, 2]', "ok"),
        ({"prefixItems": [{"type": "string"}], "items": {"type": "integer"}}, '["a", 1, "b"]', "mismatch"),
        ({"prefixItems": {"type": "string"}, "items": False}, '["a"]', "ok"),
        ({"type": "object", "patternProperties": {"^x-": {"type": "integer"}}, "additionalProperties": False}, '{"x-a": 1}', "ok"),
        ({"type": "object", "patternProperties": {"^x-": {}}, "properties": {"a": {"type": "string"}},
          "additionalProperties": False}, '{"a": 1}', "mismatch"),
        ({"type": "string", "nullable": True}, "null", "ok"), ({"type": "string", "nullable": True}, "1", "mismatch"),
        ({"enum": ["a"], "nullable": True}, "null", "ok"), ({"type": "string", "nullable": False}, "null", "mismatch")):
    check(f"keywords: {json.dumps(schema)[:70]} with {text} -> {want}", SC(schema, text) == want, SC(schema, text))
# ... and the bounds hold the work, not only the visits (TM-08)
check("a type list with an entry that is no name is not judged (no crash)", SC({"type": [{}]}, "1") == "ok"
      and SC({"type": [["string"]]}, '"a"') == "ok")
for name, schema, text in (
        ("a long enum", {"type": "array", "items": {"enum": [f"v{i}" for i in range(5000)]}}, json.dumps(["v4999"] * 50)),
        ("a long required list", {"type": "array", "items": {"required": [0] * 5000}}, json.dumps([{"a": 1}] * 50)),
        ("many properties the value lacks", {"properties": {f"p{i}": {} for i in range(20000)}},
         json.dumps({f"q{i}": 0 for i in range(20000)})),
        ("a long type list", {"type": ["string"] * 20000}, '"a"'),
        ("a deep const", {"const": json.loads("[" * 600 + "]" * 600)}, "[" * 600 + "]" * 600),
        ("a large const", {"const": [0] * 20000}, json.dumps([0] * 20000))):
    check(f"bounded: {name} is not judged", SC(schema, text) == "unknown", SC(schema, text))


class CountingWalk(schema_check._Walk):
    visits = 0

    def check(self, value, schema, depth):
        CountingWalk.visits += 1
        return super().check(value, schema, depth)


walk = CountingWalk()
walk.check(json.loads(json.dumps([0] * 50000)), {"items": {"type": "integer"}}, 0)
check("bounded: the walk stops visiting at its step bound", walk.unjudged and CountingWalk.visits <= schema_check.MAX_STEPS + 1,
      str(CountingWalk.visits))
SCHEMA_CHAT = chat(format=PERSON)
check("verdict: a matching structured answer is good", V("/api/chat", SCHEMA_CHAT, chat_answer('{"name": "Ada", "age": 36}')) is None)
check("verdict: a structured answer breaking the schema -> format_invalid",
      V("/api/chat", SCHEMA_CHAT, chat_answer('{"name": "Ada"}')) == answer_check.FORMAT_INVALID)
check("verdict: format json and prose -> format_invalid",
      V("/api/generate", {**GEN, "format": "json"}, generate_answer("Here you go")) == answer_check.FORMAT_INVALID)
check("verdict: empty stays empty with a format", V("/api/chat", SCHEMA_CHAT, chat_answer("")) == answer_check.EMPTY)
check("verdict: without format prose is good", V("/api/chat", CHAT, chat_answer("Here you go")) is None)
check("verdict: an unknown format value is not judged", V("/api/chat", chat(format="yaml"), chat_answer("a: 1")) is None)
check("verdict: a tool call beside a format is not judged against it",
      V("/api/chat", SCHEMA_CHAT, chat_answer("not json", tool_calls=CALL)) is None)
check("verdict: an answer the token limit cut is not judged against its format",
      V("/api/chat", SCHEMA_CHAT, chat_answer('{"name": "Ad', done_reason="length")) is None
      and V("/api/generate", {**GEN, "format": "json"}, generate_answer("Here is", done_reason="length")) is None)
check("verdict: an empty answer the token limit cut is still empty",
      V("/api/chat", SCHEMA_CHAT, chat_answer("", done_reason="length")) == answer_check.EMPTY)
check("verdict: a target that did not get the format is not judged against it",
      V("/api/chat", SCHEMA_CHAT, chat_answer("```json\n{}\n```"), format_sent=False) is None
      and V("/api/chat", SCHEMA_CHAT, chat_answer(""), format_sent=False) == answer_check.EMPTY)
TUPLE = {"type": "object", "required": ["pair"], "additionalProperties": False,
         "properties": {"pair": {"type": "array", "prefixItems": [{"type": "string"}, {"type": "integer"}], "items": False}}}
OA_TUPLE = openai_api.oa_chat_to_native({"model": "chat:latest", "messages": [{"role": "user", "content": "Hello"}],
                                         "response_format": {"type": "json_schema", "json_schema": {"name": "p", "schema": TUPLE}}})
check("verdict: a /v1 json_schema with prefixItems, answered by a valid tuple, is good",
      OA_TUPLE.get("format") == TUPLE and V("/api/chat", OA_TUPLE, chat_answer('{"pair": ["a", 1]}')) is None
      and V("/api/chat", OA_TUPLE, chat_answer('{"pair": ["a", 1, 2]}')) == answer_check.FORMAT_INVALID, str(OA_TUPLE.get("format")))
check("cloud: the OpenAI adapter carries the format, the Anthropic adapter does not",
      cloud.carries_format(state.CLOUD["synthetic"])
      and not cloud.carries_format(cloud.CloudTarget("other", {"kind": "anthropic", "base_url": "https://provider.invalid/"})))
use_role(tiers=TIERS)
before = retry_counter("format_invalid", "retried")
resp, body, calls, events = send(chat(format=PERSON), {**GOOD, BIG: (200, chat_answer('{"name": "Ada"}')),
                                                       MID: (200, chat_answer('{"name": "Ada", "age": 36}'))})
check("format_invalid: retried on the later tier, which gets the same format",
      [c[1] for c in calls] == [BIG, MID] and json.loads(body["message"]["content"]) == {"name": "Ada", "age": 36}
      and resp.headers.get("X-Skirnir-Retry") == "format_invalid", f"{calls} {body.get('message')}")
check("format_invalid: journal and metric", subset(retry_event(events), reason="format_invalid", result="retried")
      and retry_counter("format_invalid", "retried") == before + 1, str(retry_event(events)))
resp, body, calls, events = send(chat(format=PERSON), {**GOOD, BIG: (200, chat_answer('{"name": "Ada"}')),
                                                       MID: (200, chat_answer("not json"))})
check("format_invalid twice: the retry's answer goes back with its code, no third call",
      len(calls) == 2 and body["message"]["content"] == "not json"
      and resp.headers.get("X-Skirnir-Answer-Check") == "format_invalid"
      and subset(retry_event(events), reason="format_invalid", result="bad_again"), f"{calls} {dict(resp.headers)}")
oa = openai_api.oa_chat_to_native({"model": "chat:latest", "messages": [{"role": "user", "content": "Hello"}],
                                   "response_format": {"type": "json_schema", "json_schema": {"name": "p", "schema": PERSON}}})
resp, body, calls, events = send(oa, {**GOOD, BIG: (200, chat_answer("```json\n{}\n```")),
                                      MID: (200, chat_answer('{"name": "Bo", "age": 7}'))},
                                 shape=OpenAIChatShape(False), err=openai_error)
check("OpenAI form: response_format json_schema becomes the format; a fenced answer is retried, the good one translated",
      oa.get("format") == PERSON and len(calls) == 2
      and json.loads(body["choices"][0]["message"]["content"]) == {"name": "Bo", "age": 7}, str(body)[:200])
oa = openai_api.oa_chat_to_native({"model": "chat:latest", "messages": [{"role": "user", "content": "Hello"}],
                                   "response_format": {"type": "json_object"}})
resp, body, calls, events = send(oa, {**GOOD, BIG: (200, chat_answer("Sure: {}")), MID: (200, chat_answer("{}"))},
                                 shape=OpenAIChatShape(False), err=openai_error)
check("OpenAI form: response_format json_object asks for JSON; prose is retried",
      oa.get("format") == "json" and len(calls) == 2 and body["choices"][0]["message"]["content"] == "{}", str(body)[:200])
resp, body, calls, events = send(chat(format=PERSON, options={"num_predict": 8}),
                                 {**GOOD, BIG: (200, chat_answer('{"name": "Ad', done_reason="length"))})
check("truncated: an answer the token limit cut goes back unjudged, no retry with the same limit",
      calls == [("gpu-a", BIG, "/api/chat")] and "X-Skirnir-Answer-Check" not in resp.headers
      and body.get("done_reason") == "length", f"{calls} {dict(resp.headers)}")
ANTHROPIC_MODEL = "synthetic-anthropic-chat"
state.CLOUD["anthropic"] = cloud.CloudTarget("anthropic", {"kind": "anthropic", "base_url": "https://provider.invalid/"})
ANTHROPIC_TIER = {"model": ANTHROPIC_MODEL, "num_ctx": 131072, "busy_ok": False, "cloud": "anthropic"}
use_role(tiers=[ANTHROPIC_TIER, SMALL_TIER], latency_first=False)
resp, body, calls, events = send(chat(format=PERSON), {**GOOD, ANTHROPIC_MODEL: (200, chat_answer('```json\n{"name": "Ada"}\n```'))})
check("Anthropic tier: it never got the format, so its answer is not judged against it (no paid retry)",
      calls == [(state.CLOUD["anthropic"].name, ANTHROPIC_MODEL, "/api/chat")] and "X-Skirnir-Answer-Check" not in resp.headers,
      f"{calls} {dict(resp.headers)}")
resp, body, calls, events = send(chat(format=PERSON), {**GOOD, ANTHROPIC_MODEL: (200, chat_answer(""))})
check("Anthropic tier: an empty answer is still judged and retried", len(calls) == 2
      and resp.headers.get("X-Skirnir-Retry") == "empty", f"{calls} {dict(resp.headers)}")
use_role(tiers=[CLOUD_TIER, SMALL_TIER], latency_first=False)
resp, body, calls, events = send(chat(format=PERSON), {**GOOD, CLOUD_MODEL: (200, chat_answer("not json")),
                                                       SMALL: (200, chat_answer('{"name": "Ada", "age": 36}'))})
check("OpenAI-kind cloud tier: it got the format, so its answer is judged and retried",
      calls == [(CLOUD_NAME, CLOUD_MODEL, "/api/chat"), ("gpu-b", SMALL, "/api/chat")]
      and resp.headers.get("X-Skirnir-Retry") == "format_invalid", f"{calls} {dict(resp.headers)}")
del state.CLOUD["anthropic"]
use_role(retry=False)
resp, body, calls, events = send(chat(format=PERSON), {**GOOD, BIG: (200, chat_answer('{"name": "Ada"}'))})
check("role off: a structured answer breaking the schema goes back unjudged, as before",
      len(calls) == 1 and "X-Skirnir-Answer-Check" not in resp.headers and body["message"]["content"] == '{"name": "Ada"}')
use_role()

# --- 9) Configuration: default off, global switch with per-role override, invalid values refused ------------------------
state.CFG.roles.pop("chat:latest")   # the synthetic role is no configured role
check("default: modes.answer_retry off", state.CFG.answer_retry is False)
check("default: every role of the example configuration has the answer retry off",
      not any(r["answer_retry"] for r in state.CFG.roles.values()))
shown = config.roles_as_config()["standard"]
check("roles_as_config shows override and effective value", shown["answer_retry"] is None and shown["answer_retry_effective"] is False,
      str({k: v for k, v in shown.items() if k.startswith("answer")}))

tmp = tempfile.mkdtemp(prefix="selftest_answer_retry_")
try:
    PATH = os.path.join(tmp, "config.yaml")
    BASE = config.load_yaml(EXAMPLE)

    def load(change):
        raw = copy.deepcopy(BASE)
        change(raw)
        with open(PATH, "w", encoding="utf-8") as f:
            yaml.safe_dump(raw, f, allow_unicode=True)
        return config.Config.load(PATH, use_overrides=False)

    cfg = load(lambda raw: raw["modes"].pop("answer_retry"))
    check("without modes.answer_retry the configuration loads, off", not failed(cfg) and cfg.answer_retry is False)

    def global_on_code_off(raw):
        raw["modes"]["answer_retry"] = True
        raw["roles"]["code"]["answer_retry"] = False

    cfg = load(global_on_code_off)
    check("global on, roles.code.answer_retry false: on for the others, off for code",
          not failed(cfg) and cfg.roles["standard:latest"]["answer_retry"] and not cfg.roles["code:latest"]["answer_retry"])
    cfg = load(lambda raw: raw["roles"]["code"].__setitem__("answer_retry", True))
    check("global off, roles.code.answer_retry true: on for code only",
          not failed(cfg) and cfg.roles["code:latest"]["answer_retry"] and not cfg.roles["standard:latest"]["answer_retry"])
    for change, where in ((lambda raw: raw["modes"].__setitem__("answer_retry", "yes"), "modes.answer_retry"),
                          (lambda raw: raw["modes"].__setitem__("answer_retry", {"enabled": True}), "modes.answer_retry"),
                          (lambda raw: raw["roles"]["code"].__setitem__("answer_retry", 1), "roles.code.answer_retry")):
        cfg = load(change)
        check(f"refused: {where}", failed(cfg) and cfg.status == 400 and where in cfg.message, getattr(cfg, "message", "loaded"))
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print(f"\n{len(FAILS)} FAIL" if FAILS else "\nall PASS")
sys.exit(1 if FAILS else 0)
