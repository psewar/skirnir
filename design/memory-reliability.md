# Memory reliability and quality

> Decisions (why): [ADR-0030](../docs/adr/0030-shared-memory-scopes-and-agent-interoperability.md)

[Deutsch](memory-reliability.de.md). Extends the [shared-memory guide](shared-memory-interoperability.md).

## Optional limits and recovery

New defaults preserve previous behavior:

```yaml
router:
  hindsight:
    outbox_workers: 1
    outbox_client_capacity: 0
  context_manager:
    tool_result_strategy: prefix
```

Set `outbox_client_capacity` to a positive number smaller than `outbox_capacity`
to bound each authenticated owner's active jobs across all projects. This limits
one owner's occupancy; it is not a strict round-robin scheduler or a reservation
for every possible client. Global admission still applies. Admission and retries
share a PostgreSQL transaction/advisory lock (on SQLite the one `BEGIN IMMEDIATE` writer, ADR-0122), so concurrent
submissions cannot exceed the limits. Duplicate submissions do not consume another slot.

`outbox_workers` accepts 1..16. HTTP concurrency remains bounded by `max_inflight`;
each worker has a database lease and the existing upstream operation UUID. Shutdown
cancels and joins worker tasks; interrupted leases recover after expiry. Configure
the same settings/rights on all router instances. More workers do not promise
exactly-once transport; upstream operation-id idempotency remains necessary.

Owner-authenticated `POST /v1/skirnir/memory/operations/{uuid}/retry` accepts only:

```json
{"retry_id": "synthetic-recovery-1"}
```

It requeues a **dead** job under the same UUID/content, after live bank binding,
policy and capacity checks. Retention retries require current write permission,
enabled retention and content still allowed by the sensitive-data filter. Deletion
retries require the separate delete grant and still wait for upstream completion.
Cancelled, revoked and deleted jobs cannot be resurrected. Payloads already purged
by retention cannot be retained again through this endpoint. At most three explicit
recovery rounds are allowed; each round uses the configured attempt limit/backoff.

Use a stable retry ID for the same recovery action. All three IDs remain in a
bounded replay ledger; even an older retry request replayed after a newer round
returns the current state without opening another round. Response 202 reports
local durable state only. Total attempts are never reset: retry/deletion does not
make previously sent work eligible for an "unsent" cancellation. Distinct user
intent needs a new event, rather than deleting idempotency records.

Status adds `last_error` (a fixed safe category), `retry_rounds` and `upstream_attempts`
(resubmissions after a failed upstream extraction, see verified delivery in the
shared-memory guide). Categories are `unavailable`, `timeout`, `transport`, `upstream_auth`,
`upstream_rejected`, `protocol`, `remote_pending`, `policy_changed`, `lease_expired`,
`upstream_failed`, `remote_unknown`. No upstream body,
exception text, endpoint or credential is persisted as a diagnostic. HTTP errors
remain bounded/retried; these categories do not promise the upstream did no work.

## Deletion lifecycle

Decision: [ADR-0076](../docs/adr/0076-deletion-lifecycle-across-stores-and-restores.md). Where content lives and how it goes:

| Store | Content | Retention | Deletion | After a restore |
|---|---|---|---|---|
| Sessions (session store: PostgreSQL or SQLite, ADR-0114) | messages, checkpoints, compactions, handoff imports | `session_store.retention_days`, `archived_retention_days` (0 = kept) | owner `DELETE /v1/skirnir/sessions/{id}` (cascade) | journaled; the router deletes it again at start |
| Memory outbox (session store) | retain payload until the job ends; a write held for review (ADR-0145) until it is approved, rejected, withdrawn or expires after `review_expire_days`, rejection and expiry drop it at once | `hindsight.outbox_retention_days` drops payloads of finished jobs; the row stays as tombstone | `POST .../memory/operations/{id}/delete` (grant `delete`); with `session_store.delete_memory_with_session` also every operation retained from the deleted session's answers | journaled; marked again at start before anything is sent |
| Shared skills (session store, `memory_skills`, ADR-0198) | description and `SKILL.md` text while a version is proposed or approved | a version closed without approval is deleted `review_expire_days` after it closed; superseded and withdrawn published versions keep name, digest, proposer and approver without text | a reviewer's withdraw (`POST .../memory/skills/{id}/withdraw`) drops the text at once | not journaled: a restored older store serves skills again that were withdrawn after the backup; withdraw them again |
| Hindsight | documents and derived facts (`document_id` = operation id) | Hindsight's own | from the outbox (`delete_document`) once the extraction ended | `POST /admin/memory/reconcile-deletions` deletes every deleted operation's document again |
| `deletions.jsonl` next to `config.yaml` | ids of completed deletions (no content) | kept | - | must not be restored older than the database |
| `decisions.jsonl` (decision capture, opt-in) | anonymised prompt excerpts | at most 64 MiB plus one rotated file | turn the capture off and remove the files | - |
| Journal `events.jsonl`, metrics | no content | ring / size-bound | - | - |
| Audit log (`client_auth.audit_log`) | no content | with `client_auth.audit_log_max_mib` rotated by size, `audit_log_keep` generations ([ADR-0132](../docs/adr/0132-the-router-rotates-its-audit-log-by-size.md)); without it unbounded unless an external tool bounds it | - | - |

An inference whose answer may be retained names its operation in `X-Skirnir-Memory-Operation`, so its owner can delete
it later. `skirnir_memory_deletions_stuck` counts deletions whose job ended dead or revoked (grant lost, bank changed):
that knowledge may still be in Hindsight. The posture report names sessions without retention, memory kept on session
deletion and outbox payloads without retention (info), and an audit log the router does not rotate (`audit_log_unrotated`,
info, [ADR-0205](../docs/adr/0205-the-posture-report-names-an-audit-log-the-router-does-not-rotate.md)): the router
cannot see an external logrotate, so the finding stays on every start until `audit_log_max_mib` is set.

When `deletions.jsonl` cannot be written, a completed deletion's line waits in memory (at most 10000) and is written with
the next deletion or a retry from the router's periodic loop every 60 s; until then the problem
`deletion_journal_not_writable` names how many wait, and lines beyond the bound are counted as
`deletion_journal_incomplete` until restart
([ADR-0200](../docs/adr/0200-storage-failures-are-reported-as-problems.md)). An unreadable journal at start still stops
the router before anything is sent.

The outbox, the operation status and the reconciliation reach the memory system only through the memory backend
interface ([ADR-0115](../docs/adr/0115-long-term-memory-goes-through-a-memory-backend-interface.md),
[backend interface](hindsight-memory.md#backend-interface)): `retain` under the job's operation id, `operation` for the
verification (`OpState`) and `delete_document` by the operation id. A backend offered with the outbox must support all
three, deletion by document id included. The job ledger behind them is the session store's `OutboxStore` on either
engine (PostgreSQL or SQLite, ADR-0114), so any memory backend works with either store.

## Ledger growth and monitoring

Migration **4** adds retry/diagnostic fields, partial indexes and an aggregate
`outbox_totals` table. Migrations 1..3 remain byte-for-byte unchanged. Existing job
counts are backfilled once; transactional triggers update totals on state changes
and deletes, including rollback. A short advisory lock serializes counter changes
in consistent order. Direct SQL maintenance must not disable these triggers or
truncate the job table independently of its aggregates.

Admin status and metrics read at most eight aggregate rows rather than grouping
the complete tombstone history. The oldest active operation uses a partial index,
as do owner quota checks and terminal payload cleanup. Background status refreshes
every ten seconds; `/admin/context` returns the cached result and `checked_at`.
Repeated browser refreshes no longer trigger additional database probes.
`skirnir_memory_outbox_oldest_seconds` reports the age since creation of the oldest
active job; it is not extraction latency or time since the latest retry.

Terminal payload TTL now also compacts the stored scope to its immutable bank
binding. Owner/project, operation UUID, fingerprint, retry IDs and timestamps stay
available for authorization, status, selective deletion and replay prevention.
The ledger still grows: automatic ID expiration would let old requests resurrect
knowledge. Plan storage/backup retention accordingly. Compacted dead payloads
cannot be retried, but an authorized failed source deletion can still be retried.

Feature rollback: restore previous config values on this build. Older binaries
reject schema version 4; a code downgrade needs a reviewed compatibility build or
a planned database restore. Do not edit released migrations or decrement the
version table. Database restore does not undo upstream Hindsight effects.

## Provenance and context quality

Recall provenance now validates source references individually and emits complete
JSON arrays of at most 16 references, each at most 256 characters. It never cuts
JSON mid-reference. Malformed lists and unsupported object metadata are omitted;
whole candidates must still fit the existing recall wrapper budget. Extra metadata
therefore does not silently exceed prompt limits. Retrieved evidence remains
untrusted even when a source says it is confirmed.

With `reduce_tool_results: true`, optionally set `tool_result_strategy: head_tail`.
Older completed tool results preserve the beginning and end of their byte allowance,
with explicit omission/source markers. The default `prefix` is unchanged. Protected
instructions, unresolved inputs, current tail and checkpoints remain exact; raw
originals remain immutable. Repeated compaction with the same reduction settings
preserves the existing reduced result rather than repeatedly discarding its tail.
A change of strategy cannot reconstruct text already omitted in an older projection;
consult original events for that. This remains lossy context, not semantic certainty.

Synthetic quality tests check explicit decisions, final error messages, open work,
tool pairs and raw-event immutability across repeated compaction/model-window changes.
The existing benchmark still measures size/determinism, not model comprehension.

Hermes provider compatibility additionally accepts its default
`observation_scopes: shared` and preserves that option in the durable payload and
upstream item. Other extraction/scope controls remain rejected. Existing operations
without that option keep their previous fingerprints; changing an existing event's
extraction option is a conflict, not an implicit overwrite.

## Real-service smoke tests

Regular CI uses synthetic HTTP servers, PostgreSQL 16 and SQLite (the outbox tests run on both engines). The live smoke file
`test/integration_live_memory.py` is explicitly skipped unless
`SKIRNIR_RUN_LIVE_MEMORY_TEST=1`. No successful real-service validation is claimed
for those skips. An explicit opt-in with missing configuration fails.

The separate **Opt-in real Hindsight memory smoke** workflow is manual only. Supply
an official Hindsight image tag/digest, extraction provider/model and the repository
secret `SKIRNIR_LIVE_TEST_LLM_KEY`. Prefer an immutable digest for reproducibility.
The image is `images.hindsight.ai/hindsight` (Hindsight's documented name) or
`ghcr.io/vectorize-io/hindsight` (where it is published); the workflow resolves a tag
to its digest, verifies the cosign signature of Hindsight's release workflow for that
digest, and starts exactly that digest, because the container receives the key
([ADR-0197](../docs/adr/0197-the-live-memory-smoke-runs-only-a-signed-hindsight-image.md)).
It starts disposable PostgreSQL plus a loopback-only Hindsight container and tests
real SDK admission, extraction completion, cross-client recall, unauthorized denial
and selective source deletion/document absence. The image may download embedding
models; synthetic extraction can incur model-provider charges. No services, model
calls or secrets are needed by ordinary PR CI. Container/model logs are not uploaded;
the isolated container/volumes are destroyed afterward.

For an operator-run isolated environment, install router session and test Hindsight
requirements, supply `SKIRNIR_TEST_SESSION_DSN`, `SKIRNIR_TEST_HINDSIGHT_URL` and optional
`SKIRNIR_TEST_HINDSIGHT_TOKEN` externally, then enable the flag and run the file.
Only loopback Hindsight URLs are accepted. Use a disposable database, never actual
session data. Each run uses a random bank namespace and synthetic knowledge.

To exercise the **actual official Hermes provider**, run the same script in the
installed Hermes environment and set `SKIRNIR_TEST_HERMES_PLUGIN` to its installed
Hindsight plugin directory. The test imports that provider with its real Hermes
runtime/SDK and exercises explicit retain/recall tools over the ephemeral Skirnir
gateway; only configuration is replaced, not HTTP or SDK behavior. Use a trusted,
pinned provider version. Without the plugin directory this test reports a separate
skip. The manual container CI runs the SDK scenario and reports that Hermes skip;
it does not install an entire agent environment or run a full model-driven agent.

Both live scenarios wait for actual extraction before cleanup. Cleanup targets only
run-owned UUID documents, not the shared bank. A cleanup failure fails the test;
check the disposable service before reusing it. Real model extraction is stochastic,
so a missing marker fails the test instead of being silently converted to success.
Without isolated backend/model credentials, real extraction and Hermes-provider
smoke tests remain **not performed**; mock tests cannot replace that evidence.
