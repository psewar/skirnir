# Ollama updates through the router

> Decisions (why): [ADR-0021](../docs/adr/0021-ollama-as-agent-child-updated-through-the-router.md) (Ollama as an agent
> child, updated through the router), [ADR-0073](../docs/adr/0073-close-router-paths-to-host-privileges.md) (no
> downgrades), [ADR-0117](../docs/adr/0117-waking-nodes-and-fetching-ollama-releases-go-through-replaceable-sources.md) and
> [ADR-0124](../docs/adr/0124-wake-webhooks-and-release-documents-follow-the-cloud-transport-rules.md) (release source), [ADR-0159](../docs/adr/0159-a-new-ram-spill-after-an-ollama-version-change-holds-the-rollout.md)
> (spill gate). Operator view: [docs/operations.md](../docs/operations.md#ollama-updates).

Code: `router/skirnir_router/ollamaupdate.py`; the agent side is `agent/ollamaupdate.go`.

## Flow

1. **Version check.** Every `check_interval_h` the router reads the latest release from the release source and keeps
   it in `LATEST` (persisted as `ollama-latest.json`).
2. **Order.** UI button or rollout loop: the node is approved, connected, free, managed (`ollama_managed`), and its
   agent can update. The router sends `ollama-update` with version and expected hash; the agent downloads from its own
   source, checks the hash, reports `ready`, the router drains the node and releases the swap.
3. **Done.** The version reported by heartbeat or poll equals the target (`note_version`); the router prewarms once.
4. **Rollout loop** (every 60 s, only inside the night window, one order per round): nodes with the policy
   `ollama_auto_update` whose version is older than `LATEST`. The canary goes first; the others wait until
   `canary_clean()`.

## Spill gate (ADR-0159)

Facts per registry entry, written by the router only:

| Field | Content |
|---|---|
| `ollama_spill` | `{version, models: {model: {last, max, ts}}}`: GiB in system RAM per model observed loaded under the running version, while the node was free; at most 64 models |
| `ollama_spill_baseline` | the `ollama_spill` record of the version the node left, plus `until`; absent when nothing was observed under it |

```
apply_ollama_state (poll or agent report)
  └─ note_spill(node)          node has a GPU, is free, has loaded models -> update ollama_spill[version]
note_version(node, v)          version changed -> shift_spill_baseline: ollama_spill -> ollama_spill_baseline
spill_regression(entry)        last(model, now) >= max(model, baseline, 0 if absent) + spill_gate_gib
holds_rollout(entry)           only the canary (none configured -> nobody)
rollout_hold(LATEST)           approved nodes on LATEST with a regression whose evidence holds the rollout
rollout_once                   hold non-empty -> no order this round
canary_clean                   ... and the canary has no regression
problems()                     ollama_update_spill per (node, model) with holds_rollout; ollama_rollout_held once
status_view / update_view      hold, spill_gate_gib / spill_regression, spill_baseline_version
```

Properties:

- The regression is computed from stored observations each time it is asked for; there is no separate latch. It stays
  while a model is unloaded (its `last` keeps the value) and clears when the model loads again without the extra RAM.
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
- The GiB come from `/api/ps` entries that passed `poll.plausible_ps` (router 0.50.0,
  [ADR-0160](../docs/adr/0160-the-router-reports-each-loaded-models-share-in-system-ram.md)); an implausible `size` or
  `size_vram` makes a model's share unknown, which counts as no spill. The likely cause of a regression, the child's
  `OLLAMA_NUM_PARALLEL` and related settings, is in the node view since agent 0.39.0
  ([ADR-0161](../docs/adr/0161-the-agent-reports-an-allowlist-of-its-ollama-childs-runtime-settings.md)).
