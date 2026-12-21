# Troubleshooting

**English** · [Deutsch](troubleshooting.de.md) · [README](../README.md)

Start with the logs and the posture:

```bash
journalctl -u skirnir-router -f                                         # router log; posture findings at start (lines "posture …")
python3 /opt/skirnir-router/router.py --check /etc/skirnir-router/config.yaml --files
python3 /opt/skirnir-router/router.py --posture /etc/skirnir-router/config.yaml
```

Every response carries `X-Skirnir-Request-Id`; the same id is in the decision log (`/admin/state`, web UI *Decisions*, filter by the id) and,
for refusals, in the audit log (`client_auth.audit_log`, e.g. `/var/log/skirnir-router/audit.jsonl`).

What the router itself considers wrong is listed on the start page of the web UI under *Needs attention*, in `GET /admin/problems` and as
`skirnir_problem` in `/metrics`, with a fixed code per case ([operations.md](operations.md#problems)).

## Control port (11435)

| Symptom | Cause and fix |
|---|---|
| **503** on every page, also from loopback | No `control_auth.users`. Run `router.py --init` for a new installation, or add a user with a hash from `router.py --hash` ([ADR-0053](adr/0053-control-port-requires-users-even-on-loopback.md)). |
| **401** | Wrong user or password. After repeated failures from one address the router answers **429** for a minute. |
| **403** "CSRF protection" | A non-GET request to `/admin/*` without the header `X-Skirnir-UI: 1` ([ADR-0042](adr/0042-admin-writes-require-a-custom-header.md)); scripts must send it, the web UI does. |
| **403** "admin access is not allowed from this address" | The address is outside `router.admin_networks` ([ADR-0143](adr/0143-the-admin-part-of-the-control-port-answers-only-configured-networks.md)). Add it in `config.yaml` (the web UI cannot change the list) and reload; behind a reverse proxy the router sees the proxy's address. |
| Not reachable from another machine | `control_listen` is unset (default `127.0.0.1:11435`) or a firewall blocks 11435. |

## API port (11434)

| Status | Cause and fix |
|---|---|
| **401** | Under `client_auth.mode: enforce` the request has no valid identity: no token, a wrong token (audit `auth_denied`, counted as `bad_token`; a wrong token never falls back to the source IP), or an address not listed. Check the header (`Authorization: Bearer <token>`, or `x-api-key` for Anthropic clients). |
| **403** | The client is known but not allowed: role not in `roles`, a concrete model name without `models: true`, or `inference: false` (audit `forbidden`). |
| **429** | `requests_per_minute` exceeded (audit `rate_limited`) or more than `max_concurrent` requests in progress (audit `concurrency_limited`, `Retry-After: 1`). Raise the limit for that client. |
| **413** | Body above the client's `max_body_mib` (default 16, audit `body_too_large`), or above the global limits (`max_images` 16, `max_tools` 128, `max_messages` 1000, body 64 MiB). |
| **400** with a plain-text reason | No tier of the role has a capability from `routing.require`. |
| **400** `context_too_large` | The role has [context fit](configuration.md#roles-and-tiers) on and no tier it may use can hold the prompt plus the answer's reserve; the text names the numbers. Shorten or compact the history, raise or drop a `num_ctx` the client sends itself (it caps the local tiers), or give the role a tier with a larger context. |
| **404** | Unknown role or model, or a concrete cloud model name (only callable through roles). |
| **503** with a reason code | No capacity: no node online, `gpu_busy`, `vram_full`, `memory_pressure` (`Retry-After` 60 s), `server_busy` and `server_starting` (`Retry-After` 30 s), `node_measuring` (a measurement or benchmark runs on the held server's node, `Retry-After` 60 s), queue full (`max_queue`) or waiting budget exceeded. Anthropic clients get **529** `overloaded_error` instead. |
| **503** `model_failing`, or requests suddenly go to a lower tier | One model keeps failing on a node, for example with HTTP 500 for a certain kind of request; its breaker on that node is open (`Retry-After` 30 s) and the problem `model_failing` names node and model. The node's other models keep serving. Check the node's server log for that model (ADR-0219). |
| **424** `rerank_unavailable` | No node can rerank right now ([reference.md](reference.md#optional-rerank-endpoint)). |
| **501** on `/v1/embeddings` | The model is a chat model; embeddings need an embedding model on the node. |

In observe mode unknown callers are served and logged as `auth_missing`; switch to `enforce` once every client has its token.

## GPU nodes and agents

| Symptom | Cause and fix |
|---|---|
| Agent stays *pending* | Not approved yet. Compare the fingerprint with `skirnir-agent identity` on the node (administrator/root), then approve under *Nodes* in the web UI. |
| Agent does not appear at all | Tunnel fails: check `skirnir-agent status`, the agent log (Windows `C:\ProgramData\skirnir-agent\logs\agent.log`, Linux `journalctl -u skirnir-agent`), the router address in the configuration and the firewall for 11435. |
| TLS or certificate errors on an agent | The node does not trust the router's certificate. Use a public certificate, or set `router.ca_file` to the private CA ([install-agent.md](install-agent.md#trusting-the-routers-certificate)); `skirnir-agent check-config` refuses an unusable CA file. |
| TLS errors in Home Assistant or other clients | Same cause: the client must trust the certificate on 11434 (public certificate, or the private CA in the client's trust store). |
| Agent refuses its configuration after an update | An unknown top-level key; `skirnir-agent check-config` names it ([ADR-0051](adr/0051-agent-rejects-unknown-top-level-configuration-keys.md)). Since agent 0.44.2 also a `router.url` with `http://`: switch to `https://`, or state the reason in `router.allow_plain_http` ([install-agent.md](install-agent.md#trusting-the-routers-certificate), [ADR-0192](adr/0192-the-agent-refuses-a-plain-http-router-url-unless-a-reason-is-configured.md)). |
| Requests to a node fail over with 503 `request_limit_on_node` | The node's agent already carries 128 requests, or request bodies of 256 MiB, at once (agent 0.44.2, [ADR-0191](adr/0191-the-agent-bounds-the-requests-it-carries-through-the-tunnel.md)); `refused_at_limit` in `skirnir-agent status` counts them. Far above what admission sends a node: look for a `max_inflight` set very high or a client flooding the router. |
| Ollama update refused, kind `installed_unknown` | The agent does not know the installed Ollama version (not running, its program not asked because others can change it). Start Ollama once, make its folder writable only by the administrators, or set `ollama_update.allow_downgrade` ([ADR-0193](adr/0193-the-agent-refuses-an-ollama-update-when-it-does-not-know-the-installed-version.md)). |
| Update refused, "invalid manifest signature" | The node does not trust the signing key; add it with `Set-UpdateKey.cmd` or `update.public_keys` ([operations.md](operations.md#key-rotation)). Kind `downgrade`: the release is older than the running agent. |
| Node shows no models / role not servable | Ollama not reachable on `127.0.0.1:11434` or the role's models not pulled on that node. |
| Node stays `busy` | A game or foreign GPU load; `skirnir-agent game` shows game detection, `skirnir-agent gpu` the sensors, `/admin/state` `game_heavy` and its reason. |
| Model slow | Part of it is in system RAM: problem `ram_spill`, Home Assistant `binary_sensor.skirnir_node_<node>_ram_spill` ([operations.md](operations.md#home-assistant-entities)), the answer's header `X-Skirnir-Offload`, and per model `loaded_memory` in `/admin/state`. The node's `ollama_env` and `posture` (`ollama_parallel_large_context`) there show whether `OLLAMA_NUM_PARALLEL` multiplies a large context. |
| Measurements of one OpenAI-compatible node disagree | The server may have run in two configurations (expert budget, context, cache type). Compare `X-Skirnir-Upstream-Profile` of the answers or `upstream_profile` in `/admin/state`: label, listed start arguments, digest; a different digest is a different configuration. `null` or no header: declare `tunnel.upstream_profile` in the agent ([reference.md](reference.md#optional-openai-compatible-node)). If the agent then refuses its configuration, a listed value is not of its declared kind (`number`, `flag`, a list of allowed values: fix the kind, or declare an option without a value as `flag`), or a listed name or value looks like a secret, path or address and would leave the node; leave it out and use the label. |
| Empty answer, only thinking, or a tool call as text | The model spent its token limit on thinking (Ollama drops the thinking text: `done_reason: length` with no text), or wrote a call the rescue cannot extract (journal `toolcall_lost`). Turn on the [answer retry](configuration.md#roles-and-tiers) for the role (`answer_retry`, not streamed answers only): the router asks a later tier's model once; `X-Skirnir-Retry` and the journal event `answer_retry` show it. Otherwise raise `num_predict`, or turn thinking off for that model. |
| A streamed answer ends with `ended the stream before its final chunk`, `connection lost before the final chunk` or `timed out before the final chunk` | The node or provider stopped sending before its last chunk, or the connection dropped (router 0.72.0, [ADR-0201](adr/0201-a-relayed-stream-that-ends-before-its-final-chunk-is-an-error.md)). The journal event `stream_cut` names the node and the kind (`incomplete`, `dropped`, `timeout`), and the node's circuit breaker counts it. Look at the node: its agent's log and `skirnir-agent status` (tunnel reconnected, Ollama crashed or out of memory), Ollama's own log; `timeout` means `request_timeout_s` ran out in the middle of the answer. The client may ask again; the router does not retry a streamed answer ([clients.md](clients.md#streamed-answers-that-break-off)). |
| A JSON answer that is not JSON or does not match the schema | The model ignored `format` / `response_format` (a fenced or chatty answer, a missing field), or the serving node does not enforce the schema. With the [answer retry](configuration.md#roles-and-tiers) on for the role, such an answer that is not streamed is judged `format_invalid` (router 0.56.0) and asked once of a later tier's model; `X-Skirnir-Answer-Check` or `X-Skirnir-Retry` shows it. Rules the router does not know (`pattern`, `format`, `$ref`) are not checked. An answer the token limit cut (`done_reason: length`, `finish_reason: length`) is not judged against the format and not retried, because a later tier would get the same limit: raise `num_predict` / `max_tokens`. An `anthropic` provider does not get the format at all, so its answer is not judged against it either. Otherwise give the role a model that follows schemas, or mark the model (also an `anthropic` one) `capabilities: {structured: false}` in the catalog so schema requests skip it. |
| Each turn of an agent conversation starts slowly | The turns land on different nodes that hold the same model, and each computes the whole prompt again (`X-Skirnir-Node` changes). Send `routing.session_id`, or turn on [prefix affinity](configuration.md#roles-and-tiers) for the role (`prefix_affinity`): the `routing` block then says `affinity: "prefix"`, and `reason: affinity` when the conversation's node served again. A system prompt that changes every turn (a time stamp in it) is a new conversation each time. |
| Ollama rollout stops after the canary | Problems `ollama_rollout_held` and `ollama_update_spill`: since the update a model has more in system RAM than under the previous version; check the node's environment (e.g. `OLLAMA_NUM_PARALLEL`, context size), or update the others by hand ([operations.md](operations.md#ollama-updates)). |
| Ollama rollout stops after the canary, no spill | Problem `ollama_update_quality`: a model fails more of the quality gate's probes under the new version (`kinds` says how, e.g. `no_call` for a lost tool call); try the probe by hand on the canary. `ollama_update_quality_unclear`: the pass ran past its budget (`budget`), the probe file changed after the baseline (`probes_changed`) or a model could not be compared (`nothing_compared`, e.g. missing after the update); `baseline_budget`: the canary's baseline did not finish in time, so it is not updated (raise `quality_pass_budget_min` or shorten the probe set; the override does not apply here); `no_reference`: the canary runs a version the gate held and the probes changed since the baseline before it (override that version if its answers are fine). If the answers are fine, `POST /admin/ollama-update/quality/override` with the version and a reason ([operations.md](operations.md#ollama-updates)). |

Agent commands for diagnosis: `skirnir-agent check-config` (configuration), `status` (service and `/health`), `gpu`
(measurement source and sensors), `identity` (fingerprint), `game` (game detection and memory).

## Memory states

Requests with memory recall carry `X-Skirnir-Memory-State` ([design/hindsight-memory.md](../design/hindsight-memory.md)):

| State | Meaning |
|---|---|
| `available` | Memory answered; no facts means no matching knowledge. |
| `bank_missing` | Nothing was ever retained under this scope and namespace key (also after a namespace key change). |
| `skipped:tools` | The request carries tools and the project grant does not set `recall_into_tools: true` ([ADR-0059](adr/0059-no-automatic-recall-into-requests-with-tools.md)). Other `skipped:<reason>`: `no_messages`, `last_not_user`, `content_not_text`. |
| `query_filtered` | The sensitive-data filter kept the query from being sent; explicit recall answers 403. |
| `unavailable`, `unavailable:<kind>` | No usable answer (`timeout`, `transport`, `protocol`, `upstream_auth`, `upstream_rejected`). Inference proceeds without facts with `fail_open: true`, else 503. |

A client that does not read the header still shows up when its recalls are skipped for tools, for example a Home
Assistant entry after a tool API was enabled on it ([ADR-0090](adr/0090-report-recall-skipped-for-tools-per-client.md)):
the Overview and `/admin/context` (`recall_skipped_for_tools`) name the client, its project, since when and how many
requests, until an hour after its last such request. `skirnir_memory_recall_skipped_for_tools_clients` counts these
clients, and the log says once per client and hour that it happened, without names. If the client should get the
facts, set `recall_into_tools: true` on its grant, which accepts that facts reach a model that can call tools; otherwise
turn its recall off or leave it.

A write into a shared scope with `review: true` answers 202 with the state `awaiting_review` and is not recalled by
anyone until a reviewer approves it ([ADR-0145](adr/0145-writes-into-a-shared-memory-scope-can-wait-for-a-reviewer.md)): list and decide with
`python tools/memory_review.py list --project <alias>` as a reviewer. A 429 on such a write means this writer already
has `review_max_held` writes waiting in the scope; other writers are not affected. `/admin/context` shows the waiting
writes per scope as `review_held`.

Shared skills (`kind: skills`, [ADR-0198](adr/0198-agents-share-reviewed-skills-through-a-skills-scope.md)) answer with a
`kind` where the caller can act on it: 409 `proposal_open` (a proposal for this name already waits; withdraw it or let a
reviewer decide), 409 `skills_full` (`skills_max` approved names), 429 `review_backlog_full` (this writer's
`review_max_held` proposals wait), 403 `self_approval` (another reviewer must approve), 403 `published` (only a reviewer
withdraws an approved skill), 409 `not_open` (already decided). A 400 or 413 names the rule a `SKILL.md` broke
([ADR-0199](adr/0199-a-proposed-skill-is-refused-never-repaired.md)); fix the text and propose again, the router never
repairs it. A skill that `skill_list` names under `withheld` no longer passes the content filter and is not served. A 403
on recall, retain or a `memory_*` tool for a project bound to a skills scope is expected: a skills project serves only the
skill calls, and a fact project never serves them.
