"""OpenAI Responses API (POST /v1/responses) translated to the native Ollama API (ADR-0189).

Agent tools that speak only the Responses API (Codex CLI with `wire_api = "responses"`, `client.responses.create` in the
OpenAI SDKs) reach the same pipeline as every other client format: the request becomes a native /api/chat body and goes
through proxy.route_request (client authentication, grants, roles, admission, quotas, memory, cloud and privacy rules,
metrics, journal), and the answer comes back as a `response` object or as its event stream. The route adds parsing, not
a permission.

Stateless subset: the router stores no responses. What needs stored state (previous_response_id, conversation,
background, stored prompts, item references) and every tool the server would have to run itself is refused with 400, a
fixed message, a code (`Problem.kind`) and the parameter it concerns; nothing is decided from error text.

The translation is pure (no router state; the default for thinking is passed in) and is tested by
test/selftest_responses_api.py.
"""

import json
import secrets
import time
from dataclasses import dataclass

from aiohttp import web

from . import proxy, reasoning, state
from .common import openai_error, parse_tool_args, read_json
from .outcome import Problem, failed
from .shape import Shape
from .values import finite

ROLES = {"user": "user", "assistant": "assistant", "system": "system", "developer": "system"}
TEXT_PARTS = ("input_text", "output_text")
DATA_URL_BASE64 = ";base64"   # data:<media type>;base64,<data>: the only image source Ollama takes
METADATA_MAX_PAIRS, METADATA_KEY_MAX, METADATA_VALUE_MAX = 16, 64, 512   # the API's own bounds
MODEL_MAX_CHARS = 256
# Request fields that need state the router does not keep (ADR-0189): refused with the reason and what to send instead.
STATEFUL = {
    "previous_response_id": "previous_response_id is not supported: the router stores no responses; send the whole "
                            "conversation in input",
    "conversation": "conversation is not supported: the router stores no conversations; send the whole conversation in input",
    "prompt": "prompt is not supported: the router stores no prompt templates; send instructions and input",
    "context_management": "context_management is not supported: the router does not compact a conversation itself",
}
HINT_ANY_TOOL = "You must answer with a call to one of the available tools."
HINT_ONE_TOOL = "Call at most one tool in each answer."

# Codes in error.code (the request's Problem.kind) - fixed categories a client can test, never free text
UNSUPPORTED_PARAMETER = "unsupported_parameter"
UNSUPPORTED_TOOL_TYPE = "unsupported_tool_type"
UNSUPPORTED_TOOL_CHOICE = "unsupported_tool_choice"
UNSUPPORTED_INPUT_ITEM = "unsupported_input_item"
UNSUPPORTED_CONTENT = "unsupported_content"
INVALID_VALUE = "invalid_value"
INVALID_JSON = "invalid_json"
UNSUPPORTED_ENDPOINT = "unsupported_endpoint"


@dataclass(frozen=True, slots=True)
class FieldProblem(Problem):
    """A refused request field: Problem with the parameter it concerns (error.param), e.g. `tools[2].type`."""
    param: str = ""


def refuse(message, kind, param):
    return FieldProblem(400, message, kind, param)


def responses_error(status, msg, code=None, param=None):
    """OpenAI's error envelope, which the Responses API shares: message, type, param, code."""
    e = {"message": msg, "type": "invalid_request_error" if status < 500 else "api_error", "param": param, "code": code}
    return web.json_response({"error": e}, status=status)


def problem_response(problem):
    return responses_error(problem.status, problem.message, problem.kind or None, getattr(problem, "param", None) or None)


def new_id(prefix):
    return f"{prefix}_{secrets.token_hex(12)}"


# --- Request: Responses -> Ollama /api/chat ---------------------------------------------------------------------------

def _image(part, where):
    """input_image -> Base64 of a data URL, or a FieldProblem: the router fetches no URL and stores no file."""
    url = part.get("image_url")
    head, comma, data = url.partition(",") if isinstance(url, str) else ("", "", "")
    if head.startswith("data:") and head.endswith(DATA_URL_BASE64) and comma and data:
        return data
    return refuse("only images as base64 data URLs are supported (no URL, no file_id)", UNSUPPORTED_CONTENT, where)


def content_of(content, where, images_allowed):
    """Message or tool-output content -> (text, images) or a FieldProblem. A string is the text; a list holds parts:
    input_text/output_text (text), refusal (its text), input_image (data URL, only where images are allowed)."""
    if isinstance(content, str):
        return content, []
    if not isinstance(content, list):
        return refuse("content must be a string or a list of content parts", INVALID_VALUE, where)
    texts, images = [], []
    for j, part in enumerate(content):
        at = f"{where}[{j}]"
        typ = part.get("type") if isinstance(part, dict) else None
        if typ in TEXT_PARTS or typ == "refusal":
            text = part.get("text" if typ != "refusal" else "refusal")
            if not isinstance(text, str):
                return refuse("a text part needs its text as a string", INVALID_VALUE, at)
            texts.append(text)
        elif typ == "input_image" and images_allowed:
            data = _image(part, at)
            if failed(data):
                return data
            images.append(data)
        else:
            return refuse("content part type is not supported (input_text, output_text, refusal, input_image as data "
                          "URL in user input and tool output)", UNSUPPORTED_CONTENT, at)
    return "\n\n".join(texts), images


def _message(item, where):
    role = ROLES.get(item.get("role")) if isinstance(item.get("role"), str) else None
    if role is None:
        return refuse("role must be user, assistant, system or developer", INVALID_VALUE, f"{where}.role")
    got = content_of(item.get("content"), f"{where}.content", images_allowed=role == "user")
    if failed(got):
        return got
    text, images = got
    msg = {"role": role, "content": text}
    if images:
        msg["images"] = images
    return msg


def _function_call(item, where):
    name, call_id, args = item.get("name"), item.get("call_id"), item.get("arguments")
    if not isinstance(name, str) or not name:
        return refuse("a function_call needs its name", INVALID_VALUE, f"{where}.name")
    if not isinstance(call_id, str) or not call_id:
        return refuse("a function_call needs its call_id", INVALID_VALUE, f"{where}.call_id")
    if args is not None and not isinstance(args, (str, dict)):
        return refuse("function_call arguments must be a JSON string", INVALID_VALUE, f"{where}.arguments")
    return {"function": {"name": name, "arguments": parse_tool_args(args)}}


def _function_output(item, where, names, preserve_tool_ids):
    call_id = item.get("call_id")
    if call_id is not None and not isinstance(call_id, str):
        return refuse("call_id must be a string", INVALID_VALUE, f"{where}.call_id")
    if "output" not in item:
        return refuse("a function_call_output needs its output", INVALID_VALUE, f"{where}.output")
    got = content_of(item["output"], f"{where}.output", images_allowed=True)
    if failed(got):
        return got
    text, images = got
    msg = {"role": "tool", "content": text}
    name = names.get(call_id) or (item.get("name") if isinstance(item.get("name"), str) else None)
    if name:
        msg["tool_name"] = name
    if preserve_tool_ids and call_id:
        msg["tool_call_id"] = call_id
    if images:
        msg["images"] = images
    return msg


def input_to_native(items, preserve_tool_ids=False):
    """`input` (a string or a list of items) -> Ollama messages, or a FieldProblem.

    message items keep their order (developer becomes system); a function_call joins the assistant message right before
    it or starts one, so a turn with text and calls is one assistant message as on /api/chat; a function_call_output
    becomes a role=tool message whose tool_name comes from the call with the same call_id. reasoning items from earlier
    turns are not sent back to the model (as thinking on the other paths). Every other item type needs state or a tool
    the router does not have and is refused."""
    if isinstance(items, str):
        return [{"role": "user", "content": items}] if items else refuse("input must not be empty", INVALID_VALUE, "input")
    if not isinstance(items, list) or not items:
        return refuse("input must be a string or a nonempty list of items", INVALID_VALUE, "input")
    out, names = [], {}
    for i, item in enumerate(items):
        where = f"input[{i}]"
        if not isinstance(item, dict):
            return refuse("an input item must be an object", INVALID_VALUE, where)
        typ = item.get("type")
        if typ is None and "role" in item:
            typ = "message"   # EasyInputMessage: type is optional
        if typ == "message":
            msg = _message(item, where)
        elif typ == "function_call":
            call = _function_call(item, where)
            if failed(call):
                return call
            names[item["call_id"]] = item["name"]
            if out and out[-1]["role"] == "assistant":
                out[-1].setdefault("tool_calls", []).append(call)
                continue
            msg = {"role": "assistant", "content": "", "tool_calls": [call]}
        elif typ == "function_call_output":
            msg = _function_output(item, where, names, preserve_tool_ids)
        elif typ == "reasoning":
            continue
        elif typ == "item_reference":
            return refuse("item_reference is not supported: the router stores no items; send the item itself",
                          UNSUPPORTED_INPUT_ITEM, f"{where}.type")
        else:
            return refuse("input item type is not supported (message, function_call, function_call_output, reasoning)",
                          UNSUPPORTED_INPUT_ITEM, f"{where}.type")
        if failed(msg):
            return msg
        out.append(msg)
    return out


def tools_to_native(tools):
    """`tools` -> Ollama functions, or a FieldProblem. Only function tools: the router runs no tool itself (web search,
    file search, code interpreter, MCP, shell, custom grammars, tool search are the server's tools in OpenAI's API)."""
    if tools is None:
        return []
    if not isinstance(tools, list):
        return refuse("tools must be a list", INVALID_VALUE, "tools")
    out = []
    for i, t in enumerate(tools):
        if not isinstance(t, dict):
            return refuse("a tool must be an object", INVALID_VALUE, f"tools[{i}]")
        if t.get("type") != "function":
            return refuse("only function tools are supported: the router runs no server-side tools",
                          UNSUPPORTED_TOOL_TYPE, f"tools[{i}].type")
        name, params, desc = t.get("name"), t.get("parameters"), t.get("description")
        if not isinstance(name, str) or not name:
            return refuse("a function tool needs its name", INVALID_VALUE, f"tools[{i}].name")
        if params is not None and not isinstance(params, dict):
            return refuse("function parameters must be a JSON schema object", INVALID_VALUE, f"tools[{i}].parameters")
        if desc is not None and not isinstance(desc, str):
            return refuse("a function description must be a string", INVALID_VALUE, f"tools[{i}].description")
        out.append({"type": "function", "function": {"name": name, "description": desc or "",
                                                      "parameters": params or {"type": "object"}}})
    return out


def tool_choice_hint(choice, tools):
    """tool_choice -> (tools, hint) or a FieldProblem. none drops the tools; required and a named function become a
    system hint, because Ollama cannot force a call (as on the Anthropic path); auto or absent change nothing."""
    if choice is None or choice == "auto":
        return tools, ""
    if choice == "none":
        return [], ""
    if choice == "required":
        return tools, HINT_ANY_TOOL if tools else ""
    if isinstance(choice, dict) and choice.get("type") == "function":
        name = choice.get("name")
        if not isinstance(name, str) or not name:
            return refuse("tool_choice of type function needs its name", INVALID_VALUE, "tool_choice.name")
        return tools, f"You must answer with a call to the tool `{name}`." if tools else ""
    return refuse("tool_choice must be none, auto, required or a function", UNSUPPORTED_TOOL_CHOICE, "tool_choice")


def _number(b, key, low, high):
    """An optional sampling value within [low, high] (the API's ranges), or a FieldProblem. JSON may carry NaN and
    infinity (Python's parser takes them), so finiteness is checked before the range."""
    v = b.get(key)
    if v is None:
        return None
    if not finite(v) or not low <= v <= high:
        return refuse(f"{key} must be a number from {low} to {high}", INVALID_VALUE, key)
    return float(v)


def options_of(b):
    """max_output_tokens, temperature, top_p -> Ollama options, or a FieldProblem."""
    o = {}
    mot = b.get("max_output_tokens")
    if mot is not None:
        if not finite(mot) or not isinstance(mot, int) or mot < 1:
            return refuse("max_output_tokens must be a positive integer", INVALID_VALUE, "max_output_tokens")
        o["num_predict"] = mot
    for key, low, high in (("temperature", 0.0, 2.0), ("top_p", 0.0, 1.0)):
        v = _number(b, key, low, high)
        if failed(v):
            return v
        if v is not None:
            o[key] = v
    return o


def think_of(b, default_think):
    """reasoning.effort -> native think (ADR-0166 scale, as reasoning_effort on /v1/chat/completions: "none" = false, a
    level stays a level, anything else 400); absent -> the configured default (router.openai.default_think). The
    reasoning summary has no equivalent and is ignored."""
    r = b.get("reasoning")
    if r is None:
        return default_think
    if not isinstance(r, dict):
        return refuse("reasoning must be an object", INVALID_VALUE, "reasoning")
    effort = reasoning.parse_effort(r.get("effort"))
    if failed(effort):
        return refuse(f"reasoning.effort must be one of {reasoning.SCALE}", INVALID_VALUE, "reasoning.effort")
    return default_think if effort is None else effort


def format_of(b):
    """text.format -> native `format` (json_schema: the schema, json_object: "json", text or absent: None), or a
    FieldProblem."""
    text = b.get("text")
    if text is None:
        return None
    if not isinstance(text, dict):
        return refuse("text must be an object", INVALID_VALUE, "text")
    fmt = text.get("format")
    if fmt is None:
        return None
    typ = fmt.get("type") if isinstance(fmt, dict) else None
    if typ == "text":
        return None
    if typ == "json_object":
        return "json"
    if typ == "json_schema":
        if not isinstance(fmt.get("schema"), dict):
            return refuse("text.format of type json_schema needs its schema as an object", INVALID_VALUE, "text.format.schema")
        return fmt["schema"]
    return refuse("text.format type must be text, json_object or json_schema", INVALID_VALUE, "text.format.type")


def metadata_of(b):
    """metadata is echoed in the response, never sent to the model; within the API's bounds, or a FieldProblem."""
    md = b.get("metadata")
    if md is None:
        return {}
    if (not isinstance(md, dict) or len(md) > METADATA_MAX_PAIRS
            or not all(isinstance(k, str) and isinstance(v, str) and len(k) <= METADATA_KEY_MAX
                       and len(v) <= METADATA_VALUE_MAX for k, v in md.items())):
        return refuse(f"metadata must be at most {METADATA_MAX_PAIRS} string pairs (keys up to {METADATA_KEY_MAX}, "
                      f"values up to {METADATA_VALUE_MAX} characters)", INVALID_VALUE, "metadata")
    return md


def _flag(b, key):
    """An optional boolean field, or a FieldProblem."""
    v = b.get(key)
    if v is not None and not isinstance(v, bool):
        return refuse(f"{key} must be true or false", INVALID_VALUE, key)
    return v


def _check_stateless(b):
    """None when the request needs no stored state, else the FieldProblem naming the first field that does."""
    for key, message in STATEFUL.items():
        if b.get(key) is not None:
            return refuse(message, UNSUPPORTED_PARAMETER, key)
    if b.get("background") is True:
        return refuse("background is not supported: the router answers within the request", UNSUPPORTED_PARAMETER,
                      "background")
    return None


def _system_first(msgs, parts):
    """`parts` (instructions, hints) and the system messages that open the input (Codex sends its base instructions as
    a developer item) become one leading system message: chat templates expect at most one at the start. System
    messages later in the input stay where they are."""
    lead = 0
    while lead < len(msgs) and msgs[lead]["role"] == "system":
        lead += 1
    texts = [p for p in [parts[0], *(m["content"] for m in msgs[:lead]), *parts[1:]] if p]
    if not texts:
        return msgs
    return [{"role": "system", "content": "\n\n".join(texts)}] + msgs[lead:]


def translate(b, default_think=False):
    """Responses request body -> (native /api/chat body, echo) or a FieldProblem 400. `echo` holds the request fields
    the response object repeats. `store` is accepted and treated as false: nothing is stored either way (ADR-0189)."""
    model = b.get("model")
    if not isinstance(model, str) or not model or len(model) > MODEL_MAX_CHARS:
        return refuse("model is required (a role or model name)", INVALID_VALUE, "model")
    stateful = _check_stateless(b)
    if stateful is not None:
        return stateful
    for key in ("stream", "store", "background", "parallel_tool_calls"):
        if failed(flag := _flag(b, key)):
            return flag
    instructions = b.get("instructions")
    if instructions is not None and not isinstance(instructions, str):
        return refuse("instructions must be a string", INVALID_VALUE, "instructions")
    routing = b.get("routing")
    msgs = input_to_native(b.get("input"), preserve_tool_ids=isinstance(routing, dict) and bool(routing.get("session")))
    if failed(msgs):
        return msgs
    tools = tools_to_native(b.get("tools"))
    if failed(tools):
        return tools
    chosen = tool_choice_hint(b.get("tool_choice"), tools)
    if failed(chosen):
        return chosen
    tools, hint = chosen
    parallel = b.get("parallel_tool_calls")
    one_tool = HINT_ONE_TOOL if parallel is False and tools else ""
    options = options_of(b)
    if failed(options):
        return options
    think = think_of(b, default_think)
    if failed(think):
        return think
    fmt = format_of(b)
    if failed(fmt):
        return fmt
    metadata = metadata_of(b)
    if failed(metadata):
        return metadata
    native = {"model": model, "messages": _system_first(msgs, [instructions or "", hint, one_tool]),
              "stream": bool(b.get("stream")), "options": options}
    if tools:
        native["tools"] = tools
    if fmt is not None:
        native["format"] = fmt
    if think is not None:
        native["think"] = think
    if "routing" in b:
        native["routing"] = routing   # routing block (non-standard) as on the other paths; the router removes it
    return native, echo_of(b, metadata)


def echo_of(b, metadata):
    """The request fields a response object repeats, as the client sent them (validated by translate)."""
    r = b.get("reasoning") if isinstance(b.get("reasoning"), dict) else {}
    return {"instructions": b.get("instructions"), "max_output_tokens": b.get("max_output_tokens"), "metadata": metadata,
            "parallel_tool_calls": b.get("parallel_tool_calls") is not False, "previous_response_id": None,
            "reasoning": {"effort": r.get("effort"), "summary": r.get("summary")}, "store": False,
            "temperature": b.get("temperature"), "text": b.get("text") or {"format": {"type": "text"}},
            "tool_choice": b.get("tool_choice") if b.get("tool_choice") is not None else "auto",
            "tools": b.get("tools") or [], "top_p": b.get("top_p"), "truncation": "disabled"}


# --- Response: Ollama -> Responses ------------------------------------------------------------------------------------

def usage_of(j):
    """Ollama counters -> usage. Ollama counts thinking inside eval_count and caches nothing it reports: both details
    are 0."""
    p, c = int(j.get("prompt_eval_count") or 0), int(j.get("eval_count") or 0)
    return {"input_tokens": p, "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0},
            "output_tokens": c, "output_tokens_details": {"reasoning_tokens": 0}, "total_tokens": p + c}


def function_calls(native_calls):
    """Ollama tool_calls -> function_call items (arguments as JSON text, call_id from the node or new)."""
    out = []
    for tc in native_calls or []:
        fn = (tc or {}).get("function") or {}
        args = fn.get("arguments", {})
        if not isinstance(args, str):
            args = json.dumps(args if args is not None else {}, ensure_ascii=False)
        call_id = tc.get("id") if isinstance(tc.get("id"), str) and tc.get("id") else new_id("call")
        out.append({"type": "function_call", "id": new_id("fc"), "call_id": call_id, "name": fn.get("name") or "",
                    "arguments": args, "status": "completed"})
    return out


def part_of(kind, text):
    if kind == "message":
        return {"type": "output_text", "text": text, "annotations": [], "logprobs": []}
    return {"type": "reasoning_text", "text": text}


def item_of(kind, item_id, text, status):
    """A message or reasoning output item; text None = just added (no content yet)."""
    if kind == "message":
        return {"type": "message", "id": item_id, "status": status, "role": "assistant",
                "content": [] if text is None else [part_of(kind, text)]}
    return {"type": "reasoning", "id": item_id, "status": status, "summary": [], "encrypted_content": None,
            "content": [] if text is None else [part_of(kind, text)]}


def sse(obj):
    return f"event: {obj['type']}\ndata: {json.dumps(obj, ensure_ascii=False)}\n\n".encode()


class ResponsesShape(Shape):
    """Formats /api/chat answers as a Responses `response` object or its event stream: response.created and
    response.in_progress when the stream opens; per output item output_item.added, then for text and thinking
    content_part.added, the deltas, the text's done event, content_part.done, for a call function_call_arguments.delta
    and .done, then output_item.done; at the end response.completed (response.incomplete when the token limit cut the
    answer) with usage. Items are closed one before the next begins; every event carries the next sequence_number."""
    name = "responses"
    stream_content_type = "text/event-stream"
    reports_abort_in_stream = True   # `error` and `response.failed` events (stream_error)
    error = staticmethod(openai_error)

    def __init__(self, model, echo):
        self.id = new_id("resp")
        self.model = model
        self.echo = echo
        self.created_at = int(time.time())
        self.seq = 0
        self.items = []      # finished output items, in order
        self.open = None     # the item being streamed: {"kind", "id", "index", "parts"}
        self.finished = False

    def bind(self, request_id, model):
        """From the relay before the first byte: the request id (as X-Skirnir-Request-Id) and the name the client knows."""
        self.id = f"resp_{request_id}"
        self.model = model

    def response(self, status, output, usage=None, error=None, incomplete=None, routing=None):
        out = {"id": self.id, "object": "response", "created_at": self.created_at, "status": status, "background": False,
               "error": error, "incomplete_details": incomplete, "model": self.model, "output": output, "usage": usage,
               **self.echo}
        if status in ("completed", "incomplete"):
            out["completed_at"] = int(time.time())
        if routing:
            out["routing"] = routing
        return out

    # -- non-streaming --

    def complete(self, j):
        msg = j.get("message") or {}
        cut = j.get("done_reason") == "length"
        status = "incomplete" if cut else "completed"
        output = []
        if msg.get("thinking"):
            output.append(item_of("reasoning", new_id("rs"), msg["thinking"], status))
        if msg.get("content"):
            output.append(item_of("message", new_id("msg"), msg["content"], status))
        output += function_calls(msg.get("tool_calls"))
        self.model = j.get("model") or self.model
        out = self.response(status, output, usage_of(j), incomplete={"reason": "max_output_tokens"} if cut else None,
                            routing=j.get("routing"))
        return json.dumps(out, ensure_ascii=False).encode()

    # -- stream --

    def _event(self, typ, **fields):
        obj = {"type": typ, "sequence_number": self.seq, **fields}
        self.seq += 1
        return sse(obj)

    def head(self):
        return (self._event("response.created", response=self.response("in_progress", []))
                + self._event("response.in_progress", response=self.response("in_progress", [])))

    def _start(self, kind):
        item_id = new_id("msg" if kind == "message" else "rs")
        self.open = {"kind": kind, "id": item_id, "index": len(self.items), "parts": []}
        at = {"output_index": self.open["index"]}
        return (self._event("response.output_item.added", item=item_of(kind, item_id, None, "in_progress"), **at)
                + self._event("response.content_part.added", item_id=item_id, content_index=0, part=part_of(kind, ""), **at))

    def _close(self, status):
        if self.open is None:
            return b""
        kind, item_id, index = self.open["kind"], self.open["id"], self.open["index"]
        text = "".join(self.open["parts"])
        at = {"item_id": item_id, "output_index": index, "content_index": 0}
        if kind == "message":
            out = self._event("response.output_text.done", text=text, logprobs=[], **at)
        else:
            out = self._event("response.reasoning_text.done", text=text, **at)
        out += self._event("response.content_part.done", part=part_of(kind, text), **at)
        item = item_of(kind, item_id, text, status)
        self.items.append(item)
        self.open = None
        return out + self._event("response.output_item.done", output_index=index, item=item)

    def _delta(self, kind, text):
        out = b""
        if self.open is None or self.open["kind"] != kind:
            out += self._close("completed") + self._start(kind)
        self.open["parts"].append(text)
        at = {"item_id": self.open["id"], "output_index": self.open["index"], "content_index": 0}
        if kind == "message":
            return out + self._event("response.output_text.delta", delta=text, logprobs=[], **at)
        return out + self._event("response.reasoning_text.delta", delta=text, **at)

    def _call(self, call):
        """Ollama delivers a tool call in one piece: added, the whole arguments as one delta, their done event, done."""
        out = self._close("completed")
        index, args = len(self.items), call["arguments"]
        out += self._event("response.output_item.added", output_index=index,
                           item={**call, "arguments": "", "status": "in_progress"})
        out += self._event("response.function_call_arguments.delta", item_id=call["id"], output_index=index, delta=args)
        out += self._event("response.function_call_arguments.done", item_id=call["id"], output_index=index, arguments=args)
        self.items.append(call)
        return out + self._event("response.output_item.done", output_index=index, item=call)

    def _end(self, j):
        """Counters come with the final chunk, so the terminal event only here."""
        self.finished = True
        cut = j.get("done_reason") == "length"
        out = self._close("incomplete" if cut else "completed")
        resp = self.response("incomplete" if cut else "completed", list(self.items), usage_of(j),
                             incomplete={"reason": "max_output_tokens"} if cut else None, routing=j.get("routing"))
        return out + self._event("response.incomplete" if cut else "response.completed", response=resp)

    def chunk(self, j):
        msg = j.get("message") or {}
        out = b""
        if msg.get("thinking"):
            out += self._delta("reasoning", msg["thinking"])
        if msg.get("content"):
            out += self._delta("message", msg["content"])
        for call in function_calls(msg.get("tool_calls")):
            out += self._call(call)
        if j.get("done") and not self.finished:
            out += self._end(j)
        return out

    def tail(self):
        """A stream without a final chunk (the node went away) did not complete: it fails, so the client neither hangs
        nor takes a cut answer for a finished one."""
        return b"" if self.finished else self.stream_error(502, "the answer ended before it was complete")

    def stream_error(self, status, msg, why=None):
        """Failure inside an open stream: an `error` event, then `response.failed` with what was produced so far (the
        open item as incomplete). Codex ends a turn on response.failed; the SDKs also surface the error event."""
        self.finished = True
        code = "rate_limit_exceeded" if status == 429 else "server_error"
        output = list(self.items)
        if self.open is not None:
            output.append(item_of(self.open["kind"], self.open["id"], "".join(self.open["parts"]), "incomplete"))
            self.open = None
        error = {"code": code, "message": msg}
        if why:
            error["skirnir"] = {"code": why["code"], "retry_after": why.get("retry_after_s"), "blockers": why["blockers"]}
        return (self._event("error", code=code, message=msg, param=None)
                + self._event("response.failed", response=self.response("failed", output, error=error)))


# --- Endpoints --------------------------------------------------------------------------------------------------------

async def handle_responses(request):
    b = await read_json(request)
    if b is None:
        return responses_error(400, "invalid json", INVALID_JSON)
    if not isinstance(b, dict):
        return responses_error(400, "body must be a json object", INVALID_JSON)
    translated = translate(b, state.CFG.openai_default_think)
    if failed(translated):
        return problem_response(translated)
    native, echo = translated
    return await proxy.route_request(request, "/api/chat", native, ResponsesShape(native["model"], echo), openai_error)


async def handle_unsupported(request):
    """/v1/responses/<anything>: retrieve, delete, cancel, input_items, compact, input_tokens - nothing is stored."""
    return responses_error(404, "this Responses API endpoint is not supported: the router stores no responses",
                           UNSUPPORTED_ENDPOINT)
