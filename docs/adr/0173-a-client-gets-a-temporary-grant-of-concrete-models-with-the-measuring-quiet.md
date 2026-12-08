---
status: proposed
date: 2026-12-08
decision-makers: maintainer
---

# A client gets a temporary grant of concrete models, approved with the measuring quiet

> Extends [ADR-0140](0140-a-client-may-be-granted-a-list-of-concrete-models.md) (a client may be granted a list of
> concrete models) and [ADR-0061](0061-quiet-a-single-node-for-a-measurement.md) (quiet a single node for a measurement).
> State reported as facts ([ADR-0022](0022-components-report-state-as-facts.md)).

## Context and Problem Statement

An external model test bench is a client of the router. At night it measures candidate models through the router by
their concrete names. Its permanent settings do not list those candidates, and should not: they change every night and
the bench needs them for a few hours only. So for each such night the operator sets a grant by hand (the client's
`models` list in the web UI), quiets the measured node (`POST /admin/nodes/{fp}/quiet`), and takes the grant back the
next morning, with scheduled tasks and an elevated prompt on the operator's machine for the steps that run unattended.

A grant set by hand stays until someone removes it. If the morning step fails, the bench keeps rights nobody approved
for the day. The quiet already ends by itself; the grant does not, and the two are approved separately although they
belong to one measurement.

## Decision Drivers

* Client rights are a security boundary (TM-04, B1/B2): a temporary grant must never be wider than the measurement
  needs, and above all never widen what reaches a cloud provider (TM-05, B6) or what it may cost (TM-08).
* It ends by itself at `until`, also when the router is restarted or crashes; nothing depends on a later step.
* Start and end are audit entries (audit log and decision journal), with who, what, until and why it ended.
* The operator approves one step: the grant and the quiet of the measured nodes, all or nothing.
* The approval stays with the operator on the control port; the client cannot widen its own rights.
* Permanent client settings keep their meaning and their place (configuration, web UI).

## Considered Options

* **A temporary grant of concrete local models only, held in memory, approved with the quiet in one admin call.**
* **Extra roles in a temporary grant.** Rejected: a role can carry cloud tiers, so for a client allowed to use the cloud
  it would widen what reaches a provider; a role's tiers can change while the grant runs. The bench measures candidates
  by name, which concrete models already express.
* **`models: true` for the window.** Rejected: every model on every node is wider than a measurement of named
  candidates.
* **Any other field temporarily** (cloud permission, cloud budget, data class, priority, rate and concurrency limits,
  memory and session grants, `inference`). Rejected: these are limits and protections; widening one is a change of the
  client's permanent settings, made and reviewed there.
* **Write the grant into roles.yaml and take it back by a timer.** Rejected: the right would outlive a crash past
  `until`, taking it back depends on a later write succeeding, and it mixes into the permanent settings the operator
  edits at the same time.
* **Restore active grants after a restart.** Rejected: the right would come back without the quiet it was approved
  with (the quiet lives in memory, ADR-0061), and a crash would restore a right nobody approved again. The bench sees
  the end as 403 and in the audit; approving again is one call.
* **Two calls, grant and quiet separately.** Rejected: the caller has to order the steps and handle a half-done state
  (grant set, quiet refused for a node that is not active).
* **The client asks for its own grant within a configured envelope.** Rejected: a client raising its own rights moves
  the approval from the operator to whoever holds the token; a stolen token (TM-09) would grant itself.
* **A configurable maximum duration.** Rejected: the 12 h of the quiet keep both parts of a window equal; no use case
  needs more.

## Decision Outcome

Chosen option: "A temporary grant of concrete local models only, held in memory, approved with the quiet in one admin
call", because it gives the bench exactly the candidates it measures, for the hours it measures them, cannot reach a
cloud provider, ends by itself even across a restart, and is one approval instead of a sequence.

* **Call.** `POST /admin/clients/{name}/temporary-grant` on the control port (Basic Auth, `X-Skirnir-UI: 1`,
  `router.admin_networks` as for every admin write) with `models` (1 to 200 concrete model names), `until` (epoch
  seconds, in the future, at most 12 h ahead, as the quiet), `reason` (non-empty text, control characters folded, at
  most 200 characters) and optionally `quiet` (a list of at most 16 node fingerprints). Any other field is refused
  with 400.
* **Checked before anything changes**, each with its own status and message: the client is configured (404); it has
  not `inference: false` (409, a grant would not reach it); `router.expose_concrete_models` is on (409, concrete names
  are not served otherwise); `models` is a list, not `true`, not empty, and names neither a role nor a cloud catalog
  model (400); `until` and `reason` as for the quiet (400); each fingerprint is an approved, active node (404/409).
  Only when all pass does the router set the grant and start the quiet on each node with the same `until` and
  `reason`. A quiet is never shortened: a node already quiet for longer (another client's grant, a measurement) keeps
  its end and reason, and the answer shows that end. A second call for the same client replaces the grant (models,
  until, reason, quiet nodes) and keeps its start time (`extended: true`), as the quiet does; nodes of the replaced
  grant that are still quiet stay in its list, so its end and `quiet_still` name them.
* **What it may contain: concrete local models only.** A concrete name is always served by a local node (the scheduler
  builds a local tier for it), so the grant never reaches a cloud tier; cloud catalog names are refused to make that
  explicit. The client's cloud permission, cloud budget, data class floor, priority, limits, memory and session grants
  are not touched and cannot be set.
* **How it combines.** At each check the client's concrete models are its permanent `models` (read live, as before)
  plus the names of an active temporary grant. A change of the permanent settings applies at once; the grant keeps
  adding only its own names. Listings (`/api/tags`, `/v1/models`, `/api/ps`) follow the same check
  ([ADR-0131](0131-model-listings-follow-the-clients-grants.md)), so the
  candidates are listed while the grant runs. A token rotation does not end it (the grant belongs to the client, the
  token is only its identity). When the client is removed (web UI, reload) the grant ends (`why: client_removed`).
* **How it ends at `until`.** Every check compares `until` with the current time, so an expired grant authorizes
  nothing even before the next tick; the tick ends it within a second and writes the end (`why: expired`).
  `DELETE /admin/clients/{name}/temporary-grant` ends it at once (`why: revoked`); it is never refused for a configured
  client, so taking a right back never waits for housekeeping. The quiet is left to its own end (the same `until`, or
  `DELETE /admin/nodes/{fp}/quiet`, which has its own refusal while the safety net would unload); the answer lists the
  nodes still quiet and that next step.
* **Restart.** The grant lives in memory and is not restored. The router keeps the active grants in
  `temporary_grants.json` in its state folder (owner-only, [ADR-0056](0056-owner-only-router-files-and-log-canaries.md)) for one purpose: at the next start it writes the
  end of each grant found there (`why: router_restart`, with `until_passed`) and empties the file, so the audit has an
  end for every start, also after a crash. The file is never read back as a right. The maintainer confirmed this point
  on 2026-12-08: a measuring run that outlives a restart asks for its grant again. The ends are written once the
  router's listeners are bound (router 0.62.0, after the follow-up review): in direct mode there is no state-folder
  lock, and a second router started by hand on the same folder stops at the port bind instead of ending the running
  router's grants. An `until` in the file that is no number a float holds (text, infinity, NaN, an integer beyond
  1.8e308) is written as unknown (`until: null`) without stopping the start (router 0.62.0; before, such an integer
  raised OverflowError there, and as a request's `until` it gave a 500 instead of a 400).
* **Audit.** Start and end go to the audit log (`client_auth.audit_log`, events `temporary_grant` and
  `temporary_grant_end`) and to the decision journal (`events.jsonl`, same names): client, models, `until`, reason,
  quiet nodes, `extended` or `why`. The start's `by` names the control user whose Basic Auth approved it (router
  0.62.0; `admin-api` without a login, which only development loopback allows). No token, prompt or secret.
* **View.** `/admin/state` shows `client_auth.clients.<name>.temporary_grant` (`models`, `until`, `since`, `reason`,
  `remaining_s`, `quiet`) or `null`; the client card in the web UI shows it with its end time.

### Consequences

* Good, because the night needs one approval call; the grant and the quiet end together without a morning step.
* Good, because a forgotten or failed end cannot leave rights behind: at most 12 h, and a restart ends the grant.
* Good, because the grant cannot widen the cloud permission, a budget, a data class or a limit; it adds named local
  models only.
* Good, because every start has an end in the audit log, also after a crash.
* Bad, because a quiet that is never shortened can outlast a grant that was replaced with an earlier end; it ends at
  its own `until` or with `DELETE /admin/nodes/{fp}/quiet`.
* Bad, because a router restart during the measurement ends the grant and (ADR-0061) the quiet; the bench gets 403 and
  the operator approves again.
* Bad, because the end follows the host's wall clock: setting the clock back lengthens a grant by that amount (bounded by
  the 12 h at approval time). Clock changes are an administrator's act on the host.
* Neutral, because whoever calls the admin endpoint needs the control port's admin credentials; storing them for an
  unattended call is the operator's matter, as for every admin call.
* Neutral, because a node's Ollama can itself forward a model elsewhere (Ollama's own cloud models): the router sees a
  local name, for a temporary grant as for a permanent one. Which models a node offers stays the operator's choice on
  the node.

### Confirmation

`test/selftest_temporary_grants.py` (in CI): the accepted call with quiet, the grant in the concrete-model check and the
listings, the combination with permanent `models`, a changed permanent setting; refused: `until` in the past and too
far ahead or an integer beyond the float range, an unknown client, a client with `inference: false`, concrete names switched off, `models: true`, an empty
list, a role name, a cloud catalog model, an extra field (roles, cloud), an unknown or inactive quiet node (nothing
changes in each case), a caller without admin credentials or without the CSRF header on the real control app, a client
token on the control port; the grant gone after `until` without a tick and after the tick, after `DELETE`, after the
client is removed, and in a new process after a restart, with the audit log and journal entries for start and every
end, also for a record whose `until` is infinite, NaN or an integer beyond the float range; the start audit names
the approving control user (`admin-api` for no login, a foreign name or a malformed
header), and `app.main` ends the grants only after its listeners started.
