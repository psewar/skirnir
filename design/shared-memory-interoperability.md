# Shared memory, agent exchange and reliability

> Decisions (why): [ADR-0030](../docs/adr/0030-shared-memory-scopes-and-agent-interoperability.md),
> [ADR-0145](../docs/adr/0145-writes-into-a-shared-memory-scope-can-wait-for-a-reviewer.md) (review before a write reaches a shared bank),
> [ADR-0150](../docs/adr/0150-report-the-aggregate-state-of-multi-project-recall.md) (aggregate state of a multi-project recall),
> [ADR-0151](../docs/adr/0151-verification-of-an-accepted-memory-write-ends-at-its-deadline-also-when-its-status-is-unreadable.md) (verification deadline also for an unreadable status),
> [ADR-0152](../docs/adr/0152-a-deletion-does-not-proceed-after-an-upstream-cancellation.md) (no deletion after an upstream cancellation, rejected),
> [ADR-0188](../docs/adr/0188-agents-reach-the-memory-through-an-mcp-endpoint-on-the-api-port.md) (memory tools through an MCP endpoint on the API port),
> [ADR-0198](../docs/adr/0198-agents-share-reviewed-skills-through-a-skills-scope.md) (reviewed shared skills in a skills scope),
> [ADR-0199](../docs/adr/0199-a-proposed-skill-is-refused-never-repaired.md) (what a proposed skill must look like),
> [ADR-0202](../docs/adr/0202-recall-passes-on-hindsights-fact-dates-and-proof-count.md) (which fields of a recalled fact are passed on)

[Deutsche Anleitung](shared-memory-interoperability.de.md). This extends the existing
[session store](session-store.md), [memory adapter](hindsight-memory.md) and
[context engine](managed-context.md); it does not replace them.

## Activation and boundaries

All new switches default off. Existing private banks keep exactly the previous
HMAC identity (`v1`, principal, project, classification). Existing client memory
configuration defaults to `strategy: legacy`: explicit `routing.memory` continues
to work unchanged. No database or Hindsight dependency is added to normal inference.
The Hindsight SDK is a **test** dependency, not a router runtime dependency.

Install `router/requirements-session.txt` only for the PostgreSQL store. Set the
DSN, Hindsight HTTPS endpoint/token and independent random namespace/signing keys
through the service environment or secret store. Never put these values in YAML.
Keep the namespace key stable: changing it changes bank/operation identities.
Rotated keys do not redirect pending operations into a new bank; their binding
check revokes them. Handoff signing-key rotation invalidates outstanding packages.

The following is an illustrative fragment, merged into an existing router config.
`agent-a` and `agent-b` also need normal authenticated client credentials configured
outside this example. IP-only identity never grants session or memory access.

```yaml
router:
  session_store:
    enabled: true
    dsn_env: SKIRNIR_SESSION_DSN
    handoff_enabled: true
    handoff_key_env: SKIRNIR_HANDOFF_KEY
    retention_days: 0
    archived_retention_days: 0
    maintenance_interval_s: 300
  hindsight:
    enabled: true
    retention_enabled: true
    outbox_enabled: true
    gateway_enabled: true
    outbox_attempts: 5
    outbox_backoff_s: 2
    outbox_lease_s: 120
    outbox_capacity: 1024
    outbox_retention_days: 0
    recall_min_score: 0.0
  memory_scopes:
    shared-research: {data_class: personal, allow_cloud: false, writers: [agent-a]}
  context_manager:
    enabled: true
    optimize_recall: true
    recall_budget_percent: 20
    reduce_tool_results: true
    tool_result_bytes: 1024
    auto_checkpoints: true
  client_auth:
    clients:
      agent-a:
        session_projects: [example-project]
        memory:
          owner: skirnir
          strategy: hybrid
          default_project: example-project
          projects:
            example-project:
              scope: shared-research
              data_class: personal
              read: true
              write: true
              delete: false
              allow_cloud: false
      agent-b:
        session_projects: [example-project]
        session_handoff_from: [agent-a]
        memory:
          owner: client
          strategy: manual
          projects:
            example-project:
              scope: shared-research
              data_class: personal
              read: true
              write: false
              delete: false
              allow_cloud: false
```

A shared scope is server-owned; clients select only their configured project alias.
Multiple aliases may reference a scope, and a client may have several grants. The
shared HMAC uses `shared-v1`, scope name and classification, independently of the
principal. A missing `scope` keeps a bank private. Shared classification must match
the global scope exactly; cloud use requires both the grant and global scope to
permit it, plus the existing routing cloud checks. Read, write and source deletion
are separate grants; unknown scopes/clients are denied. Writing needs both sides (ADR-0060, router 0.20.0): the scope lists its writers in `writers`, and a write grant of a client not listed there stops loading with a message naming client and scope. Absent or empty `writers` means nobody may write; the list is checked again on every request. Reading and deletion grants need no entry. Policy is checked on each
request and again inside the HTTP concurrency slot before every upstream attempt.
Revocation stops queued work; bytes already sent cannot be recalled. Backend/pool
and lifecycle configuration changes require restart; authorization follows the
router's current loaded configuration after a reload.

**Reading a shared scope next to a private bank (`recall_with`, router 0.8.9).** A
client whose memory plugin serves a single bank (Hermes' Hindsight plugin has one
`bank_id`) cannot reach a second grant through that plugin. A project may name
further projects of the same client that are read with it:

```yaml
projects:
  hermes: {data_class: personal, read: true, write: true, recall_with: [team]}
  team: {scope: shared-research, data_class: personal, read: true, write: true}
```

A recall of `hermes` (gateway or `POST /v1/skirnir/memory/recall`) then also recalls
`team`, at the same time. The facts are interleaved rank by rank and share one set of
limits (`recall_max_bytes`, `recall_max_facts`, the caller's own `max_tokens`); a
statement present in both banks is passed on once. Facts from a further project carry
`project` (REST) or `metadata.memory_project` plus a `[team] ` prefix in the text
(gateway; the Hermes plugin forwards only the text). The answer reports each further
project as `also: [{project, memory_state, items}]`; a further project that is
unavailable, missing or no longer readable adds nothing (`denied` when the grant is
gone) and never turns the private answer into an error, while a failing primary bank
fails the whole recall as before. Successful multi-project responses include `aggregate_state`: `bank_missing` when all banks are missing, `available` when all banks answered or were missing and at least one answered, and `partial` when a further bank was denied, filtered or unavailable. Each name must be another project of the same
client with `read: true` (max 4); loading refuses anything else. Writing is not
affected: retains go only to the addressed project. Automatic recall for inference
(`routing.memory`, strategies `auto`/`hybrid`) is not affected either.

**No automatic recall into requests with tools (ADR-0059, router 0.20.0).** A fact in a shared scope may come from
another writer. When an inference request carries a nonempty `tools` list, the router therefore adds no recalled
facts and reports `skipped:tools` (header `X-Skirnir-Memory-State`, journal, counter `outcome="skipped_tools"`).
A project grant may opt in with `recall_into_tools: true` (requires `read`); the facts then arrive as before, as
untrusted data, and that client's tool calls should be confirmed or limited by the client. Explicit recall APIs
return facts to the client and are not affected.

The skip is also a state of the client (ADR-0090, router 0.29.0; `recall_skips.py`). A run starts with a client's first
recall skipped for tools and ends with its next recall that passes the tools check; it holds the project of the last
request, `since`, `last` and the number of requests. `/admin/context` lists the runs under `recall_skipped_for_tools`
while their last request is at most an hour old, and the Overview shows them in a tile.
`skirnir_memory_recall_skipped_for_tools_clients` counts them without a client label. The first request of a run logs
one warning without client or project names, at most one per client and hour. The state is in memory only.

| Strategy | Behavior |
| --- | --- |
| `legacy` (default) | Existing explicit `routing.memory`; requires router ownership. |
| `off` | No memory access, including explicit gateway/tools. |
| `manual` | Explicit memory REST/gateway only; client ownership is supported. |
| `auto` | Automatic recall for `default_project`; output retention only with explicit `auto_retain: true` and write/retention enabled. |
| `hybrid` | Automatic recall plus explicit REST/tools; no automatic output retention. |

Automatic strategies require `owner: skirnir` and a granted `default_project`.
`owner: client` with `strategy: manual` lets Hermes own memory without a second
router injection. These scoped strategies bypass the shared response cache and
shadow/observation inference, including when a particular request skips recall.
Session and memory project must agree when both are used.

## Hermes and official API compatibility

Configure the official Hermes Hindsight plugin, not direct unrestricted access to
Hindsight. Follow the [official integration guide](https://hindsight.vectorize.io/sdks/integrations/hermes)
for installation (`hermes plugins install hindsight`) and select
`memory.provider: hindsight`. Its separate `hindsight/config.json` can contain:

```json
{
  "mode": "local_external",
  "api_url": "https://router.example.net/v1/skirnir/hindsight",
  "bank_id": "example-project",
  "recall_prefetch_method": "recall",
  "recall_types": ["observation"],
  "auto_recall": true,
  "auto_retain": false,
  "memory_mode": "hybrid"
}
```

Supply the **Skirnir client token** using the plugin's external secret/environment
mechanism (`HINDSIGHT_API_KEY`), never the upstream administrative token. Point
Hermes inference to the normal Skirnir inference URL; only its memory URL uses the
gateway prefix. Set that client's memory to `owner: client`, `strategy: manual`.
Additional banks must also be explicitly granted aliases. Keep the Hindsight
service reachable only by the router (firewall/service authentication); the public
reverse proxy must route this prefix to Skirnir and must not publish a bypass to
Hindsight's bank/admin API. Use HTTPS and preserve client authentication headers.
The backend service token stays server-side. Skirnir cannot enforce grants against
a client that independently possesses unrestricted backend access.

Implemented gateway contracts under `/v1/skirnir/hindsight`:

| Method/path | Meaning |
| --- | --- |
| `GET /version` or `/v1/version` | Versionless capabilities; never advertises full-server/append support. |
| `POST /v1/default/banks/{alias}/memories/recall` | Bounded untrusted text recall with `memory_state`, `trimmed`, `duplicates` and `limited_by`; each result carries `id`, `text`, `metadata` (provenance) and, where Hindsight has them, its `mentioned_at`, `occurred_start`, `occurred_end` and `proof_count` under Hindsight's names (ADR-0202); a client's `max_tokens` counts fact text, as in Hindsight; 503 with `memory_state` when the memory is unavailable (never an empty list). |
| `POST /v1/default/banks/{alias}/memories` | One bounded item with optional `context` and `timestamp`, `async: true` or `false`, persistent outbox required. |
| `GET /v1/default/banks/{alias}/operations/{uuid}` | Owner-scoped operation status; accepted waits for actual upstream completion. |

Native retain returns HTTP **200**, matching the official SDK response contract,
with `durable: true` and an operation UUID. With `async: true` this confirms local
admission only. With `async: false` (the Hindsight default, used by the Hermes
`hindsight_retain` tool in provider 1.0.0) the job is admitted durably the same way and
the answer waits for **verified completion** (see "Verified delivery" below), bounded
by `sync_wait_s` (20 s). A timeout returns **504** with the operation UUID: the job
keeps going, and resending identical content returns the same operation. At most
`sync_max_waiting` synchronous retains wait at once; beyond that the gateway answers
503 without admitting the job. The separate Skirnir `/memory/retain` endpoint returns **202**.
Recall accepts SDK default null expansions, `types` absent, `observation`, or the
standard world/experience/observation set, and `rerank` as hindsight-client 1.x sends it (null, or prune/dedup
null = the bank's defaults; since router 0.42.7, before it was an unknown field and 400). A set `rerank` is refused
with `error.reason` `unsupported gateway recall option: rerank`. Server limits cap results and upstream
search uses the low budget. Filters, expanded entities/chunks/source facts, trace,
reflect, bank administration, extraction strategies and append are unsupported
and rejected; retain item `tags`, `entities`, `strategy` and `resolve_entities: false`
are refused with 400 and `error.reason` naming the option. Tags stay refused: the
separation runs over banks and scopes. Provider metadata is not trusted as confirmation.
Recall results keep Hindsight's dates and an observation's `proof_count`, so the Hermes plugin shows when a memory was
stated and when its event happened; they are untrusted like the text, and `proof_count` is the memory's own count of
backing facts, not proof ([hindsight-memory.md](hindsight-memory.md#dates-and-proof-count)).

Retain items may carry Hindsight's `context` and `timestamp`; both reach Hindsight,
so a date need not be written into the text:

- `context` is a label of at most 256 characters without control characters. It
  passes the same sensitive-data filter as the content (`deny_terms`, secrets,
  e-mail and private addresses), at admission and again before delivery. Skirnir
  keeps its fixed notice first and appends the label (`Unverified assistant
  response; not confirmed facts; client context: <label>`), so a client context can
  describe the content but never confirm it; the job stays `confirmed: false`.
- `timestamp` is the event time Hindsight dates the facts by ("When:"). It must be
  an ISO 8601 date and time with a UTC offset (`2026-03-14T09:30:00+01:00`, `Z`
  allowed, seconds and up to six fraction digits optional); impossible dates, a
  missing offset or Hindsight's special value `unset` are refused with 400 and
  `error.reason`. Skirnir passes it on in canonical form (`Z` becomes `+00:00`).
- `null` (as the official SDK sends unset fields) and an empty `context` mean "not
  given": Hindsight then uses its own default (extraction time) and the fixed notice.
- Neither field is part of the operation's identity. Hermes stamps every send with
  the current time, so a replay of identical document/content returns the operation
  admitted first, with that operation's context and event time. Outbox rows store
  both only when given; rows admitted before keep their shape and fingerprint.

Use manual bounded fact retention. Full transcript mirroring is intentionally not
promised: repeated identical provider document/content snapshots deduplicate;
changed snapshots become separate immutable, unconfirmed sources, rather than
implementing stable-document replacement or append. Leave Hermes `auto_retain`
false; oversized transcript retention fails explicitly. A gateway 404 for an
upstream operation evicted from Hindsight follows the plugin's existing polling
behavior; Skirnir's operation API reports `upstream_status: not_found` explicitly.
This is not proof of extraction or erasure.

Contracts were checked against the official
[retain](https://hindsight.vectorize.io/developer/api/retain),
[recall](https://hindsight.vectorize.io/developer/api/recall) and
[document](https://hindsight.vectorize.io/developer/api/documents) APIs, the Hermes
provider blob `d194a893940490bcf0b4004db56f4dcf5e2ea4e1` (plugin 1.2.3), and
OpenAPI blob `54f4e0fd6147825363e9a384ac08bfc493931265` in
[hindsightai/hindsight](https://github.com/hindsightai/hindsight) (then `vectorize-io/hindsight`).
The optional SDK contract test runs `hindsight-client>=0.10.1,<2` (CI lock 1.3.0; 0.10.3 also
tested) against a synthetic loopback server. A real Hindsight extraction/model smoke test
and a full Hermes agent run require an operator-provided test service and are not
part of these CI tests.

## MCP endpoint

Off by default (`router.hindsight.mcp_enabled`, requires `hindsight.enabled`;
[ADR-0188](../docs/adr/0188-agents-reach-the-memory-through-an-mcp-endpoint-on-the-api-port.md)). `POST /v1/skirnir/mcp` on the API port offers the memory as MCP tools to agent tools that speak the
Model Context Protocol, without bespoke REST code. It is a second door to the same rooms, not a new path:
`memory_mcp.py` calls the REST API's functions and nothing else.

```text
MCP client --POST /v1/skirnir/mcp--> client_auth_middleware (identity, rate, concurrency, body limit)
  -> memory_mcp.handle: memory on? endpoint on? principal (memory.principal_of)? POST? Origin listed? any grant?
  -> JSON-RPC: initialize | ping | server/discover | tools/list | tools/call
       memory_recall -> memory.scope_for(read) -> MemoryService.recall_merged -> memory.packed (untrusted notice)
       memory_retain -> private project  -+
       memory_share  -> shared scope, writer -+-> memory.scope_for(write) -> memory.admit -> MemoryService.submit
                                                  (content filter, outbox, review queue: awaiting_review)
       skill_list | skill_get | skill_propose -> memory_skills (kind: skills only; see "Reviewed shared skills")
```

* **Grants.** `grants_of` asks `memory.scope_for_principal` for every project in the client's grants: readable
  projects go into `memory_recall`'s enum, writable private ones (with `retention_enabled`) into `memory_retain`'s,
  writable shared ones into `memory_share`'s. A tool with no project is not listed, and calling it is an unknown tool
  (-32602). The grant is checked again on the call (`scope_for`), so a revocation between listing and calling refuses.
  A project bound to a `kind: skills` scope goes only into `skill_list` and `skill_get` (read) and `skill_propose`
  (write), never into the `memory_*` tools, and a fact project never into the skill tools (ADR-0198).
* **The shared-learning loop.** An agent calls `memory_share` with a generalised lesson. In a scope with
  `review: true` (and writers that are not reviewers) the write waits as `awaiting_review`; the tool says so with the
  operation id. A reviewer approves it through `POST /v1/skirnir/memory/review`, the outbox delivers it, and every
  client that may read the scope recalls it with `memory_recall` or automatic recall. No review tool exists through MCP.
* **Provenance.** MCP writes are `confirmed: false`, kind `assistant_derivation`, `source_refs: ["mcp:<tool>"]`. The
  event id is `mcp-` plus the SHA-256 of the content, so a repeated call is the same operation (idempotent), and a
  lesson a reviewer rejected is not stored again under the same text.
* **Protocol.** Stateless Streamable HTTP with JSON answers: revision 2026-07-28 (per-request `_meta` version, the
  `MCP-Protocol-Version`, `Mcp-Method` and `Mcp-Name` headers, `server/discover`, `resultType`) and the initialize-based
  revisions 2025-11-25 and 2025-06-18. No session id, no SSE; GET and DELETE answer 405; one message per POST.
* **Untrusted output.** Recalled facts reach the calling model behind the same notice and escaping as inference
  (`memory.packed`). A lesson in a shared scope is text another client's agent wrote, so shared scopes reachable through
  MCP should set `review: true`; posture reports `memory_mcp_unreviewed_scope` otherwise.

The client setup, the tools and the status table are in [docs/clients.md](../docs/clients.md#mcp-clients-memory-tools).
Tests: `test/selftest_memory_mcp.py` (synthetic Hindsight on loopback, SQLite review store).

## Reviewed shared skills

Off by default: a scope with `kind: skills` (router 0.70.0). Agents share procedures in the Agent Skills format: one
`SKILL.md` with front matter (`name`, `description`) and Markdown instructions. A skill is an instruction other agents
follow, so nothing a writer proposes reaches another client before a different client, a reviewer of the scope, approved
exactly that text. Why it is built this way: ADR-0198; the accepted format: ADR-0199.

```yaml
router:
  memory_scopes:
    team-skills: {kind: skills, data_class: personal, writers: [agent-a, agent-b], review: true, reviewers: [curator-a],
                  review_expire_days: 14, review_max_held: 100, skill_max_bytes: 16384, skills_max: 100}
  client_auth:
    clients:
      agent-a:
        memory: {owner: skirnir, projects: {skills: {scope: team-skills, data_class: personal, read: true, write: true}}}
      curator-a:
        memory: {owner: client, strategy: manual, projects: {skills: {scope: team-skills, data_class: personal, read: true}}}
```

* **No memory bank.** Skills are rows of `memory_skills` in the session store (PostgreSQL migration 8, SQLite migration
  3). The router never sends a skill to the memory backend, into an inference request or to a cloud provider; it serves
  skills only to clients that read the scope. `memory.scope_for_principal(kind=...)` refuses a skills project on every
  fact path (recall, retain, gateway, automatic recall, `memory_*` tools, curation, held-write review) and a fact project
  on every skills path.
* **Loading** needs `review: true` with reviewers, `hindsight.enabled` (the memory service, its identity and namespace
  key) and `session_store.enabled`; not the outbox. It refuses `allow_cloud: true` on the scope, and `delete`,
  `recall_into_tools`, `allow_cloud: true`, `recall_with` (either direction) and `default_project` on a project bound to
  it. `skill_max_bytes` (1024 to 65536) and `skills_max` (1 to 1000) exist only for `kind: skills`.
* **Roles.** `writers` with a `write` grant propose; every proposal starts as `proposed`, also a reviewer's. A reviewer
  approves, never its own proposal (403 `self_approval`): one client cannot publish alone. Reviewers reject and withdraw;
  a proposer withdraws its own open proposal. Approval checks the proposer's write grant again (`revoked` if it is gone).
  For everyone else a version does not exist (404). No MCP tool decides.
* **Versions.** The name is the identity in the scope. A proposal of a published name is its next version; readers keep
  the approved version until the new one is approved, which marks the old one `superseded`. One open proposal per name
  (409 `proposal_open`); the same text from the same proposer is the same proposal, the published text again creates
  nothing. Version numbers count published versions.
* **Text lifetime.** Description and text exist while a version is `proposed` or `approved`. A version closed without
  approval (rejected, expired, withdrawn, revoked) is deleted `review_expire_days` after it closed; approved, superseded
  and withdrawn published versions stay without text as the record of what was served (name, digest, proposer,
  approver, times). An undecided proposal expires after `review_expire_days`.
* **Bounds.** `review_max_held` open proposals per writer (429 `review_backlog_full`), `skills_max` approved names (409
  `skills_full`), `skill_max_bytes` per text (413), `offset` 0 to 100000 on every listing. A proposal past its deadline
  is no longer approved (409 `not_open`), also before maintenance expired it.
* **Races.** Every decision checks the version's state again under the store's lock, including a proposer's narrower
  right (its open proposal only): a proposer's withdraw that races a reviewer's approval does not remove the published
  version.

```text
writer --POST /skills/propose--> skills.parse (ADR-0199) -> content filter -> memory_skills (state proposed)
reviewer --POST /skills/review--> proposals with full text, proposer and the version each replaces
reviewer --POST /skills/{id}/approve--> not the proposer? proposer still a writer? -> approved (old version superseded)
reader --POST /skills/list--> name, description, version, digest, proposer, approver (approved only, no text)
reader --POST /skills/get--> the whole SKILL.md with provenance and a fixed notice (content filter checked again)
```

REST under `/v1/skirnir/memory/skills` (JSON bodies, nothing in the URL but a version id):

| Call | Who | Answer |
|---|---|---|
| `POST /list` `{project, limit?, offset?}` | readers | approved skills with provenance, `withheld` names, `total` |
| `POST /get` `{project, name}` | readers | `skill` with `content` (the whole `SKILL.md`), `digest`, provenance, `notice` |
| `POST /propose` `{project, content}` | writers | 202 `{id, name, version, state: proposed, expires_at}`; 200 with `approved` when the text is already published |
| `POST /review` `{project, limit?, offset?}` | reviewers | open proposals with `content`, `proposed_by`, `replaces` |
| `POST /{id}/approve`, `/reject`, `/withdraw` `{}` | reviewers; a proposer withdraws its own proposal | `{id, state}`, with `superseded` on an approval that replaced a version |
| `GET /{id}` | proposer, reviewers | state and provenance without text |

A refusal answers with a fixed message per status; invalid input names its reason, and the conditions `proposal_open`,
`skills_full`, `review_backlog_full`, `self_approval`, `published` and `not_open` carry `kind`. A content-filter refusal
says only "skill access or content policy denied", as on the memory API. A served skill whose text no longer passes the
content filter (for example after new `deny_terms`) is withheld (`get` 403, `list` names it under `withheld`).

**Provenance and what it proves.** Each skill carries `id`, `name`, `version`, `digest` (`sha256:` of the text), `size`,
`proposed_by`, `proposed_at`, `approved_by`, `approved_at` and the notice. Approval proves that a client listed as a
reviewer approved exactly the text with this digest at that time and that the router validated it; not that it is
correct or safe, not that a person read it, and it grants no permission. Clients confirm tool calls as before.

**MCP.** `skill_list` and `skill_get` for readers, `skill_propose` for writers, listed by `tools/list` only where the
grants allow them. `skill_get` answers with a provenance line plus the notice, and the `SKILL.md` verbatim as a second
text item. Reviewers use `tools/memory_review.py` (`skills`, `skill-show`, `skill-approve`, `skill-reject`,
`skill-withdraw`), which prints the text exactly as readers will receive it.

**Operations.** `/admin/context` shows `skills` (proposed and approved per scope, counts only, asked only while a
skills scope is configured);
`skirnir_memory_events_total{operation="skill"}` counts `proposed`, `approved`, `rejected`, `withdrawn`, `revoked`,
`superseded`, `expired`, `deleted`, `listed`, `served`, `invalid` and `filtered`. Decisions are logged with reviewer,
proposer, scope and version id, without name or text. Withdrawals are not journaled outside the database: restoring an
older session store serves skills again that were withdrawn after the backup, so withdraw them again after a restore.
Withdraw a scope's skills before removing it or changing its data class or the namespace key: afterwards its rows are
unreachable through the API and keep approved texts until a database administrator deletes them.
A rollback to a router without migration 8 (PostgreSQL) or 3 (SQLite) refuses the newer schema, as every migration does.

Tests: `test/selftest_memory_skills.py` (validation, configuration, migration, REST, MCP and the review tool against
SQLite always and PostgreSQL in CI).

## Durable admission, recovery and deletion

`outbox_enabled` requires both Hindsight and the session store (PostgreSQL or, on a single host, SQLite; ADR-0114). With
it disabled, the old bounded in-memory queue remains available and is not durable.
With it enabled, `/v1/skirnir/memory/retain` commits the job before returning 202;
a missing database returns 503. A 202 is not upstream extraction success. Automatic
output capture is best effort: a successful inference response alone never promises
retention; inspect operation status and metrics when retention is required.

Operation UUIDs are stable. Same event/content replays return the existing job;
conflicting content returns 409. Shared operations include the authenticated owner
in their identity. Workers claim using `FOR UPDATE SKIP LOCKED` and expiring UUID
leases, then retry using the same Hindsight `operation_id`. PostgreSQL and upstream
idempotency together handle crash-after-send ambiguity; there is no distributed
transaction or exactly-once transport claim. Admission is capacity-bounded. HTTP
attempts are bounded, leases default to 120 seconds, exponential delay starts at
2 seconds and caps at 3600. After five claims by default the job becomes `dead`.
No retry occurs under changed rights/classification/bank binding: state `revoked`.
Keep authorization and secret configuration consistent across worker instances.

| Operation endpoint (`/v1/skirnir/memory`) | Result |
| --- | --- |
| `GET /operations/{uuid}` | Owner-only state, attempts, timestamps, action and upstream status after acknowledgment; no payload/scope. |
| `DELETE /operations/{uuid}` | Cancel a never-attempted job. Ambiguous or in-flight work returns 409. |
| `POST /operations/{uuid}/delete` with `{}` | Separate `delete` grant; durable selective source deletion. 202 while pending, 200 once deleted. |
| `POST /list` with `{project, type?, query?, limit?, offset?}` | Curators only (see below): one page (1-50, default 20) of the shared scope's memory units with `document_id` (the operation they came from), `source_memory_ids` and provenance. Units the content filter rejects are listed under `withheld` by id only. |

**Curators of a shared scope.** A client with both `read` and `delete` on a project
bound to a shared `scope` curates that scope: it may list it (`POST /list`) and see the
status of and delete any operation in that scope's bank, also other clients' (REST
only; never cancel or retry them, never a private bank). For every other client an
operation stays owner-only and a foreign one answers 404. Each curated deletion is
logged with curator, owner and scope and counted as `outcome="curated"`; the deletion
worker then runs under the curator's grant, so revoking it stops pending deletions.
"Changing" a fact means writing the corrected fact and deleting the old operation;
Hindsight's in-place curation is not exposed.

**Review before a write reaches a shared bank (ADR-0145, router 0.43.0).** Curation acts after a fact may already
have been recalled. A scope can instead hold writes until a reviewer has seen them:

```yaml
memory_scopes:
  shared-research: {data_class: personal, writers: [agent-a, agent-b], review: true, reviewers: [curator-a],
                    review_expire_days: 14, review_max_held: 100}
```

- `review` is off by default. With it, `reviewers` is required (configured clients, each with `read` on a project
  bound to the scope), and so is `hindsight.outbox_enabled`: a held write must survive a restart. Loading refuses
  anything else, and also review settings without `review: true`.
- A write by a writer that is not a reviewer (REST retain, gateway retain, automatic retention) is admitted as
  `awaiting_review` and is never delivered until a reviewer approves it. A reviewer's own writes are not held.
- `POST /v1/skirnir/memory/review` with `{project, limit?, offset?}` (the reviewer's project alias of the scope) lists
  one page (1-50, default 20) of held writes, oldest first: `operation_id`, `writer`, `created_at`, `expires_at` and
  the exact `content`, `context` and `provenance` the backend would extract from. Entries the content filter rejects are
  listed under `withheld` by id only. A client that is not a reviewer of the scope gets 403.
- `POST /v1/skirnir/memory/operations/{uuid}/approve` or `/reject` with `{}` decides one held write. Approval moves it
  to `pending`, so the worker delivers it; it first checks the writer's grant again, and a writer that lost its right
  gets `revoked` (`reason: policy_changed`) instead. Rejection gives `rejected` (`review_rejected`) and drops the text.
  Anyone who is not a reviewer of that bank gets 404, its own writer too. A write that is no longer held answers 409
  with its `state`. Each decision is logged with reviewer, writer and scope, without content.
- `tools/memory_review.py` (`list`, `show`, `approve`, `reject`) does the same for a person. It reads the router
  address and the reviewer's token from `SKIRNIR_REVIEW_URL` and `SKIRNIR_REVIEW_TOKEN` (optional `SKIRNIR_REVIEW_CA`)
  and refuses plain http to anything but loopback.
- The writer sees `awaiting_review` in its operation status (the gateway says `pending`) and may withdraw the write
  with `DELETE`. A replay of the same event returns the existing operation, so a rejected write stays rejected.
- A held write expires after `review_expire_days` (counted from the write): `rejected` with `review_expired`, text
  dropped, at the next maintenance pass. A changed `review_expire_days` applies to new writes.
- Held writes do not count against `outbox_capacity`. Each writer may hold at most `review_max_held` per scope;
  past that only this writer's further writes into the scope get 429.
- `/admin/context` shows `review_held` (count per scope, no content); the gauge `skirnir_memory_outbox_jobs` has
  the states `awaiting_review` and `rejected`; `skirnir_memory_events_total{operation="review"}` counts `approved`,
  `rejected`, `revoked` and `expired`.
- Review is not retroactive: facts already in the bank stay until a curator deletes them. Turning `review` off
  releases nothing: held writes then have no reviewer, and they expire unless their writers withdraw them first.
  Review holds writes through the router only; direct access to the backend bypasses it like every grant (TM-11).

States are `pending`, `processing`, `accepted`, `completed`, `dead`, `revoked`,
`cancelled`, `delete_pending`, `deleted`, and with review `awaiting_review` and `rejected`. `accepted` means upstream acknowledged
retention and the job is being verified; `completed` means Hindsight reported the
extraction as completed.

**Verified delivery.** Hindsight retries a failed LLM call only briefly (by default
three retries, at most 60 s apart) and then marks the operation `failed`; a local
model busy for hours (a game on the GPU node) therefore loses the extraction. The
outbox checks every accepted job: first after `verify_delay_s`, doubling up to
`verify_max_delay_s`. `completed` ends the job. `failed`/`cancelled` requeues it after
`upstream_backoff_s` (doubling, at most 6 h) under a **new upstream operation id**
with the **same document id**, because Hindsight answers a known operation id with its
old state; at most `upstream_attempts` resubmissions per round, then `dead` with
`upstream_failed`. An operation Hindsight no longer knows becomes `dead`
(`remote_unknown`); one unconfirmed for `verify_timeout_s` becomes `dead`
(`remote_pending` for a readable pending state, otherwise the last lookup error). Unreadable status alone never triggers an automatic resubmission. Each resubmission starts a new send round. A retry round keeps
the resubmission counter, so no failed upstream id is reused. The payload of an
accepted job is kept until it is completed. The gateway status reports an accepted
job whose upstream extraction failed as still `processing`, since it will be resubmitted.

The deletion worker first requires upstream status `completed` (or `failed`, after
which no write can follow), then deletes only its immutable UUID document. Not after `cancelled`: Hindsight cancels
running work cooperatively, so its worker may still write after the status changed (ADR-0152); such a deletion keeps
waiting and, if the status never changes, becomes a dead letter counted in `skirnir_memory_deletions_stuck`.
Unknown/pending upstream operations are retried and can become dead letters; they
are not labelled erased. HTTP 404 on the document
DELETE is repeatably absent only after that completion check. Source deletion does
not delete the shared bank or unrelated sources; Hindsight controls reconsolidation
of observations with other sources. There is no guarantee about backups, external
copies, upstream retention or semantically equivalent independently sourced facts.

Session deletion (`DELETE /v1/skirnir/sessions/{id}`) removes that owner's session,
events, compactions, handoff import ledger and scope references, **not memories**.
Session/outbox TTLs default to zero (disabled). `retention_days` applies to sessions
by last update; `archived_retention_days` additionally targets archived sessions.
Maintenance skips live managed turns, processes at most 100 rows per sweep, and
cascades only session-owned data. `outbox_retention_days` scrubs terminal job
payloads; owner/project, opaque IDs, fingerprints, scope bindings and timestamps
remain as an idempotency ledger to prevent replay from resurrecting deleted data.
TTL does not delete the upstream memory. Establish separate backup retention and
upstream lifecycle policies. Do not delete tombstones while replay remains possible.

## Discovery and handoff v1

`GET /v1/skirnir/sessions` lists only the authenticated owner's granted projects.
Filters: `project`, `status=active|archived`, `updated_since` (timezone required),
`q` (project substring only), `limit` (1..100, default 50), `before` (opaque returned
cursor). Results contain minimal identifiers/classification/timestamps, no message
content or metadata. Use `next_before` for the next page. Sorting is descending
`(updated_at,id)`; concurrently updated sessions can move between pages.

Enable handoffs separately with a random signing key of at least 32 bytes.
`GET /v1/skirnir/sessions/{id}/handoff` returns a signed, bounded package:

| Field | Content |
| --- | --- |
| `schema_version`, `kind` | `1`, `skirnir-agent-handoff` |
| `source` | Principal/session/project/classification/mode/last update |
| `context` | Active messages, extractive summary, compaction version, original cursor, latest checkpoint |
| `work` | Open steps, repository/branch/commit/artifact references, observed memory scopes, unresolved tool descriptors |
| `observed` | Last persisted turn status |
| `issued_at`, `expires_at`, `signature` | 24-hour expiry, HMAC-SHA256 authentication |
| `resumable_execution` | Always `false`; no process/tool resurrection |

Session metadata `handoff` accepts repository/branch/commit/artifact references.
Only clean HTTP(S) references or relative/repo references are allowed; no embedded
credentials, query strings, traversal or absolute file paths. No referenced file
is read. Sensitive-content detection can refuse an export; it is a heuristic,
not a universal secret detector. Only export content suitable for its recipient.

`POST /v1/skirnir/sessions/import` accepts
`{"package": <exported object>, "project": "example-project", "event_id": "handoff-1", "mode": "client-managed"}`.
The server validates signature/expiry/source existence/current permissions and
creates a **new owner session** atomically. Cross-client imports additionally need
`session_handoff_from: [source-client]` on the receiving client. Both source and
destination projects must still be granted. Classification cannot be lowered;
mode may be `skirnir-managed` only when enabled. Stable event IDs make import
idempotent, conflicting replay returns 409. Key rotation, source deletion or grant
revocation can invalidate a package. Packages are not encrypted: transfer them over
a trusted authenticated channel and treat them as sensitive session exports.

Source messages, including original system instructions and tool descriptors,
become explicitly untrusted user-role context. They do not execute tools, adopt
system authority, copy memory grants or restore a running agent. Memory scopes
are references only. The latest checkpoint is preserved and available explicitly
through `GET /v1/skirnir/sessions/{id}/checkpoints/latest`.

## Context and knowledge quality

The existing extractive projection and immutable raw events remain the foundation.
`optimize_recall` caps recall to `recall_budget_percent` of the prompt budget and
removes lower-priority recall entries when protected history needs space. Entire
untrusted wrappers are bounded; no wrapper is cut in half. The estimate reuses
`context_check` and accounts conservatively for serialized bytes/tool overhead,
output allowance and safety reserve. It is not an exact model tokenizer.

`reduce_tool_results` selectively reduces **old completed** tool results pinned by
the existing engine, retaining role, ID and pairing plus a source-event marker.
Current tail, systems/developers, checkpoints and unresolved inputs remain exact.
Only projections change; raw events stay immutable. Protected content too large
returns 413, rather than silently truncating or calling an additional model/cloud.
Compaction versions record reduced source sequences and budget/model provenance.

`auto_checkpoints` commits only observed conversation progress atomically with a
completed managed turn; identical checkpoint payloads do not create a new version.
It preserves explicit goals, open work and artifacts, marks pending tools and
external work unverified, and does not copy whole assistant responses, workspaces
or credentials. It cannot infer arbitrary external task completion. Explicit
agent checkpoints remain the way to record real semantic goals and progress.

Memory provenance includes kind (`user_assertion`, `confirmed_information`,
`assistant_derivation`), origin client, observed time, confirmation, version,
source references and optional `supersedes`. Explicit Skirnir retain still requires
`confirmed: true`; automatic/provider retention is always unconfirmed derivation.
Provider metadata cannot promote assistant claims. Version/supersedes are evidence,
not automatic destructive conflict resolution: keep contradictory sources visible
and verify originals. Recall remains untrusted user-role context. Optional
`recall_min_score` uses Hindsight reranker scores; when set above zero, unscored or
below-floor results are excluded. No second knowledge graph is introduced.

## Operations, validation and rollback

Migration **3** appends discovery timestamps/indexes/triggers, handoff import keys,
session scope references and the durable outbox; published migrations 1/2 remain
unchanged. Migration **7** (SQLite: **2**, router 0.43.0) adds the outbox states `awaiting_review` and `rejected`
(ADR-0145); an older router refuses that schema, so roll back only with the backup taken before the upgrade. Startup applies it transactionally through the existing migrator.
Take an operator-managed database backup before upgrades. Do not run this test
suite against a real session database.

Control-plane `/admin/context` and the Overview tiles show aggregate backend and
outbox state under existing admin authentication, plus the clients whose recalls
are skipped for tools (`recall_skipped_for_tools`, ADR-0090). Hindsight health is `unknown`
until an actual bounded request occurs. Metrics include
`skirnir_memory_http_seconds`, `skirnir_memory_http_total`,
`skirnir_memory_events_total`, `skirnir_memory_recall_skipped_for_tools_clients`,
`skirnir_context_tokens`,
`skirnir_compaction_saved_tokens`, `skirnir_context_backend_available`,
`skirnir_memory_outbox_jobs`, `skirnir_handoff_total` and cleanup counters.
Labels use fixed operations/outcomes/parts/states, never owner/session/bank IDs or
content. Existing compaction metrics remain available. These scoped requests also
suppress shadow inference and upstream error-body logging.

Troubleshooting: 403 means missing/live-revoked grant; 409 means conflicting event,
lease or ambiguous cancellation; 413 means a bounded context/content limit; 503
means unavailable service/capacity. Inspect aggregate status and the authenticated
owner's operation status, not payload logs. A `dead` job needs operator investigation;
there is intentionally no blind retry endpoint that bypasses rights or idempotency.
Keep dead-letter rows for diagnosis. Restart resumes eligible pending/expired jobs.

Run `python -m ruff check .`, the pure example config check, all `test/selftest_*.py`,
`test/benchmark_context.py` and the existing E2E suite. Install
`test/requirements-hindsight.txt` for the actual SDK contract test. PostgreSQL CI
runs all three integration scripts against a disposable PostgreSQL 16 service.
`benchmark_context.py` uses only synthetic data: budgets 4096/8192/16384, 20 repeated
projections, retained guard markers/tool pairs, deterministic projection hashes and
a switch to a smaller model window. Its fixture drops the conservative estimate
from 83595 to 2495 (97.02%); this measures projection size, not semantic recall
accuracy or real model quality. Timing is informational and host-dependent. Separate
relevance tests reject low-score/unscored facts and check provenance. No real
Hindsight service/model or full Hermes agent is exercised by the synthetic suite.

For rollback, stop new traffic/workers, disable the new options and restore the
previous client memory configuration (older versions reject new config keys).
Do not casually switch durable retention to the volatile queue while jobs remain:
first drain or deliberately suspend them and keep the database. Disable features on the upgraded build to retain the additive schema safely. An
older binary whose migrator knows only versions 1/2 refuses schema version 3: a
code downgrade requires a reviewed compatibility build that recognizes migration 3,
or a separately planned restore of the pre-upgrade database. Never decrement the
version table, edit migrations 1/2 or drop the schema as a shortcut. New signed
handoffs/automatic strategies need the new code. Restore from backup only under an
explicit data recovery plan, including tombstones and upstream idempotency; database
restoration does not roll back Hindsight side effects.
