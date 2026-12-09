---
status: accepted
date: 2026-12-04
decision-makers: maintainer (accepted on 2026-12-09, with the gate on by default: `spill_gate_gib` 0.5 GiB)
---

# A new RAM spill after an Ollama version change holds the rollout

> Extends [ADR-0021](0021-ollama-as-agent-child-updated-through-the-router.md) (Ollama updated through the router) and
> uses the spill fact of router 0.9.2 and the problem records of
> [ADR-0101](0101-problems-are-structured-records-exported-as-metrics.md). Downgrades stay refused as in
> [ADR-0073](0073-close-router-paths-to-host-privileges.md).

## Context and Problem Statement

An Ollama upgrade can change how memory is allocated for parallel contexts. If the cache grows enough, some model
layers move to system RAM and inference slows down without failing. The router already reports `ram_spill`, but
the rollout did not consult it: `canary_clean()` only checked that the canary ran the new version online for
`canary_clean_h` hours. A scheduled rollout could therefore spread the regression to the other nodes.

A spill as such is not a regression. Some nodes always run a model partly from system RAM (a model larger than the card,
a second model next to the first), and a game or other foreign GPU load pushes models out under any version. What
matters is a spill that appeared with the version change.

## Decision Drivers

* The rollout must not spread a version that made a node slower in a way the router can already see.
* Compare a node with itself under the previous version, so a node that always spills some model is not blocked forever.
* The hold is a fact with model and GiB (state, problem record, update status), not error text (AGENTS.md: exceptions and
  error messages are not a control signal).
* The check works for a version installed by hand as well: the observed case was a manual upgrade.
* An installation without the condition behaves as before; the gate can be switched off.

## Considered Options

* **Gate the rollout on a spill regression against a per-version baseline** kept by the router.
* **Gate on any spill of the canary** (problem `ram_spill` active). Rejected: blocks nodes that always spill some model,
  and a game on the canary would hold the rollout.
* **Baseline snapshot at order time** (the node's current `ram_spill` when the router sends the update). Rejected as the
  only source: it sees only the models loaded at that moment and nothing for a version installed by hand.
* **The agent rolls Ollama back automatically** when the first load after an update spills where it did not before.
  Rejected for now (below).
* **Do nothing; the operator watches `ram_spill`.** Rejected: the rollout runs at night, unattended, one node per minute.

## Decision Outcome

Chosen option: "Gate the rollout on a spill regression against a per-version baseline", because it uses a fact the
router already has, compares each node with its own past, and covers router-ordered and manual upgrades alike.

* **Observation.** On every `/api/ps` result (router poll or agent report) of a node with a GPU that is `free`, the
  router records per loaded model the GiB in system RAM under the running Ollama version in the registry entry
  (`ollama_spill` = {version, models: {model: {last, max, ts}}}, at most 64 models). Observations while the node is busy
  are skipped. A node without a GPU records nothing (ADR-0102). Synthetic reports from a serving OpenAI-compatible
  upstream are not Ollama measurements; on a standby node only the Ollama observations count (ADR-0158).
* **Baseline.** When the node's Ollama version changes, the record of the version it leaves becomes
  `ollama_spill_baseline`. If nothing was observed under that version, there is no baseline and no gate for this
  version change: no evidence, behaviour as before.
* **Regression.** A model whose last observation under the new version has at least `spill_gate_gib` more in system RAM
  than the most it had under the previous version (0 if it was not loaded then; reported as `seen_before: false`).
  It stays while the model is unloaded and clears when the model loads again without the extra RAM (for example after
  the operator lowered `OLLAMA_NUM_PARALLEL`) or the version changes again.
* **Hold.** While the canary runs the latest version with a regression, it is not clean (`canary_clean()` is false) and
  the rollout of that version orders no further node. Only the canary's evidence holds: the operator chose it to carry
  the evidence for the others, and it could already delay them by not becoming clean. A regression on any other node
  (one updated by hand, or every node when no canary is configured) is reported but holds nothing, so an approved agent
  cannot delay every node's Ollama updates with a made-up report (TM-07). A newer release is not held by a regression of
  an older one.
* **Facts.** Problem `ollama_update_spill` (warning; node, model as subject, `gib`, `baseline_gib`, `version`,
  `baseline_version`, `holds_rollout`) for every node with a regression, whether or not it holds the rollout; problem
  `ollama_rollout_held` (warning; one record, `version` and `nodes` as parameters, no labels) while the rollout holds. Both
  appear in `/admin/problems`, `/metrics` and Home Assistant. `GET /admin/ollama-update` carries `spill_gate_gib` and
  `hold` {version, nodes: {node: [regression]}}; the node view carries `spill_regression` and `spill_baseline_version`;
  the decision log gets an `ollama_update` event with state `spill`.
* **Configuration.** `modes.ollama_update.spill_gate_gib`, default 0.5 GiB (the default of `ram_spill_problem_gib`),
  0 = off, 0 to 64; editable in the web UI.
* **Override.** The gate holds only the automatic rollout. The per-node button (and `POST /admin/nodes/{fp}/ollama-update`)
  still orders the update, so the operator who accepts the extra RAM updates the other nodes by hand or sets the gate to 0.

### Automatic rollback: not now

Rejected for this change, open for a later ADR:

* A spill depends on more than the version: what else is loaded, the context a client asked for, foreign GPU load. An
  automatic rollback acts on one observation and removes the evidence the operator needs to tell a version regression
  from a configuration that the new version merely treats differently (for example after raising the slot count).
* After a rollback the rollout loop would order the same version again in the next window; a rollback needs a
  "skip this version" state first, or it flaps.
* Agents refuse downgrades unless the node's configuration allows them (ADR-0073); a router-triggered rollback would need
  that permission on every node and weaken a deliberate security boundary.
* Holding is enough to stop the spread; one node runs slower until the operator acts, and the problem record tells them.

### Consequences

* Good, because a version that pushes a model into system RAM stops at the first node that shows it, unattended.
* Good, because nodes that always spill some model, and spills caused by games, do not block the rollout.
* Good, because the hold is a fact in the same places as every other problem, with model and GiB.
* Bad, because the gate needs observations: after a router upgrade, or for a model never loaded under the previous
  version, the comparison has no or a zero baseline. The first case lets the version pass as before; the second can hold
  the rollout for a model that always spilled but was not loaded, until it loads cleanly or the operator orders by hand.
* Bad, because a model the router does not see loaded after the update (nobody asks for it) cannot reveal a regression;
  the canary's `canary_clean_h` and prewarming after the update make it likely that the main models load.
* Bad, because a regression on a node updated by hand does not hold the rollout; the canary gets the version and holds
  it if the regression shows there too. The other node's regression is still a problem record.
* Bad, because without a canary the gate only reports: the rollout behaves as before. The protection needs a canary, as
  the clean-time check always did.
* Bad, because the rollout behaviour changes by default (a hold that did not exist); `spill_gate_gib: 0` restores router
  0.48.

### Confirmation

`test/selftest_ollama_update_spill.py` (in CI) drives the router's real report path (`poll.apply_ollama_push`):
observations per version, the baseline shift at a version change also without a router order, the regression with
problem records, texts in both languages, canary check, rollout hold, update status and node view; a non-canary node's
regression that is reported but holds nothing, with and without a canary configured; latching while unloaded and clearing by a clean load; the growth margin for a model that always spilled; a
model not seen before; and the compatible cases (no baseline, gate 0, busy node, node without GPU, malformed registry
records). It also checks that switching from the standby to an OpenAI upstream cannot clear an Ollama spill.
`test/selftest_problems.py` raises both new codes with their German texts.
