# Connecting clients

**English** · [Deutsch](clients.de.md) · [README](../README.md)

Clients talk to the API port **11434**. Each client gets its own identity and token (web UI, tab *Clients*, or
`client_auth.clients` in the configuration, see [configuration.md](configuration.md#client-identities-on-the-inference-port));
the token is shown once. Clients ask for a **role** such as `standard:latest`, not for a model.

| Client | Base URL | Model | Credential |
|---|---|---|---|
| Ollama API (Home Assistant, Node-RED, scripts) | `https://<name>:11434` | role, e.g. `standard:latest` | `Authorization: Bearer <token>` |
| OpenAI-compatible tools and SDKs | `https://<name>:11434/v1` | role | API key = token |
| Anthropic SDKs, Claude Code | `https://<name>:11434` | role, e.g. `code:latest` | `ANTHROPIC_AUTH_TOKEN` or `ANTHROPIC_API_KEY` = token |
| Responses API clients (Codex CLI, `responses.create` in the OpenAI SDKs), when enabled | `https://<name>:11434/v1` | role | API key = token |
| Clients that cannot send a header | `https://<name>:11434` | role | source IP (`ip:` in the client entry) |
| MCP clients, memory tools only ([below](#mcp-clients-memory-tools)) | `https://<name>:11434/v1/skirnir/mcp` | – | `Authorization: Bearer <token>` |

All endpoints: [reference.md](reference.md#interfaces).

## Home Assistant

1. In the web UI, tab *Clients*, create a client `home-assistant` with the roles it may use; copy the token (shown once).
2. In Home Assistant: *Settings → Devices & services → Add integration → Ollama*.
3. URL `https://<name>:11434/`, API key = the client token.
4. Model = the role name, e.g. `standard:latest` (or `auto:latest` with the [auto role](configuration.md#auto-role-the-decision-engine)).

The integration sends the key as `Authorization: Bearer`. Home Assistant must trust the router's certificate (public, or the
private CA added to its trust store). Voice assistants benefit from a role with `priority: interactive` and a `busy_ok` tier,
so they keep answering while a node is gaming. Home Assistant can also show the router as a device with sensors over MQTT
([operations.md](operations.md#home-assistant-entities)). The integration sends tool results without the tool's name and
calls without IDs; since router 0.78.0 the router names each result after the call it answers, by position, because some
models' templates refuse a tool result without a name or an ID ([ADR-0217](adr/0217-tool-results-are-named-and-keep-their-call-ids-on-every-path-into-ollama.md)).

## Node-RED

- Nodes that let you set headers (e.g. *http request*): POST to `https://<name>:11434/api/chat` with
  `Authorization: Bearer <token>` and a role as `model`.
- `node-red-contrib-ollama` sends its key only to ollama.com, so it cannot authenticate: give its client the Node-RED host's
  source address instead (`ip: ["192.0.2.20"]` in the client entry). A wrong token never falls back to the IP.

## OpenAI-compatible clients and SDKs

```bash
curl https://<name>:11434/v1/chat/completions -H "Authorization: Bearer <client token>" -H "Content-Type: application/json" \
  -d '{"model":"standard:latest","messages":[{"role":"user","content":"Hello"}]}'
curl https://<name>:11434/v1/models -H "Authorization: Bearer <client token>"
```

SDKs: base URL `https://<name>:11434/v1`, API key = the client token, model = a role. The router translates `/v1` to Ollama's
`/api/chat` itself, so roles, context tiers and `keep_alive` apply; SSE streaming, `tools` and `response_format` work.
`/v1/embeddings` needs an embedding model on the node. In a tool round each call keeps its `id` and each result its
`tool_call_id`, and a result without `name` takes the name of the call it answers, because some models' templates need
the name or the ID (router 0.78.0, [ADR-0217](adr/0217-tool-results-are-named-and-keep-their-call-ids-on-every-path-into-ollama.md)). The request for an Ollama node names its
results on every path, the native `/api/chat` included: by call ID, or by position where the calls carry no IDs; a name
the client sent stays. A request for a cloud model is named by call ID only, because its privacy check redacts by tool
name.

Native Ollama:

```bash
curl https://<name>:11434/api/chat -H "Authorization: Bearer <client token>" \
  -d '{"model":"standard:latest","messages":[{"role":"user","content":"Hello"}],"stream":false}'
```

## Anthropic clients (Claude Code)

Claude Code and the Anthropic SDKs speak the Messages API. Pointed at the router (`ANTHROPIC_BASE_URL=https://<name>:11434`,
model = a role such as `code:latest`), they get the same as every other client: the role's tiers, the tier's `num_ctx` (or the
larger context the model is already loaded with), warm first, waiting on `gpu_busy`, tool-call rescue, client identity, metrics
and the decision log (`via=anthropic`). Ollama's own `/v1/messages` cannot do that: it knows no `num_ctx`, so the model reloads
with Ollama's default context and pushes out the runner all other clients share.

| Anthropic | Ollama `/api/chat` |
|---|---|
| `system` (string or text blocks, `cache_control` ignored) | one `system` message |
| `text` / `image` (base64) blocks | `content` / `images`; image URLs → 400 |
| `tool_use` (assistant) / `tool_result` (user) | `tool_calls` with the `tool_use` id / one `role: tool` message each, `tool_name` from the matching `tool_use` id, `tool_call_id` = `tool_use_id`; `is_error` → prefix `Error: ` |
| `thinking` / `redacted_thinking` in the history | dropped |
| `role: system` inside `messages` (not in the public API, but Claude Code 2.x sends it) | a `system` message at that position |
| `tools` (`input_schema`) | `tools` as functions; Anthropic server tools without a schema are left out |
| `tool_choice` | `none` drops the tools; `any` / `tool` become a system hint (Ollama cannot force a call) |
| `max_tokens`, `temperature`, `top_p`, `top_k`, `stop_sequences` | `num_predict`, `temperature`, `top_p`, `top_k`, `stop` |
| `thinking: {type: enabled\|adaptive}` | `think: true`; missing or `disabled` → `think: false`; `display: omitted` → thinking blocks without text (with `ping` events while the model thinks) |

Responses carry `id: msg_<request id>` (as in `X-Skirnir-Request-Id`), the requested role as `model`, a `thinking`, a `text` and
one `tool_use` block per call, and `stop_reason` `tool_use`, `max_tokens` or `end_turn` (Ollama does not tell a stop sequence
from a natural end). Streaming follows Anthropic's event order: `message_start`, per block `content_block_start` /
`content_block_delta` / `content_block_stop` (thinking closes with an empty `signature_delta`, a tool call is one
`input_json_delta` with the complete arguments), then `message_delta` with the real token counts and `message_stop`. Ollama sends
its response headers only with the first token, which with a 196k context can take two minutes; after
`router.anthropic.keepalive_s` (15 s) without an answer the router opens the stream and sends `ping` events. From then on a
failing node ends the stream with an `error` event instead of falling over to the next candidate; fast failures come earlier and
keep the fall-over.

Errors use Anthropic's form `{"type": "error", "error": {"type", "message"}}`. No capacity (no node, `gpu_busy`, `vram_full`,
queue deadline) is **HTTP 529 `overloaded_error`** with `Retry-After` where waiting helps, because Claude Code retries 529 by
itself; reason code and blockers are in `error.skirnir`. A prompt too long for every tier of a role with context fit
(`context_too_large`) is **400** `invalid_request_error`, since retrying does not help. `count_tokens` returns an estimate (characters per token as in the
context check). Claude Code sends `ANTHROPIC_AUTH_TOKEN` as `Authorization: Bearer` and `ANTHROPIC_API_KEY` as `x-api-key`; the
router accepts both. `anthropic-version` and `anthropic-beta` are accepted and only logged. `router.anthropic.enabled: false`
switches the endpoints off.

`router.anthropic.think` (also in the UI settings, applies without restart): `auto` follows the client's `thinking` block,
`on` and `off` override it. Claude Code asks for adaptive thinking on every turn, and a model that only knows on or off (such
as qwen3.8) then thinks on every turn, including trivial ones like reading a file. The decision log records `think` for every
request.

## Responses API clients (Codex CLI)

Codex CLI, `client.responses.create` in the OpenAI SDKs and agent frameworks built on it speak only the OpenAI Responses
API (`POST /v1/responses`). With `router.responses.enabled: true` (off by default, read at start; router 0.68.0,
[ADR-0189](adr/0189-the-router-speaks-a-stateless-subset-of-the-openai-responses-api.md)) the router translates it to
`/api/chat` like the Anthropic API, so roles and tiers, client identity and grants, admission, memory, the cloud and privacy
rules, metrics and the decision log (`via=responses`) apply unchanged. The router stores no responses: every request
carries the whole conversation, as Codex does with `store = false`.

Codex CLI, `~/.codex/config.toml`:

```toml
model = "code:latest"                   # a role
model_provider = "skirnir"
model_context_window = 65536            # the role's context, so Codex compacts in time
web_search = "disabled"                 # the router runs no server-side tools

[model_providers.skirnir]
name = "Skirnir"
base_url = "https://router.example.org:11434/v1"
env_key = "SKIRNIR_TOKEN"               # the client token, sent as Authorization: Bearer
wire_api = "responses"
```

```bash
export SKIRNIR_TOKEN='<client token>'
curl https://router.example.org:11434/v1/responses -H "Authorization: Bearer ${SKIRNIR_TOKEN}" \
  -H "Content-Type: application/json" -d '{"model":"code:latest","input":"Hello"}'
```

| Responses | Ollama `/api/chat` |
|---|---|
| `instructions` and the `system` / `developer` items that open `input` | one `system` message at the start; later ones stay in place |
| `input` as a string, `message` items with `input_text`, `output_text` or `refusal` parts | `user`, `assistant`, `system` messages |
| `input_image` as a base64 data URL (user input, tool output) | `images`; an image URL or `file_id` → 400 |
| `function_call` / `function_call_output` | `tool_calls` of the assistant message before it, with `call_id` as the call's id / one `role: tool` message each, `tool_name` from the call with the same `call_id`, `tool_call_id` = `call_id` |
| `reasoning` items of earlier turns | dropped |
| `tools` of `type: function` | `tools` as functions; any other type → 400 |
| `tool_choice` | `none` drops the tools; `required` and a named function become a system hint (Ollama cannot force a call); `auto` changes nothing |
| `parallel_tool_calls: false` | a system hint, one call per answer (Ollama cannot enforce it) |
| `max_output_tokens`, `temperature`, `top_p` | `num_predict`, `temperature`, `top_p` |
| `reasoning.effort` | `think` on the one scale ([reasoning levels](#reasoning-levels)); absent → `router.openai.default_think` |
| `text.format` `json_schema` / `json_object` | `format` (the schema / `json`) |
| `metadata` | repeated in the response, not sent to the model |
| `store` | accepted; nothing is stored, the response says `store: false` |
| `include`, `truncation`, `service_tier`, `prompt_cache_key`, `user`, `max_tool_calls`, `top_logprobs`, `text.verbosity`, `reasoning.summary` | accepted and ignored |

Refused with **400**, a fixed message, `error.code` and `error.param` (before routing, nothing reaches a node):
`previous_response_id`, `conversation`, `prompt`, `context_management` and `background: true` (`unsupported_parameter`),
any tool other than a function such as `web_search`, `file_search`, `mcp`, `custom` (`unsupported_tool_type`),
`item_reference` and other input item types (`unsupported_input_item`), other content parts such as `input_file`
(`unsupported_content`), other `tool_choice` types (`unsupported_tool_choice`), malformed fields (`invalid_value`) and a body
that is not a JSON object (`invalid_json`). Paths below `/v1/responses/` (retrieve, delete, cancel, input items, compact,
input tokens) answer **404** `unsupported_endpoint`. Codex sends a `web_search` tool unless `web_search = "disabled"`.

Answers carry `id: resp_<request id>` (as in `X-Skirnir-Request-Id`), the requested role as `model`, `status` `completed`, or
`incomplete` with `incomplete_details.reason: max_output_tokens` when the token limit cut the answer, and in `output` a
`reasoning` item with the model's thinking (`reasoning_text`), a `message` with `output_text` and one `function_call` per
call (`call_id`, `name`, `arguments` as JSON text). `usage` has input, output and total tokens; Ollama counts thinking in
the output tokens and reports no cache, so both details are 0. Streaming: `response.created`, `response.in_progress`, then
per item `response.output_item.added`, for text and thinking `response.content_part.added`, the deltas
(`response.output_text.delta`, `response.reasoning_text.delta`), their `.done` and `response.content_part.done`, for a call
one `response.function_call_arguments.delta` with the whole arguments and `.done`, then `response.output_item.done`; at the
end `response.completed` (or `response.incomplete`) with usage. Every event carries `sequence_number`, counting from 0. A
failure inside the stream, and a stream the node ends without its final chunk, end with an `error` event and
`response.failed`. There are no keep-alive events: the stream opens with the node's first token, as on
`/v1/chat/completions`, so a node failing before that still falls over to the next candidate, and the client's own wait for
the first byte must cover a long prompt.

Errors before the stream use OpenAI's form `{"error": {"message", "type", "param", "code"}}`; no capacity is 503 with the
reason code in `error.code` and `Retry-After` where waiting helps, as on `/v1`. The model list is `GET /v1/models`
(`router.openai.enabled`).

## Streamed answers that break off

Since router 0.72.0 ([ADR-0201](adr/0201-a-relayed-stream-that-ends-before-its-final-chunk-is-an-error.md)) a streamed
answer is complete only when the node's or provider's final chunk arrived. If the node stops sending before it, or the
connection drops in between, the stream ends with the format's error event instead of its normal ending, and the
message says what happened (`upstream <node>: ended the stream before its final chunk`, `connection lost before the
final chunk`, `timed out before the final chunk`):

| Format | Ends with | Missing |
|---|---|---|
| Ollama (`/api/chat`, `/api/generate`) | a line `{"error": "..."}`, as Ollama itself writes one | the chunk with `"done": true` |
| OpenAI (`/v1/chat/completions`, `/v1/completions`) | an SSE event with an `error` object (`code: upstream_error`) | `data: [DONE]` |
| Anthropic (`/v1/messages`) | `event: error` | `message_delta`, `message_stop` |
| Responses (`/v1/responses`) | `error`, then `response.failed` | `response.completed` |

Treat such an answer as failed, also the text received before the error. The router does not retry a streamed answer,
because part of it has already reached the client; ask again if needed. If nothing had been sent yet (a cloud provider
or OpenAI-compatible node failing before its first chunk), the router tries the next candidate as for any failure
before the first byte. The journal records `stream_cut`, and the request counts as an error.

## Reasoning levels

Since router 0.53.0 ([ADR-0166](adr/0166-reasoning-levels-are-carried-through-the-router.md)) a client can ask how much a
model thinks, not only whether it thinks. The router knows one scale and carries it to the model:

| The client sends | Means |
|---|---|
| native `think: false`, `/v1` `reasoning_effort: "none"` | no thinking |
| native `think: true` | thinking at the model's default effort |
| native `think` or `/v1` `reasoning_effort`: `minimal`, `low`, `medium`, `high`, `xhigh` | that level, lowest first |
| nothing, or `think: null` | no wish: the model's default (on `/v1`: `router.openai.default_think`, `false` by default) |

On `/v1` the non-standard `think` takes the native values and wins over `reasoning_effort`. Anything else (`max`, `High`,
`"false"` as a string, a number, a boolean `reasoning_effort`) is **400** with the reason, before routing. On
`/v1/responses`, `reasoning.effort` takes the values of `reasoning_effort` (router 0.68.0). The Anthropic API stays on or
off (`thinking`, above); its `budget_tokens` is not a level.

What the model gets depends on what serves it:

- **Ollama node:** `think: <level>`. Ollama takes `low` to `xhigh`, so `minimal` becomes `low`. The catalog key
  `think_levels` can narrow that per model ([configuration](configuration.md#reasoning-levels-per-model)).
- **OpenAI-compatible node (Strata, llama-server, vLLM) and OpenAI cloud model:** the level only where the catalog says
  the model takes it, as `reasoning_effort` or as a token budget (`think_budget`). Without such a key a level sends
  nothing and the server thinks at its default effort, as before. `false` stays `reasoning_effort: "none"` on a node
  (or, since router 0.54.0, the field the catalog's `think_off` names, such as `chat_template_kwargs.enable_thinking`)
  and the model's `reasoning_off` in the cloud.
- **Anthropic cloud model:** no level; the router sends no thinking settings there.

A level the model does not take becomes the nearest level it takes (the lower one on a tie), or thinking on when it takes
none. The answer says what went out: header `X-Skirnir-Think` (`false`, `true` or the level), the same value as `think`
in the `routing` block and in the decision log. A measurement pinned to a level should check this header.

```bash
curl https://<name>:11434/v1/chat/completions -H "Authorization: Bearer <client token>" -H "Content-Type: application/json" \
  -d '{"model":"standard:latest","reasoning_effort":"high","messages":[{"role":"user","content":"Hello"}]}' -D - -o /dev/null
# X-Skirnir-Think: high
```

## The routing block

The client describes, the router decides. Every inference request may carry a `routing` block. Ollama never sees it.

```json
{"model": "standard:latest", "messages": [...],
 "routing": {"require": ["tools"], "prefer": ["thinking"], "min_context": 32768,
             "priority": "interactive", "session_id": "conversation-17",
             "data_class": "internal", "execution": "auto", "request_id": "ha-4711"}}
```

| Field | Effect |
|---|---|
| `require` | Required capabilities (`tools`, `vision`, `thinking`, `structured`, `embedding`, `insert`, `completion`). Tiers without them are dropped; if no tier of the role can, the answer is **400** with a plain-text reason. |
| `prefer` | Wish: if there are tiers with these capabilities, only they are considered, otherwise the wish is ignored. |
| `min_context` | Lower bound for the tier's context. With [context fit](configuration.md#roles-and-tiers) on for the role, the router also derives one from the prompt itself and answers **400** `context_too_large` when no tier can hold it. |
| `priority` | `interactive` < `normal` < `batch` for admission; otherwise the role's priority applies, capped by the client maximum. |
| `deadline_ms` | Maximum waiting time in the queue, then 503 with a plain-text reason. |
| `session_id` | Affinity: the same session stays on its warm node (`session_affinity_ttl_s`, 30 min). Without it, a role with [prefix affinity](configuration.md#roles-and-tiers) on keeps a chat on its warm node by its start (router 0.60.0); a `session_id` wins. |
| `data_class`, `execution` | Data class (`personal` < `internal` < `public`) and `auto` / `local` / `cloud` for the [cloud tiers](configuration.md#cloud-as-a-tier-in-roles). |
| `idempotency_key` | or header `Idempotency-Key`: non-streaming repeats return the same response (`X-Skirnir-Idempotent-Replay: 1`). |
| `request_id` | mirrored in response, header and log; otherwise `X-Request-Id` or generated (`skirnir-…`). |

Even without the block the router reads the request: `tools` → tools, images → vision, `think: true` or a level → thinking, `format` →
structured, `suffix` → insert. Capabilities come from Ollama's `/api/show`, complemented by catalogue overrides
(`models.<name>.capabilities: {structured: false}` for models that answer a schema with HTTP 500). Unknown capabilities never block.

The response always carries the headers `X-Skirnir-Request-Id`, `-Node`, `-Model`, `-Tier`, `-Warm`; a request with memory
recall also carries `X-Skirnir-Memory-State` (`available`, `bank_missing`, `query_filtered` or `unavailable[:<kind>]`, see
[design/hindsight-memory.md](../design/hindsight-memory.md)); a request whose answer may be retained carries
`X-Skirnir-Memory-Operation` with the operation id to delete it later (ADR-0076). An answer from a local model that
had at least 0.05 GiB in system RAM when the node answered carries `X-Skirnir-Offload: <GiB>` (router 0.51.0,
[ADR-0161](adr/0161-the-router-reports-each-loaded-models-share-in-system-ram.md)): those layers ran on the CPU, so the
answer was slower than usual and a measurement taken from it is not representative. Absent means not seen in RAM; the
first answer of a cold load and a stream already opened for keep-alive pings can lack it. A request with a `think` value
carries `X-Skirnir-Think`, the value the serving model got ([reasoning levels](#reasoning-levels), router 0.53.0). With the
[answer retry](configuration.md#roles-and-tiers) on for the role (router 0.55.0,
[ADR-0169](adr/0169-a-failed-answer-is-retried-once-on-a-later-tier.md)), an answer the router judged failed carries
`X-Skirnir-Answer-Check: <code>` (`empty`, `thinking_only`, `toolcall_lost`, since router 0.56.0 `format_invalid`), and the answer of a retry on a later tier
carries `X-Skirnir-Retry: <code>` with the code of the answer it replaced; `-Model` and `-Tier` are then the retry's.
An answer of a node's OpenAI-compatible server whose agent declares a profile (`tunnel.upstream_profile`, agent 0.40.0,
router 0.57.0, [ADR-0172](adr/0172-the-agent-reports-a-declared-profile-of-its-openai-compatible-upstream.md)) carries `X-Skirnir-Upstream-Profile`, the configuration the server was
started with as compact JSON, for example `{"args":{"--n-cpu-moe":"12"},"digest":"3f2a9c1b7d4e5f60","label":"experts-12"}`: the operator's label, the
values of listed start arguments (a number, one of the operator's listed words, `""` = a flag is given, `null` = not
given under any spelling the operator listed) and a digest that changes with every
change of the server's command, folder, arguments, `env` and listed run files on that node (not with the environment the
server inherits; see [reference](reference.md)). Group measurements by it; an answer without it came from Ollama,
from the node's standby Ollama, or from a node that declares no profile.
With [prefix affinity](configuration.md#roles-and-tiers) on for the role (router 0.60.0,
[ADR-0175](adr/0175-a-conversation-without-session-id-keeps-its-warm-node-by-a-keyed-prefix-hash.md)), a chat without
`session_id` from an identified client carries `affinity: "prefix"` in the `routing` block, and `reason: affinity` when
the node that served its start served again; the router keeps only a keyed hash of that start, which no answer, header
or log shows. The `routing` block in the
body (node, model, tier, `reason`, `skipped` with a reason per skipped tier, `candidates` with score, `queued_ms`, `decision`, `think`,
`retry`, `answer_check`, `upstream_profile`, `affinity`) is
only included if the client itself sent a `routing` block – legacy clients see an unchanged body. For `/v1` it is in the
`chat.completion` or in the last SSE chunk.

Size limits before the backend (413): `max_images` 16, `max_tools` 128, `max_messages` 1000, body 64 MiB. A client's own
`max_body_mib` (default 16) applies before that.

## Memory and sessions

For successful multi-project recall through REST or the Hindsight gateway, `memory_state` describes the primary bank. Use `aggregate_state` for the whole lookup. A missing private bank and a responding team bank give `available`. If every bank is missing, the value is `bank_missing`. A denied, filtered or unavailable secondary lookup gives `partial`. The `also` array identifies the affected projects.

Persistent sessions, long-term memory (`routing.memory`), managed context and shared memory are optional and off by default.
Overview and links to the setup guides: [reference.md](reference.md#optional-persistent-session-api).

## MCP clients (memory tools)

Agent tools that speak the Model Context Protocol (coding agents, chat agents, home automation assistants) reach the
long-term memory through one endpoint, `POST /v1/skirnir/mcp` on the API port, with their normal client token. It adds no
permission: each client sees and uses only what its memory grants allow, exactly as on the REST API
([ADR-0188](adr/0188-agents-reach-the-memory-through-an-mcp-endpoint-on-the-api-port.md)).

**Enable** it in the memory section (off by default; requires `hindsight.enabled`; like every memory backend setting it
applies after a restart):

```yaml
router:
  hindsight:
    enabled: true
    retention_enabled: true      # without it only memory_recall is offered
    mcp_enabled: true
    mcp_origins: []              # browser origins allowed to call it; empty refuses every request with an Origin header
```

The client needs a memory grant with `owner: skirnir`, or `owner: client` with `strategy: manual`, as for the REST API
([shared memory](../design/shared-memory-interoperability.md#activation-and-boundaries)). An identity by source address
alone never reaches memory.

**Tools.** `tools/list` names only those the client can use; each lists the client's allowed projects.

| Tool | Arguments | What it does |
|---|---|---|
| `memory_recall` | `query`, `project` (optional with one readable project or a `default_project`) | Recall as `POST /v1/skirnir/memory/recall`, including `recall_with` and the same byte budget. A first text line gives the state (`memory_state`, facts, `trimmed`, `limited_by`), a second the facts behind the untrusted-data notice: source, text, provenance and, where the memory has them, `mentioned_at`, `occurred_start`, `occurred_end` and for an observation `proof_count` (ADR-0202; a count of the memory, not proof). |
| `memory_retain` | `content`, `project` (optional with one) | Stores a fact in a **private** project the client may write. |
| `memory_share` | `content`, `project` (optional with one) | Proposes a generalised lesson for a **shared scope** that lists the client as a writer. Its description tells the model to name no person, host, address or private detail, and says per project whether a reviewer approves. |
| `skill_list` | `project` (optional with one), `offset` | Lists the **approved** skills of a skills project: name, description, version, proposer and approver, no text. |
| `skill_get` | `name`, `project` (optional with one) | Returns one approved `SKILL.md` verbatim, after a provenance line (version, digest, proposer, approver) and a notice that approval grants no permission. |
| `skill_propose` | `content`, `project` (optional with one) | Proposes a whole `SKILL.md` for a skills scope that lists the client as a writer; a reviewer must approve it before anyone receives it. |

Writes go through the REST API's path: content filter, outbox and review queue. They are stored as unconfirmed assistant
output (`confirmed: false`, source `mcp:<tool>`); the same text is one operation. The result says `Accepted` (operation
and state), `Pending review` (held until a reviewer of the scope approves it, `POST /v1/skirnir/memory/review`) or
`Refused` with a fixed reason, never the content. There are no review tools: approving stays with a person
(`tools/memory_review.py`). **Set `review: true` on every shared scope that agents write through MCP**; the posture report
names a shared scope with writers but without review (`memory_mcp_unreviewed_scope`).

**Shared skills** (off by default, router 0.70.0). A scope with `kind: skills` holds procedures in the Agent Skills format
(`SKILL.md`: front matter with `name` and `description`, then Markdown instructions) instead of facts. A client lists the
approved skills (`skill_list`) and loads one only when a task needs it (`skill_get`), as Agent Skills clients do with
their own skills directories. A proposal (`skill_propose`) waits until a reviewer other than its proposer approves it;
until then no other client receives it, and a newer version replaces the published one only once approved. The router
refuses a proposal it cannot accept unchanged (CR line ends, invisible or bidirectional characters, also behind YAML
escapes, unquoted values such as `n` or `1e3` that some YAML parsers read as booleans or numbers, `allowed-tools`,
unknown front matter keys, more than `skill_max_bytes`) instead of repairing it. Approval is a reviewer's judgement of
exactly that text, not a permission: a client confirms the tool calls and commands a skill suggests as it does for any
other instruction. Reviewers use `tools/memory_review.py skills` and `skill-approve`. Setup, REST calls and limits:
[reviewed shared skills](../design/shared-memory-interoperability.md#reviewed-shared-skills)
([ADR-0198](adr/0198-agents-share-reviewed-skills-through-a-skills-scope.md),
[ADR-0199](adr/0199-a-proposed-skill-is-refused-never-repaired.md)).

**Client configuration.** Most MCP clients take a JSON entry like this (field names vary by client; the token is the
client's own, from the *Clients* tab):

```json
{
  "mcpServers": {
    "skirnir-memory": {
      "type": "http",
      "url": "https://router.example.org:11434/v1/skirnir/mcp",
      "headers": { "Authorization": "Bearer ${SKIRNIR_TOKEN}" }
    }
  }
}
```

**Protocol.** Streamable HTTP with JSON answers, revision 2026-07-28 without a handshake, and the initialize-based
revisions 2025-11-25 and 2025-06-18: `initialize` is answered but not required, `ping` and `server/discover` are answered.
No session (`Mcp-Session-Id` is neither issued nor needed), no SSE stream: `GET` and `DELETE` answer 405. One JSON-RPC
message per POST (a batch is refused), at most 1 MiB, `Content-Type: application/json`. A notification gets 202. A
request in revision 2026-07-28 sends `MCP-Protocol-Version`, `Mcp-Method` and, for `tools/call`, `Mcp-Name`; a header
that disagrees with the body is refused (400, -32020).

| Answer | When |
|---|---|
| 404 | `mcp_enabled` is off, or memory is off (`memory is disabled`) |
| 401 / 403 | no client credentials, or no memory grant: as on `POST /v1/skirnir/memory/recall` |
| 405 | any method but POST |
| 403, -32600 | the request carries an `Origin` header not listed in `mcp_origins` |
| 415 / 413, -32600 | `Content-Type` is not `application/json` / the body exceeds 1 MiB |
| 400, -32700 / -32600 | not JSON, or not one JSON-RPC 2.0 request or notification |
| 400, -32022 | unsupported `MCP-Protocol-Version` (the answer lists the supported ones) |
| 404, -32601 | unknown method |
| 200, -32602 | unknown tool (also one this client may not use), or arguments not an object |
| 200, `isError: true` | the tool refused: invalid arguments, a project it may not use, the content filter, memory unavailable |
