"""OpenAI-compatible /v1 translated to the native Ollama API."""

import json
import re
import secrets
import time

from aiohttp import web

from . import anthropic_api, proxy, reasoning, state, values
from .common import name_tool_results, openai_error, parse_tool_args, read_json, tool_call_ref
from .outcome import failed, invalid
from .shape import Shape


def oa_id(prefix):
    return f"{prefix}-{secrets.token_hex(12)}"


def oa_tool_calls(native):
    """Ollama message.tool_calls (arguments als Objekt) -> OpenAI (arguments als JSON-String, id, type)."""
    out = []
    for i, tc in enumerate(native or []):
        fn = tc.get("function") or {}
        args = fn.get("arguments", {})
        if not isinstance(args, str):
            args = json.dumps(args, ensure_ascii=False)
        out.append({"id": tc.get("id") or oa_id("call"), "index": tc.get("index", i), "type": "function",
                    "function": {"name": fn.get("name", ""), "arguments": args}})
    return out


def oa_finish(j, has_tools):
    if has_tools:
        return "tool_calls"
    return "length" if j.get("done_reason") == "length" else "stop"


def oa_usage(j):
    p = int(j.get("prompt_eval_count") or 0)
    c = int(j.get("eval_count") or 0)
    return {"prompt_tokens": p, "completion_tokens": c, "total_tokens": p + c}


def oa_messages_to_native(msgs):
    """OpenAI chat messages -> Ollama messages. A tool call keeps its `id` and a tool result its `tool_call_id`, and a
    tool result without `name` takes the name of the call with the same ID (`common.name_tool_results`, by ID only, as
    on /v1/messages and /v1/responses): some Ollama renderers refuse a tool message with neither (router 0.78.0,
    ADR-0217; before, the IDs passed only with a managed session and the name only when the client sent it)."""
    out = []
    for m in msgs or []:
        if not isinstance(m, dict):
            continue
        n = {"role": m.get("role", "user")}
        content = m.get("content")
        if isinstance(content, list):   # Content parts: join text, pass data-URL images as Base64
            texts, images = [], []
            for part in content:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "text":
                    texts.append(part.get("text", ""))
                elif part.get("type") == "image_url":
                    url = (part.get("image_url") or {}).get("url", "") if isinstance(part.get("image_url"), dict) else str(part.get("image_url", ""))
                    if url.startswith("data:") and "," in url:
                        images.append(url.split(",", 1)[1])
            n["content"] = "".join(texts)
            if images:
                n["images"] = images
        else:
            n["content"] = "" if content is None else str(content)
        if m.get("tool_calls"):
            tcs = []
            for tc in m["tool_calls"] if isinstance(m["tool_calls"], list) else []:
                tc = tc if isinstance(tc, dict) else {}
                fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                call = {"function": {"name": fn.get("name", ""), "arguments": parse_tool_args(fn.get("arguments", {}))}}
                ref = tool_call_ref(tc.get("id"))
                if ref:
                    call["id"] = ref
                tcs.append(call)
            n["tool_calls"] = tcs
        if m.get("role") == "tool":
            ref = tool_call_ref(m.get("tool_call_id"))
            if isinstance(m.get("name"), str) and m["name"]:
                n["tool_name"] = m["name"]
            if ref:
                n["tool_call_id"] = ref
        out.append(n)
    return name_tool_results(out, by_position=False)


_OA_NUMBERS = (("temperature", False), ("top_p", False), ("seed", True), ("frequency_penalty", False),
               ("presence_penalty", False))


def oa_options(b):
    """Sampling parameters OpenAI -> Ollama options, or a Problem 400 for a value that is not a number (or `stop` that is
    neither text nor a list of texts). Until router 0.64.1 such a value ended in a 500."""
    o = {}
    for key, whole in _OA_NUMBERS:
        if b.get(key) is not None:
            n = values.number(b[key], key, integer=whole)
            if failed(n):
                return n
            o[key] = n
    key = "max_completion_tokens" if b.get("max_completion_tokens") is not None else "max_tokens"
    if b.get(key) is not None:
        n = values.number(b[key], key, integer=True)
        if failed(n):
            return n
        o["num_predict"] = n
    stop = b.get("stop")
    if stop:
        if isinstance(stop, str):
            o["stop"] = [stop]
        elif isinstance(stop, list) and all(isinstance(s, str) for s in stop):
            o["stop"] = list(stop)
        else:
            return invalid("stop must be text or a list of texts")
    return o


def oa_think(b):
    """The request's native `think`: its own (non-standard) `think`, else reasoning_effort ("none" = false, a level stays
    a level, ADR-0166), else the configured default. None = no wish; a Problem 400 for a value outside the scale."""
    if b.get("think") is not None:
        return reasoning.parse(b["think"])
    eff = reasoning.parse_effort(b.get("reasoning_effort"))
    if eff is not None:
        return eff
    return state.CFG.openai_default_think


def oa_format(b):
    rf = b.get("response_format")
    if not isinstance(rf, dict):
        return None
    if rf.get("type") == "json_object":
        return "json"
    if rf.get("type") == "json_schema":
        schema = (rf.get("json_schema") or {}).get("schema")
        return schema or "json"
    return None


def oa_chat_to_native(b):
    """The /v1/chat/completions body as a native /api/chat body, or a Problem 400 (a reasoning level outside the scale)."""
    think = oa_think(b)
    if failed(think):
        return think
    options = oa_options(b)
    if failed(options):
        return options
    native = {"model": b.get("model"), "messages": oa_messages_to_native(b.get("messages")),
              "stream": bool(b.get("stream", False)), "options": options}
    if b.get("tools"):
        native["tools"] = b["tools"]
    fmt = oa_format(b)
    if fmt is not None:
        native["format"] = fmt
    if think is not None:
        native["think"] = think
    if "routing" in b:
        native["routing"] = b["routing"]   # Stage 1: routing block (non-standard), router removes it again
    return native


class OpenAIChatShape(Shape):
    """Formats /api/chat answers as chat.completion or SSE chunks."""
    name = "openai"
    stream_content_type = "text/event-stream"
    reports_abort_in_stream = True   # error object as its own SSE event (stream_error)

    def __init__(self, include_usage=False):
        self.id = oa_id("chatcmpl")
        self.created = int(time.time())
        self.include_usage = include_usage
        self.saw_tools = False

    error = staticmethod(openai_error)

    def complete(self, j):
        msg = j.get("message") or {}
        tcs = oa_tool_calls(msg.get("tool_calls"))
        m = {"role": "assistant", "content": msg.get("content", "") or ("" if tcs else "")}
        if tcs:
            m["tool_calls"] = tcs
            m["content"] = msg.get("content") or None
        if msg.get("thinking"):
            m["reasoning"] = msg["thinking"]
        out = {"id": self.id, "object": "chat.completion", "created": self.created, "model": j.get("model"),
               "system_fingerprint": "fp_skirnir_router",
               "choices": [{"index": 0, "message": m, "finish_reason": oa_finish(j, bool(tcs))}],
               "usage": oa_usage(j)}
        if j.get("routing"):
            out["routing"] = j["routing"]
        return json.dumps(out, ensure_ascii=False).encode()

    def _sse(self, obj):
        return ("data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode()

    def _chunk(self, model, delta, finish=None):
        return {"id": self.id, "object": "chat.completion.chunk", "created": self.created, "model": model,
                "system_fingerprint": "fp_skirnir_router", "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}

    def chunk(self, j):
        msg = j.get("message") or {}
        out = b""
        delta = {"role": "assistant"}
        if msg.get("content"):
            delta["content"] = msg["content"]
        if msg.get("thinking"):
            delta["reasoning"] = msg["thinking"]
        tcs = oa_tool_calls(msg.get("tool_calls"))
        if tcs:
            self.saw_tools = True
            delta["tool_calls"] = tcs
        if j.get("done"):
            if len(delta) > 1:
                out += self._sse(self._chunk(j.get("model"), delta))
            fin = self._chunk(j.get("model"), {}, oa_finish(j, self.saw_tools))
            if j.get("routing"):
                fin["routing"] = j["routing"]
            out += self._sse(fin)
            if self.include_usage:
                u = self._chunk(j.get("model"), {})
                u["choices"] = []
                u["usage"] = oa_usage(j)
                out += self._sse(u)
            return out
        if len(delta) > 1:
            out += self._sse(self._chunk(j.get("model"), delta))
        return out

    def tail(self):
        return b"data: [DONE]\n\n"

    def stream_error(self, status, msg, why=None):
        """Error mid-stream (Ollama abort, node gone): OpenAI error object as separate SSE event, then [DONE]."""
        e = {"message": msg, "type": "api_error" if status >= 500 else "invalid_request_error", "param": None,
             "code": "upstream_error" if status >= 500 else None}
        return self._sse({"error": e})


class OpenAICompletionShape(OpenAIChatShape):
    """Legacy /v1/completions via /api/generate: text_completion."""

    def __init__(self, include_usage=False):
        super().__init__(include_usage)
        self.id = oa_id("cmpl")

    def complete(self, j):
        out = {"id": self.id, "object": "text_completion", "created": self.created, "model": j.get("model"),
               "system_fingerprint": "fp_skirnir_router",
               "choices": [{"index": 0, "text": j.get("response", ""), "logprobs": None, "finish_reason": oa_finish(j, False)}],
               "usage": oa_usage(j)}
        if j.get("routing"):
            out["routing"] = j["routing"]
        return json.dumps(out, ensure_ascii=False).encode()

    def chunk(self, j):
        base = {"id": self.id, "object": "text_completion", "created": self.created, "model": j.get("model"), "system_fingerprint": "fp_skirnir_router"}
        out = b""
        if j.get("response"):
            out += self._sse({**base, "choices": [{"index": 0, "text": j["response"], "logprobs": None, "finish_reason": None}]})
        if j.get("done"):
            out += self._sse({**base, "choices": [{"index": 0, "text": "", "logprobs": None, "finish_reason": oa_finish(j, False)}]})
            if self.include_usage:
                out += self._sse({**base, "choices": [], "usage": oa_usage(j)})
        return out


class OpenAIEmbedShape(Shape):
    """Formats /api/embed answers as an embeddings list; never streamed."""
    name = "openai"
    stream_content_type = "application/json"
    error = staticmethod(openai_error)

    def complete(self, j):
        embs = j.get("embeddings") or ([j["embedding"]] if j.get("embedding") else [])
        p = int(j.get("prompt_eval_count") or 0)
        out = {"object": "list", "model": j.get("model"),
               "data": [{"object": "embedding", "index": i, "embedding": e} for i, e in enumerate(embs)],
               "usage": {"prompt_tokens": p, "total_tokens": p}}
        if j.get("routing"):
            out["routing"] = j["routing"]
        return json.dumps(out).encode()

    def chunk(self, j):
        return b""

    def tail(self):
        return b""


def oa_model_entry(t):
    stamp, created = str(t.get("modified_at", ""))[:19], 0
    if ISO_SECONDS.fullmatch(stamp):
        try:
            created = int(time.mktime(time.strptime(stamp, "%Y-%m-%dT%H:%M:%S")))
        except (ValueError, OverflowError):  # exception-ok: strptime/mktime are the reference calendar check (month 13, year 9999)
            created = 0
    return {"id": t["name"], "object": "model", "created": created, "owned_by": "library"}


ISO_SECONDS = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")


async def handle_oa_models(request):
    if anthropic_api.wants_anthropic(request):   # same path, Anthropic format for Claude Code etc.
        return anthropic_api.models_response(proxy.tags_list(request))
    return web.json_response({"object": "list", "data": [oa_model_entry(t) for t in proxy.tags_list(request)]})


async def handle_oa_model(request):
    mid = request.match_info["model"]
    if anthropic_api.wants_anthropic(request):
        return anthropic_api.model_response(proxy.tags_list(request), mid)
    for t in proxy.tags_list(request):
        if t["name"] == mid or t["name"] == f"{mid}:latest":
            return web.json_response(oa_model_entry(t))
    return openai_error(404, f"model '{mid}' not found")


async def _oa_body(request):
    b = await read_json(request)
    if b is None:
        return None, openai_error(400, "invalid json")
    if not isinstance(b, dict):
        return None, openai_error(400, "body must be a json object")
    return b, None


def _include_usage(b):
    so = b.get("stream_options")
    return bool(isinstance(so, dict) and so.get("include_usage"))


async def handle_oa_chat(request):
    b, e = await _oa_body(request)
    if e:
        return e
    if not isinstance(b.get("messages"), list) or not b["messages"]:
        return openai_error(400, "messages is required")
    if isinstance(b.get("routing"), dict) and b["routing"].get("session"):
        # Do not silently drop unsupported OpenAI image/audio parts during native
        # translation: managed raw history must contain all accepted input.
        for message in b["messages"]:
            if not isinstance(message, dict):
                return openai_error(400, "managed messages must be objects")
            content = message.get("content")
            if isinstance(content, list) and any(not isinstance(part, dict) or part.get("type") != "text" for part in content):
                return openai_error(400, "managed sessions support text content only")
    native = oa_chat_to_native(b)
    if failed(native):
        return openai_error(native.status, native.message)
    return await proxy.route_request(request, "/api/chat", native, OpenAIChatShape(_include_usage(b)), openai_error)


async def handle_oa_completions(request):
    b, e = await _oa_body(request)
    if e:
        return e
    think = oa_think(b)
    if failed(think):
        return openai_error(think.status, think.message)
    prompt = b.get("prompt", "")
    if isinstance(prompt, list):
        prompt = "".join(str(p) for p in prompt)
    options = oa_options(b)
    if failed(options):
        return openai_error(options.status, options.message)
    native = {"model": b.get("model"), "prompt": str(prompt), "stream": bool(b.get("stream", False)), "options": options}
    if "routing" in b:
        native["routing"] = b["routing"]
    if b.get("suffix"):
        native["suffix"] = b["suffix"]
    if think is not None:
        native["think"] = think
    return await proxy.route_request(request, "/api/generate", native, OpenAICompletionShape(_include_usage(b)), openai_error)


async def handle_oa_embeddings(request):
    b, e = await _oa_body(request)
    if e:
        return e
    if b.get("input") is None:
        return openai_error(400, "input is required")
    native = {"model": b.get("model"), "input": b["input"], "stream": False}
    if "routing" in b:
        native["routing"] = b["routing"]
    return await proxy.route_request(request, "/api/embed", native, OpenAIEmbedShape(), openai_error)


async def handle_oa_unknown(request):
    return openai_error(404, f"{request.method} {request.path} is not supported by the router")
