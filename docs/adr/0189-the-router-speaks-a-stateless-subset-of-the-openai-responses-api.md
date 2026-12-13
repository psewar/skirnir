---
status: proposed
date: 2026-12-13
decision-makers: maintainer (proposed by Claude)
---

# The router speaks a stateless subset of the OpenAI Responses API

> Extends [ADR-0018](0018-api-front-doors-translated-to-ollama-chat.md) (front doors translated to Ollama's chat inside
> the router) by a third format, rendered through the shape protocol of
> [ADR-0120](0120-response-shapes-share-a-base-class-with-default-methods.md). Reasoning levels follow
> [ADR-0166](0166-reasoning-levels-are-carried-through-the-router.md).

## Context and Problem Statement

A growing class of agent tools speaks only OpenAI's Responses API (`POST /v1/responses`): Codex CLI (whose provider
configuration knows no other wire protocol), `client.responses.create` in the OpenAI SDKs, and agent frameworks built
on them. Such a tool cannot use the router today: `/v1/responses` falls into the `/v1` catch-all and answers 404.

The Responses API differs from Chat Completions in three ways that matter here. Input and output are typed items
(messages, function calls, function call outputs, reasoning) instead of messages. The stream is a sequence of named
events with a `sequence_number`, and a client ends its turn only on a terminal event. And the API is stateful by
default: OpenAI stores every response (`store` defaults to true), a request can continue from `previous_response_id`
or a `conversation`, run in the `background`, reference stored items, and ask for tools the server runs itself (web
search, file search, code interpreter, MCP, shell).

Wire format verified against openai-python at commit `249599d8c6a48288735a5815cbabbd52c03f13de` (2026-12-12;
`src/openai/types/responses/`: `response_create_params.py`, `response.py`, `response_usage.py`,
`response_stream_event.py` and the event types, `response_input_item_param.py`, `easy_input_message_param.py`,
`function_tool_param.py`, `tool_param.py`, `response_error.py`) and Codex at commit
`9596d6e4c133bab37753d10b1595fc7c8d772d38` (2026-12-13; `codex-rs/codex-api/src/common.rs` for the request it sends,
`codex-rs/codex-api/src/sse/responses.rs` and `codex-rs/core/src/client.rs` for the events it reads and how it ends a
turn, `codex-rs/protocol/src/models.rs` for its items, `codex-rs/model-provider-info/src/lib.rs` and
`codex-rs/config/src/config_toml.rs` for its provider configuration).
Findings that shape the decision: Codex sends `store: false` and the whole conversation on every turn, its base
instructions as the first `developer` item rather than `instructions`, and a `web_search` tool unless
`web_search = "disabled"`; it fails a turn whose stream closes before `response.completed` (or `response.incomplete`),
turns `response.failed` into an error, and ignores an `error` event with a code it does not know.

## Decision Drivers

* The route adds parsing, not a permission: client identity, grants, roles, admission, quotas, memory, the cloud and
  privacy rules, metrics and the journal apply exactly as on `/api/chat`, `/v1/chat/completions` and `/v1/messages`.
* Roles, context tiers and `keep_alive` must reach the request, which a pass-through to Ollama's or a node's own
  `/v1/responses` cannot guarantee (the reason for ADR-0018).
* No new data store and no new data class: the router keeps sessions only where an operator turned on the session API.
* A client must learn plainly what the router does not do, as a fixed category it can test, never by guessing from text.
* Off by default; an existing configuration behaves exactly as before.

## Considered Options

1. **Translate a stateless subset to `/api/chat` inside the router**, refuse what needs stored state or server tools.
2. **A stateful responses store**: keep responses and conversations so that `previous_response_id`, `conversation`,
   `background`, retrieve, delete and cancel work.
3. **Pass the request through** to nodes or providers that speak `/v1/responses` natively.

## Decision Outcome

Chosen option 1: a new module `responses_api` translates the request to a native `/api/chat` body and hands it to
`proxy.route_request`, the same entry the Anthropic and OpenAI paths use; a `ResponsesShape` renders the answer as a
`response` object or its event stream. The route exists only when `router.responses.enabled` is true (default false).

**Switch.** `router.responses.enabled` is read at start, like `router.anthropic.enabled`, and is not in the web UI's
`EDITABLE` list: it adds or removes a route on the inference port, which is a change of what the port exposes and
belongs to the configuration file, not to a runtime toggle. Off, `/v1/responses` answers the `/v1` catch-all's 404 as
before.

**Supported.** `model` (a role or, with model rights, a model), `input` as a string or a list of `message` items (roles
user, assistant, system, developer; content as a string or `input_text`, `output_text`, `refusal` parts; images as base64
data URLs in user input and tool output), `function_call` and `function_call_output` items (a call joins the assistant
message before it; an output becomes a `tool` message named after the call with the same `call_id`), `reasoning` items
(dropped, as earlier thinking on the other paths). `instructions` and the leading `system`/`developer` items become one
leading system message. `tools` of type function, `tool_choice` (`none` drops the tools; `required` and a named
function become a system hint, as on the Anthropic path, because Ollama cannot force a call), `parallel_tool_calls`
(false becomes a hint), `max_output_tokens`, `temperature`, `top_p`, `reasoning.effort` on the one scale of ADR-0166
(absent: `router.openai.default_think`; `max`, which the SDK lists, is refused like every value outside the scale),
`text.format` (`json_schema`, `json_object`), `metadata` (echoed, never sent to the model), and the `routing` block.
Fields with no equivalent that change nothing about the answer (`include`, `truncation`, `service_tier`,
`prompt_cache_key`, `user`, `max_tool_calls`, `top_logprobs`, `stream_options`, `text.verbosity`, `reasoning.summary`)
are accepted and ignored.

**`store`.** Accepted with either value and treated as false: nothing is stored, and the response says `store: false`.
Refusing `store: true` would break every client that omits the field (the API's default is true) for no protection,
since a client that wants a stored response learns from the echoed `false` and from the refused follow-ups below that
there is none.

**Refused** with 400, a fixed message, `error.code` (the request's `Problem.kind`) and `error.param`, before routing:
`previous_response_id`, `conversation`, `prompt`, `context_management`, `background: true` (`unsupported_parameter`);
every tool type other than function (`unsupported_tool_type`); `item_reference` and every other input item type
(`unsupported_input_item`); other content parts (`unsupported_content`); other tool choices (`unsupported_tool_choice`);
malformed values (`invalid_value`); a body that is not a JSON object (`invalid_json`). Every path below
`/v1/responses/` (retrieve, delete, cancel, input items, compact, input tokens) answers 404 `unsupported_endpoint`. The
messages never echo the client's value.

**Response.** `id` is `resp_<request id>` (as `X-Skirnir-Request-Id`), `model` the name the client asked for, `output`
a reasoning item (`reasoning_text`), a message (`output_text`) and one `function_call` per call with arguments as JSON
text; `status` is `incomplete` with reason `max_output_tokens` when Ollama reports `done_reason: length`. Usage maps
Ollama's counters; cached and reasoning token details are 0 because Ollama reports neither.

**Stream.** `response.created`, `response.in_progress`, then per item `output_item.added`, for text and thinking
`content_part.added`, the deltas, the text's `.done`, `content_part.done`, for a call one
`function_call_arguments.delta` with the whole arguments and its `.done`, then `output_item.done`; the terminal
`response.completed` or `response.incomplete` comes with the final chunk and carries usage. Items are closed one before
the next begins; every event carries the next `sequence_number` from 0. A failure inside the stream, and a stream that
ends without its final chunk, emit an `error` event and then `response.failed` with what was produced so far; a client
never takes a cut answer for a finished one. No keep-alive: as on `/v1/chat/completions`, the stream opens with the
node's first token, so a node that fails before it still falls over to the next candidate.

### Why not option 2 or 3

Option 2 makes the router a store of prompts and answers: a new data store with retention, deletion and access rules,
a new data class in the threat model, and cross-request state that a client could reach by guessing an id. The managed
session API (ADR-0029) already offers server-side context to clients that want it, under its own rules. The clients
that motivate this change (Codex with `store = false`, SDK agents that keep their own history) do not need it.
Rejected.

Option 3 bypasses what the router is for: roles, context tiers and `keep_alive` would not reach Ollama's own
`/v1/responses`, which knows neither `num_ctx` nor `keep_alive` (the reason for ADR-0018); a node's or provider's
server-side state and tools would run outside the router's privacy and cloud rules; and every node would need to speak
the format. Rejected.

### Consequences

* Good: Codex CLI and Responses-only SDK agents reach local models through roles, with the same identity, grants,
  admission, memory, privacy rules and journal as every other client; no new permission, no new data store.
* Good: what is not supported is refused before routing with a code and a parameter a client can test.
* Bad: a third translation to keep in step with an evolving API; new item or event types need a router release.
* Bad: Ollama cannot force a tool call or a single call, so `tool_choice: required`, a named function and
  `parallel_tool_calls: false` are hints, not guarantees (as on the Anthropic path).
* Bad: no keep-alive while a long prompt is prefilled; a client's own first-byte timeout must cover it.
* Bad: a managed-session commit that fails after the terminal event was rendered leaves a gap in the sequence numbers
  before the `error` event (the same relay order as the other stream formats).
* Neutral: Codex users must set `web_search = "disabled"`, or every request is refused with `unsupported_tool_type`.

### Confirmation

* `test/selftest_responses_api.py` (in CI): the translation of every supported field, the response object, the event
  order and sequence numbers, usage, an answer cut by the token limit, failures inside the stream; over the real API app
  with a fake node: the route off by default answers as before, 401 without credentials, 403 for a client without
  inference, for a role not granted and for a concrete model without model rights, 400 for `previous_response_id`, a
  server tool, malformed input and invalid JSON with nothing reaching the node, 404 below `/v1/responses/`, and text,
  a tool-call round trip and streaming accepted with what the node received.
* `test/check_control_flow.py`: the module decides every refusal from checks, not from exceptions or error text.
* Not yet confirmed: a run of Codex CLI against a router with a real node.
