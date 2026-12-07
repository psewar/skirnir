---
status: proposed
date: 2026-12-07
decision-makers: maintainer (proposed by Claude)
---

# The agent reports an allowlist of its Ollama child's runtime settings

> Extends the heartbeat of the versioned protocol ([ADR-0107](0107-versioned-router-agent-protocol-with-a-written-specification.md))
> and the posture report ([ADR-0064](0064-report-the-security-posture-as-facts.md)). Values are checked like the other
> heartbeat facts ([ADR-0137](0137-the-router-uses-only-plausible-gpu-numbers-from-an-agent.md)); threat: TM-07.
> Companion of [ADR-0160](0160-the-router-reports-each-loaded-models-share-in-system-ram.md), which shows the effect.

## Context and Problem Statement

How much memory a loaded model needs depends on settings Ollama reads from its environment, not only on the model and
the context the router asks for. Ollama 0.40.21 took `OLLAMA_NUM_PARALLEL=2` literally, gave each of the two slots the
full 196k context, doubled the KV cache and pushed a 27B model into system RAM. The router saw the spill (ADR-0159, and
per answer with ADR-0160) but not its cause: the environment of the Ollama process lives on the node, in the agent's
`children[].env` or in the variables of the account the child runs as. An operator had to log on to the node to find it.

## Decision Drivers

* The router names the cause next to the effect, per node, without a login on the node.
* Nothing but these settings leaves the node: an environment can hold tokens, paths and host names.
* State as a fact: absent when the agent cannot tell, never a guessed default.
* The router treats the values as untrusted input from an approved agent.
* An operator who reads the posture report at the start sees configuration facts in one place.

## Considered Options

* **The agent reports the values of a fixed list of variables (`OLLAMA_NUM_PARALLEL`, `OLLAMA_KV_CACHE_TYPE`,
  `OLLAMA_FLASH_ATTENTION`, `OLLAMA_CONTEXT_LENGTH`) from the environment its Ollama child really started with, as the
  heartbeat field `ollama_env`; the router shows them per node and adds a posture finding.**
* Report them once in the facts at login. Rejected: the facts go out before the supervisor has started Ollama, and on
  Windows the child's environment comes from the LOCAL SERVICE token (ADR-0088), known only at the start.
* Report the whole environment, or every `OLLAMA_*` variable. Rejected: secrets and paths would leave the node, and the
  router would have to filter what the agent should never have sent.
* Ask Ollama for its settings. Rejected: Ollama has no endpoint for its effective configuration; its log line at start
  is text, and parsing it would make error-text-like output a control signal.
* A new problem record (Home Assistant, metrics). Not now: a parallel setting is not wrong in itself (a small model with a
  small context profits from it); the effect has its own problems (`ram_spill`, `ollama_update_spill`).

## Decision Outcome

Chosen option: the first, because it reports what the child process got, keeps the allowlist in the agent's type and in
the schema, and puts the cause where the operator already reads configuration facts.

* **Agent (0.39.0).** At every start of an Ollama child (`ollama`/`ollama.exe`) the supervisor records the four values
  from the environment it passes to the process: the account's environment with the child's `children[].env` over it; of
  two entries for a name the last counts, and on Windows names are case-insensitive, as `os/exec` and Windows treat
  them. The struct `OllamaEnv` is the allowlist. A name set empty or not set is absent; a value is cut to 64 characters.
  The heartbeat carries `ollama_env` for the child that serves the node (the one `OllamaUpdater` manages: the first
  enabled Ollama child, or the standby with `tunnel.upstream_fallback`), from its last start, also while it is held for an
  update. Absent when Ollama is not a child or has not started yet.
* **Protocol.** `heartbeat.schema.json` gains `ollama_env` (object, the four names, string values of at most 64
  characters, `additionalProperties: false`), since agent 0.39.0. Older routers ignore it; with older agents the router
  shows `null`.
* **Router (0.50.0).** `poll.note_ollama_env` keeps only the listed names with printable string values of at most 64
  characters; anything else is dropped and named `ollama_env` in `implausible_fields`. The node view shows `ollama_env`
  (`null` = unknown, `{}` = nothing set) and `posture`, the findings below.
* **Posture.** `posture.node_findings` reports `ollama_parallel_large_context` (severity info, risk `performance`) once
  per node whose `OLLAMA_NUM_PARALLEL`, read as Ollama reads it (spaces and quotes stripped, whole number), is above 1
  while the node has the model of a local role tier with `num_ctx` of at least 32768 tokens. It names the largest such
  tier and the next step (`OLLAMA_NUM_PARALLEL=1` in the child's env, or a smaller `num_ctx`). An unset or non-numeric
  value claims nothing: Ollama's default differs between versions. The router checks with every heartbeat (the
  configuration can change), logs a new finding once in the format of the start's posture lines and logs when it is
  gone. The start and `router.py --posture` have no agent reports and are unchanged.

### Consequences

* Good, because the cause of a spill is visible per node, next to the spill, without a login on the node.
* Good, because only four named values leave the node, cut and checked on both sides.
* Bad, because a setting outside the list stays invisible (for example `OLLAMA_MAX_LOADED_MODELS`); a new name needs an
  agent release, a schema change and a router change, like any protocol field.
* Bad, because Ollama started by other means (tray app, own service) reports nothing; the router shows `null`, not a guess.
* Bad, because a compromised agent can report false settings; they only change what the operator reads (view, log), not
  routing.
* Neutral: the posture report gets a finding that is not a security risk; its risk field says `performance`.

### Confirmation

`agent/ollamaenv_test.go` (Linux and Windows CI): only the four names, the last entry wins, case-insensitive names only
where the platform folds them, values cut to the schema length, a real child start through the supervisor records the
child's env over the account's and nothing for a non-Ollama child, and the heartbeat carries the field only when known.
`agent/protocol_conformance_test.go` and `test/selftest_protocol.py` keep the agent, the router and the schema in step.
`test/selftest_ollama_env.py` (in CI): kept and rejected names and values, unknown versus nothing set, the finding with its
threshold and every rejected case (one slot, unset, not a number, small context, model not on the node, cloud tier), the
value read as Ollama reads it, and the log line once per change. Without the change the new tests fail.
