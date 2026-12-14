---
status: proposed
date: 2026-12-14
decision-makers: maintainer
---

# Recall passes on Hindsight's fact dates and proof count

> Threat: TM-10. Refines the recall wrapper of [ADR-0028](0028-optional-hindsight-long-term-memory.md) and the typed
> facts of [ADR-0115](0115-long-term-memory-goes-through-a-memory-backend-interface.md). Router 0.73.0.

## Context and Problem Statement

Hindsight answers a recall with one `RecallResult` per fact: `id`, `text`, `type`, `entities`, `context`,
`occurred_start`, `occurred_end`, `mentioned_at`, `document_id`, `metadata` (text to text), `chunk_id`, `tags`,
`source_fact_ids`, `proof_count`, `scores` and `attachments`. `mentioned_at` is when the fact was stated (the retain's
`timestamp`, else the time of extraction), `occurred_start` and `occurred_end` date the event the fact describes, and
`proof_count` says for an observation how many facts back it (since Hindsight 1.3.1).

The router read `created_at` and `updated_at` from each result and rendered them into the recall wrapper. A recall
result has neither: the generated client model (`hindsight_client_api/models/recall_result.py`) lacks them at every
release checked (0.4.0, 0.8.0, 0.10.0 to 0.10.3, 1.0.0 to 1.3.2) and on the main branch, and so does the server's HTTP
model (`hindsight_api/api/http.py`, 0.10.1, 1.0.0, 1.3.0, main), which builds each result from named fields only.
Only the router's synthetic test fixtures sent the two names. So with a real Hindsight no recalled fact ever reached a
client or a model with a date, and an observation came without its support. A model could not tell a fact stated a
year ago from one stated today; Hindsight's own Hermes plugin shows `mentioned_at` and `occurred_*` next to every
recalled memory for that reason, and through Skirnir's gateway it received none.

Which fields of a recalled fact should the router pass on, and under which names?

## Decision Drivers

* A model weighs stale memory by its dates and an observation by how many facts back it.
* Pass on what the backend actually sends; test fixtures follow the real answer shape.
* The Hindsight-compatible gateway keeps Hindsight's field names, so its clients read them unchanged.
* Everything recalled stays untrusted data; no new channel for free text into a prompt.
* The recall cap (`recall_max_bytes`) covers every byte of the wrapper; each field passed on costs facts.

## Considered Options

1. **Keep reading `created_at` and `updated_at`.** Rejected: no supported Hindsight sends them, so this passes nothing.
2. **Map Hindsight's dates onto the old names** (`mentioned_at` as `created_at`). Rejected: the names suggest when
   something was stored, not when it was said or happened, and the gateway would answer with names Hindsight's clients
   do not know.
3. **Chosen: pass on `mentioned_at`, `occurred_start`, `occurred_end` and `proof_count` under Hindsight's names**, and
   stop reading `created_at` and `updated_at` in recall.
4. **Pass on every field of the result.** Rejected: in a recall `document_id` is the router's own operation id (its
   owner knows it, a curator gets it from the listing), the reranker score only decides `recall_min_score`, and
   `chunk_id`, `context` (the retain notice), `tags`, `entities` and `attachments` are backend internals. They would
   take bytes of the cap and tell a model nothing about how far to trust a fact.

## Decision Outcome

Chosen option 3.

* The adapter (`hindsight.recalled_fact`) reads the three dates where they are text and `proof_count` where it is an
  integer, not a bool, into `Fact.mentioned_at`, `occurred_start`, `occurred_end` and `proof_count`.
* The router's policy for any backend (`MemoryService.recall`): a date is passed on only in ISO 8601 form (date, optional
  time with fraction, optional `Z` or offset; at most 35 characters), otherwise it is left out and the fact stays. A
  date passed on also goes through the content filter, and a rejected one drops the fact, as rejected provenance does.
  `proof_count` is passed on from 0 to 1,000,000, otherwise left out.
* Every recall item (REST `items`, the data message in the model's context, the MCP tool `memory_recall`, managed
  sessions) carries the fields after `provenance`; the gateway's `results` carry them after `metadata`. They count
  toward `recall_max_bytes` like everything else in the wrapper.
* The notice in front of the facts says that facts, their dates and counts may be wrong; the MCP tool description says
  the same. Documentation states that `proof_count` is the memory's own count, not proof.
* The curator listing is unchanged: its `date` and `updated_at` are fields of Hindsight's `MemoryUnitListItem` (checked
  at 0.10.1, 1.3.0 and main).

### Consequences

* Good, because a model sees when a fact was stated and when its event happened, and can prefer fresh knowledge.
* Good, because the Hermes plugin shows the dates it was built to show, through the gateway as from Hindsight itself.
* Good, because an observation backed by several facts can be told from one backed by a single fact.
* Good, because the fixtures now have the shape of a real answer, and the live smoke checks `mentioned_at` against a
  real Hindsight, so the same mistake cannot pass the tests again.
* Neutral, because the recall wrapper changes as a correction: `created_at` and `updated_at` disappear from it, but they
  were never filled with a real Hindsight, so no client received them. Not breaking in practice.
* Bad, because each fact takes up to about 150 bytes more, so the default 4096-byte cap holds fewer facts; an operator
  who wants the former count raises `recall_max_bytes`.
* Bad, because a model may read `proof_count` as evidence. It counts facts in the same memory, possibly written by the
  same writer; the notice and the documentation say so, but cannot make a model weigh it correctly.
* Bad, because a backend that writes dates in another form loses them silently (left out, not counted).

### Confirmation

`test/selftest_memory.py` serves results with every field of Hindsight's `RecallResult` and checks that REST recall and
the model's context carry exactly the four fields and none of the others (it fails with the former code, which found no
date). `test/selftest_memory_mcp.py` checks the MCP tool's answer, and the byte-for-byte expectations in
`test/selftest_memory_backend.py` cover the gateway and REST answers, the adapter's type checks (a bool `proof_count`,
dates that are not text) and the policy (a date that is not ISO 8601, a date the content filter rejects, a negative or
oversized count). `test/integration_live_memory.py` asserts that a fact recalled from a real Hindsight carries
`mentioned_at`.
