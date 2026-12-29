# Configuration

**English** · [Deutsch](configuration.de.md) · [README](../README.md)

## Files

| File | Purpose |
|---|---|
| `/etc/skirnir-router/config.yaml` | The configuration (root, 0640: the router reads it through its group `skirnir-router`, ADR-0086). Start from [router/config.minimal.yaml](../router/config.minimal.yaml) (a small, safe start: one role, one client; `router.py --init` fills it in, see [install-router.md](install-router.md#first-configuration)) or [router/config.example.yaml](../router/config.example.yaml) (the full reference with every option and its comment). |
| `/var/lib/skirnir-router/roles.yaml` | Overrides written by the web UI into the router's state folder (`router.state_dir`); survives deploys and upgrades. The router writes all its own files there - `roles.yaml`, `nodes.json`, journals, metrics, a SQLite session store named by a relative `sqlite:///` URL (ADR-0114) - and nothing in `/etc/skirnir-router` (ADR-0086). Without `state_dir` they lie next to `config.yaml`, which only suits development: the service's account cannot write `/etc/skirnir-router`. |
| `/etc/skirnir-router/secrets.env` | Secrets as environment (root, 0640 for the router's group; [install-router.md](install-router.md#secrets)). |

Roles, catalogue and most runtime settings are editable in the UI; the UI writes them to `roles.yaml`. Ports, TLS, Basic Auth,
identities, provider endpoints and the egress allowlist remain deploy matters on purpose. Catalogue entries from both files
are merged field by field: a measurement in `roles.yaml` replaces the size fields (weights, KV, measured values) as a unit,
while other fields from `config.yaml` such as `max_parallel` or capability overrides keep applying.

After every change: `python3 router.py --check /etc/skirnir-router/config.yaml` (unknown keys are reported with a suggestion;
`--pure` ignores `roles.yaml`) and `python3 router.py --posture /etc/skirnir-router/config.yaml`.

`router/config.example.yaml` names every key the schema knows. A key the example does not set is a commented line with
its default and what it does (`# key: value   # ...`), in the section where it belongs; keys that are explained nowhere
else are listed under [keys without a section of their own](#keys-without-a-section-of-their-own). CI checks this with
`test/check_config_example.py` ([ADR-0203](adr/0203-the-example-configuration-lists-every-key-checked-in-ci.md)); the
only keys it leaves out on purpose are the old names `budget_month_chf` and `price_chf_per_m` (ADR-0105).

Every number is checked for its kind before it is used (router 0.63.0, ADR-0177): text that is no number, `true`/`false`,
`null`, `.inf`, `.nan`, an integer beyond the float range and, for a count such as `offline_after_misses` or a model's
`max_parallel`, a fraction are refused with the key's name. Numeric text (`"30"`) still loads. The ranges the web UI
enforces do not apply to the file: it may set shorter timings than the UI offers.

## Client identities on the inference port

`router.client_auth` knows the clients and introduces them in two phases: `mode: observe` serves everything, counts unknowns and
writes them to the audit log; `mode: enforce` answers without a valid identity with 401 (Ollama, OpenAI or Anthropic error format).
`/` and `/api/version` stay open. `locked: true` prevents the mode from being changed via UI or API.

Three ways, in this order: `Authorization: Bearer <token>` (this is how the Home Assistant Ollama integration sends its API key,
OpenAI clients likewise; Anthropic clients may send the token as `x-api-key` instead), `Authorization: Basic <client>:<token>`
and **source IP** for clients that cannot send a header (e.g. `node-red-contrib-ollama`, which only sends its key to
ollama.com). A wrong token does not fall back to the IP, it counts as `bad_token`. Tokens are 256 bits of randomness, only
their **sha256** is stored – the check runs on every request, PBKDF2 would be self-sabotage here.

```yaml
client_auth:
  mode: enforce
  locked: true
  audit_log: /var/log/skirnir-router/audit.jsonl
  audit_log_max_mib: 64   # rotate at 64 MiB, keep 5 generations (ADR-0132)
  audit_log_keep: 5
  clients:
    home-assistant: { token_sha256: "…", roles: ["*"], models: true, requests_per_minute: 120 }
    node-red:       { token_sha256: "…", ip: ["192.0.2.20"], roles: ["*"], models: true }
    batch-jobs:     { token_sha256: "…", roles: ["gross"], models: false, max_priority: batch, cloud: false, data_class: internal }
```

| Per client | Meaning |
|---|---|
| `roles` | Roles the client may use (`["*"]` or missing = all); model listings show it only these ([ADR-0131](adr/0131-model-listings-follow-the-clients-grants.md)) |
| `models` | Concrete model names: `true` = all, `false` or missing = none (roles only, load-time warning), or a list of the allowed names, e.g. `[qwen3-coder:30b, nomic-embed-text]` (a name without a tag means `:latest`); listings show only these ([ADR-0140](adr/0140-a-client-may-be-granted-a-list-of-concrete-models.md), since router 0.42.16; in the web UI: `*`, empty or a comma list) |
| `requests_per_minute` | Rate limit; above it 429 |
| `max_concurrent` | Requests in progress at once, default 4; the next one gets 429 with `Retry-After: 1` ([ADR-0063](adr/0063-bound-concurrency-and-body-size-per-client.md)) |
| `max_body_mib` | Body size, default 16; above it 413: a declared size before any work, a chunked body while it is read (ADR-0063, ADR-0129) |
| `max_priority` | Highest admission priority the client may claim |
| `cloud`, `data_class` | Cloud tiers allowed, declared data class ([below](#cloud-as-a-tier-in-roles)) |
| `cloud_budget_month` | The client's spend on cloud tiers per calendar month over all providers, in the catalogue currency; exhausted = its cloud tiers are skipped, local tiers continue; 0 or missing = no limit ([ADR-0135](adr/0135-a-client-can-have-its-own-monthly-cloud-budget.md)) |

The audit log (`audit_log`) rotates by size when `audit_log_max_mib` is set (1-4096): before a line goes into a file that reached the limit, the file becomes `audit.jsonl.1`, older generations move up to `audit_log_keep` (1-100, default 5) and the oldest is removed. `0` or no setting means no rotation, as before router 0.42.9; then an external tool such as logrotate has to bound the file ([ADR-0132](adr/0132-the-router-rotates-its-audit-log-by-size.md)). Without `audit_log` in the configuration the router writes `/var/log/skirnir-router/audit.jsonl`. While the audit log is on and `audit_log_max_mib` is 0 or unset, `router.py --posture` and the start log report `audit_log_unrotated` (info): the router cannot see whether an external tool bounds the file, so the line stays until you set `audit_log_max_mib`, also when logrotate already does the work ([ADR-0205](adr/0205-the-posture-report-names-an-audit-log-the-router-does-not-rotate.md)). Use one of the two, not both on the same file.
Refusals of an identified client (`rate_limited`, `concurrency_limited`, `body_too_large`, `forbidden`) are written at most once a minute per client and kind; the next line carries `suppressed` with the number withheld, and the client's counters in the UI and the metrics count every refusal (since router 0.42.11, [ADR-0134](adr/0134-refusal-audit-lines-of-identified-clients-are-throttled.md)).
| `privacy_check` | Content check before a cloud tier (below) |
| `rerank` | Right to use the [rerank endpoint](reference.md#optional-rerank-endpoint) |
| `inference` | `false` = only the rerank endpoint, everything else 403 |
| `ip` | Source addresses for clients without a header |

Refusals go to the audit log, never with prompts or tokens: `auth_denied` (no valid identity under `enforce`, 401; under
`observe` it is logged as `auth_missing`), `bad_token`, `forbidden` (role, concrete model or inference not allowed, 403),
`rate_limited` and `concurrency_limited` (429), `body_too_large` (413). Clients can also be created in the UI; the router
generates the secret, shows the plain text exactly once and stores the hash in `roles.yaml`. Such a client starts with
every role and with cloud tiers allowed; narrow it in its view in the web UI (`#client/<name>`), which shows the same
fields as for a client from `config.yaml`. The **Try** button uses the
internal identity `skirnir-ui`, which is only valid from localhost.

### Temporary grants for a measuring window

A client that measures candidate models for a few hours (a model test bench at night) does not need them in its
permanent `models`. One admin call on the control port grants the named concrete models until a given time and quiets
the measured nodes for the same window (since router 0.58.0, [ADR-0173](adr/0173-a-client-gets-a-temporary-grant-of-concrete-models-with-the-measuring-quiet.md)):

```
POST /admin/clients/<name>/temporary-grant
{"models": ["candidate-a:7b", "candidate-b:14b"], "until": <epoch seconds>, "reason": "night run 7", "quiet": ["<node fingerprint>"]}
```

- `models`: 1 to 200 concrete model names, added to the client's permanent `models` while the grant runs; the listings
  show them too. Refused: `true`, an empty list, a role, a cloud catalogue model, and every other field. Roles, cloud
  permission, cloud budget, data class and limits stay as configured, and a concrete name is always served by a local
  node, so the grant never reaches a cloud tier.
- `until` (at most 12 h ahead) and a non-empty `reason` as for the quiet of a node
  ([ADR-0061](adr/0061-quiet-a-single-node-for-a-measurement.md)); `quiet` (optional) lists up to 16 node fingerprints
  that are quiet until the same time with the same reason. A quiet is never shortened: a node already quiet for longer
  (another grant, a measurement) keeps its end, which the answer shows; a replaced grant keeps naming its nodes that
  are still quiet.
- Everything is checked first; on a refusal nothing changes: 404 unknown client or node, 409 a client with
  `inference: false`, `expose_concrete_models` off or a node not approved and active, 400 for the body, 503 when the
  state folder cannot record the grant. A second call replaces the grant and keeps its start (`extended: true`); the
  answer names models the client already has permanently (`already_permanent`).
- It ends by itself at `until` (an expired grant authorizes nothing, and the end is written within a second), with
  `DELETE /admin/clients/<name>/temporary-grant` (never refused; the quiet keeps its own end and is listed in
  `quiet_still`), when the client is removed, and with a router restart: it is not restored.
- Start and end are entries in the audit log and the decision journal: `temporary_grant` and `temporary_grant_end` with
  `why` (`expired`, `revoked`, `client_removed`, `router_restart`). `/admin/state` shows the running grant under
  `client_auth.clients.<name>.temporary_grant`, the web UI marks it ⏳ in the client table and shows its end time in the
  client's view. The record `temporary_grants.json` in the state folder only makes sure the end is written after a
  crash.

## Roles and tiers

```yaml
roles:
  standard:
    exposed_as: standard:latest
    priority: normal                      # interactive | normal | batch (admission)
    tiers:
      - { model: qwen3.6:35b-a3b, num_ctx: 65536 }
      - { model: qwen3.6:35b-a3b, num_ctx: 32768 }
      - { model: gemma4:12b,      num_ctx: 65536 }            # fallback tier on the second node
      - { model: granite4.2:8b,   num_ctx: 32768, busy_ok: true }   # may run on a GPU that is gaming
  assist:
    priority: interactive
    options: { temperature: 0 }           # sampling defaults for the local tiers (ADR-0093)
    system_append:                        # text only for the model that serves (ADR-0094)
      granite4.2:8b: "Answer in at most two sentences."
    tiers: [...]
```

- **Every tier names `model` and `num_ctx`**, a cloud tier too ([ADR-0156](adr/0156-every-role-tier-names-its-context-size.md)):
  a request with `min_context` skips tiers whose `num_ctx` is smaller. A cloud tier does not send the value to the
  provider; it only decides which of these requests the tier takes. Set it to the context the provider grants for the model (at most its `context_tokens` in the catalogue). `model`
  must be in the catalogue, `num_ctx` a whole number. A missing or malformed tier stops the configuration from loading
  with its place, e.g. `roles.code.tiers[3]: num_ctx missing`.
- **Sampling defaults per role** (`roles.<r>.options`, router 0.30.0, [ADR-0093](adr/0093-sampling-defaults-per-role.md)). Keys:
  `temperature`, `top_p`, `top_k`, `min_p`, `presence_penalty`, `frequency_penalty`, `repeat_penalty` (Ollama names). The
  router fills them into a request for the role when the client leaves them out; a value the client sends wins. They go to
  the role's local tiers only: Ollama nodes get them as options, OpenAI-compatible nodes (llama.cpp, Strata) as request
  fields (`repeat_penalty` as `repetition_penalty`); a cloud tier never gets them, since some cloud models refuse a
  temperature other than their default. A request for a concrete model gets none. Unknown keys, wrong types and values out
  of range stop the configuration from loading. Like `priority`, put them in `config.yaml`: a role saved from the web UI
  does not carry them.
- **System text per model** (`roles.<r>.system_append`, router 0.31.0, [ADR-0094](adr/0094-system-text-per-model-of-a-role.md)).
  Maps catalogue models to text (at most 8000 characters each). When a model with an entry serves a chat request for
  the role, the router appends its text to the leading system message (or sends it as a new leading system message);
  every tier with that model gets it, including a canary, no other model does. Use it for prompt rules one model
  needs and another one does not. `/api/generate`, embeddings and requests for a concrete model are unchanged. The
  route entry in the journal records the appended length, not the text. A model missing from the catalogue, non-text
  or an over-long text stops the configuration from loading. Like `options`, put it in `config.yaml`; a role saved
  from the web UI keeps it. The text reaches a cloud tier like the client's system prompt and is not classified by
  the privacy check, so it must not contain personal data.
- **Ranking = quality ceiling and cold-start order.** If a listed model is already loaded on any node, it wins (among several warm
  ones, the highest ranked). Globally `modes.warm_first`, per role `latency_first`.
- **Context ladder.** The same model with a smaller `num_ctx` is the next tier when the context does not fit into VRAM.
  Fit check: `VRAM need = weights + context cost × num_ctx/1000 + 0.8 GiB`. Weights and context cost per model live in the
  catalogue (`models:`), measured with the UI button **Measure** (loads at 8k and 32k, reads `/api/ps`) or estimated.
  Reference values: [operations.md](operations.md#measurements-as-a-reference).
- **Context fit** (router 0.50.0, [ADR-0160](adr/0160-tier-selection-skips-tiers-too-small-for-the-prompt.md), off by
  default). Ollama does not refuse a prompt longer than `num_ctx`: it drops the oldest messages and answers as usual. With
  context fit on, the router estimates the prompt's tokens before it chooses a tier (digits one token each, other text UTF-8
  bytes / 3.5; images do not count) and skips every tier whose context cannot hold the prompt plus a reserve for the
  answer. The reserve is the request's `num_predict` (OpenAI and Anthropic `max_tokens` arrive as it), at most
  `max_output_reserve_tokens`, otherwise `output_reserve_tokens`. A local tier's context is its `num_ctx`, lowered by a
  `num_ctx` the request sends itself; a cloud tier keeps its `num_ctx`, so a cloud tier with enough context stays
  eligible. The decision log lists a skipped tier in `skipped` with reason `context_too_large`. If no tier the request may
  use can hold it, the answer is **400** `context_too_large` with the numbers; if one can but cannot serve right now, the
  request waits for it as usual or gets that tier's 503 (for example `gpu_busy`), whose blockers and text also name the
  skipped tiers. Managed sessions (the context manager fits them), embeddings and concrete models are not checked.

  ```yaml
  modes:
    context_fit:
      enabled: false                    # global; also in the web UI
      output_reserve_tokens: 2048       # reserve when the request names no num_predict
      max_output_reserve_tokens: 8192   # a larger num_predict counts only this much
  roles:
    code:
      context_fit: true                 # per role; empty = the global value
  ```

  A client that sends its whole history with its own small `num_ctx` and relies on Ollama to cut it gets 400 for a long
  history once its role has context fit on. The estimate is not exact (measured: the real count up to a quarter above it,
  whitespace-heavy text well below it), so near the boundary a tier can be skipped or used wrongly; role text from
  `system_append` is not counted; the context check after the answer still reports a truncation it
  confirms (`context_truncated`). Metric `skirnir_context_fit_total{role, outcome}`: `skipped` (served after skipping a
  tier), `refused` (400), `unavailable` (503 with skipped tiers).
- **Answer retry** (router 0.55.0, [ADR-0169](adr/0169-a-failed-answer-is-retried-once-on-a-later-tier.md), off by
  default). A node can answer with status 200 and still say nothing useful: an empty text (a model that thinks without
  showing it can spend the whole token limit on thinking, and Ollama drops the thinking text), only a thinking trace, or a
  tool call written as text the tool call rescue cannot extract. With the answer retry on, the router judges a role's
  answer that is not streamed and asks a later tier once more: only tiers after the one that failed whose model differs,
  on any node (also the one that answered, which is healthy). Nothing is woken for a retry; waiting for a slot or a
  loading model stays within the request's admission deadline. The client gets the retry's answer, also when it fails
  too (there is no second retry). If no later tier can serve, or the retry ends in an error status, the first answer goes
  back. Codes: `empty`, `thinking_only`, `toolcall_lost` (Ollama nodes with the tool call rescue on), and since router
  0.56.0 `format_invalid` ([ADR-0171](adr/0171-a-structured-answer-is-checked-against-its-format.md)):
  * the request asked for JSON: `format: "json"`, a JSON Schema in `format`, or `response_format` on `/v1`;
  * the text is not JSON, or it breaks a rule of the schema: `type`, `enum`, `const`, `required`, `properties`,
    `additionalProperties`, `items`, the length and count bounds, `minimum`/`maximum`, `anyOf`/`oneOf`/`allOf`;
  * rules the router does not know, such as `pattern`, `format` or `$ref`, never fail an answer. Where one of them changes
    what a known rule covers, the known rule follows it: beside `prefixItems`, `items` covers only the elements after the
    prefix; beside `patternProperties`, `additionalProperties` is not checked; OpenAPI's `nullable: true` lets `null` pass.

  Not judged:
  streamed answers, requests for a concrete model, requests with memory retain or a managed session (their answer is
  persisted), embeddings, Ollama's load and unload calls and `num_predict: 0`. Not judged against its format: an answer
  the token limit cut (`done_reason: length`; a later tier would get the same limit, and the client sees the cut in the
  answer), an answer from an `anthropic` provider (its adapter does not pass the format on), and an answer the check
  cannot read within its bounds (deep nesting, very large schemas or answers, numbers the parser does not convert).

  ```yaml
  modes:
    answer_retry: false                 # global; also in the web UI
  roles:
    assist:
      answer_retry: true                # per role; empty = the global value
  ```

  The answer says what happened ([clients.md](clients.md#the-routing-block)): `X-Skirnir-Answer-Check:
  <code>` on an answer the router judged failed, `X-Skirnir-Retry: <code>` on the answer of a retry. The decision log
  lists the tiers left out in `skipped` with reason `answer_retry` and writes one `answer_retry` event per retried
  request with the code, the failed tier and the result. Metric `skirnir_answer_retry_total{role, reason, result}` with
  result `retried`, `bad_again` (the retry failed too), `no_tier` or `retry_failed` (first answer returned). A failed
  answer costs up to twice the time and tokens, and on a cloud tier money; a model that legitimately says nothing is
  retried too.
- **Prefix affinity** (router 0.60.0, [ADR-0175](adr/0175-a-conversation-without-session-id-keeps-its-warm-node-by-a-keyed-prefix-hash.md),
  off by default). A node's prompt cache holds the start of the conversations it served, so the next turn on the same
  node does not compute the system prompt and history again. A client that sends `routing.session_id` stays on that node
  ([clients.md](clients.md#the-routing-block)); most agent clients and SDKs send no session id. With prefix affinity on,
  the router recognises a chat by its start, the messages up to and including the first user message, and keeps it on
  the node that served it: when the tier the selection chose has the same model, that node is a candidate for it, holds
  the model warm at a context the request can use without a reload, has a free slot and is not steered away from by the
  selection (GPU guard high load or throttling, a breaker probe, recent errors), it serves. The tier stays the one the role's order and its rules choose, and a
  request never waits for a busy warm node; then the selection's own node serves. A changed system prompt or first
  message is a new conversation. An explicit `session_id` wins.

  Only a keyed hash is kept: HMAC-SHA256 under a random key made at start and held only in memory, over the client's
  identity and those messages. No content is stored, and the hash appears in no log, header, body, journal entry or
  metric. Entries expire like session affinity (`router.session_affinity_ttl_s`, 30 min); a restart forgets them. Only
  requests with a client identity take part (one anonymous caller cannot be kept apart from another). Each client has
  its own table of at most 1,000 entries (least recently used first out), so one client can neither steer nor probe
  another's entries, nor push them out with many conversations of its own. Not covered: `/api/generate`, embeddings, concrete models, managed sessions; a cloud tier and the answer
  retry's attempt are not remembered.

  ```yaml
  modes:
    prefix_affinity: false              # global; also in the web UI
  roles:
    code:
      prefix_affinity: true             # per role; empty = the global value
  ```

  The `routing` block and the journal's `route` entry say `affinity: "prefix"` when the router derived the affinity, and
  `reason: affinity` when the remembered node served. `/admin/state` shows the number of entries (`prefix_affinities`),
  `/metrics` the gauge `skirnir_prefix_affinities`. With one or two GPU nodes the gain is small: it pays off where several
  nodes hold the same model warm for agents with long prompts. A client identity shared by several people is one scope;
  give them their own identities.
- **Benchmark.** The UI button **Benchmark** measures generation and prompt speed of a loaded model (one warm-up, two runs,
  200 tokens, temperature 0) with `router.benchmark.prompt` (router 0.37.0,
  [ADR-0106](adr/0106-language-dependent-defaults-live-in-the-configuration.md)). The default is the German prompt of all
  earlier measurements, unchanged. Tokens per second depend on the language of prompt and answer (tokenizers split
  languages into differently many tokens), so set a prompt in your clients' language and compare only results with the
  same `prompt_id`, which every result records.

  ```yaml
  router:
    benchmark:
      prompt: "Explain in about 200 words what a network router does and how it differs from a switch."
  ```
- **Busy.** A node is `busy` when foreign VRAM (used − Ollama − desktop baseline) exceeds the threshold or the GPU is loaded
  without router requests. Then only `busy_ok` tiers run; non-`busy_ok` models are unloaded every 30 s. The desktop baseline is
  learned per node (median of hourly means while the GPU is quiet) and capped by a policy value. Leaving `busy` is easier
  than entering it (hysteresis): the node stays busy while the load is above `busy_exit.gpu_util_pct` (20 %) and foreign VRAM
  is in use, and only after `below_for_s` of quiet does it become free - a light game hovering around the entry threshold
  otherwise flipped the node every few seconds.
- **Game and memory as facts (agent 0.17.0, Windows).** The agent reports whether a game is running (process path under a
  Steam library or the install folder of a known game publisher; by the name of a large program in such a folder when
  the path is not readable) and the free main memory (available RAM and free commit). A running game makes the node `busy`
  after `busy_enter.game_sustain_s` (10 s), even when it uses little VRAM, and keeps it busy for `busy_exit.game_quiet_s`
  (60 s) after it ends. Since router 0.8.7 / agent 0.19.0 this applies only to a game that needs the GPU: the agent also
  reports the game's own GPU use (dedicated + shared graphics memory, highest engine load, over all game processes), and
  the game counts once it reaches `busy_enter.game_min_gpu_gib` (2 GiB) or `game_min_gpu_pct` (10 %), or during memory
  pressure; from then on it holds the node busy until it ends. Shared memory counts because a game that gets no VRAM next
  to a large model moves there. A light game (measured: 735 MiB, 2 %) leaves the node free, and prewarm still runs; a
  prewarm skipped while the game was still being judged runs once it counts as light or has ended (0.8.8). An
  agent that does not report GPU use gets the old behaviour. `game_heavy` and its reason are in `/admin/state`.
  Since agent 0.36.0 `game.enabled: false` in the agent configuration switches detection off (ADR-0103); the agent then
  reports `enabled: false` and the router knows no game for the node. A node without a GPU (`gpu_present: false`,
  ADR-0102) has no GPU busy detection; the router sizes its models by the memory facts below.
  When available RAM or free commit stays below `memory_pressure.min_free_gib` (8 GiB) for
  `memory_pressure.polls` heartbeats (2), the node is under memory pressure: nothing is loaded cold and no prewarm runs,
  loaded models keep answering and nothing is unloaded. Reason code `memory_pressure` with `Retry-After` 60 s.
  `skirnir-agent game` prints what the agent detects.
- **Prewarm.** After coming online and after `busy → free` the router preloads the rank-1 models of the roles, as many as fit
  into VRAM together. A prewarm skipped under memory pressure is made up for once the pressure is over and `prewarm.free_delay_s`
  has passed, if the node is still free (0.80.1, [ADR-0221](adr/0221-a-prewarm-skipped-under-memory-pressure-is-made-up-for-afterwards.md)). A **residency rule** brings back an evicted rank-1 model once the evictor has not been requested for
  5 min – otherwise "warm first" would stay stuck on the fallback tier forever.
- **Concrete models** (`qwen3-coder:30b`) remain directly callable (`expose_concrete_models`) and go 1:1 to a node that has
  them; otherwise 404 as with Ollama. A client needs `models: true` for them; without the setting it gets roles only and
  the router warns at load time (ADR-0052). Since router 0.42.8 the listings (`/api/tags`, `/v1/models`) show a
  client only the roles it may use and concrete names only with `models: true` (ADR-0131); since router 0.42.10 `/api/ps` too: a role-only client sees its loaded roles by role name, without model or node (ADR-0133).
- **Canary** (`roles.<r>.canary: {model, num_ctx, percent}`) sends a share of the traffic to a candidate, even cold.
  **Shadow** (`roles.<r>.shadow`) repeats a share of the requests after the response, without streaming, against a second model on
  a free node; the client notices nothing, speed and error rate end up in the statistics. Without
  `num_ctx`, a canary or shadow gets the context of the role's first tier.

### Reasoning levels per model

Router 0.53.0, [ADR-0166](adr/0166-reasoning-levels-are-carried-through-the-router.md). A client's reasoning level
(`think` or `reasoning_effort`: `minimal`, `low`, `medium`, `high`, `xhigh`, see
[clients.md](clients.md#reasoning-levels)) reaches the model as far as the model takes it. Two optional catalog keys say
what it takes; without them nothing changes for an existing configuration:

| Key | Ollama node | OpenAI-compatible node, OpenAI cloud model |
|---|---|---|
| none (default) | `think: <level>` for `low` to `xhigh` (`minimal` becomes `low`) | no level is sent; the server's default effort |
| `think_levels: [low, medium, high]` | only these levels | these levels as `reasoning_effort` |
| `think_budget: {field, tokens}` | as without a key | a level's tokens under `field`, no `reasoning_effort` |

A level the model does not take becomes the nearest level it takes (the lower one on a tie), or thinking on when it takes
none; `X-Skirnir-Think` in the answer says which. `think: false` is unchanged: `reasoning_effort: "none"` on an
OpenAI-compatible node (or the field `think_off` names, see below), the model's `reasoning_off` in the cloud (see
[cloud](#cloud-as-a-tier-in-roles)).

```yaml
models:
  qwen3.8:27b:                  # Ollama node whose Ollama predates xhigh
    weights_gib: 17.0
    think_levels: [low, medium, high]
  example-moe-q2:               # OpenAI-compatible node that takes reasoning_effort levels
    weights_gib: 31
    think_levels: [low, medium, high]
  example-reasoner:             # OpenAI-compatible node that takes a thinking budget instead
    weights_gib: 24
    think_budget:
      field: reasoning_budget_tokens   # a request field; one level deep also works (chat_template_kwargs.thinking_budget)
      tokens: { low: 4096, medium: 12288, high: 32768 }
```

`think_levels` and `think_budget` exclude each other; with `think_budget` its `tokens` name the levels the model takes.
`field` may not be a field the router writes itself (`model`, `messages`, `max_tokens`, `reasoning_effort`, the sampling
fields …); a budget is 1 to 1,048,576 tokens. On a cloud model both keys need `reasoning: true` and a provider of kind
`openai` (the `anthropic` adapter sends no thinking settings). Put a level in only after you know the server takes it: an
OpenAI-compatible server usually refuses a `reasoning_effort` value it does not know with HTTP 400, and the client gets
that error. Check with one request per level and look at the server's thinking length (`eval_count`, or the length of
`thinking`). `PUT /admin/config` and the web UI keep both keys.

**Off on an OpenAI-compatible node** (router 0.54.0, [ADR-0168](adr/0168-an-openai-compatible-node-names-the-field-that-turns-thinking-off.md)).
`think: false` (or `reasoning_effort: "none"`) reaches such a node as `reasoning_effort: "none"`. Some chat templates
switch thinking with a variable instead, which the server takes as `chat_template_kwargs`. For such a model, name that
field and its value:

```yaml
models:
  example-reasoner:
    weights_gib: 24
    think_off: { field: chat_template_kwargs.enable_thinking, value: false }
```

With `think_off`, `think: false` sends `{"chat_template_kwargs": {"enable_thinking": false}}` and no
`reasoning_effort`; a level, `true` or no `think` send nothing from this key. `field` follows the same rules as
`think_budget.field`. `value` is `true`, `false`, a whole number or a printable text of at most 64 characters. The key
may share a parent field with `think_budget` (for example both under `chat_template_kwargs`): a request is either off or
a level. On an Ollama node the key does nothing (Ollama takes `think: false` itself); on a cloud model it is refused, use
`reasoning_off` there. Check that it works with one request with `think: false`, before and after: the answer's
`eval_count` (output tokens, thinking included) and the time to the first token drop. The answer's missing `thinking`
proves nothing, because the router drops the server's reasoning text for `think: false` anyway. `X-Skirnir-Think` says
`false` either way. `PUT /admin/config` and the web UI keep the key.

The context size is not a level and does not travel this way: an OpenAI-compatible server's context is fixed when it
starts, and a request's `num_ctx` never reaches it ([ADR-0167](adr/0167-the-request-num-ctx-does-not-reach-an-openai-compatible-node.md)).
Write the tier's `num_ctx` to match the server's start setting.

## Scheduler, circuit breaker, admission

- **Score** among the candidates of a tier: warm +100, per running request −10, full node −50, free VRAM (share) ×2, weight ×1,
  speed (EWMA tok/s / 100) ×2, error rate of the last 20 results ×20, breaker probe −5, switching to a standby Ollama −60
  ([reference.md](reference.md#optional-openai-compatible-node)). Weights in `modes.score` (keys `warm`, `inflight`,
  `saturated`, `vram_free`, `weight`, `speed`, `errors`, `half_open`, `switch`), editable in the UI; enter only weights that
  differ from the defaults.
- **Statistics per `model@node`:** mean of the last 20 warm runs and EWMA (α 0.3) for tok/s and time to first token, results
  ok / error / timeout / structured_error. Persisted in `perf.json`.
- **Circuit breaker per node** (`modes.breaker`): three backend errors in 60 s → `open` (30 s), then `half_open` with exactly
  one probe. A restart of the node resets it. Retry on another node on connection error or 5xx before the first byte.
- **Circuit breaker per model on a node** (router 0.79.0, ADR-0219), with the same thresholds: an error status the node's
  server answers with (500 and every other 5xx except 501, 502, 503 and 504) counts for that model on that node, not for
  the node. While it is open, the role takes its next tier, on the same node too, and the request that failed moves on to
  it at once; a 503 names the model with the code `model_failing`. Connection errors, timeouts, a lost tunnel and 502, 503
  and 504 count for the node as before, and so do failures of two or more models of one node within the window with no
  good answer between them. Journal event `model_breaker`, problem `model_failing`, `model_breakers` in the node's state.
- **Model switch:** while a node is loading a model, further requests that would need that node wait for the load to
  finish instead of getting 503 (event `wait_load`). The same holds before a cold pick: if a local tier ranked before the
  picked tier is loading its own model, the request waits once for that load (at most until its admission deadline)
  instead of going to the cloud (ADR-0095) or loading a lower model beside it (ADR-0096). A lower tier that is already
  loaded is still taken at once.
- **Admission** (`modes.admission`): at most `max_inflight` concurrent requests per node (policy in the registry, default 2 –
  should match the node's `OLLAMA_NUM_PARALLEL`). Further requests wait in the router; when a slot frees up, the best rank from
  priority class and age wins (`aging_s` 30 s so that batch does not starve). `max_queue` exceeded → 503 immediately.
- **Models without parallel requests:** `models.<m>.max_parallel` caps concurrent requests per node for one model. qwen3.8
  (architecture qwen35) cannot run two requests at once in Ollama; a second request sent anyway waits in Ollama's own queue,
  and Ollama then reloads the runner as soon as the first one finishes (5–7 s, context checkpoints and prompt cache lost).
  With `max_parallel: 1` the second request waits in the router instead, with priority, and the runner stays.
- **Waiting budget per priority class** when the request sets no `deadline_ms`: `max_wait_interactive_s` (60 s; a voice
  command that waited a minute is lost anyway), `max_wait_s` for normal (600 s; agent requests often take minutes) and
  `max_wait_batch_s` (1800 s).
- **Interactive requests do not queue behind a busy warm model** if another local tier can serve right away: first a free
  warm tier, then a free cold one, other nodes before the busy one (never a cloud tier on this path); the decision log shows
  `reason: fallback`. A cold tier on the busy node is taken only if it fits beside the model that is answering there;
  one that would need that model's memory would evict it as soon as its request ends (ADR-0097). Without a busy warm
  model, warm first decides as before; if no tier is free, the request waits within its interactive budget.
- **Observation mode** (`decision_engine.observe_blocked`): when a request for a role has to wait, the decision engine
  classifies it in the background with its CPU chain only (embedding, TF-IDF, rules; never the LLM, which would queue on
  the very GPU being waited for), and the decision log records `decision_observe`: class, confidence, the first free lower
  tier of the same role and `would_fallback` for the classes in `observe_light`. Routing does not change; the point is to
  measure how often a free smaller model would have been good enough before letting the router act on it.
  Without `observe_light` the configuration check sets `[standard, assist]`, limited to the names among `options` (router
  0.37.0, [ADR-0106](adr/0106-language-dependent-defaults-live-in-the-configuration.md)); with roles named differently,
  list your light classes. A given list is taken as is, and `[]` means that no class counts as light.
  `observe_all` goes further: every request to `/api/chat` or `/api/generate` is classified in the background when it starts,
  and when it ends the router appends one line to `requests.jsonl` next to the configuration (`observe_path`): class,
  duration, waiting time, tokens, thinking, tool count, client, role, outcome - no prompt contents. A separate file, so the
  decision log keeps its window; it rotates at 20 MB. The response never waits for the classification.

## Waking nodes

When no candidate is left for a request, the router may wake one offline node that knew the model and then route the
request again (router 0.41.0, ADR-0117). A node takes part when its policy or static entry says `wol: true` (the name stays
from the Wake-on-LAN-only days); `waker` says how. The waiting is the same for every waker: the router polls the node every
2 s for up to `router.wol.wait_up_s` (90 s), and tries the same node again only after `router.wol.cooldown_s` (300 s). A
waker that reports *sent* only means the signal left the router; the poll decides whether the node came up.

| Waker | What it does | Needs |
|---|---|---|
| `wol` (built in, default) | UDP magic packet to each of `router.wol.broadcast_addresses`, port 9, again every `retry_interval_s` while waiting | the node's MAC (from the agent or the policy), the router in the same broadcast domain |
| `http_webhook` | one `POST` with the fixed JSON body `{"event": "wake", "node": "<name>", "mac": "<mac or null>"}` per attempt | a configured final URL; optional bearer token |

```yaml
router:
  wakers:
    plug:                                  # any name except wol
      kind: http_webhook
      url: https://automation.example.net/api/webhook/skirnir-wake
      token_env: SKIRNIR_WAKE_TOKEN        # optional; the token comes from the environment (secrets.env)
      timeout_s: 10                        # whole call, 1-60 s
      repeat: false                        # true = send again every router.wol.retry_interval_s
nodes:
  pc-example: { wol: true, waker: plug }   # a registered node takes this as its base; the policy key waker overrides it
```

- **Where the webhook goes:** a Home Assistant webhook trigger (`/api/webhook/<id>`) that switches a smart plug or calls
  `wake_on_lan.send_magic_packet` in another subnet, an ioBroker or openHAB rule behind an HTTP endpoint, or a controller
  of your own. The body names the node, so one endpoint can serve several nodes.
- **Transport rules** (ADR-0124, the same as for cloud providers in ADR-0048): HTTPS, plain HTTP only to literal
  `127.0.0.1` or `::1`; no credentials, query or fragment in the URL; a redirect is refused, not followed (enter the final
  URL); `timeout_s` bounds the whole call, and a slow receiver only delays the request that waits for this node. The token is
  sent as `Authorization: Bearer ...`; if `token_env` is set but the variable is empty, nothing is sent. The log names only
  the receiver's host, never the URL path (a Home Assistant webhook ID is a secret).
- **`repeat`** stays off for anything that toggles: a second "press the power button" would switch the machine off again.
  Turn it on for idempotent calls ("plug on") if the receiver may miss the first one.
- **Choosing per node:** `nodes.<name>.waker` in the configuration file, or the policy key `waker` through the admin API
  (`POST /admin/nodes/<fp>/policy {"waker": "plug"}`, `null` returns to `wol`). The policy accepts only `wol` or a name
  from `router.wakers`; destinations and secret references live only in the configuration file. An unknown name in the
  configuration is refused at load.
- **No command waker:** the router runs unprivileged and executes nothing that the configuration names (ADR-0118). Power-on
  through a BMC (IPMI, Redfish) or a cloud API goes through a webhook receiver that holds those credentials; a native `ipmi`
  waker is not implemented yet.

## Auto role: the decision engine

A client that does not know which role fits asks `auto:latest`. A chain of engines picks one of the configured roles; uncertain
(small gap between rank 1 and 2, high entropy, low probability) means: next engine, at the end `default`.
Design: [design/decision-engine.md](../design/decision-engine.md) (German), measurements:
[decision-eval/README.md](../decision-eval/README.md) (German).

| Engine | What | Top-1 on 132 unseen test cases | Latency | Where |
|---|---|---|---|---|
| `embed` | `multilingual-e5-small` as ONNX int8 (113 MB) + softmax head, own container ([decision-embed/](../decision-embed/)) | **0.932** | 10–19 ms | CPU, 4 cores, 456 MiB |
| `local_llm` | small model through the router itself with an enforced JSON schema | **0.977** | ~200 ms warm | GPU node |
| `tfidf` | character n-grams + softmax regression, 570 KB JSON in-process ([decision-eval/train_tfidf.py](../decision-eval/train_tfidf.py)) | 0.848 | < 1 ms | in the router |
| `rules` | keywords, deterministic, end of chain | 0.523 | 0.1 ms | in the router |
| `jevlike` | [Jevlike](https://github.com/vinnylarouge/jevlike) adapter ([decision-jevlike/](../decision-jevlike/)); built, measured, not worth it for fixed roles | 0.750 | 15 ms | own service |

The table is one split of the earlier data set (2026-09-17). Retrained on the neutral data (router 0.25.1, ADR-0077)
and measured over 50 splits of the templates: tfidf 0.91 ± 0.06, embed 0.96 ± 0.03, the same as before within the
spread; one split alone moves top-1 by several points
([design/decision-training-data.md](../design/decision-training-data.md)).

Recommended chain `[embed, local_llm, tfidf, rules]`: embed decides in under 20 ms, when uncertain (~6 % of cases) the router asks
the LLM, and if the GPU node is down, tfidf and rules take over. Routing accuracy of the chain 0.947; CPU only
(`[embed, tfidf, rules]`) 0.909.

```yaml
decision_engine:
  enabled: true
  role: auto                                   # appears as auto:latest in /api/tags
  options: [standard, gross, assist, code]
  default: standard
  chain: [embed, local_llm, tfidf, rules]
  policy: { min_top_probability: 0.5, min_margin: 0.2, max_entropy_ratio: 0.75 }
  tfidf: { model_path: /etc/skirnir-router/decision-tfidf.json }
  embed: { endpoint: http://127.0.0.1:8082, timeout_s: 2 }
  local_llm: { model: "assist:latest", timeout_s: 20, descriptions: { code: "programming, scripts, debugging", ... } }
  capture: { enabled: false, path: /var/lib/skirnir-router/decisions.jsonl, clients: [], anonymize: true }
```

`config.example.yaml` ships this block enabled with the chain `[embed, local_llm, tfidf, rules]`. The tfidf file and the embed
container are optional ([install-router.md](install-router.md#optional-decision-engine-for-the-auto-role)): if the tfidf file
cannot be loaded, the router logs a warning at start and leaves the engine out; if the embed container does not answer, each
decision logs a warning and continues with the next engine. Without them set `enabled: false` or a shorter chain such as
`[local_llm, rules]`. `local_llm` needs `descriptions` for the roles; the names alone tell the model nothing.

The result is in `routing.decision` (distribution, engine, latency, uncertainty reasons, fallback trace), in the metrics
`skirnir_decision_*` and in the decision log. `POST /admin/decide` queries one engine directly, `GET /admin/decision` shows chain,
policy and health. **Capture** writes training data (JSONL) only for opted-in clients, anonymised (keys, e-mail, IP, URL, long
numbers) and with a group hash; the clients' real role choices (`client`) stay separate from engine pseudo-labels (`engine`).
The embedding head retrains from that in seconds; the embedding model stays.

## Cloud as a tier in roles

Cloud providers are **models in the catalogue** (`"openai:gpt-5-mini": {cloud: openai, provider_model: gpt-5-mini, price_per_m: {...}}`)
and sit as a tier in exactly those roles that are allowed to use them. Concrete cloud model names are not directly callable
(404), only via roles. A cold local model wins over the cloud. Three cases in which the cloud gets its turn: no local node can
(all gaming or off), a capability is missing locally, or the client demands it (`routing.execution: cloud`).

Limits (`router.cloud`):

- **Data classes as a declaration**, not a content classifier: `routing.data_class`, else `clients.<c>.data_class`, else
  `default_data_class` (**personal**). Cloud only up to `max_cloud_data_class` (**internal**). Consequence: whoever declares nothing
  never goes to the cloud. Exception: an [institutional provider](#institutional-providers) takes its own limit.
- **Content check instead of a blanket block** (router 0.13.0, opt-in per client: `clients.<c>.privacy_check: true` and
  `router.cloud.privacy_check.enabled: true`): for a client whose class is `personal` by default (not declared), the cloud tier
  stays a candidate, and when it is actually chosen the request is checked: rules on what the user wrote (operator `terms`
  such as family names, e-mail, phone, IBAN, AHV, street address, built-in keyword groups for health, finances, credentials,
  relationships, law), then a classifier on the router host (decision-embed `POST /privacy`, e5-small plus a trained head,
  a few ms). Above its threshold, on a rule hit, or when the classifier does not answer (fail closed) the request stays
  local and gets the configured `refusal` sentence as its answer. Before an allowed request leaves, tool results are redacted:
  Home Assistant live-context entries of `redact_domains` (person, device_tracker, todo, lock, camera, ...),
  `redact_device_classes` (motion, presence, door, window, ...) and `redact_names`, and the whole result of `redact_tools`.
  Patterns and texts for other countries and other tool formats: [below](#content-check-locale-packs-and-redactors).
  The journal records `privacy_check` with outcome, rule or probability and the number of redacted entries, never the text.
  A declared `routing.data_class` is never overruled.
- **Credential scan** (`block`): prompts with recognisable keys (`sk-…`, `AKIA…`, `ghp_…`, JWT, `PRIVATE KEY`, `password: …`)
  do not go to the cloud; locally they run normally. It reads every text the provider would receive: message contents
  (also as content parts), tool results, the arguments of tool calls in the history, prompt and system (since router
  0.42.6; before, content parts and tool call arguments were not read), and the IDs of tool calls and results (since
  router 0.78.0, which passes a client's IDs on; an ID other than letters, digits, `_` and `-` up to 40 characters reaches
  the provider replaced by one derived from it; tool results reach the privacy check named only by the client or by
  their call ID, never by position, [ADR-0217](adr/0217-tool-results-are-named-and-keep-their-call-ids-on-every-path-into-ollama.md)).
- **Budget** per provider and month (`budget_month`), in the currency of the catalogue prices (`price_per_m`, per million
  tokens); exhausted = the provider drops out as a tier, from `warn_at_percent` on a Home Assistant problem is raised. Cost
  per request in usage and metrics. See [currency](#currency-of-prices-and-budgets). A client can also have its own
  monthly limit over all providers (`client_auth.clients.<c>.cloud_budget_month`, since router 0.42.12, ADR-0135).
- **Egress allowlist** for `base_url` (+ `egress_allow`), keys only from `secrets.env`, never in the log; circuit breaker as
  with nodes; shadow runs never go to the cloud.
- **Transport:** providers require the final HTTPS endpoint. HTTP is supported only for explicitly allowlisted literal
  loopback addresses (127.0.0.1 and ::1). Provider redirects return an upstream error.

Adapters: `openai` (also for OpenAI-compatible endpoints) and `anthropic` (Messages API). Both translate into the Ollama format,
after which the same paths as for nodes apply.

**Further OpenAI-compatible providers** (for example Mistral's EU endpoint `https://api.eu.mistral.ai/v1`) need no code:
a provider with `kind: openai`, its `base_url`, `api_key_env` and `secrets_file`, the host in `router.cloud.egress_allow`, and
catalogue entries named `<provider>:<model>` with `cloud: <provider>` and prices. Their order inside a role decides which
provider is asked first. With `render-env.sh`, name the key in `render-env.conf` as `EXTRA_SECRET_KEYS="EXAMPLE_API_KEY"` so it
reaches `secrets.env` (ADR-0080); names must end in `_KEY` or `_TOKEN`, because `secrets.env` is the router unit's environment. See the disabled `mistral` provider in [config.example.yaml](../router/config.example.yaml).

**Turning a cloud model's reasoning off** (router 0.33.0, [ADR-0098](adr/0098-a-cloud-model-names-the-value-that-turns-its-reasoning-off.md)):
for a catalogue entry with `reasoning: true`, a client's `think: false` becomes `reasoning_effort` in the request to an
`openai` provider; `think: true` or no `think` sends nothing and leaves the provider's default. `reasoning_off` names the
value: `minimal` (the default, OpenAI's gpt-5 models) or `none` (servers that ignore `minimal`, for example a reasoning
model served by vLLM). The configuration check refuses other values, and the key without `reasoning: true` or on a local
model. Levels other than off reach a cloud model only with `think_levels` or `think_budget` in its entry (router 0.53.0,
see [reasoning levels per model](#reasoning-levels-per-model)).

```yaml
models:
  "example-llm:reasoner-small":
    cloud: example-llm
    provider_model: example-org/reasoner-small
    reasoning: true
    reasoning_off: none
```

To find the value a model needs, send it a request with `think: false` and a small `num_predict` (64): if the answer
ends with `done_reason: length` and empty content, or `eval_count` is far above the length of the answer, the model still
thinks and needs `none`. The provider's thought (`reasoning_content`, or `reasoning` as vLLM sends it) arrives as
Ollama's `thinking` (`reasoning` in the OpenAI shape, a thinking block in the Anthropic shape), except for a client that
sent `think: false`.

### Currency of prices and budgets

Router 0.37.0, [ADR-0105](adr/0105-currency-neutral-cost-keys.md): the router never converts currencies. Prices
(`models.<m>.price_per_m`), budgets (`router.cloud.providers.<p>.budget_month`), spend and usage costs are all in the
currency you write the prices in. `router.cloud.currency` (default `CHF`, three capital letters, also in the web UI) names
it for display: the web UI shows it with every amount, the provider snapshot carries `currency`, and `/metrics` has
`skirnir_cloud_currency_info`. Changing it converts nothing; change the prices and budgets with it.

```yaml
router:
  cloud:
    currency: EUR
    providers:
      openai: { kind: openai, base_url: https://api.openai.com/v1, api_key_env: OPENAI_API_KEY, budget_month: 20 }
models:
  "openai:gpt-5-mini": { cloud: openai, price_per_m: { input: 0.25, output: 2.0 } }
```

- **Old names.** Up to router 0.36 the keys were `budget_month_chf` and `price_chf_per_m`. They stay accepted with the same
  meaning in `config.yaml`, in `roles.yaml` (catalogue entries and the web UI's setting
  `router.cloud.providers.<p>.budget_month_chf`) and in `PUT /admin/config`. The web UI writes the new names, so a stored
  old name migrates with the next save.
- **Both names in one place:** the same value is accepted; different values are refused, and the message names both keys.
  Across files there is no conflict: a `roles.yaml` value overrides `config.yaml` whichever name each uses.
- **Field and metric names** keep the suffix `_chf` (`spend_month_chf`, `budget_month_chf`, `cost_chf`,
  `skirnir_cloud_*_chf*`), so dashboards, alerts and Home Assistant entities keep working; their values are in the
  configured currency. The Home Assistant cost sensor still has the unit `CHF`.

### Content check: locale packs and redactors

Router 0.42.0 ([ADR-0119](adr/0119-privacy-redaction-per-tool-format-and-locale-pack.md), [ADR-0125](adr/0125-unrecognised-tool-results-pass-unless-the-operator-keeps-them-local.md)).
Without the new keys the content check behaves exactly as before (Swiss and German patterns, Home Assistant redaction,
unrecognised tool results pass). All of them are set in `config.yaml` only; the web UI cannot change them.

| Key under `router.cloud.privacy_check` | Default | Meaning |
|---|---|---|
| `locale` | `ch-de` | Locale pack: the patterns and keyword groups the rules check, the default `refusal` and the marker that replaces a whole tool result. `ch-de`: e-mail, Swiss phone numbers, IBAN, AHV number, street addresses with German suffixes, German and English keyword starts, German refusal. `en`: e-mail, phone numbers (international `+`/`00`, North American, national with a leading 0), IBAN, English keyword starts, English refusal; no national identifier and no street address. Your own `terms` and `refusal` apply on top of either. |
| `redactors` | `[ha_assist]` | Tool formats redacted, in this order. `ha_assist`: Home Assistant's live context (entries of `redact_domains`, `redact_device_classes`, `redact_names`). `generic_json`: configured paths and keys of JSON tool results (below). At least one; `redact_tools` applies independently of the list. |
| `generic_json` | – | Required with the redactor `generic_json`, refused without it. `tools` maps a tool name, or `*` for every JSON result, to dotted paths to remove (`events.*.attendees`: `*` stands for every key of an object or element of a list); an empty list marks a tool as recognised with nothing to remove. `keys` removes keys of these names at any depth in those results. A result of a tool named in `tools` that is not JSON keeps the request local. |
| `unrecognised_tool_results` | `pass` | `keep_local`: a tool result that no redactor recognises keeps the request local. Recognised are Home Assistant's JSON with a `result` text, text with live-context entries, a tool in `redact_tools` and a JSON result of a tool in `generic_json.tools`. With Home Assistant, intent results such as `HassTurnOn` are not live context; list such tools under `generic_json.tools` with `[]` if they may pass. |

```yaml
router:
  cloud:
    privacy_check:
      enabled: true
      locale: en
      redactors: [ha_assist, generic_json]
      generic_json:
        tools: {calendar_events: ["events.*.attendees", owner], HassTurnOn: []}
        keys: [email, phone]
      unrecognised_tool_results: keep_local
```

A request kept local by the redaction gets the refusal like any other; the journal records `result: unredacted` with
`by: redaction:generic_json` or `redaction:unrecognised`. JSON nested deeper than 512 levels (100 for `generic_json`) is not
inspected and also keeps the request local. `/admin/state` shows the locale, the redactors, the mode and,
for `generic_json`, only the number of tools and keys. With `unrecognised_tool_results: pass` (the default), tool results
of formats no redactor knows are sent as they are: the content check protects what the user wrote and the house context
in known formats. Redactors for openHAB or ioBroker are not built yet; they will be added together with test data of
their real formats. Locale packs are added only together with test sentences for their patterns. The privacy classifier
is trained on German and English sentences; another locale pack does not change that.

### Institutional providers

Router 0.34.0, [ADR-0099](adr/0099-institutional-providers-take-their-own-data-class-limit.md):
a model server run by your own organisation (a university or company cluster), cleared under its data protection rules
for personal data. Configure it like any OpenAI-compatible provider and add `trust: institutional` with its own
`max_data_class`:

```yaml
router:
  cloud:
    egress_allow: [llm.example.org]
    providers:
      institution:
        kind: openai
        trust: institutional          # config.yaml only, not editable in the web UI
        max_data_class: personal      # replaces max_cloud_data_class for this provider
        base_url: https://llm.example.org/v1
        api_key_env: INSTITUTION_API_KEY
        secrets_file: /etc/skirnir-router/secrets.env
        budget_month: 0
```

- Its own `max_data_class` **replaces** `max_cloud_data_class` for this provider. It may be any class below the highest,
  so `secret` never leaves the house. With `trust: cloud` (the default) a provider's own class only narrows the global
  limit. A higher value has no effect, and the router logs a warning at start.
- Without its own `max_data_class` an institutional provider gets the global limit like any other.
- Everything else stays: `routing.execution: local`, `clients.<c>.cloud: false`, memory projects with `allow_cloud: false`
  and managed sessions keep requests away from it. The credential scan, HTTPS, the egress allowlist, budget and circuit
  breaker apply.
- The content check (`privacy_check`) runs only for providers whose limit is below the request's class. An
  institutional provider cleared for `personal` gets the request without the check and without redaction.
- A data class says how sensitive data is, not whose it is. Put the institutional model in its **own role**, granted
  only to the clients whose data the organisation may process (`clients.<c>.roles`). Do not add it as a fallback tier to
  roles that household or private clients use.
- `/admin/state` and the cloud table of the web UI show each provider's `trust` and its effective limit (`ceiling`).
- Use the organisation's HTTPS endpoint. A plain-HTTP address inside its network is refused like any other HTTP
  provider.

## Keys without a section of their own

Every other key is explained in its section above, in the linked design documents or in the comment next to it in
[router/config.example.yaml](../router/config.example.yaml). These are explained only here:

| Key | Default | Meaning |
|---|---|---|
| `router.idempotency_ttl_s` | `600` | How long the router keeps the answer (status 200) of a non-streaming request that carries the header `Idempotency-Key` or `routing.idempotency_key` ([clients.md](clients.md#the-routing-block)). A repeat with the same key gets that answer again with `X-Skirnir-Idempotent-Replay: 1`, a concurrent repeat waits for the first. Kept in memory only (at most 500 answers of up to 1 MiB each, gone after a restart); `0` replays no finished answer. Editable in the web UI. |
| `router.hindsight.allow_http_loopback` | `false` | `true` also accepts a plain `http://` Hindsight endpoint on a loopback address (`127.x.x.x`, `localhost`, `[::1]`), for development. Otherwise the endpoint must be HTTPS, without credentials, query or fragment ([design/hindsight-memory.md](../design/hindsight-memory.md)). |
| `router.cloud.data_classes` | `[public, internal, personal, secret]` | The data classes, lowest first. `default_data_class`, `max_cloud_data_class`, a provider's `max_data_class`, a client's `data_class` and the class of every memory project and scope must be one of them. The highest never leaves the house, not even to an [institutional provider](#institutional-providers). |
| `nodes.<name>.vram_total_gib`, `gpu`, `foreign_vram_baseline_gib` | `0`, empty, `0` | Facts of a static node without an agent: the card's memory in GiB, its name for the web UI, and the desktop's VRAM that does not count as foreign for busy detection. An agent reports the first two itself; for the baseline the lower of this value and the one the router learned applies. |
| `nodes.<name>.ollama_tls_fingerprint`, `ollama_tls_cert` | – | Pin the certificate of a node reached at an `https://` address: its SHA-256 (64 hex digits, colons allowed), or the certificate file, which wins over the fingerprint. Without either, the router takes the fingerprint the node's agent reports in its heartbeat. |
| `models.<m>.source`, `note`, `measured_at`, `measured_on`, `real`, `vram_real_gib`, `vram_ps_gib`, `vram_gib_8k`, `vram_gib_32k`, `partial_offload` | – | The record a measurement writes into `roles.yaml` together with the weights and KV ([reference.md](reference.md#interfaces), Measurement). `source` and `note` are free text for the catalogue and may also be set by hand. With `real: true` the weights and KV are the card's real use (nvidia-smi) and no `modes.fit_overhead_gib` is added; `partial_offload` lists the contexts at which part of the model spilled into system RAM. |
| `router.client_auth.clients.<c>.created`, `token_rotated` | – | Times the web UI writes into `roles.yaml` when it adds a client or rotates its token. Shown in the client list, not set by hand. |
| `decision_engine.calibration_path` | – | A JSON file with a temperature per engine, as `decision-eval/run_eval.py` writes it. The decision engine rescales each engine's probabilities with it before its uncertainty policy decides. Absent or unreadable = uncalibrated. |
