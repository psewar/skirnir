"""Self-test: tool call IDs and tool names reach the model on every client API (router 0.78.0, ADR-0217).

Clients that follow the OpenAI API (agent frameworks, chat front ends) send a tool result with `tool_call_id` and
without `name`. Some Ollama renderers refuse a tool message that has neither a tool name nor a call ID, so the router
1. keeps the `id` of each assistant tool call and the `tool_call_id` of each tool result on the native messages, on
   /v1/chat/completions, /v1/messages and /v1/responses alike, with or without a managed session,
2. gives every tool result without a name the name of the call it answers (`common.name_tool_results`): the client
   APIs by call ID; the body for an Ollama node, on every path including the native /api/chat, also by position where
   the calls carry no IDs, as Home Assistant sends them (`proxy._backend_body`); never the body for a cloud target, whose
   privacy check redacts by tool name,
3. leaves out an ID that is not a nonempty string instead of passing it on (Ollama would refuse the request),
4. sends a cloud target an ID it accepts: a client's ID outside letters, digits, `_` and `-` (at most 40 characters) is
   replaced by one derived from it, the same for the call and its result; an OpenAI-compatible server gets the client's
   IDs as they are; a call without ID, or with an ID repeated in its turn, gets one no ID of the request uses; a result
   without ID answers the first open call without ID (before, the first call of the turn, answered or not), and the
   credential scan before a cloud request reads these IDs as well.
Runs without router, network and Ollama.
"""
import json
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "router"))
from skirnir_router import anthropic_api, cloud, openai_api, proxy, responses_api, state   # noqa: E402
from skirnir_router.common import name_tool_results   # noqa: E402
from skirnir_router.outcome import failed   # noqa: E402

# the only settings these conversions and proxy._backend_body read
state.CFG = SimpleNamespace(openai_default_think=None, roles={}, keep_alive={}, models={})
FAILS = []


def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  [{info}]"))
    if not cond:
        FAILS.append(name)


def call(ident, name, args):
    return {"id": ident, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


# --- 1./2. /v1/chat/completions with a client-style transcript: IDs on the calls, results with tool_call_id only
CLIENT = [
    {"role": "system", "content": "You can use tools."},
    {"role": "user", "content": "What time is it, and how is the weather?"},
    {"role": "assistant", "content": None, "tool_calls": [call("call_k1", "get_time", {"tz": "CET"}),
                                                          call("call_k2", "get_weather", {"place": "example"})]},
    {"role": "tool", "tool_call_id": "call_k2", "content": "sunny"},     # answered out of order on purpose
    {"role": "tool", "tool_call_id": "call_k1", "content": "12:00"},
    {"role": "user", "content": "Thanks."},
]
native = openai_api.oa_chat_to_native({"model": "m", "messages": CLIENT})
check("/v1/chat/completions: the body converts", not failed(native), native)
msgs = native["messages"] if not failed(native) else []
check("each assistant tool call keeps its id",
      [c.get("id") for c in msgs[2].get("tool_calls", [])] == ["call_k1", "call_k2"], msgs[2:3])
check("a result without name takes the name of the call it answers, also out of order",
      [(m.get("tool_name"), m.get("tool_call_id")) for m in msgs[3:5]] == [("get_weather", "call_k2"), ("get_time", "call_k1")],
      msgs[3:5])
check("... without a managed session (before router 0.78.0 the IDs passed only with one)",
      "routing" not in native and all(m.get("tool_call_id") for m in msgs[3:5]))
check("arguments still become an object", msgs[2]["tool_calls"][0]["function"] == {"name": "get_time", "arguments": {"tz": "CET"}})
managed = openai_api.oa_chat_to_native({"model": "m", "messages": CLIENT, "routing": {"session": {"id": "x"}}})
check("with a managed session the messages are the same", managed["messages"] == msgs)

named = openai_api.oa_messages_to_native([
    {"role": "assistant", "tool_calls": [call("call_a", "get_time", {})]},
    {"role": "tool", "tool_call_id": "call_a", "name": "clock", "content": "12:00"}])
check("a name the client sends wins over the derived one", named[1].get("tool_name") == "clock", named)
orphan = openai_api.oa_messages_to_native([{"role": "tool", "tool_call_id": "call_gone", "content": "x"}])
check("a result whose call is not in the history keeps its ID and gets no name",
      orphan == [{"role": "tool", "content": "x", "tool_call_id": "call_gone"}], orphan)

# --- 3. rejected values: left out, never passed on, nothing crashes
odd = openai_api.oa_messages_to_native([
    {"role": "assistant", "tool_calls": [{"id": 7, "function": {"name": "get_time", "arguments": "{}"}},
                                         {"id": "", "function": {"name": "get_weather", "arguments": "{}"}},
                                         None, "text", {"id": "call_ok", "function": "not an object"}]},
    {"role": "tool", "tool_call_id": 7, "content": "a"},
    {"role": "tool", "tool_call_id": ["call_ok"], "name": 5, "content": "b"}])
check("rejected: an ID that is a number or empty is left out", [("id" in c) for c in odd[0]["tool_calls"][:2]] == [False, False],
      odd[0]["tool_calls"])
check("rejected: a tool call that is not an object becomes an empty call instead of a 500",
      odd[0]["tool_calls"][2:4] == [{"function": {"name": "", "arguments": {}}}] * 2, odd[0]["tool_calls"])
check("... a function that is not an object keeps the ID, with an empty name",
      odd[0]["tool_calls"][4] == {"id": "call_ok", "function": {"name": "", "arguments": {}}}, odd[0]["tool_calls"][4])
check("rejected: a tool_call_id or name that is not text is left out; the client API names by ID only",
      odd[1] == {"role": "tool", "content": "a"} and odd[2] == {"role": "tool", "content": "b"}, odd[1:])
check("... the body for a node then names them by position",
      [m.get("tool_name") for m in name_tool_results(odd)[1:]] == ["get_time", "get_weather"])

# --- 2. native /api/chat: one naming step for every path into Ollama
HA = [   # Home Assistant style: tool calls without id, tool results without tool_name and without tool_call_id
    {"role": "system", "content": "You control a home."},
    {"role": "user", "content": "Turn on the lamp and tell me the time."},
    {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "HassTurnOn", "arguments": {"name": "lamp"}}},
                                                        {"function": {"name": "GetTime", "arguments": {}}}]},
    {"role": "tool", "content": "{\"success\": true}"},
    {"role": "tool", "content": "12:00"},
    {"role": "user", "content": "And now off."},
    {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "HassTurnOff", "arguments": {"name": "lamp"}}}]},
    {"role": "tool", "content": "{\"success\": true}"},
]
named = name_tool_results(HA)
check("Home Assistant style: results without name or ID are named by position, per assistant turn",
      [m.get("tool_name") for m in named if m["role"] == "tool"] == ["HassTurnOn", "GetTime", "HassTurnOff"], named)
check("... the client's messages are not changed in place, the others are the same objects",
      all("tool_name" not in m for m in HA) and named[0] is HA[0] and named[2] is HA[2])
mixed = name_tool_results([
    {"role": "assistant", "tool_calls": [{"function": {"name": "a"}}, {"function": {"name": "b"}}]},
    {"role": "tool", "content": "1", "tool_name": "b"},
    {"role": "tool", "content": "2"}])
check("a named result answers the open call of its name, so the next one gets the other", mixed[2].get("tool_name") == "a", mixed)
by_id = name_tool_results([
    {"role": "assistant", "tool_calls": [{"id": "x1", "function": {"name": "a"}}, {"id": "x2", "function": {"name": "b"}}]},
    {"role": "tool", "content": "2", "tool_call_id": "x2"},
    {"role": "tool", "content": "?", "tool_call_id": "x9"},
    {"role": "tool", "content": "1"}])
check("by ID first; an ID that matches none of the calls gets no guess; a result without ID takes the open call",
      [m.get("tool_name") for m in by_id[1:]] == ["b", None, "a"], by_id)
check("a tool message before any tool call, a non-list and non-objects pass unchanged",
      name_tool_results([{"role": "tool", "content": "x"}]) == [{"role": "tool", "content": "x"}]
      and name_tool_results("text") == "text" and name_tool_results([None, 5]) == [None, 5])
more = name_tool_results([{"role": "assistant", "tool_calls": [{"function": {"name": "a"}}]},
                          {"role": "tool", "content": "1"}, {"role": "tool", "content": "2"}])
check("more results than calls: the extra one stays unnamed", [m.get("tool_name") for m in more[1:]] == ["a", None], more)
MIXED = [{"role": "assistant", "content": "", "tool_calls": [{"id": "A", "function": {"name": "a", "arguments": {}}},
                                                             {"function": {"name": "b", "arguments": {}}}]},
         {"role": "tool", "content": "for b"}, {"role": "tool", "content": "for a", "tool_call_id": "A"}]
check("calls with and without IDs: a result without ID answers the open call without ID",
      [m.get("tool_name") for m in name_tool_results(MIXED)[1:]] == ["b", "a"], name_tool_results(MIXED))
check("without position (the client APIs) only an ID names a result",
      [m.get("tool_name") for m in name_tool_results(MIXED, by_position=False)[1:]] == [None, "a"])

# --- 2. the body for a node is named, the body for a cloud target is not (its privacy check redacts by tool name)
role, tier = {"exposed": "m", "name": "m"}, {"model": "m"}
local = SimpleNamespace(is_cloud=False, state="free", loaded_context=lambda model: None)
remote = SimpleNamespace(is_cloud=True, state="free", loaded_context=lambda model: None)
for_node, _ = proxy._backend_body({"model": "m", "messages": HA}, role, tier, 4096, local)
check("the body for an Ollama node names the results by position",
      [m.get("tool_name") for m in for_node["messages"] if m["role"] == "tool"] == ["HassTurnOn", "GetTime", "HassTurnOff"])
for_cloud, _ = proxy._backend_body({"model": "m", "messages": HA}, role, tier, 4096, remote)
check("rejected: the body for a cloud node gets no names by position", all("tool_name" not in m for m in for_cloud["messages"]))
for_cloud_tier, _ = proxy._backend_body({"model": "m", "messages": HA}, role, {"model": "m", "cloud": "provider"}, 4096, local)
check("rejected: nor the body for a cloud tier", all("tool_name" not in m for m in for_cloud_tier["messages"]))

# --- 1. /v1/messages (Anthropic): tool_use id -> call id, tool_result tool_use_id -> tool_call_id
an, err = anthropic_api.to_native({"model": "m", "max_tokens": 64, "messages": [
    {"role": "user", "content": "What time is it?"},
    {"role": "assistant", "content": [{"type": "tool_use", "id": "toolu_k1", "name": "get_time", "input": {"tz": "CET"}}]},
    {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_k1", "content": "12:00"}]}]})
check("/v1/messages: the body converts", err is None, err)
an_msgs = (an or {}).get("messages", [])
check("the tool_use id is the call's id, the tool_result names it and the tool",
      an_msgs[1:] == [{"role": "assistant", "content": "", "tool_calls": [
          {"id": "toolu_k1", "function": {"name": "get_time", "arguments": {"tz": "CET"}}}]},
          {"role": "tool", "content": "12:00", "tool_call_id": "toolu_k1", "tool_name": "get_time"}], an_msgs)
an_odd, err = anthropic_api.to_native({"model": "m", "max_tokens": 64, "messages": [
    {"role": "assistant", "content": [{"type": "tool_use", "id": 3, "name": "get_time", "input": {}}]},
    {"role": "user", "content": [{"type": "tool_result", "tool_use_id": 3, "content": "x"}]}]})
check("rejected: a tool_use id that is not text is left out on both sides",
      err is None and "id" not in an_odd["messages"][0]["tool_calls"][0] and "tool_call_id" not in an_odd["messages"][1],
      an_odd or err)
an_list, err = anthropic_api.to_native({"model": "m", "max_tokens": 64, "messages": [
    {"role": "assistant", "content": [{"type": "tool_use", "id": ["x"], "name": "get_time", "input": {}}]},
    {"role": "user", "content": [{"type": "tool_result", "tool_use_id": {"x": 1}, "content": "x"}]}]})
check("rejected: a tool_use id that is a list or an object is left out instead of a 500",
      err is None and "id" not in an_list["messages"][0]["tool_calls"][0], an_list or err)

# --- 1. /v1/responses: function_call call_id -> call id, function_call_output call_id -> tool_call_id
rs = responses_api.translate({"model": "m", "input": [
    {"role": "user", "content": "What time is it?"},
    {"type": "function_call", "call_id": "call_r1", "name": "get_time", "arguments": "{\"tz\": \"CET\"}"},
    {"type": "function_call_output", "call_id": "call_r1", "output": "12:00"}]})
check("/v1/responses: the body converts", not failed(rs), rs)
rs_msgs = rs[0]["messages"] if not failed(rs) else []
check("the call_id is the call's id and the output's tool_call_id, with the tool name",
      rs_msgs[1:] == [{"role": "assistant", "content": "", "tool_calls": [
          {"id": "call_r1", "function": {"name": "get_time", "arguments": {"tz": "CET"}}}]},
          {"role": "tool", "content": "12:00", "tool_name": "get_time", "tool_call_id": "call_r1"}], rs_msgs)

# --- 4. towards a cloud or OpenAI-compatible target
NATIVE = {"messages": [
    {"role": "user", "content": "q"},
    {"role": "assistant", "content": "", "tool_calls": [
        {"id": "call_k1", "function": {"name": "get_time", "arguments": {}}},
        {"id": "functions.get_weather:0", "function": {"name": "get_weather", "arguments": {}}},
        {"function": {"name": "get_date", "arguments": {}}}]},
    {"role": "tool", "content": "sunny", "tool_call_id": "functions.get_weather:0", "tool_name": "get_weather"},
    {"role": "tool", "content": "12:00", "tool_call_id": "call_k1", "tool_name": "get_time"},
    {"role": "tool", "content": "today", "tool_name": "get_date"}]}
oa = cloud._oa_messages(NATIVE, "/api/chat")
ids = [c["id"] for c in oa[1]["tool_calls"]]
check("OpenAI target: a fitting client ID passes unchanged", ids[0] == "call_k1", ids)
check("... an ID outside the alphabet is replaced, the same for call and result",
      cloud.TARGET_CALL_ID.fullmatch(ids[1]) and ids[1] != "functions.get_weather:0" and oa[2]["tool_call_id"] == ids[1]
      and oa[3]["tool_call_id"] == "call_k1", oa)
check("... a call without ID still gets one, and a result without ID answers the open call without ID",
      ids[2] and oa[4]["tool_call_id"] == ids[2], oa)
check("... the replacement is stable: the next turn names the same call",
      [c["id"] for c in cloud._oa_messages(NATIVE, "/api/chat")[1]["tool_calls"]][1] == ids[1])
an_body = cloud._an_body(NATIVE, "/api/chat", "m", False)
uses = [p["id"] for m in an_body["messages"] for p in (m["content"] if isinstance(m["content"], list) else []) if p.get("type") == "tool_use"]
results = [p["tool_use_id"] for m in an_body["messages"] for p in (m["content"] if isinstance(m["content"], list) else [])
           if p.get("type") == "tool_result"]
check("Anthropic target: every tool_use id fits the API's pattern and each result names its call",
      all(cloud.TARGET_CALL_ID.fullmatch(i) for i in uses) and uses[0] == "call_k1" and results == [uses[1], uses[0], uses[2]],
      (uses, results))
long_id = "call_" + "x" * 40
replaced = cloud._CallPairs([], "call").target(long_id)
check("an ID longer than 40 characters is replaced as well", replaced != long_id and cloud.TARGET_CALL_ID.fullmatch(replaced))


def sent_ids(native, **kw):
    """(call IDs, result IDs) an OpenAI target receives for a native history."""
    out = cloud._oa_messages({"messages": native}, "/api/chat", **kw)
    return ([c["id"] for m in out for c in m.get("tool_calls") or []], [m["tool_call_id"] for m in out if m["role"] == "tool"])


def turn(call_ids, result_ids):
    calls = [{"function": {"name": f"f{i}", "arguments": {}}, **({"id": c} if c is not None else {})} for i, c in enumerate(call_ids)]
    return [{"role": "assistant", "content": "", "tool_calls": calls}] + [
        {"role": "tool", "content": "r", **({"tool_call_id": r} if r is not None else {})} for r in result_ids]


calls, results = sent_ids(turn(["call_2", ""], ["call_2", ""]))
check("a new ID never repeats a client's ID of the request", len(set(calls)) == 2 and results == calls, (calls, results))
calls, results = sent_ids(turn(["dup", "dup"], ["dup", "dup"]))
check("an ID repeated in one turn: the second call gets a new one, the results pair in order",
      calls[0] == "dup" and calls[1] != "dup" and results == calls, (calls, results))
calls, results = sent_ids(turn(["A", None], [None, "A"]))
check("calls with and without IDs: the result without ID answers the call without ID", results == [calls[1], "A"], (calls, results))
calls, results = sent_ids(turn([None, None], ["x", "y"]))
check("results with IDs where the calls carry none pair by position", results == calls, (calls, results))
calls, results = sent_ids(turn(["\ud800x"], ["\ud800x"]))
check("rejected: an ID with a lone surrogate (valid JSON) is replaced instead of a 500",
      cloud.TARGET_CALL_ID.fullmatch(calls[0]) and results == calls, (calls, results))
vllm_like = "chatcmpl-tool-" + "0123456789abcdef" * 2
calls, results = sent_ids(turn(["functions.get_weather:0", vllm_like], ["functions.get_weather:0", vllm_like]), local_server=True)
check("an OpenAI-compatible server gets the client's IDs as they are (its template may render them)",
      calls == ["functions.get_weather:0", vllm_like] and results == calls, (calls, results))
check("rejected: tool_calls that are not a list end in no call instead of a 500",
      cloud._oa_messages({"messages": [{"role": "assistant", "content": "", "tool_calls": 5}]}, "/api/chat")[0]["tool_calls"] == []
      and cloud._an_body({"messages": [{"role": "assistant", "content": "x", "tool_calls": 5}]}, "/api/chat", "m", False)["messages"])
KEY_LIKE = "sk-" + "a1B2" * 6   # synthetic, shaped like a provider key; fits the ID alphabet, so it would pass
check("rejected: the credential scan before a cloud request reads the IDs of calls and results",
      cloud.scan_secrets({"messages": [{"role": "tool", "content": "x", "tool_call_id": KEY_LIKE}]}) is not None
      and cloud.scan_secrets({"messages": [{"role": "assistant", "content": "", "tool_calls": [
          {"id": KEY_LIKE, "function": {"name": "f", "arguments": {}}}]}]}) is not None
      and cloud.scan_secrets(NATIVE) is None)
check("rejected: an ID that is not text counts as missing", cloud._CallPairs([], "call").target(5) is None
      and cloud._CallPairs([], "call").target("") is None)

print()
print("all checks passed" if not FAILS else f"FAILED: {len(FAILS)}")
sys.exit(1 if FAILS else 0)
