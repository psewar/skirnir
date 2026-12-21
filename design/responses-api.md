# OpenAI Responses API (`POST /v1/responses`)

> Decisions (why): [ADR-0189](../docs/adr/0189-the-router-speaks-a-stateless-subset-of-the-openai-responses-api.md),
> building on [ADR-0018](../docs/adr/0018-api-front-doors-translated-to-ollama-chat.md) and the shape protocol of
> [ADR-0120](../docs/adr/0120-response-shapes-share-a-base-class-with-default-methods.md).

The router speaks a stateless subset of OpenAI's Responses API for agent tools that speak nothing else (Codex CLI,
`client.responses.create` in the OpenAI SDKs). It is a third front door next to `/v1/chat/completions` and
`/v1/messages`: the request is translated to a native `/api/chat` body and goes through the same pipeline; the answer
comes back as a `response` object or as its event stream. Operator documentation:
[clients.md](../docs/clients.md#responses-api-clients-codex-cli).

Disabled by default (`router.responses.enabled: false`, read at start, not editable in the web UI). Off, the route does
not exist and `/v1/responses` answers the `/v1` catch-all's 404 as before.

## Path of a request

```
client --POST /v1/responses (11434)--> client_auth_middleware (401 / 403 inference_disabled)
       --> responses_api.handle_responses
             read_json                               -> 400 invalid_json
             translate(body, router.openai.default_think)
                                                     -> 400 FieldProblem(kind, param), nothing routed
       --> proxy.route_request(request, "/api/chat", native, ResponsesShape(model, echo), openai_error)
             _prepare: routing block, limits, grants (403), managed session, memory
             admission, tiers, cloud and privacy rules, context fit, answer retry (unary only), metrics, journal (via=responses)
       --> ResponsesShape.complete(j)                 non-streaming
           ResponsesShape.head / chunk / tail / stream_error   streaming
```

`/v1/responses/{anything}` (retrieve, delete, cancel, input items, compact, input tokens) is routed to
`handle_unsupported` when the switch is on, after the same authentication middleware: 404 `unsupported_endpoint`.

## Translation (`translate`)

Pure: no router state, the thinking default is passed in. Each step returns a value or a `FieldProblem` (a `Problem`
with `param`); the first problem ends the translation. In order:

1. `model`: a nonempty string of at most 256 characters.
2. Stored state: `previous_response_id`, `conversation`, `prompt`, `context_management` not null, or `background: true`
   -> `unsupported_parameter`.
3. Booleans: `stream`, `store`, `background`, `parallel_tool_calls` are booleans or absent.
4. `instructions`: a string or absent.
5. `input` (`input_to_native`): a nonempty string becomes one user message. A list is walked in order:
   - `message` (also without `type` when it has `role`): role user, assistant, system or developer (developer becomes
     system); content a string or parts `input_text`, `output_text`, `refusal` (joined by a blank line) and
     `input_image` with a base64 data URL in user messages;
   - `function_call`: needs `name` and `call_id`; appended to the `tool_calls` of the assistant message right before
     it, or starts an empty assistant message, with the `call_id` as the call's `id`; arguments as JSON text become an
     object (`parse_tool_args`);
   - `function_call_output`: a `tool` message whose `tool_name` comes from the call with the same `call_id`; content a
     string or parts, images allowed; the `call_id` is kept as `tool_call_id`, since router 0.78.0 also without a
     managed session ([ADR-0217](../docs/adr/0217-tool-results-are-named-and-keep-their-call-ids-on-every-path-into-ollama.md));
   - `reasoning`: skipped;
   - `item_reference` and every other type -> `unsupported_input_item`.
6. `tools`: each of `type: function` with a name, an optional schema object and description -> native function;
   anything else -> `unsupported_tool_type` with `tools[i].type`.
7. `tool_choice`: `auto` or absent nothing; `none` drops the tools; `required` and `{type: function, name}` add a
   system hint when tools remain; other types -> `unsupported_tool_choice`.
8. `parallel_tool_calls: false` with tools adds the hint "Call at most one tool in each answer."
9. Options: `max_output_tokens` (positive integer) -> `num_predict`; `temperature` (0..2), `top_p` (0..1), finite.
10. `reasoning.effort` -> `think` through `reasoning.parse_effort` (ADR-0166 scale); absent -> the default.
11. `text.format`: `json_schema` -> its schema as `format`, `json_object` -> `"json"`, `text` -> nothing.
12. `metadata`: at most 16 string pairs (keys up to 64, values up to 512 characters); kept for the echo only.

`_system_first` then merges `instructions`, the system messages that open the input (Codex's base instructions arrive
as a leading developer item) and the hints into one leading system message; later system messages stay in place.
`routing` is passed on unchanged; the router removes it in `request.parse` as on every path.

The echo (`echo_of`) holds what the response object repeats: instructions, limits, metadata, `parallel_tool_calls`,
reasoning, `store: false`, sampling, `text`, `tool_choice` (default `auto`), `tools`, `truncation: disabled`.

## Response (`ResponsesShape`)

`bind` sets `id = resp_<request id>` and `model` to the name the client asked for before the first byte. Item ids are
new random ids (`rs_`, `msg_`, `fc_`); a call keeps the node's call id, else gets a new `call_`.

Non-streaming (`complete`): output in the order reasoning (`reasoning_text`), message (`output_text`), function calls;
`status` `completed`, or `incomplete` with `incomplete_details.reason: max_output_tokens` and the items marked
incomplete when `done_reason` is `length`. Usage: `input_tokens = prompt_eval_count`, `output_tokens = eval_count`
(includes thinking), details 0.

Streaming, one state machine over the native chunks:

```
head                 response.created, response.in_progress          (status in_progress, output [])
chunk  thinking      open reasoning item if another kind is open: close it first
                     output_item.added, content_part.added (first delta of an item), reasoning_text.delta
       content       the same for a message item, output_text.delta
       tool_calls    close the open item; per call: output_item.added (arguments ""), function_call_arguments.delta
                     (whole arguments), function_call_arguments.done, output_item.done
       done          close the open item (incomplete when cut); response.completed | response.incomplete with usage
close of an item     output_text.done | reasoning_text.done, content_part.done, output_item.done
tail                 nothing after the terminal event; otherwise stream_error(502)
stream_error         error {code, message}, response.failed {output so far, open item incomplete, error}
                     code rate_limit_exceeded for 429, else server_error; reason code and blockers in error.skirnir
```

`sequence_number` counts every event from 0. `reports_abort_in_stream` is true, so the relay ends a failed stream
through `stream_error` instead of cutting the connection. `keepalive_s` is 0: the stream opens with the node's first
token, and a node that fails before it falls over to the next candidate like on `/v1/chat/completions`.

## Errors

Before the stream, OpenAI's envelope `{"error": {"message", "type", "param", "code"}}`: translation problems with their
code and parameter, everything from the pipeline through `openai_error` (no capacity 503 with the reason code and
`Retry-After`, grants 403, unknown role 404). Authentication errors come from the middleware in the same envelope.

## Limits of the subset

- Nothing is stored; `store: true` is accepted and answered with `store: false`.
- Hints are not guarantees: Ollama can neither force a call nor limit an answer to one call.
- Images only as base64 data URLs; no file inputs.
- No reasoning summaries or encrypted reasoning; `include` is ignored.
- A managed-session commit that fails after the terminal event was rendered leaves a gap in the sequence numbers before
  the `error` event.
