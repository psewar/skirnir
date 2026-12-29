---
status: accepted
date: 2026-12-29
decision-makers: maintainer (asked for the fix; proposed by Claude)
---

# A prewarm skipped under memory pressure is made up for afterwards

> Extends [ADR-0004](0004-busy-detection-is-a-first-class-scheduler-input.md) (prewarm after a game). Test:
> `test/selftest_prewarm_after_memory_pressure.py`.

## Context and Problem Statement

When a node turns free after a game, the router prewarms the rank-1 models after `modes.prewarm.free_delay_s`. Under memory
pressure it skips that prewarm, because loading would fill the main memory further. Right after a game, memory is often
short for a few minutes, so the two meet.

The skipped prewarm was then forgotten. The end of memory pressure changes no node state, so nothing planned it again, and
the residency rule only acts when another model is loaded. The node stayed free and empty until a request came, and that
request waited for the whole cold load, for a large model tens of seconds.

A prewarm skipped because of a game that was still being judged is already noted and made up for (router 0.8.8).

## Decision Drivers

* The first request after a game should find the model loaded.
* No loading while memory is short, and no loading back and forth when free memory swings around the limit.
* No new configuration key.

## Considered Options

1. **Note the skipped prewarm and plan it again when the pressure ends**, after the same delay as for a freed node.
2. **Plan it again at once when the pressure ends.**
3. **Let the residency rule also act on an empty node.**

## Decision Outcome

Chosen option: 1, because it extends the existing note for games by a second reason and keeps every check of `prewarm`.

* `Node.prewarm_skipped` holds the reason as a fact: empty, `game` or `memory_pressure`. It replaces the flag
  `prewarm_after_game`.
* When the node is free, the pressure is over and no game blocks, `evaluate` clears the note and plans one prewarm with the
  reason `memory_ok` after `modes.prewarm.free_delay_s`. The prewarm checks everything again after the delay; if pressure
  has returned, it is skipped and noted again.
* If the node turned busy or went offline in between, the note is dropped: the next free or online plans its own prewarm.
* A prewarm of the residency rule is not noted. The rule asks again every `residency_check_s`, and only while the model that
  displaced the rank-1 model is unused.

### Consequences

* Good, because the model is loaded again soon after the memory is free, without waiting for a request.
* Good, because swinging free memory causes at most one attempt per delay, and an attempt under pressure loads nothing.
* Bad, because on a node whose memory stays just below the limit the model stays unloaded, as before.

### Security

No new endpoint, configuration key or data. A node's report could already end memory pressure and turn the node free; it can
now cause one prewarm of the roles' own rank-1 models, as turning free already does.

### Confirmation

`test/selftest_prewarm_after_memory_pressure.py` (in CI) covers the case, the single attempt, pressure returning during the
delay, the residency rule, busy and offline in between, a game that still blocks, and the way from the agent's figures to
the plan. Without the change it fails.

## Pros and Cons of the Options

### 2. Plan it again at once

* Good, because the model is back sooner.
* Bad, because free memory swings right after a game; a load would start in a gap of a second.

### 3. Let the residency rule act on an empty node

* Good, because it would cover any reason for an empty node.
* Bad, because it would also load models that an operator or a client unloaded on purpose.
