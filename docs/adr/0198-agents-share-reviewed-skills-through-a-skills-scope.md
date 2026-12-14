---
status: proposed
date: 2026-12-14
decision-makers: maintainer
---

# Agents share reviewed skills through a skills scope

> Threat: TM-10 (shared-memory poisoning, indirect prompt injection; validation gap V9). Builds on the shared scopes of
> [ADR-0030](0030-shared-memory-scopes-and-agent-interoperability.md), their writers
> ([ADR-0060](0060-shared-memory-scopes-name-their-writers.md)), the review queue of
> [ADR-0145](0145-writes-into-a-shared-memory-scope-can-wait-for-a-reviewer.md), the SQLite store of
> [ADR-0114](0114-the-session-store-is-chosen-by-its-connection-url.md) and the MCP endpoint of
> [ADR-0188](0188-agents-reach-the-memory-through-an-mcp-endpoint-on-the-api-port.md). What a proposal must look like
> is [ADR-0199](0199-a-proposed-skill-is-refused-never-repaired.md). Router 0.70.0.

## Context and Problem Statement

Agents learn procedures: how to run a project's checks, how to restart a service safely, how a home automation is
built. The de-facto format for such procedural memory is the Agent Skills format (agentskills.io): a `SKILL.md` file
with YAML front matter (`name`, `description`) and Markdown instructions. Agents list skills by name and description and
load the full text only when a task needs it ("progressive disclosure").

Sharing skills between agents (a home assistant agent, coding agents) would let one agent's lesson help the others. But
a skill is not a fact: it is an **instruction** that other agents will follow, often with tools at hand. A poisoned
skill is persistent indirect prompt injection with the reach of every reader. The facts path of the memory does not fit
either:

* Hindsight extracts facts from retained text and consolidates observations across sources (ADR-0145). A skill would
  not come back verbatim; recall finds statements by similarity, not a document by name.
* After extraction nobody can show which text an agent will read, so a reviewer could not approve "exactly this".

The questions are where skills live, how they get there, who may publish them, how readers get them, and what a reader
can rely on.

## Decision Drivers

* Nothing a writer proposes reaches any other client before a reviewer approved exactly that text. No bypass, also not
  for a reviewer's own proposal.
* What the reviewer approves is byte for byte what readers receive; each served skill names its proposer, its approver
  and when.
* The same client identity, grants, data classes and scope lists as the memory; no second permission model.
* Readers load skills on demand: a small listing (name, description) and a fetch of one full text.
* Skills never reach a model through the router itself: not the memory backend, not inference, not a cloud provider.
* Off by default. Existing configurations and scopes behave exactly as before.
* Refusals are values with fixed reasons (AGENTS.md, explicit control flow); a model verdict is never a permission.

## Considered Options

1. **Skills as text in the Hindsight bank of a shared scope.** Rejected: extraction and consolidation rewrite the text,
   recall works by similarity, and a reviewer approves a source that readers never see.
2. **Skills as a second kind of entry in an existing reviewed fact scope** (`skills: true` on a scope with facts).
   Rejected: whoever may write facts could also publish instructions; a reviewer's own fact writes skip review
   (ADR-0145), which must not hold for instructions; `allow_cloud` means "facts may reach cloud inference" there and has
   no meaning for skills.
3. **Chosen: a scope kind of its own, `kind: skills` in `memory_scopes`**, stored in the session store. It reuses the
   scope's `writers`, `reviewers`, `data_class` and the clients' project grants, but has no memory bank, and fact paths
   refuse it.
4. **A separate top-level section (`skill_scopes`) with its own grants.** Rejected: a second grant model next to the
   memory's that must stay in step (writers, reviewers, data classes, owner and strategy rules).
5. **Skills as files in a repository, served read-only.** Works without router code and has strong review (pull
   requests), but agents cannot propose through their tools; the learning loop stays manual. Remains possible as an
   interim pattern, outside the router.
6. **Automatic screening of proposals by a classifier or model as the gate.** Rejected as in ADR-0145: heuristics have
   false negatives, an attacker adapts, and a model verdict is not a permission. It may later help a reviewer.
7. **The router injects skill descriptions into inference requests.** Rejected: shared instructions would reach every
   request, also those with tools and those bound for a cloud provider; on-demand loading leaves the choice with the
   client and keeps contexts small.
8. **Signing approved skills** (for example Ed25519 by the router). Not now: readers receive skills from the router
   over its authenticated API, so a router signature would prove what that answer already proves (origin), not truth
   or safety, and would add key management. Revisit when skills are exported or mirrored outside the router.
9. **MCP resources or prompts instead of tools.** Rejected for now: semantically close, but many agent clients do not
   let the model read resources on demand; tools work in every client the endpoint serves.

## Decision Outcome

Chosen option 3, because it keeps one permission model and one place (the scope) that says who proposes and who
approves, while a skill never mixes with facts.

### Configuration

```yaml
router:
  memory_scopes:
    team-skills:
      kind: skills                 # default facts; skills: reviewed SKILL.md documents, no memory bank
      data_class: personal
      writers: [agent-a, agent-b]  # may propose
      review: true                 # required for kind skills
      reviewers: [curator-a]       # required; approve, reject, withdraw
      review_expire_days: 14       # an undecided proposal expires (default 14, 1 to 365)
      review_max_held: 100         # open proposals per writer (default 100, 1 to 10000)
      skill_max_bytes: 16384       # largest SKILL.md (default 16384, 1024 to 65536)
      skills_max: 100              # approved skills in the scope (default 100, 1 to 1000)
```

* `kind` is `facts` (default, everything as before) or `skills`. `skill_max_bytes` and `skills_max` exist only for
  `kind: skills`.
* A skills scope needs `review: true` with reviewers. `allow_cloud: true` is refused: the router never sends a skill to
  any model, so the setting would look like a permission that does nothing.
* Loading needs `hindsight.enabled` (the memory service, its client identity and namespace key) and
  `session_store.enabled` (skills live there); the durable outbox is not needed.
* Clients reach the scope through project grants with `scope: team-skills`, as for facts: `read` lists and fetches,
  `write` proposes (and needs an entry in `writers`, ADR-0060). On such a grant loading refuses `delete`,
  `recall_with` (in either direction), `recall_into_tools`, `allow_cloud: true` and its use as `default_project`.
* Every reviewer needs `read` on a project bound to the scope (as in ADR-0145).

### Storage, versions and states

Skills are rows of a new table `memory_skills` in the session store (PostgreSQL migration 8, SQLite migration 3). A
row is one version of one skill:

* identity: the scope key (HMAC of `skills-v1`, scope name and data class under the namespace key, so a skill never
  shares an identity with a bank and a changed classification or key makes old skills unreachable), the name, the
  version (1, 2, ... per name);
* content while it matters: description and the whole `SKILL.md`; always: its SHA-256 digest and size;
* provenance: proposer and its project, proposal time, approver and approval time, who closed it and when.

States: `proposed` → `approved` | `rejected` | `expired` | `withdrawn` | `revoked`; `approved` → `superseded` |
`withdrawn`.

* A proposal of a name that has an approved version is the next version: an update. Readers keep getting the approved
  version until a reviewer approves the new one; that approval marks the old one `superseded`.
* One open proposal per name and scope. A second one for the same name is refused (409, `proposal_open`) until the
  first is decided or withdrawn; the same text from the same proposer is the same proposal (idempotent). The approved
  text proposed again creates nothing.
* `withdrawn`: a reviewer withdraws a proposal or an approved skill; the proposer withdraws its own open proposal. A
  withdrawn skill is no longer listed or served; nothing older takes its place silently.
* `revoked`: at approval the proposer's write grant is checked again; a proposer that lost it meanwhile (for example
  removed from `writers`) gets `revoked`, nothing is published.
* A proposal past its review deadline is not approved, also before maintenance marked it `expired` (409, `not_open`).
  Every decision checks the version's state again under the store's lock, including the narrower right of a proposer
  (only its open proposal), so a decision racing another one never acts on a state it was not allowed to act on.
* Description and text are dropped when a version leaves `proposed` or `approved`; name, digest, size and provenance
  stay. A version that was never approved (rejected, expired, withdrawn as proposal, revoked) is deleted
  `review_expire_days` after it closed, so its proposer can still read the outcome. Approved, superseded and withdrawn
  published versions stay as the record of what was served.
* Bounds: `review_max_held` open proposals per writer and scope (429, `review_backlog_full`), `skills_max` approved
  names per scope (409, `skills_full`), `skill_max_bytes` per text (413).

### Who proposes, who approves

* **Propose:** a client listed in `writers` with a `write` grant on a project bound to the scope. Every proposal starts
  as `proposed`, also one by a reviewer: review is mandatory and has no bypass.
* **Approve:** a reviewer of the scope, never the proposer of that version (four eyes). One client cannot publish an
  instruction alone, also not with a reviewer credential. A scope whose only reviewer wants to publish its own text
  needs a second reviewer; the router separates identities, not persons.
* **Reject:** a reviewer of the scope.
* **Withdraw:** a reviewer (proposal or approved skill), or the proposer (its own open proposal only).
* Every other client: the version does not exist (404), as for held writes in ADR-0145. A proposer that is not a
  reviewer can read its own version's state.
* No MCP tool approves, rejects or withdraws: review stays outside any model loop (ADR-0188). A person reviews with
  `tools/memory_review.py` and a reviewer credential.
* Decisions are logged with reviewer, proposer, scope and version id, without name or text, and counted as
  `skirnir_memory_events_total{operation="skill",outcome=...}`.

### Interface

REST on the API port, JSON bodies (no names in URLs), under `/v1/skirnir/memory/skills`:

| Call | Who | Answer |
|---|---|---|
| `POST /list` `{project, limit?, offset?}` | readers | approved skills: name, description, version, digest and provenance; no text |
| `POST /get` `{project, name}` | readers | one approved skill: the whole `SKILL.md` with digest and provenance |
| `POST /propose` `{project, content}` | writers | the version with state `proposed` (202) |
| `POST /review` `{project, limit?, offset?}` | reviewers | open proposals with full text, provenance and the approved version they would replace |
| `POST /{id}/approve`, `/reject`, `/withdraw` `{}` | see above | the new state |
| `GET /{id}` | proposer, reviewers | state and provenance, no text |

MCP (ADR-0188): `skill_list`, `skill_get` for readers and `skill_propose` for writers, offered by `tools/list` only to
clients whose grants allow them. A skill a reader fetches is checked against the content filter again (configured terms
may have changed); one that no longer passes is withheld, named only.

### What a reader can rely on

Each served skill carries `id`, `name`, `version`, `digest` (`sha256:`), `size`, `proposed_by`, `proposed_at`,
`approved_by`, `approved_at` and a fixed notice. Approval proves that a client listed as a reviewer of the scope,
authenticated with its credential, approved exactly the text with this digest at that time, and that the router
validated it (ADR-0199). It does **not** prove that the instructions are correct, safe or current, that a person read
them (a reviewer credential may be automated or stolen), or that the proposer meant well. It grants no permission: a
skill cannot pre-approve tools (ADR-0199), and clients confirm tool calls and commands as before. The digest lets a
client see that the text it holds is the one listed.

The router itself never puts a skill into an inference request, the memory backend or a cloud request. Whether a
reader's own model runs in a cloud is outside the router's view: the operator decides it by granting `read`.

### Consequences

* Good, because nothing a writer proposes reaches another client before a different client approved exactly that text,
  on every read path (REST and MCP), enforced in the router.
* Good, because a reviewer reads the text that readers will get, with its proposer and the version it replaces.
* Good, because skills reuse the memory's grants, scope lists and data classes; facts and skills never mix.
* Good, because readers load a skill only when they need it; a listing costs name and description per skill.
* Bad, because approval is judgement, not proof; a careless or compromised reviewer publishes a poisoned instruction to
  every reader. Withdrawal stops further serving but cannot take a skill back from a context that already loaded it.
* Bad, because skills need the memory service enabled (its identity and key) although they never reach the backend.
* Bad, because a new table needs a migration; a router without it refuses the newer schema, so a rollback follows the
  session store's rollback rules.
* Bad, because a single-file skill drops what the format allows beside it (`scripts/`, `references/`, `assets/`);
  see ADR-0199.
* Bad, because withdrawals are not journaled outside the database as deletions are (ADR-0076): restoring an older
  session store serves skills again that were withdrawn after the backup, until a reviewer withdraws them again.
* Bad, because removing a skills scope or changing its data class or the namespace key leaves its rows unreachable:
  no client can list, serve or withdraw them, and approved texts stay in the store until a database administrator
  deletes them. Withdraw a scope's skills before removing or reclassifying it.
* Bad, because a writer learns a little about the scope without read access: a proposal's answer carries its version
  number (how many versions of the name were published) and `proposal_open` says that a name has an open proposal.
* Bad, because roles follow client names, as everywhere in the router: a client removed and created again under the
  same name is the proposer of the old client's versions.
* Neutral, because one open proposal per name lets a writer hold a name until a reviewer decides or the proposal
  expires; a reviewer can reject it at once.

### Confirmation

`test/selftest_memory_skills.py` (in CI, SQLite always, PostgreSQL in the job `sessions-postgres`) runs through the
router's HTTP API, the MCP endpoint and `tools/memory_review.py` with a real session store:

* an unreviewed skill is not listed, not served and not offered through MCP; after approval it is, with provenance and
  the exact text;
* approval by the proposer (also when it is a reviewer), by another writer, by a reader and by a reviewer of another
  scope is refused; an unknown token gets 401;
* oversized texts, invalid front matter and filtered content are refused through the API;
* a withdrawn skill is no longer listed or served and its text is gone from the store; an update supersedes the old
  version only when approved;
* a skills project is refused on every fact path and a fact project on every skills path; readers of one skills scope
  see nothing of another;
* expiry, deletion of refused versions, revocation at approval, the bounds, a restart of the store and the SQLite
  migration keep existing rows;
* configuration: off by default, the refusals above at parse and load time.
