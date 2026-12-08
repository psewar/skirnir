---
status: proposed
date: 2026-12-08
decision-makers: maintainer
---

# An Ollama update holds when the canary answers its probes worse

> Extends [ADR-0021](0021-ollama-as-agent-child-updated-through-the-router.md) (Ollama updated through the router) and
> sits beside the spill gate of [ADR-0159](0159-a-new-ram-spill-after-an-ollama-version-change-holds-the-rollout.md).
> Problem records as in [ADR-0101](0101-problems-are-structured-records-exported-as-metrics.md).

## Context and Problem Statement

A new Ollama version can change how a model answers without anything failing: a new chat template or parser loses tool
calls (the answer comes back empty, or the call arrives as text), a changed default cuts a long prompt to the context,
thinking now uses the token limit. The spill gate (ADR-0159) sees a model that became slower; nothing saw one that
answers worse. `canary_clean()` only asked whether the canary ran the new version for `canary_clean_h` hours without a
spill regression, and the rollout then spread the version to every node with `ollama_auto_update`, at night and
unattended.

What "worse" means depends on the operator's models and use: the router cannot know which answers are right. The
operator can: a tool call that their assistant makes every day, an answer with a known result.

## Decision Drivers

* The rollout must not spread a version under which the canary answers known questions worse.
* The verdict is a fact with counts and failure kinds (state, problem record, journal), not error text, and not a model's
  opinion of another model's answer.
* A difference must be larger than the noise of the same model on the same node; a probe that is not stable under the
  old version tells nothing about the new one.
* A probe that could not be measured before the update (prompt cut to the context, token limit used up by thinking,
  model missing) is a fault of the probe, not of the version, and must not count as a failure. One that was measured
  and passed before and cannot be measured after is a change of the version.
* A version the gate did not let go on must not become the reference for the next one.
* No prompt or answer is kept or logged: the probes are the operator's, and they may contain what their assistant sees.
* Off by default; an installation without probes behaves exactly as before.
* The probes must not crowd out the night window or run while the canary is needed.

## Considered Options

* **Operator-defined probes with known results, a paired A/A-before / once-after comparison on the canary, and a sign
  test threshold.**
* **A generic benchmark shipped with the router** (a fixed set of tasks for every model). Rejected: it measures what the
  router's authors chose, not what the operator relies on, and a generic task set would either be too small to see a
  change or too large for the window.
* **An LLM judge** (a second model rates the answers). Rejected: a judge has its own noise and its own version changes; the
  verdict would not be a fact the operator can reproduce.
* **Compare against a fixed pass rate** (for example "at least 90 % of probes pass"). Rejected: it mixes the quality of
  the probe set with the quality of the version; a probe set that fails a little today would hold every update.
* **Take the baseline under whatever version the canary runs.** Rejected (found in review): a held version would become
  the reference for the next release, so a regression that stays in it would pass.
* **A single baseline run.** Rejected: without a second run under the old version the gate cannot tell a version
  change from the model's ordinary variation and would hold on noise.
* **Roll back automatically.** Rejected for the same reasons as in ADR-0159: a rollback acts on one observation, flaps
  without a "skip this version" state, and needs the downgrade permission ADR-0073 keeps off.

## Decision Outcome

Chosen option: "Operator-defined probes with known results, a paired comparison on the canary, and a sign test", because
it judges what the operator relies on, compares the canary with itself, separates noise and measurement faults from
change, and gives a verdict anyone can reproduce with the same probe.

* **Probe file.** `modes.ollama_update.quality_probes` names a YAML file (relative to `config.yaml`, at most 1 MiB and
  200 probes). Each probe names a concrete model, says whether it thinks (`think` is required), may set `options`,
  `format` and `tools` (plain JSON values only: a YAML date is refused; since router 0.62.0 at most 20,000 values per
  probe, counted with YAML aliases expanded, so a few lines of aliases cannot stand for millions), has messages and one expectation: `tool_call` (name, and arguments that must match; texts without
  case), `no_tool_call`, or the answer by `answer_regex`, `answer_equals`, `answer_contains` or `json_equals`. `fill`
  inserts deterministic neutral filler before the last message, so a long-context probe needs no real text in the file;
  `min_prompt_tokens` turns a probe whose prompt arrived shorter into an invalid one. A bad file refuses the configuration.
  The file needs a canary (`ollama_update.canary` or `agent_update.canary`). A digest of the probes binds a baseline to
  the probes it was made with: it covers their checked values as canonical JSON, so a comment, the key order or the
  YAML layout does not change it, while any change to a probe does (router 0.62.0, after the follow-up review; before,
  the file's bytes counted).
* **Baseline (A/A).** Before the canary is updated (only a canary with `ollama_auto_update`), the router runs the whole
  set on it twice under the running version and stores both runs as outcome codes (`ollama_quality_baseline`). The
  canary is not updated until a baseline for its running version and the current probes exists. A probe whose two runs
  disagree (ok in one only) is noisy and left out of the comparison.
* **After.** Once the canary runs the new version, is free and has run it for five minutes (models listed again), the set
  runs once more.
* **Outcome codes.** `ok`; failures `no_call`, `text_instead_of_call`, `wrong_tool`, `wrong_argument`, `extra_call`,
  `wrong_answer`, `error`; invalid `truncated` (prompt shorter than `min_prompt_tokens`), `budget` (empty answer at the
  token limit), `missing_model`. A probe invalid in a baseline run, or with its model missing after, is not judged. A
  probe ok in both baseline runs that comes back `truncated` or `budget` after is lost with that kind: with the same
  probe on the same node only the version changed (a new default context, thinking that uses the limit). Not ok before
  and invalid after says nothing and is not judged.
* **Verdict.** Per model, over the probes valid in both baseline runs and not noisy: `lost` (ok before, not after) and
  `gained` (the reverse). The model holds the rollout when `lost >= quality_min_lost` and `lost - gained >=
  quality_min_lost` (default 4), with the threshold as it is set now (a change applies to stored counts at once; a
  done result that a raised threshold leaves without a hold is unclear when a model could not be compared, as if
  nothing had held when it was written, router 0.62.0). This
  is a sign test on the probes that changed: 4:0 has p of about 0.06, 5:0 about 0.03;
  it assumes nothing about the distribution of answers.
* **Unclear is not clean.** A pass that runs past `quality_pass_budget_min` (default 15 minutes, the baseline twice that),
  a probe file changed since the baseline, or a model none of whose probes could be compared make the result `unclear`.
  It holds like a regression and is tried again after 12 hours, or at once when the operator changes the budget. A
  baseline past its budget is unclear the same way (`baseline_budget`) and keeps the canary on its version. A pass that
  would not fit the rest of the night window does not start. A pass during which the canary stops being free (a game,
  offline, its agent gone) is interrupted: nothing is recorded, and a later round starts it again. The override does not
  apply to `baseline_budget`; the budget, the window or the probe set does. The configuration refuses a night window
  shorter than twice the pass budget plus 10 minutes, where the baseline could never run.
* **A held version is no reference.** While the canary runs a version that is held or unclear and not overridden, no
  baseline is taken under it. A newer release is compared with the stored baseline of the version before (the canary
  may be updated with it), so a regression that stays in the newer release still holds. The same holds for a version
  the gate has not judged yet while a baseline of the version before is at hand: the next release came before its
  pass (router 0.62.0, after the follow-up review; before, it got a baseline and became the reference unseen).
  Without such a baseline (the
  probes changed since) the canary stays on its version with `ollama_update_quality_unclear` (`no_reference`) until
  the operator overrides the running version, which makes it the reference. If the gate is switched on only after the canary has the new version, there is no baseline; the result
  is `no_baseline` and holds nothing (no evidence, behaviour as before).
* **Hold.** While a model holds or the result is unclear, the canary is not clean and the rollout of that version orders
  no other node. A newer release is not held by an older one's result.
* **Override.** `POST /admin/ollama-update/quality/override` with the canary's current version and a printable reason (1 to
  300 characters) lets a held or unclear version go on; it is refused when nothing is held or unclear. The override and
  its reason are a journal entry. The per-node update button is not gated, as with the spill gate.
* **Facts.** Problems `ollama_update_quality` (per held model: `lost`, `gained`, `compared`, failure `kinds`, both
  versions) and `ollama_update_quality_unclear` (`reason`); `GET /admin/ollama-update` carries `quality_gate` (probe count,
  digest, thresholds, the canary's facts) and the node view `quality`; the decision log gets `ollama_quality` events
  (phase, state, counts) and `ollama_quality_override`. Only probe names, outcome codes and counts are stored or logged.
* **Load on the canary.** A pass counts as a running request (inflight), like a benchmark: no update or measurement
  starts on the node meanwhile, and no pass starts while an update runs. Requests are still routed to it; the probes
  judge answers, not speed. Probes load their models with the `keep_alive` of a request on the free node, and after
  the passes the canary's rank-1 models are prewarmed again (with `prewarm_on_free`), as after a benchmark.
* **Registry.** A result record that does not have the form the gate writes (the registry can be edited by hand)
  counts as no result: nothing is held on it, the canary is not clean, and the next round runs the pass again. A
  result or baseline record whose time or budget is not a number counts as none as well (router 0.62.0; before, the
  retry check raised in every round).
* **Configuration.** `quality_probes` (path, empty = off, only in `config.yaml`), `quality_min_lost` (1 to 100, default 4)
  and `quality_pass_budget_min` (1 to 240 minutes, default 15), the two numbers editable in the web UI.

### Consequences

* Good, because a version that loses the operator's tool calls or answers stops at the canary, unattended, with the probe
  names and failure kinds that show what changed.
* Good, because noise (A/A) and measurement faults (invalid outcomes) are separated from change, so the gate does not hold
  on a probe that was never stable or never fit the context.
* Good, because the verdict is reproducible: the same probe on the same node gives the same kind of answer.
* Good, because nothing of the probes' content reaches logs, journal, registry or Home Assistant.
* Bad, because the gate is only as good as the probes: it sees nothing the operator did not write down, and a small set
  can only detect a large change (four lost probes per model at least).
* Bad, because the passes take canary time in the night window: three passes per version, each within its budget. A
  window too short for the baseline delays the canary's update to the next night.
* Bad, because requests routed to the canary during a pass share it with the probes; a busy canary skips the pass until
  it is free.
* Bad, because the operator decides what is right: a probe with a wrong expectation fails under both versions and is
  never compared, which hides its fault. The documentation asks for probes that pass today.
* Bad, because an unclear result holds the rollout until the retry succeeds or the operator overrides; the gate prefers
  waiting to passing a version it did not see.
* Bad, because a canary on a held version whose probes changed waits for an override (`no_reference`): there is no
  reference left that the gate trusts.
* Bad, because a pass resets the keep-alive of the models it probes to that of a request and may evict rank-1 models
  until the prewarm after it has loaded them again.

### Confirmation

`test/selftest_quality_gate.py` (in CI) covers the probe file with its rejected cases (unknown keys, bad expectations,
regex that does not compile, duplicate names, missing `think`, filler out of bounds, missing, oversized or broken file)
and the configuration (relative path, canary required, bounds); the deterministic filler and request body; every outcome
code of `judge`, including a wrong expectation that turns red on a right answer and a long-context probe with a too small
context that comes out invalid and not failed; the comparison with the hold rule, A/A noise and invalid runs; the rollout
through `rollout_once` with a fake Ollama: no canary update without a baseline, a baseline that does not fit the window,
the settle time, a clean result, a hold that blocks the follower, budget, changed probes and an unseen model as unclear,
the retry after 12 hours and on a changed budget, a baseline past its budget, passes interrupted by a game or a dropped agent, `no_baseline` also after an unfinished baseline, a busy, OpenAI or non-auto canary; a held version that is no baseline for the next release (a regression that stays holds again, a fix passes), a
version the next release overtook before its pass (compared with the baseline before it), a held result with a model
not compared under a threshold raised afterwards (unclear, tried again), records whose time is not a number, unknown
probe keys of which one is a number, YAML aliases that stand for more values than a probe may hold, `no_reference` and its override, the threshold changed after the comparison, a record broken by hand, no pass during an update, the request keep_alive and the prewarm after the passes; a probe ok twice before and cut or empty at the limit after counts as lost; a window too short for the baseline and a YAML date in a probe are refused; the override with its rejected cases
(no reason, a blank or multi-line or too long reason, another version, nothing held, gate off); and that no prompt or
answer reaches the log, the journal or the registry. With the gate's verdict disabled, the test fails.
