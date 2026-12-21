# Reference

**English** · [Deutsch](reference.de.md) · [README](../README.md)

## Interfaces

| Port | What | Who |
|---|---|---|
| **11434** | Ollama API: `GET /api/tags`, `/api/ps`, `/api/version`, `POST /api/show`; inference `POST /api/chat`, `/api/generate`, `/api/embed`, `/api/embeddings` (streaming is passed through, `model` in the response carries the role name). `/api/pull`, `push`, `create`, `copy`, `delete` → 403. TLS with the router's own certificate when `api_tls: true` (default `false`). | Clients |
| **11434 `/v1`** | OpenAI-compatible: `GET /v1/models`, `POST /v1/chat/completions` (SSE streaming, `tools`, `response_format`, `reasoning_effort` levels), `/v1/completions`, `/v1/embeddings`. The router translates to `/api/chat` itself so that roles, context tiers and `keep_alive` apply – Ollama's own `/v1` knows neither `num_ctx` nor `keep_alive`. `reasoning_effort` (`none`, `minimal` … `xhigh`) reaches the model as a level; another value is 400 ([reasoning levels](clients.md#reasoning-levels), ADR-0166). | OpenAI clients |
| **11434 `/v1/messages`** | Anthropic Messages API: `POST /v1/messages` (streaming and not), `POST /v1/messages/count_tokens`; `GET /v1/models` answers in Anthropic form when the request carries `anthropic-version`. Translated to `/api/chat` like `/v1`, see [Anthropic clients](clients.md#anthropic-clients-claude-code). | Claude Code, Anthropic SDKs |
| **11434 `/v1/responses`** | OpenAI Responses API, off by default (`router.responses.enabled`, read at start; router 0.68.0, [ADR-0189](adr/0189-the-router-speaks-a-stateless-subset-of-the-openai-responses-api.md)): `POST /v1/responses` (streaming and not), stateless. `previous_response_id`, `conversation`, `background: true`, stored prompts, item references and every tool other than a function → 400 with `error.code` and `error.param`; paths below `/v1/responses/` → 404. Translated to `/api/chat` like `/v1`, see [Responses API clients](clients.md#responses-api-clients-codex-cli). | Codex CLI, OpenAI SDKs (`responses.create`), agent frameworks |
| **11434 `/rerank`, `/info`** | Optional TEI-compatible reranking on a GPU node through the agent tunnel (off by default, client right `rerank`), see [rerank endpoint](#optional-rerank-endpoint). | Memory services |
| **`router.services.<name>.listen`** | Optional Wyoming listener per speech service (STT, TTS) served by node engines through the agent tunnel; no listener without `router.services`, only the addresses in `allow`, see [speech services](#optional-speech-services-wyoming). | Home Assistant |
| **11434 `/v1/skirnir/…`** | Optional session and memory APIs, off by default ([below](#optional-persistent-session-api)); the memory as MCP tools at `/v1/skirnir/mcp` ([clients.md](clients.md#mcp-clients-memory-tools), [ADR-0188](adr/0188-agents-reach-the-memory-through-an-mcp-endpoint-on-the-api-port.md)). | Agent frameworks, MCP clients |
| **11435** | Web UI (`/`), `GET /admin/state`, `GET/PUT /admin/config`, `GET /admin/roles` (role → model@context, read only, [ADR-0147](adr/0147-a-read-only-admin-endpoint-lists-each-role-as-model-at-context.md)), `POST /admin/try`, `/admin/loadtest`, `/admin/measure`, `/admin/bench`, `/admin/decide`, `GET /admin/decision`, `/admin/usage`, `/admin/ha`, `/admin/problems` (active problems as records, [operations.md](operations.md#problems)), `/admin/nodes` (`POST`/`DELETE /admin/nodes/{fp}/quiet`: quiet one node for a measurement, no unloading or prewarming until a given time, [ADR-0061](adr/0061-quiet-a-single-node-for-a-measurement.md); `POST /admin/nodes/{fp}/unload`: unload everything on one node and answer once its agent reports Ollama's runner memory released, [operations.md](operations.md#unloading-a-node-before-a-large-job), [ADR-0149](adr/0149-an-admin-unload-answers-once-the-runner-memory-is-released.md)), `/admin/clients` (`POST`/`DELETE /admin/clients/{name}/temporary-grant`: concrete models for a client until a given time, with the quiet of the measured nodes, [configuration.md](configuration.md#temporary-grants-for-a-measuring-window), [ADR-0173](adr/0173-a-client-gets-a-temporary-grant-of-concrete-models-with-the-measuring-quiet.md)), `GET /metrics`. Basic Auth (PBKDF2 hashes in the configuration, a verified pair is cached for 10 min). Every non-GET request to `/admin/*` also needs the header `X-Skirnir-UI: 1` (CSRF protection, [ADR-0042](adr/0042-admin-writes-require-a-custom-header.md); the web UI sends it). Default listener `127.0.0.1:11435`; set `control_listen` for remote agents and browsers ([ADR-0040](adr/0040-authentication-fails-closed-control-port-on-loopback-by-default.md)). Without `control_auth.users` the port answers 503, also on loopback; unauthenticated loopback access only with `control_auth.allow_unauthenticated_loopback: true` for development ([ADR-0053](adr/0053-control-port-requires-users-even-on-loopback.md)). TLS with `control_tls`. With `router.admin_networks` only the listed networks reach this part, while `/v1/` stays open to the agents ([ADR-0143](adr/0143-the-admin-part-of-the-control-port-answers-only-configured-networks.md)). | Browser, scripts, Prometheus |
| **11435 `/v1/tunnel`** | WebSocket from the agent: login with an Ed25519 signature over a challenge, heartbeat, configuration package, all Ollama calls as multiplexed streams (REQ/RESP/DATA/END/ERR/CANCEL). Specified in [protocol.md](protocol.md) with JSON Schemas in `docs/protocol/`. | Agent → router |
| MQTT 8883 | Discovery and states for Home Assistant (TLS, password from `secrets.env`). | Router → broker |

Requests may take up to 600 s (`request_timeout_s`). If the client disconnects, the router closes the upstream response, the tunnel
sends CANCEL and the agent terminates the Ollama request. The inference port uses TCP keepalive (first probe after 60 s of
silence, then every 15 s, dead after 4): a non-streaming request can run for minutes without a single byte, and connection state
somewhere on the way to the client may expire silently; the probes keep it fresh and make a dead connection show up as an error.

**Cost fields** (router 0.37.0, [ADR-0105](adr/0105-currency-neutral-cost-keys.md)): amounts are in the currency of the
catalogue prices, named by `router.cloud.currency`; the router never converts. The field and metric names keep their
historical `_chf` suffix: `spend_month_chf`, `budget_month_chf` and `currency` per provider in `/admin/state` (`cloud`),
`cost_chf` in `/admin/usage`, `skirnir_cloud_spend_month_chf`, `skirnir_cloud_budget_month_chf` and
`skirnir_cloud_cost_chf_total` in `/metrics`, plus `skirnir_cloud_currency_info{currency="CHF"} 1`. Catalogue entries in
`GET /admin/config` (`models`) and `/admin/state` (`catalog_effective`) carry the price as `price_per_m` and, with the same
value, `price_chf_per_m`. `PUT /admin/config` accepts both price names and both budget setting paths.

**Benchmark** (`POST /admin/bench`, [ADR-0106](adr/0106-language-dependent-defaults-live-in-the-configuration.md)): one
warm-up and two measured runs with `router.benchmark.prompt`, 200 tokens, temperature 0. Each result in `/admin/state`
(`perf.<model>@<node>.bench`) records `prompt_id`, the first 12 hex digits of the prompt's SHA-256; a result without it used
the default prompt. Tokens per second depend on the language of prompt and answer, so compare only results with the same
`prompt_id`.

**Measurement** (`POST /admin/measure` with `{model, node?, contexts?}`, [ADR-0146](adr/0146-a-measurement-takes-the-contexts-the-caller-names.md)): on a node that reports GPU
values the router loads the model alone at each context and writes the real use (nvidia-smi) into the catalog
(`vram_real_gib`), at 8k, 32k, every context a role loads it with, and the optional `contexts` (1 to 6 distinct
integers from 2048 to 1048576). So a candidate is measured where a role would run it, without a temporary role. The
answer names the contexts. A node without GPU values is measured by `/api/ps` at 8k and 32k only; with `contexts` it is
refused (409).

Measurement and benchmark speak Ollama's API, so they run only where a node serves the model with Ollama
([ADR-0170](adr/0170-measuring-and-benchmarking-refuse-models-of-openai-compatible-servers.md), router 0.55.1). A model
that only an OpenAI-compatible server has is refused with **409** and `reason: "openai_upstream"` plus the names in
`nodes`, before anything is unloaded. This includes the held server's models while the standby Ollama serves. Where an
Ollama node also has the model, the run goes there, also when a server node has the larger card. Naming a server node
in `node` gets the same 409 with `reason: "openai_upstream"`, even when an Ollama node has the model. While a
measurement or benchmark runs on a node whose server is held, the router does not release that server: a request for
the server's model is served elsewhere or gets 503 with the reason code `node_measuring` and `Retry-After` 60 s, so
the release cannot stop the standby under the run (router 0.62.0).

**Roles** (`GET /admin/roles`, [ADR-0147](adr/0147-a-read-only-admin-endpoint-lists-each-role-as-model-at-context.md)): `{version, roles}`, where `roles` has the shape of `roles` in
`GET /admin/config` reduced to `exposed_as` and, per tier in order, `model`, `num_ctx` and `cloud` for a cloud tier. No
prompts or other settings; a tool that reads the roles from `/admin/config` switches by changing the URL.

## GPU guard

Agent 0.7.0, [design/gpu-guard.md](../design/gpu-guard.md) (German). The agent sets a power limit of 80 % of the card's default
(460 W for a 575 W card), drops to 70 % for 5 minutes after 10 minutes of sustained full load, re-applies after driver resets,
never raises above the default, and warns on 16-pin voltage sag, memory temperature and hardware throttling. On by default;
opting out (`gpu_guard.enabled: false`) is deliberate and therefore reported as a problem. On a node without a GPU
(agent 0.36.0, `gpu.probe`, ADR-0102) the guard reports `not_applicable`, which is no problem and does not cap the node. Setting the limit needs the
LocalSystem account on Windows. The router caps a throttled node to one request, penalises it in the score and forwards
problems to Home Assistant (`modes.gpu_guard`, per-node policy in the agent registry).

## Optional persistent session API

The router can persist explicit client events using an opt-in session API at `/v1/skirnir/sessions`. It is
**disabled by default** and adds no dependency or service requirement to existing installations. Enable
`router.session_store`, supply the store's URL through the configured environment variable, and grant
`session_projects` to individual authenticated clients. The URL picks the engine (ADR-0114): `postgresql://...` for a
PostgreSQL database (install `router/requirements-session.txt`; `install.sh` does), or `sqlite:///sessions.db` for a file
in the state folder on a single host, without a database server or extra package.

The API supports session metadata/status, append-only messages, idempotent event IDs,
paginated history, versioned task checkpoints and explicit session deletion. Owner
isolation uses the authenticated client, never a supplied session ID. Token credentials
are required even in observe mode; IP-only access is denied. `routing.session_id`
continues to mean node/model affinity only. Existing inference/streaming is unchanged.

`client-managed` keeps explicit event persistence; Hermes retains its own compaction
and memory behavior. See the [API, configuration, migration, rollback and test
guide](../design/session-store.md).

## Optional Hindsight memory

An opt-in Hindsight REST adapter adds scoped long-term recall and conscious asynchronous
retention, independent of the Session Store. It is disabled by default; existing clients
keep their behavior. Service URLs/tokens and a stable namespace key come from the
environment, while client/project policies separately grant read/write access.

Explicit `routing.memory` works through the existing native/OpenAI/Anthropic chat path.
Retrieved facts are bounded, source-labelled untrusted user-role data. Cloud use is
denied by default for memory projects. Retention is separately disabled by default;
incomplete streams, tool workflows and detected sensitive content are excluded.
Hermes clients with their own memory provider keep `memory.owner: client` to prevent
double processing. See [configuration, API contract and limitations](../design/hindsight-memory.md).
Memory states in responses: [troubleshooting.md](troubleshooting.md#memory-states).

The router reaches memory through a backend interface; Hindsight is its only adapter
(`hindsight.backend: hindsight`, the default). Grants, the content filter, recall budgets,
the outbox and the deletion lifecycle apply to every backend alike, and the
Hindsight-compatible gateway keeps its format. Further adapters (for example mem0 or
pgvector) would come as pull requests with the same contract tests
([backend interface](../design/hindsight-memory.md#backend-interface)).

Public changes are checked for common identifying/secret patterns in CI, with manual
privacy review required by [repository guidance](../AGENTS.md). Examples/tests use only
synthetic data; connection values and real memory data must stay outside the repository.

## Optional managed session context

Enable `router.context_manager` alongside the Session Store and explicitly create a
`skirnir-managed` session to persist delta-only native/OpenAI/Anthropic chat requests.
Model-dependent budgets, immutable extractive compaction versions, exact system/tool
history and versioned task checkpoints bound the active context. Original events
remain available through paginated history and scoped search. Snapshots export active
context with version/provenance; running processes and tools are not resumed.

Default remains off. Client-managed sessions and stateless forwarding keep their
behavior. Managed inference is currently local only and text/tool only; protected
context that cannot fit fails explicitly. Completed responses are committed before
a normal success response/stream terminal is sent. See [setup, delta/retry contract,
limits and migration/rollback](../design/managed-context.md).

## Optional shared memory and agent interoperability

Server-controlled shared scopes, a durable memory outbox in the session store, signed agent
handoffs and session discovery extend the existing optional context gateway. New
strategies, tool-result reduction, automatic checkpoints and retention remain off
by default. Private bank IDs and existing inference clients stay compatible.
See the [activation, Hermes integration, API and rollback guide](../design/shared-memory-interoperability.md).
MCP clients reach recall, retain and share through `/v1/skirnir/mcp` with their own grants; writes into a shared
scope wait for a reviewer where the scope has `review: true` ([clients.md](clients.md#mcp-clients-memory-tools)).
A scope with `kind: skills` shares reviewed procedures in the Agent Skills format (`SKILL.md`) instead of facts: a writer
proposes, another client listed as reviewer approves, and readers list and fetch only approved skills over REST or MCP
([reviewed shared skills](../design/shared-memory-interoperability.md#reviewed-shared-skills)).

Operational improvements: [memory reliability, recovery and live smoke tests](../design/memory-reliability.md).

## Optional rerank endpoint

`POST /rerank` on the inference port speaks the TEI rerank protocol and passes the request through the agent tunnel to a
reranker service on a GPU node (agent route `rerank`, health reported in the heartbeat). Disabled by default; a client needs
the right `rerank: true` and may be identified by source address. No Wake-on-LAN, queue or retry: if no node can rerank, the
router answers at once with `424 rerank_unavailable` and a reason, so a caller with its own CPU reranker falls back without
delay. See [configuration, wire format and reasons](../design/rerank.md). A reranker for Intel iGPU, CPU or NPU ships in
[rerank-server/](../rerank-server/).

## Optional speech services (Wyoming)

With `router.services` the router offers speech-to-text and text-to-speech to Home Assistant over Wyoming, one listener
per service, served by engines that run as agent children on the nodes (ADR-0184, ADR-0185). A node offers an engine as a
tunnel route that declares its service (`tunnel.routes[].service: {kind, compat}`, agent 0.43.0), so no node needs an
inbound firewall rule. The router chooses the first usable node per utterance or synthesis, never wakes a node, and fails
over to the next node with the same `compat`: STT replays the buffered utterance, TTS repeats at most the sentence that
broke (nothing with `tts.sentence: hold`) and can also ask a second node when the first is slow (`tts.hedge_after_ms`).
When no node can serve, the router closes the connection at once, and the Home Assistant entity "<name> verfügbar" is
OFF, so the client's fallback starts at once. Each listener accepts only the networks in `allow` and bounds every size, the time a client may take to read included;
Wyoming has no authentication or TLS, so the posture report names a listener on a network address and an allow list
wider than a /24 (`speech_listener_on_network`, `speech_allow_broad`).
`tts.text` (`off` by default, `de`, `ch-de`) rewrites numbers, units and franc amounts before the engine, so a German
engine does not read a decimal point as a date, and keeps abbreviations like `Fr.` from ending a sentence (ADR-0220).
Engines: `skirnir-stt` (a small HTTP contract a node's STT service implements) and `zonos3`. See
[configuration, engines and failover](../design/speech-services.md).

## Optional OpenAI-compatible node

A GPU node can run an OpenAI-compatible inference server instead of Ollama, for example Strata, which serves a large
mixture-of-experts model from one GPU plus system RAM. The agent setting `tunnel.upstream_api: openai` (default `ollama`)
points the tunnel at that server: the agent reports its models from `/v1/models` and says so in its facts. The router then
sends chat and generate requests as `/v1/chat/completions` through the tunnel, translated the same way as a cloud request,
so the answer reaches every client format, and it leaves out what only Ollama has: no `/api/show` (capabilities come from
the catalog), no Ollama update. Run the server as an agent child (`children:`) and switch the Ollama child off, because
both need the GPU. The server's GPU memory counts as the agent's own, so busy detection treats it like a loaded model. The
model goes into the catalog with `weights_gib` and its `capabilities`, and into a role tier like any local model. Embeddings
go to `/v1/embeddings` (a server without it is skipped for them), and managed session turns are served as on an Ollama
node. Router 0.10.0, agent 0.21.0.

**Reasoning levels and context** (router 0.53.0, [ADR-0166](adr/0166-reasoning-levels-are-carried-through-the-router.md),
[ADR-0167](adr/0167-the-request-num-ctx-does-not-reach-an-openai-compatible-node.md),
[ADR-0168](adr/0168-an-openai-compatible-node-names-the-field-that-turns-thinking-off.md)): `think: false` goes out as
`reasoning_effort: "none"`, as since router 0.10.0, or since router 0.54.0 as the field and value the model's
`think_off` names (for a chat template that switches thinking with `chat_template_kwargs.enable_thinking`). A level (`low`, `high` …, from a native `think` or a `/v1`
`reasoning_effort`) goes out only when the model's catalog entry says the server takes it: `think_levels` sends it as
`reasoning_effort`, `think_budget` as a token budget under a named field such as `chat_template_kwargs.thinking_budget`
([configuration](configuration.md#reasoning-levels-per-model)). Without them the server thinks at its default effort, and
the answer's `X-Skirnir-Think: true` says so. What Strata takes beyond `none` is not documented publicly; enter levels for
it only after checking them. A request's `num_ctx` is never sent: the server's context is fixed when it starts (Strata
reports it as `meta.n_ctx` in `/v1/models`), so write the tier's `num_ctx` to match.

**Freeing the GPU for a game** (router 0.11.0, agent 0.22.0): such a server cannot unload its model. With
`tunnel.upstream_child` naming the child that runs it, the router stops the server when the node turns busy and starts it
again when the node is free (where Ollama nodes are prewarmed) or when a request needs the model; that request waits until
the model is loaded, up to three minutes. The agent reports the server as *held* or *starting* instead of unreachable, and
its Home Assistant device takes loaded models and GPU memory from that report. Without `upstream_child` a busy node keeps
its model and is only skipped.

**Which configuration the server runs** (agent 0.40.0, router 0.57.0,
[ADR-0172](adr/0172-the-agent-reports-a-declared-profile-of-its-openai-compatible-upstream.md)): the same server can run with an expert budget or with all
experts, another context or cache type, and no answer says which. With `tunnel.upstream_profile` the agent reports what
you declare, and every answer of the server carries it as `X-Skirnir-Upstream-Profile` ([clients](clients.md)):

```yaml
tunnel:
  upstream_child: strata
  upstream_profile:                      # off without the block; {} = the digest alone
    label: experts-12                    # your name for this configuration
    args:                                # start arguments of the child whose values are reported,
      --n-cpu-moe: number                #   each with the kind of its value
      --ctx-size|-c: number              #   either spelling, reported as --ctx-size
      --flash-attn: [on, off, auto]      #   only one of these values
      --no-mmap: flag                    #   given without a value
    run_files: ['D:\models\strata\run.yaml']   # content counts into the digest, never leaves the node
```

`args` maps up to 16 names (`-x` or `--name`) to the kind of value each may report: `number` (`12`, `-1`, `0.95`, at most
20 characters), `flag` (given without a value) or a list of 1 to 16 allowed values. A name may list the server's other
spellings of the same argument, separated by `|` (`--ctx-size|-c`); the value is reported under the first. The agent reads
the values from the child's `args` (`--name value` or `--name=value` under any listed spelling, the last one counts; `""`
= the flag is given, `null` = given under none of the listed spellings, so list every spelling you use); only a value of
its declared kind leaves the node, so a short secret under an innocent-looking name is refused unless it is a number of at
most 20 characters. `run_files` takes up to 8 absolute paths of files of at most 1 MiB. They are read at each start of the
server: one that is missing, not a regular file or larger leaves the digest out until it can be read again (the log and
`check-config` say why); the agent runs either way. The digest is an HMAC over the child's command, `cwd`, arguments, `env`
and those files, keyed with a secret derived from the agent's identity: it changes with every change of these settings,
also when you forget the label, and reveals nothing. It does not cover the environment the child inherits from the agent
(or from LOCAL SERVICE) nor files the server reads that are not listed, such as a model replaced under the same path: put
variables the server reads (`LLAMA_ARG_*`, `VLLM_*`, ...) into the child's `env`, and name the model in the label when it
matters. **The configuration does not load** when a value is not of its declared kind (a word not in the list, a number or
a word given without a value, a number of more than 20 characters, a flag given one), when a label or value is longer than
64 characters, holds anything but `A-Z a-z 0-9 . _ , : + = * -` (a slash, backslash, space or quote: a path, URL or
address) or a run of more than 24 letters and digits (a key or token), or when a listed name or spelling names a secret,
path or address (`--api-key`, `--hf-token`, `--host`, `--model-path`, `--log-file`, ...): that would leave the node. The
error names the field, never the refused value. Leave such a name out and say what matters in the label. It does not load
either when the block has a key other than `label`, `args` and `run_files` (a misspelt key would be ignored) or when a
spelling is listed twice. Declare an option that takes no value as `flag`: the element after it is then the server's next
argument, not its value.

**Standby Ollama during a game** (router 0.12.0, agent 0.23.0): while the server is held, the node has nothing to serve,
not even a small `busy_ok` model such as the voice assistant's. With `tunnel.upstream_fallback` the agent starts an Ollama
child in its place once the server has stopped and sends the tunnel's requests there:

```yaml
tunnel:
  upstream: http://127.0.0.1:8080
  upstream_api: openai
  upstream_child: strata
  upstream_fallback:
    child: ollama                      # an enabled Ollama child; the agent keeps it stopped until a hold
    upstream: http://127.0.0.1:11434   # default
    max_ram_percent: 90                # default; 0 = no RAM check before starting the server
```

The agent reports Ollama's models (OLLAMA `serving: "ollama"`) together with the held server's, and the router treats the
node as an Ollama node meanwhile: `busy_ok` models run during the game, anything else is unloaded as usual. A request for
the server's model, or prewarm once the node is free, releases the server; the agent lets running answers on the standby
finish (at most two minutes), stops it, and only then starts the server, so the two never share the card. Since agent
0.38.0 the standby is the agent's managed Ollama and gets the router's Ollama updates; the swap waits for a running switch
and, while the standby is stopped, happens in that gap without starting it (ADR-0158,
[operations.md](operations.md#ollama-updates)). Before, the standby was left out and the node reported `ollama_managed: false`.

**Start held, RAM check before a start** (agent 0.26.0, router 0.17.0): the agent remembers the server's models and its
RAM need (see below) in `<identity dir>/upstream.json`. With that file it
starts with the server held and the standby serving, so a restart does not load the server only for the router to hold
it again; the router releases it when it wants it (a request for its model, prewarm, the window). Without the file
(first start, new server) the server starts once as before and the agent learns both. Before every start the agent
checks that the RAM in use plus that need stays within `max_ram_percent`; otherwise the server stays held and the
OLLAMA frame carries `upstream_blocked` (reason `memory`, available, total, need, limit) until there is room again. The
router then offers no release candidate and answers `memory_pressure` with these numbers; prewarm and the window send
no release meanwhile.

**What the RAM need is** (agent 0.35.1, ADR-0092): the larger of two measures, plus 10 %. One is the peak private
working set of the server's process tree (its private pages in RAM, including memory it locked for the GPU), sampled
every 30 s while it runs and once more before a hold (Windows only, where the agent lists the tree). File pages the
server read, such as the parts of its expert file under a resident budget, do not count: the system takes them back
under pressure. The other is the RAM that becomes available when a hold stops the server, without what went to the file
cache, read right after its process tree ended and again two seconds later; it also covers pages a driver held for the
server outside its working set. The need only grows while the server's start configuration (command, working folder,
arguments, environment) stays the same, because memory grows over hours and a short run would otherwise lower it; a
changed configuration, such as another resident budget, has the need learned again. A need measured another way is
discarded on the first start of 0.35.1 and the next run is measured anew, with no RAM check until then: up to agent
0.34.x it was the peak private bytes (commit), which also counts reserved memory that never becomes resident, and in
0.35.0 the whole working set, which also counts the file pages. The file records how the need came about:

| Field | Meaning |
|---|---|
| `need_bytes` | what the RAM check uses; 0 = not learned yet, no check |
| `measure` | `private`; missing (commit) or `resident` (working set) = an older agent's measure, discarded |
| `config` | fingerprint of the server's start configuration when learned |
| `peak_private_working_set_bytes` | highest private working set of the process tree |
| `released_bytes` | most RAM that became available when the server stopped, without the file cache |
| `peak_working_set_bytes` | highest whole working set, for comparison only |
| `released_to_cache_bytes` | file cache that grew at that stop, for comparison only |
| `peak_commit_bytes` | highest private bytes (commit), for comparison only |

Each hold logs these values (`upstream: run of <child> ended - peak private working set ..., released at the stop ...
(plus ... into the file cache); for comparison peak working set ..., peak commit ...; RAM need ...`). While the server
reads its expert file, RAM in use can rise above `max_ram_percent`: the check bounds the memory the system cannot take
back, not the file pages shown in use. A change that the start configuration does not show, such as a model swapped
behind the same command line, keeps the higher need; delete `upstream.json` to have it learned again. On Linux the
release alone gives the need (the rise of `MemAvailable`, which leaves the page cache out).

**Switching to the standby for a request** (router 0.15.0, agent 0.25.0): the agent also reports the standby's models
while the standby is stopped (heartbeat `standby_models`, read from its model store `OLLAMA_MODELS/manifests`). A request
whose model only the standby has may then hold the server, as a concrete model or as a role tier: the node is a cold
candidate with the penalty `modes.score.switch` (default 60), so any node that has the model without switching wins.
The request waits until the standby serves, up to three minutes, and then runs as an ordinary Ollama request. Strata
comes back the existing way: with the next request for its model, or through the residency check once the standby's
model has been idle for `residency_idle_s`. The UI marks such models with ↻ in its model lists and models no node can
serve with ✕.
The hold stops the server at once, so since router 0.16.4 a switching request first waits until no answer is running on
the server (an agent's tool calls leave such gaps), at most for its priority's wait budget (`modes.admission`). If no gap
comes, it gets 503 with the reason code `server_busy` and `Retry-After` 30 s.
Since router 0.59.0 ([ADR-0174](adr/0174-no-hold-while-the-openai-compatible-server-is-starting.md)) the router also does
not hold a server while the agent reports it starting and lists none of its models. Until the server's first answer
the agent may not know its models, and a server held then would list none, so no request could release it again. This
happens on an agent's first start, before it has written `upstream.json`. A start after a release keeps the models
listed and is held as before. A switching request waits until the server answers, within the same wait
budget. If the budget runs out first, the request gets 503 with the reason code `server_starting` and `Retry-After` 30 s.
The journal records the wait as `wait_server_start`.

**Only in a window or on request** (router 0.16.0, `modes.upstream_window`, off by default): such a server takes most of
the card. With the window on, the router keeps it for the hours you set, for example 01:00 to 07:00 for unattended jobs at
night. During the day the standby Ollama serves and is prewarmed like any Ollama node.

- Outside the window, a request for the server's model, for instance through a role of its own, still starts it.
- Outside the window, a server that has been idle for `idle_hold_s` (default 900 s) is held again. Prewarm, residency and
  the end of a game no longer bring it back. What counts is the agent's report that the server answers, not the router's
  last order (router 0.29.1): an agent that restarted without `upstream.json` starts the server once to learn it, and the
  router holds it again after `idle_hold_s` although its last order was already a hold. A hold counts as under way for
  60 s after it was sent.
- Inside the window, a held server is released once the node is free and the standby has been idle for the same time, so a
  deliberate standby request at night does not switch back and forth.

**llama-server in router mode** (router 0.66.0, agent 0.44.0,
[ADR-0187](adr/0187-llama-server-in-router-mode-is-an-upstream-whose-models-the-router-loads-and-unloads.md)): llama.cpp's
`llama-server` started without a model (no `-m`; the models come from its cache, `--models-dir` or `--models-preset`) runs
as a router of its own: it lists every model it knows in `/v1/models` with a status (`unloaded`, `loading`, `loaded`, `sleeping`, ...) and loads and
unloads single models on request, each in a process of its own. With `tunnel.upstream_api: llama-server` the agent treats it
as an OpenAI-compatible server, so everything above applies (chat, embeddings, catalog, reasoning levels, profile), and in
addition:

- it reports every listed model as installed and only those with the status `loaded` as loaded;
- while the server answers in router mode (every listed model carries a status), its OLLAMA frame says so as the fact
  `model_load_api: "llama-server"` ([protocol](protocol.md)); a server started with `-m`, a held or starting server and the
  standby Ollama report no such fact;
- it forwards exactly `POST /models/load` and `POST /models/unload` from the router to that server, never `/models` itself
  (download, delete), and to no other kind of upstream.

A node with the fact (the UI shows its inference server as "llama-server, loads and unloads models one by one") is handled
like an Ollama node instead of being held:

- When it turns busy, the router unloads every loaded model that is not a `busy_ok` model and has no request in flight, one
  by one with `POST /models/unload?wait=1`, which answers once the model's process has exited. The `busy_ok` models stay
  loaded and serve during the game, without a standby Ollama. A model with a request in flight follows at the next check
  (`unload_on_busy_interval_s`). Quiet (ADR-0061) stops this as it stops Ollama's unloads.
- When it is free, prewarm loads the roles' rank-1 models with `POST /models/load`, one after the other, within the same
  budget as on an Ollama node. The server reports size 0 for its models, so the catalog's `weights_gib` and `kv_gib_per_1k`
  count: put the server's models into the catalog, or they count as almost nothing. Unlike Ollama the server does not
  evict a model to load another, so the models it keeps loaded besides the rank-1 models count against the budget too.
- A request for a model that is not loaded loads it with `POST /models/load` and waits until the agent reports it loaded, up
  to three minutes; two requests for the same model share one load.
- The admin unload (`POST /admin/nodes/{fp}/unload`, [operations](operations.md)) works on such a node.

Without the fact (an agent before 0.44.0, `upstream_api: openai`, a server started with one model) the node is handled as
described above, with the hold. `tunnel.upstream_child` stays optional: with it, a held server is released as before, and the
standby switch and the window keep working. llama-server's own `--sleep-idle-seconds` and `busy_ok` work together: the
server frees idle models itself, the router unloads the big ones when a game starts and leaves the `busy_ok` ones loaded. A
model the server lists as sleeping counts as not loaded: prewarm leaves it asleep, and a request for it goes to the server,
which reloads it for that request. Before a load the router asks the server for the model's status, because the server
refuses `/models/load` for a model whose process runs (loaded, loading or sleeping). When the server runs as an agent child, its model processes
are the child's own: on Windows their GPU memory counts as the agent's children's (`children_vram_mib`). On Linux the agent
does not measure GPU memory per process, for any child: there the models count as foreign memory, as for every
OpenAI-compatible server, and a large loaded model can make the node busy, after which the router unloads it. Until the
agent measures this on Linux, the node's busy threshold for foreign memory (`busy_foreign_gib`) can be raised above the
largest model, at the cost of not seeing a smaller game. A server that is not an agent child counts as foreign memory on
every system.

## Limits and non-goals

- One router process, not a cluster: shared state (queue, breaker, registry) lives in memory and in JSON files.
- No content classifier for data classes (they are declarations; the opt-in privacy check guards only cloud tiers), no model
  signing beyond Ollama's digests, no OpenTelemetry.
- Busy detection on Windows has no per-process VRAM (WDDM reports `N/A`); it works with totals and learned baselines and has
  hold-off and claim mechanics against phantom values in return.
- `/v1/embeddings` needs an embedding model on the node; chat models answer with 501 there, which the router passes through.
- The deploy scripts (`deploy/deploy.py`) assume LXC; `router/install.sh` covers Debian and Ubuntu.

## Performance

Measured, the router is I/O-bound: around 0.6 ms CPU per forwarded request on the test bench, about 10 ms per `/api/chat` in
production versus 200–300 ms in the model. One process with one event loop is enough because the GPU nodes deliver 2–4
requests/s and the actual limit is `OLLAMA_NUM_PARALLEL`.

## Repo layout

| Path | Content |
|---|---|
| `router/router.py`, `router/skirnir_router/` | Service: `app`, `config` (schema), `proxy` (Ollama API), `openai_api`, `anthropic_api`, `responses_api` (OpenAI Responses API, ADR-0189), `shape` (response formats: native, OpenAI, Anthropic, Responses; ADR-0120), `request` (routing block), `scheduler`, `admission`, `nodes`, `poll` (state machine, prewarm), `registry` (agent registry), `tunnel`, `auth`, `cloud`, `decision/` (engines), `metrics`, `perf`, `ops` (idempotency, canary, shadow, manifest), `ha` (MQTT), `admin`, `settings` (UI allowlist), `toolcall_rescue` (tool calls that Ollama's parser loses as text are recovered), `wol` (magic packet), `wakers` (waking offline nodes: `wol`, `http_webhook`), `posture`, `process_view` (what the running router could change), `setup_init` (`--init`) |
| `router/ui.html`, `router/ui.js`, `router/ui.css`, `router/skirnir.png`, `router/favicon.png` | Web UI (page, its script and style sheet, ADR-0128, ADR-0130) and logo |
| `router/install.sh` | Install or upgrade the router on Debian/Ubuntu |
| `router/config.minimal.yaml`, `router/config.example.yaml` | Minimal first configuration (template for `--init`) and full reference |
| `router/*.service`, `*.timer`, `*.path`, `render-env.sh`, `render-env.conf.example` | systemd units, secrets renderer |
| `router/requirements.txt`, `router/requirements-session.txt` | Runtime dependencies (the second adds the optional session store) |
| `router/decision-tfidf.json` | trained TF-IDF model of the auto role |
| `agent/` | Agent for the GPU nodes (Go 1.27, Windows service / Linux binary), `Install-Service.ps1`, `Set-UpdateKey.cmd`, `sign.ps1`, own README (German) |
| `decision-eval/` | Dataset generator (127 templates, 1216 examples, group split; checked by `test/check_training_data.py`), trainers for TF-IDF and Jevlike, evaluation (top-1, calibration, chains, repeated splits), results |
| `decision-embed/` | Stage 2 of the auto role: ONNX export, head training, service, container |
| `decision-jevlike/` | Jevlike service (prototype, measured, not in production) |
| `rerank-server/` | Optional cross-encoder reranker with the TEI `/rerank` protocol on OpenVINO (Intel iGPU, CPU, NPU), run as an agent child for a memory service such as Hindsight; own README |
| `deploy/` | `agent_keys.py` (signing keys and signed agent releases, standalone), `deploy.py` and `ops_env.py` (the maintainer's LXC deploy) |
| `design/` | Design notes: `routing-algorithm.md`, `roadmap.md` (stages and decisions), `decision-engine.md`, `gpu-guard.md`, memory and session designs; logos (generated with an image model, metadata removed) |
| `docs/` | User documentation (this folder, English and German), `docs/adr/` (Architecture Decision Records, MADR 4.0, index in `docs/adr/README.md`), `docs/protocol/` (router–agent protocol schemas), `docs/security/` (threat model, risk register, reviews) |
| `test/` | Test suite, fakes, dev environment, test bench |
| `tools/` | measurement scripts for the GPU guard (load test, stage-2 night run) |
| `monitoring/` | Prometheus + Grafana next to the router (compose, scrape config, provisioned dashboard, secret renderer, `deploy_ct.py`), own README |
| `.github/workflows/ci.yml`, `CHANGELOG.md`, `SECURITY.md`, `AGENTS.md` | CI (lint, Go vet/test, Windows cross-build, self-tests; the end-to-end suite nightly), release history, vulnerability reporting, development workflow |
