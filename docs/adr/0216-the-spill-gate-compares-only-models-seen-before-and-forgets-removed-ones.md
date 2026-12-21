---
status: accepted
date: 2026-12-21
decision-makers: maintainer (asked for both changes after a first load of a large model held the rollout; proposed by Claude)
---

# The spill gate compares only models seen before, and forgets removed ones

> Changes [ADR-0159](0159-a-new-ram-spill-after-an-ollama-version-change-holds-the-rollout.md) in two points: which model
> counts as a regression, and when an observation leaves the record. The rest of ADR-0159 stays. Test:
> `test/selftest_ollama_update_spill.py`.

## Context and Problem Statement

ADR-0159 holds the automatic Ollama rollout when the canary places at least `spill_gate_gib` more of a model in system
RAM than under the previous Ollama version. A model that the previous version never had loaded was compared with 0 GiB
(`seen_before: false`). ADR-0159 accepted that as a drawback: such a model "can hold the rollout ... until it loads
cleanly or the operator orders by hand".

In practice the drawback is the common case, and a second gap came with it:

* A large model that is loaded for the first time after an update spills under any Ollama version. A model of about
  49 GiB on a card with less memory had about 20 GiB in system RAM, so it became a regression against 0 GiB and held
  the rollout. There was no earlier observation to compare with, so it said nothing about the new version.
* An observation leaves the record only when the model loads again without the extra RAM, or when the Ollama version
  changes. A model deleted from the node does neither. Its regression, the problem record and the hold stayed until the
  next Ollama version, and no admin path cleared them short of editing the registry.

## Decision Drivers

* The gate compares a node with itself (ADR-0159). Without an observation under the previous version there is no
  comparison, as ADR-0159 already decided for a version change with no observations at all.
* A hold and a problem record must clear by themselves once their cause is gone; nobody should edit the registry.
* Only a real answer of the node may remove an observation: a node that does not answer, a network fault or an
  OpenAI-compatible server's model list must not clear the evidence.
* An agent must not gain a new way to delay or release other nodes' updates (TM-07).

## Considered Options

1. **Compare only models seen under the previous version, and remove a model from the record once the node no longer
   has it.** A model without a baseline is listed as information.
2. **Only remove deleted models**, keep comparing new models with 0 GiB.
3. **A per-node "acknowledge" action** in the web UI and API that clears the record.
4. **Keep ADR-0159 as it is**: the operator orders the other nodes by hand or sets `spill_gate_gib: 0`.

## Decision Outcome

Chosen option: 1, because both problems disappear without an operator action and without a new write path.

* **Regression.** Only a model loaded under the previous version can be a regression; its baseline is the most it had
  in system RAM then. `spill_regression` no longer carries `seen_before`, because every entry was seen before.
* **Without a baseline.** A model the previous version never had loaded, with at least `spill_gate_gib` in system RAM
  under the running one, is listed in the node view as `spill_without_baseline` (model, GiB, versions). It raises no
  problem and holds nothing. A slow model of this kind is still visible through the problem `ram_spill` and the Home
  Assistant entity, which report any spill.
* **Removed model.** With every complete answer of the node (`/api/tags` and `/api/ps`, from the router's poll or the
  agent's report), a model that is neither installed nor loaded leaves the record of the running version. That also
  happens while the node is busy, because the list of installed models does not depend on GPU load. Its regression, the
  problem record and the hold clear with it, and the change is saved and published at once. The baseline keeps the
  model: pulled again, it is compared with the previous version as before.
* **What removes nothing.** A node that does not answer or whose Ollama is down, and the model list of an
  OpenAI-compatible server (which lacks the standby Ollama's models, ADR-0158). A model that is loaded but missing from
  the installed list stays.

### Consequences

* Good, because a first load of a large model after an update no longer holds the rollout.
* Good, because deleting a model clears its regression; no registry edit is needed.
* Good, because the record keeps only models the node has, which also frees places under the limit of 64.
* Bad, because a new version that spills a model that was not loaded under the previous version is not caught. There
  was no observation to compare with; the canary's `canary_clean_h` and prewarming make it likely that the main models
  were loaded before the update.
* Bad, because the gate no longer holds for a model that was deleted and pulled again before it loaded under the new
  version. When it loads again, it is compared with its baseline.
* Neutral: `spill_regression` loses its `seen_before` field in `/admin/ollama-update` and the node view.

### Security

The canary carries the evidence for the rollout (ADR-0159). By leaving a model out of its report it can now clear its
own regression. It could already do that by reporting the model without spill, so this adds no capability. Another
node's report still holds nothing (TM-07). The change adds no endpoint, no configuration key and no write path; it
only changes what the router derives from reports it already receives.

### Confirmation

`test/selftest_ollama_update_spill.py` (in CI) drives the router's report path:

* a model not loaded under the previous version is no regression, is listed as information in the node view, and
  raises no problem and no hold; below the gate it is not listed;
* a large model loaded for the first time after the update does not hold the rollout;
* a deleted model leaves the record also while the node is busy; regression, problem and hold clear, the change is
  saved, the follower is ordered; pulled again and still spilling more, it is a regression again;
* rejected cases: Ollama down, a model that is loaded but missing from the installed list, and an OpenAI-compatible
  server's model list remove nothing.

Without the change the new checks fail.

## Pros and Cons of the Options

### 1. Compare only models seen before, and forget removed ones

* Good, because each rule follows from ADR-0159's own principle: no comparison without an observation, and evidence only
  while the thing it describes exists.
* Bad, because a model without a baseline can no longer hold the rollout (see Consequences).

### 2. Only remove deleted models

* Good, because a model that was never loaded before still holds the rollout.
* Bad, because any large model loaded for the first time after an update still holds it, which is the case that
  happened. The operator would still have to order by hand or switch the gate off.

### 3. An acknowledge action

* Good, because the operator decides each case.
* Bad, because it is a new write path to the registry, with authentication, an audit entry and a UI, for a state the
  router can derive by itself. And the next large model would hold the rollout again.

### 4. Keep ADR-0159

* Bad, because a hold that cannot clear by itself trains the operator to switch the gate off, which removes the
  protection for the cases it was made for.
