# Ollama updates through the router

> Decisions (why): [ADR-0021](../docs/adr/0021-ollama-as-agent-child-updated-through-the-router.md) (Ollama as an agent
> child, updated through the router), [ADR-0073](../docs/adr/0073-close-router-paths-to-host-privileges.md) (no
> downgrades), [ADR-0117](../docs/adr/0117-waking-nodes-and-fetching-ollama-releases-go-through-replaceable-sources.md) and
> [ADR-0124](../docs/adr/0124-wake-webhooks-and-release-documents-follow-the-cloud-transport-rules.md) (release source), [ADR-0159](../docs/adr/0159-a-new-ram-spill-after-an-ollama-version-change-holds-the-rollout.md)
> (spill gate), [ADR-0176](../docs/adr/0176-an-ollama-update-holds-when-the-canary-answers-its-probes-worse.md) (quality gate),
> [ADR-0193](../docs/adr/0193-the-agent-refuses-an-ollama-update-when-it-does-not-know-the-installed-version.md) (unknown installed version). Operator view: [docs/operations.md](../docs/operations.md#ollama-updates).

Code: `router/skirnir_router/ollamaupdate.py`; the agent side is `agent/ollamaupdate.go`.

## Flow

1. **Version check.** Every `check_interval_h` the router reads the latest release from the release source and keeps
   it in `LATEST` (persisted as `ollama-latest.json`).
2. **Order.** UI button or rollout loop: the node is approved, connected, free, managed (`ollama_managed`), and its
   agent can update. The router sends `ollama-update` with version and expected hash; the agent downloads from its own
   source, checks the hash, reports `ready`, the router drains the node and releases the swap. Before it downloads, the
   agent compares the order with the installed version and refuses an older or non-release one (kind `downgrade`), and
   since agent 0.44.2 also any order while it does not know the installed version (kind `installed_unknown`,
   [ADR-0193](../docs/adr/0193-the-agent-refuses-an-ollama-update-when-it-does-not-know-the-installed-version.md)),
   unless the node sets `ollama_update.allow_downgrade`. The router shows the failed report and retries after `RETRY_S`.
3. **Done.** The version reported by heartbeat or poll equals the target (`note_version`); the router prewarms once.
4. **Rollout loop** (every 60 s, only inside the night window, one order per round): nodes with the policy
   `ollama_auto_update` whose version is older than `LATEST`. The canary goes first; the others wait until
   `canary_clean()`.

## Spill gate (ADR-0159)

Facts per registry entry, written by the router only:

| Field | Content |
|---|---|
| `ollama_spill` | `{version, models: {model: {last, max, ts}}}`: GiB in system RAM per model observed loaded under the running version, while the node was free; at most 64 models; a model the node neither has installed nor loaded leaves it (ADR-0216) |
| `ollama_spill_baseline` | the `ollama_spill` record of the version the node left, plus `until`; absent when nothing was observed under it |

```
apply_ollama_state (poll or agent report)
  └─ note_spill(node)          node has a GPU and speaks Ollama -> drop models neither installed nor loaded;
                               node is free and has loaded models -> update ollama_spill[version]
note_version(node, v)          version changed -> shift_spill_baseline: ollama_spill -> ollama_spill_baseline
spill_regression(entry)        model in the baseline and last(model, now) >= max(model, baseline) + spill_gate_gib
spill_without_baseline(entry)  model not in the baseline and last(model, now) >= spill_gate_gib (information, ADR-0216)
holds_rollout(entry)           only the canary (none configured -> nobody)
rollout_hold(LATEST)           approved nodes on LATEST with a regression whose evidence holds the rollout
rollout_once                   hold non-empty -> no order this round
canary_clean                   ... and the canary has no regression
problems()                     ollama_update_spill per (node, model) with holds_rollout; ollama_rollout_held once
status_view / update_view      hold, spill_gate_gib / spill_regression, spill_without_baseline, spill_baseline_version
```

Properties:

- The regression is computed from stored observations each time it is asked for; there is no separate latch. It stays
  while a model is unloaded (its `last` keeps the value) and clears when the model loads again without the extra RAM,
  or when the node no longer has the model (router 0.77.0,
  [ADR-0216](../docs/adr/0216-the-spill-gate-compares-only-models-seen-before-and-forgets-removed-ones.md)). Only a complete answer of the
  node removes a model: a node that does not answer and an OpenAI-compatible server's list remove nothing, nor does a
  model that is loaded but missing from the installed list.
- A model that was not loaded under the previous version has no baseline and is no regression (ADR-0216); it is listed
  in the node view as `spill_without_baseline`, without a problem or a hold.
- A change of the regression list saves the registry at once and publishes to Home Assistant; other observations wait
  for the registry's periodic save.
- Another node's regression is reported but holds nothing, so a single compromised agent cannot delay every node's
  Ollama updates (TM-07); the canary gets the version and shows whether the regression is real. Without a canary the
  gate only reports.
- Busy nodes (a game or foreign GPU load) are not observed: models spill there under any version.
- While an OpenAI-compatible upstream serves instead of Ollama its synthetic model reports neither record observations
  nor clear a spill observed while standby Ollama was serving (ADR-0158).
- The gate holds only the automatic rollout; an order from the UI or the API is not gated. The router never rolls back.
- `spill_gate_gib: 0` turns the gate off; then the rollout behaves as before router 0.49.0.
- The GiB come from `/api/ps` entries that passed `poll.plausible_ps` (router 0.51.0,
  [ADR-0161](../docs/adr/0161-the-router-reports-each-loaded-models-share-in-system-ram.md)); an implausible `size` or
  `size_vram` makes a model's share unknown, which counts as no spill. The likely cause of a regression, the child's
  `OLLAMA_NUM_PARALLEL` and related settings, is in the node view since agent 0.39.0
  ([ADR-0162](../docs/adr/0162-the-agent-reports-an-allowlist-of-its-ollama-childs-runtime-settings.md)).

## Quality gate (ADR-0176)

Code: `quality_probes.py` (the probe file: load, filler, request body, `judge`) and `quality_gate.py` (passes, comparison,
gate checks, override); `ollamaupdate.py` calls it. Off while `modes.ollama_update.quality` (the loaded probe set) is
None, that is, while `quality_probes` is empty.

Facts per registry entry of the canary, written by the router only:

| Field | Content |
|---|---|
| `ollama_quality_baseline` | `{version, digest, state: done, at, runs: [run, run]}`: two runs of the probe set under the version the canary ran before its update; a run is `{probe name: outcome code}`. Past its budget: `{version, digest, state: unclear, reason: budget, budget_s, at, t}` |
| `ollama_quality` | `{version, baseline_version, state, reason?, blind?, budget_s, at, t, models: {model: {compared, lost, gained, invalid, noisy, kinds, lost_probes, hold}}}`; `state` is `done`, `unclear` or `no_baseline` |
| `ollama_quality_override` | `{version, reason, at}`: the operator lets this version go on |

```
rollout_once (in the window, no spill hold)
  ├─ quality_gate.hold(canary, LATEST)        a model holds -> no order this round
  ├─ quality_gate.step(...)                   at most one pass per round; True -> the round ends
  │    no pass while an Ollama update runs on the canary
  │    canary auto-updated, on an older version, no baseline for (version, digest)
  │      running version held or unclear (not overridden), or not judged while a baseline of the version before
  │         exists (the next release came before its pass) -> no baseline under it: the stored baseline of the
  │         version before is the reference (baseline_ready); without one (probes changed) -> stays, no_reference
  │      -> two passes within 2 x budget, only if the window has that much left -> ollama_quality_baseline
  │         (past the budget: unclear, again after RETRY_S or with another budget; the canary stays)
  │    canary on LATEST, settled (SETTLE_S), no result or an unclear one older than RETRY_S (or another budget)
  │      no finished baseline of another version  -> no_baseline (holds nothing)
  │      baseline of other probes        -> unclear / probes_changed
  │      one pass within budget          -> compare -> done, or unclear / budget, or unclear / nothing_compared
  ├─ loop: the canary is skipped until baseline_ready
  └─ canary_clean: ... and quality_gate.clean (off, overridden, no_baseline, or done without a hold)
run_pass                    /api/chat per probe (not streamed, its own think and options), inflight held, deadline per pass;
                            done | budget | interrupted (the node stopped being free: nothing is recorded, a later round reruns)
judge                       ok | no_call text_instead_of_call wrong_tool wrong_argument extra_call wrong_answer error
                            | truncated budget missing_model (invalid: not judged)
compare                     per model over probes valid in both baseline runs; noisy = the two baseline runs disagree;
                            ok twice before and truncated/budget after = lost; missing after = not judged;
                            hold = lost >= min_lost and lost - gained >= min_lost (min_lost as set now, on read);
                            done with no hold left and a model not compared -> unclear / nothing_compared
after the passes            the canary's rank-1 models are prewarmed again (prewarm_on_free), as after a benchmark
problems()                  ollama_update_quality per held model, ollama_update_quality_unclear (also baseline_budget,
                            no_reference); a result or baseline record not in the gate's form (also a time or budget
                            that is no number) counts as none (the pass reruns)
POST .../quality/override   version == the canary's, printable reason <= 300 characters, only when held or unclear
```

Properties:

- The comparison is paired: the same probes, the same node, the same options, before and after. The A/A baseline
  measures the noise of the node and the model under the old version; a probe that is not stable there tells nothing.
- The threshold is a sign test on the probes that changed: 4 lost and none gained has p of about 0.06, 5:0 about 0.03.
  It needs no assumption about the distribution of answers; more probes per model give a smaller detectable change.
- Invalid outcomes are measurement errors of the probe, not of the version: a prompt cut to `num_ctx`
  (`min_prompt_tokens`), an empty answer at the token limit (thinking used `num_predict`), a missing model.
- Unclear is not clean: the gate must not pass a version it did not see. It holds until the retry after RETRY_S (or with
  a changed budget) succeeds or the operator overrides with a reason. A baseline past its budget keeps the canary on its
  version; the override does not apply there, the budget, the window or the probe set does.
- A pass whose node stops being free (busy, offline, agent gone, OpenAI server serving) is interrupted: errors and slow
  answers from a node that is busy with something else say nothing about the version, so nothing is recorded.
- A held or unclear version is no reference: otherwise the next release would be compared with the regressed one and a
  regression that stays would pass. The baseline is only taken under a version the gate passed, or never judged and
  had no baseline of the current probes to judge it against: a version the next release overtook before its pass is
  no reference either (router 0.62.0).
- The night window must hold the baseline: the configuration refuses a window shorter than 2 x budget + 10 minutes.
- Only probe names, outcome codes and counts are kept and logged; prompts and answers stay in memory for the length of one
  probe. The probe file is the operator's and is read once at configuration load; a bad file refuses the configuration.
- Like the spill gate, it holds only the automatic rollout; an order from the UI or the API is not gated.
