# Operations

**English** · [Deutsch](operations.de.md) · [README](../README.md)

## Web UI

![Start page of the web UI: attention band, five key figures, node cards](../design/ui-uebersicht.png)

*Start page in the local development environment (`test/dev_env.py`) with fake nodes and synthetic traffic. The UI is available in English and German (toggle in the header).*

`https://<name>:11435/`, login with a user from `control_auth.users`. One page ([router/ui.html](../router/ui.html) with its script [router/ui.js](../router/ui.js) and styles [router/ui.css](../router/ui.css), no inline script or style), no
external libraries, fonts or CDNs. How it is built and why: [design/control-ui.md](../design/control-ui.md) and ADR-0163 to ADR-0165.

The **start page** answers "is everything fine, and if not, where do I act?": first what needs attention (active
**problems**, critical first, in the UI language, [below](#problems), each linked to the node, client, role, model or
setting it concerns; agents waiting for approval), or a line saying all is clear; then five key figures (requests
running and waiting with requests/min and tokens/s, error share over the last 30 s and today, cloud spend this month
against the budget, open and failed agent and Ollama updates, the memory outbox), the node cards and the latest events.

Ten areas in the top bar, with a counter where something needs attention:

- **Nodes** (`#nodes`, `#node/<name>`, `#updates`): a table to compare the nodes (state, GPU and VRAM, loaded models,
  requests, agent), agents waiting for approval above it; a node's own view shows its runtime state, VRAM split into
  models, foreign use and free, loaded models (with their VRAM/RAM split when part of a model is in system RAM), the
  Ollama child's settings and notes on them, the agent's facts, per-node policy (WOL, weight, busy thresholds, GPU
  guard, MQTT, auto-update), revoke and delete; *Updates*: staged agent version, Ollama version check and rollout per
  node.
- **Roles** (`#roles`, `#role/<name>`, `#try`): a table of the roles (tiers, which tier would serve now, priority,
  warm first, experiments); a role's own view holds the tier editor with priority, canary, shadow ([ADR-0186](adr/0186-the-node-role-and-model-lists-are-tables-and-an-object-is-edited-in-its-view.md));
  **Try it** (role or model,
  num_ctx, execution, data class, priority, think) with node, tier, reason, skipped tiers, duration split into queue /
  model / router; **load test** (n requests with concurrency c, plus probes with `interactive`).
- **Clients** (`#clients`, `#client/<name>`): a table to compare the clients (identity, roles, data class, cloud,
  limits, requests, last seen); a client's own view generates and rotates its secret and edits its source IPs,
  roles and limits ([ADR-0178](adr/0178-the-client-list-is-a-table-and-a-client-is-edited-in-its-view.md)).
- **Models** (`#models`, `#model/<name>`): a read-only catalogue table with weights, context cost, VRAM need, source,
  speed, capabilities, nodes and roles; a model's own view shows where it runs and offers measure and benchmark, for a
  cloud model its prices and context.
- **Cloud** (`#cloud`): providers, spend against budget, breaker, data class ceilings.
- **Traffic** (`#traffic`): **live charts** (canvas from `/metrics` and `/admin/usage`): requests/min, tokens/s, GPU and
  VRAM per node, daily history, latency histogram, shares by node/role/client, effectively used models.
- **Decisions** (`#decisions?q=...&events=1`): the decision and event log with a filter that stays in the address.
- **Settings** (`#settings`, `#settings/<group>`): everything the router reads at runtime (allowlist in
  [settings.py](../router/skirnir_router/settings.py)), with the config.yaml value, changed values marked, and reset.
- **System** (`#system`): context gateway and memory, operations (usage today, scheduler, admission, breaker), build and
  supply chain, TLS and client authentication.

Every object has its own address in the URL fragment, so a link in a chat or a ticket opens exactly that node, client,
role, model or problem (`#problem/<code>`). The addresses are relative and also work under a proxy prefix or base path.
Bookmarks of the earlier tabs (`#uebersicht`, `#agenten`, `#rollen`, `#katalog`, `#einstellungen`) still open the
matching area.

Changes to roles, client settings, the model catalogue and settings are collected in **one bar** at the bottom
(*Save & go live* or *Discard*, with a count per area); a value edited back to what is live no longer counts, and leaving
the page with unsaved changes asks first. Adding or deleting a client, renewing a secret and node actions take effect
at once. Anything that deletes, revokes or invalidates asks first in the page's own dialog and says the consequence.
Colour scheme Auto/Light/Dark in the header; the page works at phone width and with the keyboard (skip link, visible
focus); it refreshes every 3 s without losing focus or what is being typed and pauses while the tab is hidden. The browser
keeps four preferences in `localStorage` (language, last area, colour scheme, length of the decision log), no data.

Look at it locally without real nodes: `python test/dev_env.py` starts fake nodes, fake cloud, fake agent and the router without
TLS and login at `http://127.0.0.1:21435/`.

To quiet a single node for a measurement (no unloading or prewarming until a given time): `POST /admin/nodes/{fp}/quiet`,
ended early with `DELETE` ([ADR-0061](adr/0061-quiet-a-single-node-for-a-measurement.md); endpoints in
[reference.md](reference.md#interfaces)). When a client measures through the router, one call grants it the measured models until the same time and quiets
the nodes with it: [temporary grants](configuration.md#temporary-grants-for-a-measuring-window) ([ADR-0173](adr/0173-a-client-gets-a-temporary-grant-of-concrete-models-with-the-measuring-quiet.md)).

### Unloading a node before a large job

After `keep_alive: 0` a model leaves `/api/ps` at once, but Ollama's runner process keeps the model's main memory for
several seconds until it has exited. A large job started in that gap (a VM, say) can push the node close to full RAM.
Since agent 0.37.0 the agent reports the runner processes in every heartbeat when Ollama is its child on Windows; the
node view in `/admin/state` shows them as `ollama_runners: {count, private_mib}` (`null` where the agent cannot tell), and
`/metrics` as `node_ollama_runners` and `node_ollama_runner_private_gib` ([ADR-0148](adr/0148-the-agent-reports-ollamas-runner-processes-and-their-memory.md)).
`count` 0 means no runner lives, so the memory is released.

`POST /admin/nodes/{fp}/unload` (optional body `{"timeout_s": 1..600}`, default 120) does the whole sequence: it unloads
every model `/api/ps` lists, waits for an empty `/api/ps` and then for a heartbeat received after that with `count` 0
([ADR-0149](adr/0149-an-admin-unload-answers-once-the-runner-memory-is-released.md)).

| Answer | Meaning |
|---|---|
| 200 `released: true` | The memory is released; `unloaded` names the models, `waited_s` the time. |
| 409 | Refused before anything was unloaded: the node is offline, its upstream is an OpenAI-compatible server that cannot unload single models, its agent does not report runners (older than 0.37.0, Linux, Ollama not its child), an unload already runs on it, or a measurement or benchmark runs on it. `error` and `next` say which and what to do. |
| 503 `released: false` | `reason` is `timeout` (a model is still listed or a runner still lives at the deadline; see `loaded` and `ollama_runners`), `not_reported` (the agent stopped reporting runners, for example because Ollama restarted) or `offline`. |
| 502 | Ollama on the node could not be asked. |

A node whose upstream is a llama-server in router mode (router 0.66.0,
[ADR-0187](adr/0187-llama-server-in-router-mode-is-an-upstream-whose-models-the-router-loads-and-unloads.md)) is
unloaded through the server itself: every model it lists as loaded or sleeping gets `POST /models/unload?wait=1`, which
answers once the model's process has exited, and the answer is 200 once the server lists none running. There are no
Ollama runners to wait for, so `ollama_runners` stays `null` and the agent need not report them; `timeout` then means a
model is still listed, and 502 that the server could not be asked or refused an unload.

The answer is a moment: a request that arrives afterwards loads a model again. Quiet stops the router's own prewarming,
not requests.

## Observability

`GET /metrics` (control port, Basic Auth) returns Prometheus text without `prometheus_client`, prefix `skirnir_`:
`requests_total{role,node,model,client,via,outcome}`, `tokens_total{kind,…}`, histograms `request_duration_seconds`,
`ttft_seconds`, `queue_wait_seconds`, `events_total{event,node}`, per node `node_up`, `node_state`, `node_inflight`,
`node_gpu_util_percent`, `node_vram_*_gib`, `node_breaker`, `node_ollama_runners` and `node_ollama_runner_private_gib`
(only for nodes whose agent reports them), per model `model_loaded_gib`, `perf_gen_tps`, `perf_error_rate`, plus `decision_*`, `cloud_*`, `usage_today_*`, `info`, and the active problems as `problem{code,severity,node,subject}` and
`problems_active` ([below](#problems)).

```yaml
scrape_configs:
  - job_name: skirnir
    scheme: https
    metrics_path: /metrics
    basic_auth: { username: metrics, password_file: /etc/prometheus/skirnir.pass }
    static_configs: [{ targets: ["router.example.net:11435"] }]
```

`usage.json` keeps requests, tokens, errors and cloud costs per day and client for 90 days (`GET /admin/usage`). The counters
and histograms behind `/metrics` persist in `metrics.json` next to the configuration (written a minute after a change and at
shutdown), so a deploy no longer resets them; the UI labels them 'total' since the recording began. For history over days
and weeks point a Prometheus at `/metrics` (scrape config above); the router is not a time-series database.
[monitoring/](../monitoring/) ships exactly that: Prometheus with 90 days of retention and a Grafana dashboard as two
containers on the router host.

The decision log (`/admin/state`, last 2000 entries, persisted in `events.jsonl` next to the configuration so it survives
restarts; `?decisions=N` selects how many are returned, default 50) holds the most recent routes and events (busy/free, WOL,
breaker, queue, shadow, decision). `/admin/state` also shows `build` (deploy manifest) and `supply_chain` (Ollama version and
model digests per node). Refused and limited requests are in the audit log (`client_auth.audit_log`).

### Problems

Conditions the operator should act on while the router keeps serving (router 0.35.0,
[ADR-0101](adr/0101-problems-are-structured-records-exported-as-metrics.md)). They are computed without MQTT and reach
every channel from the same list: `GET /admin/problems[?lang=de|en]` (control port, Basic Auth; records with `code`,
`severity`, `node`, `subject`, `params`, `message`), the web UI overview, `/metrics` and the Home Assistant attribute
`problems`.

| Code | Severity | When |
|---|---|---|
| `no_node_online` | critical | No node is online. |
| `role_not_servable` | critical | No online node could serve the role (`subject`), not even when free; a role that waits only for a busy node is not a problem. |
| `agent_heartbeat_missing` | warning | The node's agent reported before and has been silent longer than `router.agent_missing_problem_s`. |
| `ram_spill` | warning | A loaded model (`subject`) has at least `router.ram_spill_problem_gib` in system RAM. |
| `agent_free_vram_mismatch` | warning | For three heartbeats in a row the agent reported more free VRAM than its card can hold next to the models it reports loaded (ADR-0142). Check the node; revoke it if its reports cannot be explained. |
| `agent_idle_while_generating` | warning | For three heartbeats in a row the agent reported about 0 % GPU load while the router was receiving output from the node (ADR-0142). Also appears when Ollama works on a second GPU the agent does not report. |
| `gpu_guard` | warning | The agent reports a GPU guard problem (unavailable, deselected, hardware warning) and the router considers the guard. Never for a node without a GPU (`gpu_present: false`, ADR-0102). |
| `agent_update_failed`, `agent_update_stalled` | warning | An agent update failed or has not reported for too long. |
| `ollama_update_failed`, `ollama_update_stalled` | warning | The same for an Ollama update. |
| `ollama_update_spill` | warning | Since its last Ollama version change, a model (`subject`) has at least `modes.ollama_update.spill_gate_gib` more in system RAM than under the previous version; parameter `holds_rollout` is true on the canary, whose evidence holds the rollout ([Ollama updates](#ollama-updates), ADR-0159). |
| `ollama_rollout_held` | warning | The rollout of the latest Ollama version holds because of `ollama_update_spill` on the canary; parameters `version` and `nodes`. |
| `ollama_update_quality` | warning | On the canary, a model (`subject`) fails at least `modes.ollama_update.quality_min_lost` probes more under the new Ollama version than under the previous one; the rollout holds. Parameters `model`, `version`, `baseline_version`, `lost`, `gained`, `compared`, `kinds` ([Ollama updates](#ollama-updates)). |
| `ollama_update_quality_unclear` | warning | The canary's quality check of the new Ollama version is unclear (`reason`: `budget`, `probes_changed` or `nothing_compared`, the rollout holds until it is tried again or overridden; `baseline_budget` while the canary waits for its baseline, which a larger budget or a shorter probe set fixes; `no_reference` while the canary runs a held version and the probes changed, which an override of that version fixes). |
| `ollama_version_check_failing` | warning | The Ollama version check has failed for three days (or never succeeded). |
| `cloud_budget_warning` | warning | A provider (`subject`) is above `warn_at_percent` of its monthly budget. |
| `prefix_affinity_without_clients` | warning | [Prefix affinity](configuration.md#roles-and-tiers) is on for the roles in parameter `roles`, but `client_auth.clients` is empty: no request has a client identity, so the switch does nothing (router 0.62.0, ADR-0175). |
| `cloud_budget_exhausted` | critical | A provider's monthly budget is used up; it drops out as a tier. |
| `node_register_damaged` | critical | `nodes.json` could not be read or has no mapping `nodes`; the router renamed it to `nodes.json.corrupt-<UTC time>` (parameter `copy`) and runs with an empty register. Stop the router, put the copy (or a backup) back as `nodes.json` and start it, or approve the nodes again. Stays until restart ([ADR-0200](adr/0200-storage-failures-are-reported-as-problems.md)). |
| `node_register_damaged_not_moved` | critical | The same, but the rename failed (parameter `error`): the router does not save its register at all, so the damaged file stays as it is. Repair or restore it and restart. |
| `node_register_not_writable` | warning | The last save of `nodes.json` failed (parameter `reason`); approvals, policies and learned baselines since the last save are lost on a restart. Clears with the next save that works. |
| `audit_log_not_writable` | warning | The last event could not be written to `client_auth.audit_log` (parameter `reason`); events are only in the journal (`AUDIT` lines). Clears with the next line written (TM-15). |
| `deletion_journal_not_writable` | warning | `deletions.jsonl` cannot be written; the deletions in parameter `pending` wait in memory and are written with the next deletion or a retry every 60 s, which clears the problem. A restart before that loses them from the journal, and a database restore would bring the deleted data back (TM-12, [ADR-0076](adr/0076-deletion-lifecycle-across-stores-and-restores.md)). |
| `deletion_journal_incomplete` | warning | More than 10000 deletions waited for the journal; those in parameter `dropped` are missing from it for good. Take a new database backup once the journal is writable. Stays until restart. |
| `cloud_secrets_file_unreadable` | critical | An enabled provider (`subject`) has no key in its `api_key_env`, and its `secrets_file` exists but cannot be read (parameter `reason`: rights, not UTF-8 text); it drops out as a tier. Clears at the next configuration reload or start that reads the key. A missing file is no problem; the cloud table shows "no key". |
| `node_wake_failed` | warning | The last wake attempt of a node that is still offline failed: the signal was not sent (parameter `kind` is the waker's, e.g. `wake_send_failed`, `wake_unreachable`, `wake_no_mac`) or the node did not come up within `router.wol.wait_up_s` (`wake_timeout`). Clears with a wake that works or once the node is online. |
| `model_failing` | warning | The breaker of one model (`subject`) on the node is open or probing: that model kept failing there (parameter `reason`, the router's own text such as `HTTP 500`; `breaker`: `open` or `half_open`). The node and its other models keep serving, and roles take their next tier ([ADR-0219](adr/0219-a-model-failure-opens-the-breaker-of-that-model-on-its-node-not-the-node.md)). Clears with the model's next good answer after its probe, or when the node comes online again. The node's own breaker is in the node's state (`breaker`), not a problem. |

`critical` means requests fail or a configured tier drops out now; `warning` means the router still serves, but slower,
without a safety function or without fresh facts. In `/metrics`, `skirnir_problem` has one series per active problem
(value 1, or the number of problems with the same labels) and none while there is nothing; an empty `node` or `subject`
means none. Labels never carry free text; the values behind the message (minutes, GiB, an agent's error) are in
`/admin/problems`. An alert rule without Home Assistant:

```yaml
groups:
  - name: skirnir
    rules:
      - alert: SkirnirProblem
        expr: skirnir_problem > 0
        for: 5m
        annotations: { summary: "{{ $labels.code }} {{ $labels.node }} {{ $labels.subject }}" }
```

## Home Assistant entities

Home Assistant is optional. Without an `mqtt:` section, or without `paho-mqtt` installed, the router publishes nothing. Routing,
the UI, `/admin/*`, `/metrics` and every fact the agents report work the same way: GPU, game, memory, sleep. The agent's own MQTT
device is optional as well (`mqtt:` in the agent configuration). The router publishes over MQTT with TLS (port 8883), the
password comes from `secrets.env`. A router installed with `install.sh --without-mqtt` has no MQTT library and publishes nothing
either; install again without the option before adding an `mqtt:` section (the script refuses the option while one is set).

The router registers via MQTT discovery as the device **Skirnir**: sensors for nodes online/busy, available models, ready roles
(attribute: which node and model would be chosen right now), requests and tokens today, cloud costs this month, last assignment,
per node state / GPU utilisation / free VRAM, a `binary_sensor` **Problem** with attribute `problems` (the texts of the
[problems](#problems) in `router.problem_language`: `de` by default, the sentences automations have matched since router
0.1, or `en`) and a sensor **Node awaiting approval** for new agents. Last will
`ollama-router/status=offline` (the MQTT topic and entity ids keep the old name on purpose); missing readings are `unavailable`,
not `unknown`. Node entities are kept in sync: blocked or deleted nodes disappear from Home Assistant, even if they vanished
during a router restart. Connecting Home Assistant as a client: [clients.md](clients.md#home-assistant).

**Slowness signals** (router 0.9.2). Nothing fails when a model runs slowly, so these are reported as facts per node:
`binary_sensor.skirnir_node_<node>_ram_spill` **Model partly in RAM** is on while Ollama has placed part of a loaded model in
system RAM (`/api/ps`: `size` larger than `size_vram`; those layers run on the CPU, every request is many times slower), with the
models and GiB as attributes; from `router.ram_spill_problem_gib` (0.5 GiB, 0 = off) it is also a **Problem**.
Since router 0.51.0 `/admin/state` shows per node `loaded_memory`, each loaded model's `size_gib`, `vram_gib` and
`ram_gib` (`null` when unknown), and an answer from a model with at least 0.05 GiB in RAM carries `X-Skirnir-Offload`
([ADR-0161](adr/0161-the-router-reports-each-loaded-models-share-in-system-ram.md)). The usual cause is in the same view
since agent 0.39.0: `ollama_env`, the `OLLAMA_NUM_PARALLEL`, `OLLAMA_KV_CACHE_TYPE`, `OLLAMA_FLASH_ATTENTION` and
`OLLAMA_CONTEXT_LENGTH` the agent's Ollama child started with (`null` = unknown, e.g. Ollama not a child of the agent),
and `posture`, where `ollama_parallel_large_context` says that more than one parallel slot meets a role tier with a large
`num_ctx` on that node; Ollama then reserves the KV cache once per slot. The router logs that finding once when it appears
and once when it is gone ([ADR-0162](adr/0162-the-agent-reports-an-allowlist-of-its-ollama-childs-runtime-settings.md)).
On a node with an OpenAI-compatible server the same view has `upstream_profile` since agent 0.40.0 (router 0.57.0): the
configuration the server was started with as far as the agent's `tunnel.upstream_profile` declares it (label, listed start
arguments, digest; `null` = nothing declared or not started yet), and the server's answers carry it as
`X-Skirnir-Upstream-Profile`, so measurements of two configurations can be told apart
([ADR-0172](adr/0172-the-agent-reports-a-declared-profile-of-its-openai-compatible-upstream.md)).
`sensor.skirnir_node_<node>_gen_tps` and `_prompt_tps` carry the generation and prompt rate (tok/s) of the last warm request on
the node, with the model as attribute; a reply under 20 tokens or a prompt under 200 new tokens does not count, nor do
benchmarks. New tokens are those Ollama did not serve from its prompt cache (`prompt_eval_cached_count`, router 0.34.1,
[ADR-0100](adr/0100-the-prompt-rate-counts-only-the-tokens-ollama-processed.md)); the prompt rate is computed over them, and a
node whose Ollama does not report the cached part sends no prompt rate. Their raw values are meant for a baseline in Home
Assistant (e.g. a statistics helper with the median of a week).

## Agent updates and rollout

Agents update themselves through the router. The binaries come with a manifest signed by an operator key (never by the router);
agents pull them through their outbound connection, verify signature and hash, swap themselves and restart. Publishing a
release:

- with the standalone tool: `python deploy/agent_keys.py --keys <folder> sign-release <dist> --version <v>` writes the manifest
  and the release-named binaries (`skirnir-agent-<version>-linux-amd64`, `skirnir-agent-<version>-windows-amd64.exe`) to copy
  to `/etc/skirnir-router/agent/` on the router ([ADR-0068](adr/0068-standalone-agent-key-and-release-tool.md));
- in the maintainer's deploy environment: `deploy.py --agent` places them on the router directly.

Then a button per node in the web UI, or the rollout loop with a per-node policy and a canary node that gets new versions first
(`modes.agent_update`: `canary`, `canary_clean_h`). Failures and stalls become Home Assistant problems.

An agent refuses a signed version older than the one it runs (update kind `downgrade`); a deliberate rollback needs
`update.allow_downgrade: true` in the node's own configuration
([ADR-0054](adr/0054-agent-refuses-signed-downgrades.md)). The Windows release binary is not Authenticode-signed
([ADR-0179](adr/0179-the-windows-agent-binary-stays-unsigned-for-now.md)), so Smart App Control can block it. The old agent
then keeps running, the update is reported as `failed` with kind `app_control`, and for a node with automatic updates the
router tries again every 30 minutes ([what to do](install-agent.md#when-windows-blocks-the-file)). With a code-signing
certificate of your own you can sign your copy before the manifest (`agent/sign.ps1`; `deploy.py --agent` refuses an unsigned
binary once a signing thumbprint is configured).

**Hybrid signature (post-quantum).** A release can carry a second signature over the same manifest, made with an
ML-DSA-65 key (FIPS 204), so a forged update would have to break Ed25519 and ML-DSA
([ADR-0213](adr/0213-agent-updates-can-require-a-hybrid-ed25519-and-ml-dsa-65-signature.md)). The ML-DSA key is optional
and lives next to the Ed25519 key:

```bash
python deploy/agent_keys.py --keys <folder> create --mldsa   # needs the Ed25519 key and cryptography 48 or newer
python deploy/agent_keys.py --keys <folder> state            # both public parts
```

From then on `sign-release` and `deploy.py --agent` sign with both keys; the web UI's update view shows *Hybrid
signature (ML-DSA-65): signed*. A node requires the hybrid signature once its configuration lists the ML-DSA public key
in `update.mldsa_public_keys` (agent 0.46.0, see [install-agent.md](install-agent.md#updates-and-the-update-key)); it
then reports `update_signatures: ["ed25519", "mldsa65"]`. The router (0.76.0) does not send such a node a release
without the ML-DSA signature and says why. Rotation and a lost key work as for the Ed25519 key, with `--mldsa`
(`next --mldsa`, `use-next --mldsa`, `replace-lost --mldsa "<reason>"`); during a rotation the node lists both ML-DSA
keys. The tool refuses to sign when the ML-DSA key exists but the installed `cryptography` cannot use it.

## Verifying a release

When a release is published, the workflow *Release provenance* rebuilds the agent binaries from the tag (clean export of
`agent/`, the Go toolchain recorded in the published binary, CGO off, `-trimpath`) and compares them byte for byte with
the release assets. Only if they are identical does GitHub attest their build provenance, and the release gets CycloneDX
SBOMs: one per agent binary (Go toolchain, modules with `go.sum` hashes, build settings) and one for the router's Python
requirements (`skirnir-router-<version>.cdx.json`). A difference fails the workflow with both hashes (ADR-0075). A release
that ships the agent of an earlier release is rebuilt from the release that first published that agent version when its
own tag does not reproduce it (for example after a dependency bump in `agent/` without a new agent); the run's summary
names the source (ADR-0141). To check a downloaded binary:

```bash
gh attestation verify skirnir-agent-<version>-windows-amd64.exe --repo psewar/skirnir
```

The router is released as source. The same workflow attaches `skirnir-router-<version>.tar.gz`, the `router/` folder of
the tag as `git archive` writes it, and attests its build provenance (ADR-0139). To install from it instead of a clone:

```bash
gh attestation verify skirnir-router-<version>.tar.gz --repo psewar/skirnir
tar -xzf skirnir-router-<version>.tar.gz && sudo bash skirnir-router-<version>/router/install.sh
```

The operator's Ed25519 signature on the update manifest stays the trust anchor of the agents' self-update; the
attestation shows that the published bytes come from the tagged source. For an earlier release, start the workflow by
hand with its tag.

## Ollama updates

Router 0.3.0, agent 0.12.0. Once Ollama runs as a child of the agent service, the tray app's own updater no longer applies (it
runs under the desktop user, and the installer is per-user). The router checks the latest Ollama release every few hours and
shows it per node under *Nodes* › *Updates*; a per-node policy *Ollama auto-update* lets the rollout loop update nodes inside a night
window (`modes.ollama_update`, default 02:00 to 05:00 router local time), canary first, only when the node is free. The agent
downloads the release archive (`ollama.exe` plus `lib/ollama`, no installer) from its own fixed source and verifies it against
the release's `sha256sum.txt` while Ollama keeps serving requests. Only then does it report *ready*; the router takes the node
out of routing, waits until no request is running and releases the swap (agent 0.15.0). The agent stops Ollama, swaps the
files, restarts it and rolls back if the new version does not answer. While an update runs the router does not prewarm the
node, and it prewarms once when the update is done. The router therefore chooses only the version, never the code, and
since agent 0.31.0 no older version: an order below the installed Ollama (or a pre-release) is refused unless the node's
configuration sets `ollama_update.allow_downgrade: true` for a deliberate rollback (ADR-0073). Since agent 0.44.2
(ADR-0193) the same holds when the agent does not know the installed version (Ollama does not answer, and its program is
not asked because others can change it): the order is refused with the kind `installed_unknown` in the report. Start
Ollama once, make its folder writable only by the administrators, or set `allow_downgrade`. An installed pre-release
(`0.14.0-rc2`) compares by its release part. Windows nodes only for now; Linux archives are tar.zst.

**Which Ollama, and why not** (router 0.48.0, agent 0.38.0, ADR-0158): on a node whose upstream is an OpenAI-compatible
server with a standby Ollama (`tunnel.upstream_fallback`), the standby child is the Ollama the agent updates; the heartbeat
reports its version (from its own URL while it serves, else the version last seen or installed; the binary itself is asked
only when nobody but the system and the administrators can change it). The swap respects the switch between server
and standby: it waits until a running hold or release has finished, and no switch starts until the swap and its check are
done. A standby that serves is stopped, swapped, started and checked like any Ollama. A standby that is stopped stays
stopped (the server has the card): the agent swaps its files in that gap, checks that the file in place is the binary it verified, keeps
the backup and checks the version again at the standby's next start; if it does not answer with the new version there, the
backup goes back and the update is reported failed. A node that the agent does not update reports why
(`ollama_unmanaged_reason`): `not_a_child` (Ollama is a tray app or its own service), `no_ollama` (an OpenAI-compatible
server without a standby), `update_disabled` (`ollama_update.enabled: false`), `unsupported_platform` (no archive the agent
can install, Linux for now). The node view in the web UI and the HA node attribute `ollama_unmanaged_reason` show that code, and an
order is refused with it, also with *force*. Agents before 0.38.0 send no reason; for them the router still guesses `tray`
from `ollama_managed: false` (legacy).

**Spill gate** (router 0.49.0, ADR-0159): a new Ollama version can place more of a model in system RAM than the old one
with the same environment (for example when it allocates every parallel slot with the full context), and the node then
runs several times slower without anything failing. The router keeps, per node and Ollama version, what each loaded
model had in system RAM while the node was free; when the version changes (router order or installed by hand), the
record of the old version becomes the baseline. A model that now has at least `modes.ollama_update.spill_gate_gib`
(default 0.5 GiB) more in system RAM than the most it had under the old version is a regression, reported as problem
`ollama_update_spill` with node, model and GiB. On the canary it means the canary is not clean: the rollout of this
version orders no further node, and problem `ollama_rollout_held` says so. A regression on another node (for example
one updated by hand) is reported but holds nothing, so a single agent cannot delay every node's updates; without a
canary the gate therefore only reports. `GET /admin/ollama-update` shows the hold under `hold`, the node under `ollama_update.spill_regression`, the decision log as event `ollama_update` with state `spill`. A model
that always spilled the same amount, a spill while a game runs, and a version change without observations of the old
version do not count. Since router 0.77.0 ([ADR-0216](adr/0216-the-spill-gate-compares-only-models-seen-before-and-forgets-removed-ones.md)) a model that was not loaded under the old
version does not count either: there is nothing to compare it with, and a large model spills under any version. The
node view lists it as `ollama_update.spill_without_baseline`, as information only; the problem `ram_spill` reports its
spill as before. The hold clears when the model loads again without the extra RAM (for example after lowering
`OLLAMA_NUM_PARALLEL`), when the model is deleted from the node (router 0.77.0), or when a newer release appears. To accept the extra RAM, update the other nodes with their button or
set `spill_gate_gib: 0` (off, as before router 0.49.0). The router does not roll Ollama back by itself.

**Quality gate** (router 0.61.0, ADR-0176, off by default): the spill gate notices a model that became slower; this
gate notices one that answers worse, for example a tool call that a new Ollama version silently loses. Set
`modes.ollama_update.quality_probes` to a probe file next to `config.yaml` (template: `quality-probes.example.yaml` in
the router's folder); it needs a canary. Each probe names a model, says whether it thinks, and has a known result: a
tool call with given arguments, no tool call, or an answer matched by a regular expression, a text, contained texts or a
JSON value. Before the canary gets a new version, the router runs the whole set on it twice under the running version
(A/A baseline: a probe whose two runs disagree is noisy and left out); after the update, once the canary is free and
has run the new version for five minutes, once more. Per model it counts the probes that passed before and fail now
(`lost`) and the reverse (`gained`); a probe that could not be measured in the baseline (its prompt cut to the context,
see `min_prompt_tokens`, or empty at the token limit) or whose model is missing is not judged, while one that passed
both baseline runs and now comes back cut or empty at the limit counts as lost with that kind: only the version
changed. When `lost` reaches `quality_min_lost` (default 4, applied as it is set now, also to stored counts; a model that could not be compared then makes the result
unclear when nothing holds any more)
and exceeds `gained` by at least as much, the canary is not clean, the rollout orders no further node, and problem
`ollama_update_quality` names node, model, the counts and the failure kinds. A pass must fit
`quality_pass_budget_min` (default 15 minutes; the baseline needs twice that) and the rest of the night window: one that
does not fit does not start; one that runs longer, changed probes, or a model none of whose probes could be compared
make the result unclear (problem `ollama_update_quality_unclear`), which is not clean either and is tried again after 12
hours or as soon as the budget is changed. A baseline that runs longer keeps the canary on its version the same way
(reason `baseline_budget`); the override does not apply there: raise the budget or shorten the probe set. The
configuration refuses a night window shorter than twice the budget plus 10 minutes, since the baseline would never
fit. A pass during which the canary stops being free (a game starts, it goes offline) is interrupted: its answers count
for nothing, and a later round starts it again. No pass starts while an Ollama update runs on the canary; probes are
loaded with the `keep_alive` of a request on the free node, and the canary's rank-1 models are prewarmed again after the
passes. A version the gate held or found unclear is no reference: when a newer release comes while the canary still
runs it, the canary gets the newer release without a new baseline, and that release is compared with the baseline of
the version before, so a regression that stays in it still holds. The same applies to a version the gate has not
judged yet when the next release comes before its pass. If the probes changed since that baseline, the
canary stays on its version (reason `no_reference`) until its running version is overridden. When the gate is switched on after the canary was updated there is no baseline (`no_baseline`), and nothing
holds. To let a held or unclear version go on, send `POST /admin/ollama-update/quality/override` with
`{"version": "<the canary's version>", "reason": "<why>"}`; the reason is a journal entry. `GET /admin/ollama-update`
shows the gate under `quality_gate`, the node under `ollama_update.quality`, the decision log as event
`ollama_quality`. Only probe names and outcome codes are kept, never prompts or answers. A pass counts as a running
request on the canary, like a benchmark; requests are still routed to it. Like the spill gate, it holds only the
automatic rollout.

**Release source** (router 0.41.0, ADR-0117): `modes.ollama_update.release_source` selects where the router learns the
latest version. `github` (default) reads the GitHub API at `release_url` as before. `document` reads a neutral release
document at `release_url`, for example from a mirror or an internal repository without GitHub access:

```json
{"version": "0.35.1",
 "files": {"windows/amd64": {"url": "https://mirror.example.net/ollama/v0.35.1/ollama-windows-amd64.zip",
                             "sha256": "<64 hex digits>", "size": 1900000000}}}
```

The rules are strict (ADR-0124): final HTTPS URL (plain HTTP only to `127.0.0.1`/`::1`), no redirect, at most 64 KiB,
20 s, `version` in the agent's version grammar, `sha256` with 64 hex digits, `size` in bytes, and every `url` ends in the
archive name the agent expects for that platform. Platforms without an agent archive are skipped; a malformed entry for a
known platform discards the whole document and the router keeps the last known version (problem `ollama_version_check_failing`
after three days without a successful check). The document names only the version and the expected hashes. The agent still downloads from
its own source `ollama_update.source` in the layout `<source>v<version>/<archive>` and `<source>v<version>/sha256sum.txt`
and refuses an order whose hash does not match that source's `sha256sum.txt`. For a mirror both sides therefore point at it:
the router at the document, each agent with `ollama_update.source` at the directory. Nothing changes on the agent.

**Waking in the log:** every wake attempt appears in the decision log as event `wol` with the field `waker` (`wol` or the
name from `router.wakers`); the journal writes `WOL <node> (<mac>)` or `wake via <waker> <node> (<host> HTTP <status>)`. If a
waker could not send anything, it writes `wake <node> via <waker>: ... (<kind>)` with a fixed kind: `wake_no_mac`,
`wake_send_failed`, `wake_unknown_waker`, `wake_secret_missing`, `wake_unreachable`, `wake_redirect`, `wake_refused`; the
router then does not wait but answers 503 at once. Configuration: [configuration.md](configuration.md#waking-nodes).

## Secrets renderer

`render-env.sh` renders `secrets.env` before every router start (`skirnir-router-secrets.service`) and, with the optional
timer, daily (`skirnir-router-secrets-refresh.service`, restarts the router when the file changed). Its output is in the
journal: `journalctl -u skirnir-router-secrets -u skirnir-router-secrets-refresh`. Every run ends with a state line
([install-router.md](install-router.md#secrets), ADR-0104, ADR-0180):

| State | Meaning | Next step |
|---|---|---|
| `STATE: written` | The file was replaced; the line before names how many of the names were present. | None. Names reported as `missing in the source` are simply not in the file. |
| `STATE: unchanged` | Same content as before. | None. |
| `STATE: kept` | The existing file stays: the secret store refused the login or answered it with another status below 500 (`refused the login (HTTP ...)`), `SECRET_FILE` is missing, a name could not be fetched for a reason a new attempt does not change (`fetch failed (HTTP 4xx)`, a 200 without a value), or the source holds none of the names. | Fix what the line above names; the next run or `systemctl start skirnir-router-secrets` renders again. To empty the file on purpose, delete it by hand. |
| `STATE: not-ready` | The existing file stays: the secret store gave no answer (`secret store not reachable`) or answered with a 5xx status, at the login or for a name (`secret store not ready ...`; nothing is dropped because of a transient fault). Typical for a secret store that starts after the router host. The run ends with exit code 75; every other state ends with 0. | None at first: the timer's unit tries again every 30 s, at most 40 times an hour; then the run counts as failed (`systemctl status skirnir-router-secrets-refresh`), and the next timer run starts anew. If it stays, check the store and `SECRET_STORE_DOMAIN`. |
| `STATE: not-configured` | No `render-env.conf`: `secrets.env` is maintained by hand. | None, or set up a source. |
| `STATE: refused` | `render-env.conf`, `SECRET_STORE_AUTH_FILE` or `SECRET_FILE` failed a check (owner, mode, a path the router may write), the configuration is incomplete, or `SECRET_SOURCE` is unknown. | Fix the file the line above names. |

The two units treat `not-ready` differently (ADR-0180). `skirnir-router-secrets.service`, which runs before the router
starts, counts exit code 75 as success (`SuccessExitStatus=75`) and never retries: the router starts at once with the
`secrets.env` it has. `skirnir-router-secrets-refresh.service`, which the timer starts 40 s after boot and daily, retries
(`Restart=on-failure`, `RestartSec=30`, `StartLimitBurst=40` in `StartLimitIntervalSec=3600`) and restarts the router
once a run wrote a changed file. Without the timer nothing retries.

A value with a line break is never written (it would start a further variable in the router unit's environment); the name
is reported and skipped. No secret value appears in the output.

## Key rotation

The agent signing key can be rotated without a gap ([ADR-0058](adr/0058-rotate-the-agent-signing-key-with-several-trusted-keys.md)):

1. Create the next key: `python deploy/agent_keys.py --keys <folder> next` (or `deploy.py --new-agent-key`); it prints the
   public part.
2. Add it to `update.public_keys` on every node. On Windows nodes `agent\Set-UpdateKey.cmd -Step Add -Key <public key>` does
   this as administrator, with backup, `check-config` and rollback.
3. Switch signing: `python deploy/agent_keys.py --keys <folder> use-next` (or `deploy.py --use-next-agent-key`); the old key is kept as retired.
4. Let every node install a release signed with the new key. A node that does not trust it yet keeps its binary and reports an
   invalid manifest signature.
5. Remove the old public key from the nodes: `Set-UpdateKey.cmd -Step Complete -Key <new public key>` (the new key becomes
   `update.public_key`).

**Lost signing key** ([ADR-0066](adr/0066-explicit-agent-key-creation-and-lost-key-recovery.md)): `python deploy/agent_keys.py --keys <folder>
replace-lost "<reason>"` (or `deploy.py --replace-lost-agent-key "<reason>"`) creates a new key with a record, and every node needs
`Set-UpdateKey.cmd -Step Replace -Key <new public key>` (on Linux: set `update.public_key` by hand) before it accepts a release
again. Neither tool creates a key implicitly: `create` (or `deploy.py --create-agent-key`) is for a new installation only.

## What to back up

Skirnir has no backup function of its own; back up these files with the tool you already use. Paths are the defaults of
`install.sh` and the agent's `setup`; a different `--config-dir`, `router.state_dir` or `identity.dir` moves them.

**Router**

| What | Default path | Why |
|---|---|---|
| Configuration folder | `/etc/skirnir-router/` | `config.yaml` (written by root tools, never by the router), the certificates in `certs/` (or `tls/` on older installations) and the release folder `agent/` (`manifest.json` and the signed agent binaries; these can also be copied again from a release). |
| Source of the secrets | your secret store, and `/etc/skirnir-router-secrets/render-env.conf` with its access (with `SECRET_SOURCE=file`: the file `SECRET_FILE` names instead of the store) | `secrets.env` is rendered from it and can be rendered again: back up the source, not the rendered file. If you maintain `secrets.env` by hand, it is the source. The access file holds a credential; keep its backup as protected as the file itself. |
| State folder (`router.state_dir`) | `/var/lib/skirnir-router/` | Everything the router writes itself, see the next table. Without `state_dir` these files lie next to `config.yaml`. |
| Session database (optional) | the PostgreSQL database or the SQLite file that `SKIRNIR_SESSION_DSN` (`session_store.dsn_env`) names (ADR-0114) | Sessions (events, managed turns, compactions, handoff imports) and the memory outbox. PostgreSQL: back it up with its own tools. SQLite: see `sessions.db` below. |
| Memory backend (optional) | outside Skirnir (Hindsight) | The long-term memory lives there; back it up as that service documents. |
| Logs | `/var/log/skirnir-router/` | `audit.jsonl` (`client_auth.audit_log`) and, with `audit_log_max_mib`, its rotated generations `audit.jsonl.1` ... (ADR-0132), if you need the audit trail. |

Files in the state folder:

| File | Content | If it is lost |
|---|---|---|
| `nodes.json` | node registry: each agent's public key, approval state, policy and facts | every node shows up as pending and has to be approved again. A file the router cannot read is kept as `nodes.json.corrupt-<UTC time>`, never overwritten (problem `node_register_damaged`, ADR-0200) |
| `roles.yaml` | what the web UI changed: roles, models, settings, clients added in the UI (token hashes) | the UI changes are gone; `config.yaml` applies alone |
| `deletions.jsonl` | deletion journal, ids only (ADR-0076) | a restored database brings deleted sessions and memory back; see below |
| `sessions.db` (with `sqlite:///sessions.db`; the name is yours) | the SQLite session store: session content and the memory outbox, owner-only (0600). While the router runs, copy it only with `sqlite3 sessions.db ".backup /backup/sessions.db"`; a plain copy can miss what is still in `sessions.db-wal`. Stopped, a plain copy of the file is enough | stored sessions and pending memory jobs are gone; the router creates an empty store |
| `usage.json` | usage per client and month, including the cloud spend per provider | the monthly cloud budget starts again at zero |
| `metrics.json`, `perf.json` | cumulative counters; measured speed per model and node for the catalog | counters and speed values start from scratch |
| `events.jsonl` | the event and decision log the web UI shows | history only |
| `requests.jsonl` | decision observation (`decision_engine.observe_all`) | observation data only |
| `ollama-latest.json` | last known Ollama release | nothing, it is fetched again |
| `temporary_grants.json` | the temporary client grants running now, only so their end reaches the audit log after a crash (ADR-0173) | nothing: grants are never restored from it; only that end entry is missing |

The opt-in decision capture writes to its own path (`decision_engine.capture.path`, default
`/var/lib/skirnir-router/decisions.jsonl`), inside the state folder by default.

**Nodes and operator**

| What | Default path | Why |
|---|---|---|
| Agent configuration | Windows `C:\ProgramData\skirnir-agent\config.yaml`, Linux `/etc/skirnir-agent/config.yaml` | router URL, `update.public_key(s)`, children and local settings |
| Agent identity | the `identity.dir`: Windows `C:\ProgramData\skirnir-agent\identity\`, Linux (after `setup`) `/var/lib/skirnir-agent/identity/` | `agent-identity.key` is the node's identity towards the router; `provisioned.json` is the last bundle from the router and comes again on the next connection. On Windows both are DPAPI-protected for the machine and can only be restored onto the same Windows installation; after a reinstall the agent creates a new key and the node is approved again. |
| Update signing key | the operator's key folder (`deploy/agent_keys.py --keys <folder>`), off the router | `agent-update.key`, a prepared `agent-update.next.key` and the retired keys. Without it no node accepts a new release until every node trusts a replacement (see [Key rotation](#key-rotation), lost signing key). Keep the backup offline and encrypted. |

## Restoring a backup

Deletions are recorded outside the database, ids only, in `deletions.jsonl` in the router's state folder
(`router.state_dir`, otherwise next to `config.yaml`; ADR-0076):

1. **Session database restored** (PostgreSQL, or the SQLite file copied back with the router stopped and its `-wal` and
   `-shm` files removed): start the router as usual. Before the memory outbox sends
   anything it applies the journal again; the log says how many sessions and operations were back and are deleted again.
   Restore `deletions.jsonl` never older than the database - keep it out of the database restore.
2. **Hindsight restored**: documents of deleted memory operations are back. Delete them again, page by page:

   ```bash
   curl -u admin -X POST https://<router>:11435/admin/memory/reconcile-deletions -H 'Content-Type: application/json' \
     -d '{"after": "00000000-0000-0000-0000-000000000000", "limit": 500}'
   ```

   Repeat with `"after": <next>` until `next` is null. `unavailable` counts documents Hindsight did not answer for; run
   again later.
3. Watch `skirnir_memory_deletions_stuck`: deletions whose job ended dead or revoked need a look.

## Names

Since router 0.2.0 / agent 0.11.0 the technical names follow the product: package `skirnir_router`, service and paths
`skirnir-router` (`/opt/skirnir-router`, `/etc/skirnir-router`), agent binary `skirnir-agent`, Windows service `SkirnirAgent`
("Skirnir Agent"). `deploy.py` moves an existing router installation once (directories, units), and the agent's `setup`
migrates an existing node (directories, service, relay task). An agent that updated itself under the old file name keeps
working: old configuration path, service and task names are found as fallbacks until `setup` has run. The MQTT side moved
too: base topic `skirnir-router`, discovery node id `skirnir_router`, unique ids `skirnir_router_*`, entity ids
`<domain>.skirnir_*` (English since router 0.9.0 via `default_entity_id`, see
[design/english-names.md](../design/english-names.md)); the router clears the retained topics of the old names on its first
connect. Home Assistant keeps entity registry entries per unique id, so custom entity ids of the old entities have to be
carried over once (an operator script does that over the WebSocket API); recorder history does not carry over.

## Measurements as a reference

VRAM need according to the formula in [configuration.md](configuration.md#roles-and-tiers), measured on a 32 GB GPU (31.8 GiB
usable, KV cache f16, Ollama 0.33/0.34); speed from the UI benchmark (200 tokens, temperature 0, median of two runs, context 8k).

| Model | Weights GiB | Context cost MiB/1k | VRAM @8k / @32k / @64k GiB | gen tok/s | prompt tok/s | Capabilities |
|---|---|---|---|---|---|---|
| qwen3.6:35b-a3b | 20.6 | 1 | 21.4 / 21.4 / 21.5 | 254 | 1219 | vision, tools, thinking |
| qwen3-coder:30b | 17.3 | 98 | 18.9 / 21.2 / 24.2 | 285 | 5964 | tools |
| glm-4.7-flash | 17.7 | 50 | 18.9 / 20.1 / 21.7 | 224 | 10689 | tools, thinking |
| granite4.2:30b | 16.8 | 248 | 19.5 / 25.3 / 33.1 ✗ | 76 | 3478 | tools, thinking |
| gemma4:26b | 16.1 | 12 | 17.0 / 17.3 / 17.7 | 233 | 1822 | vision, tools, thinking |
| gpt-oss:20b | 12.0 | 2 | 12.8 / 12.8 / 12.9 | 270 | 6712 | tools, thinking (no `structured`) |
| gemma4:12b (smaller second GPU) | 7.8 | 2 | 8.6 / 8.6 / 8.7 | 71 | 1277 | vision, tools, thinking |
| granite4.2:8b | 5.0 | 162 | 7.0 / 10.8 / 15.9 | 213 | 7919 | tools, thinking |

Models with hybrid attention (qwen3.6, gemma4, gpt-oss) cost practically no VRAM per context token; granite and the coder models
pay noticeably. Thinking models produce invisible reasoning tokens unless `think: false` is set – the response time is then no
measure of speed. Re-measure when Ollama, driver or KV cache type change.
