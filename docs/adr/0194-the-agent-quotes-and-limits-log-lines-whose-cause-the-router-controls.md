---
status: proposed
date: 2026-12-14
decision-makers: maintainer
---

# The agent quotes and limits log lines whose cause the router controls

> The agent's counterpart of ADR-0057 (bounded audit volume in the router); TM-14, TM-07. Agent 0.44.2.

## Context and Problem Statement

The agent logs what the router sends it: a refused path, a status message and its text, the state in a heartbeat
answer, the version and file of an update order, a release for an Ollama swap. These values went into the log with `%s`
or `%v`, and several lines were written once per frame or message. A router could therefore write log lines of its own
choosing (a line break in a path starts a new, forged line), write megabytes into one line (a REQ frame's path), and fill
the disk or bury the agent's own lines by repeating a refused request. The Ollama proxy logged its refusals the same way.

## Decision Drivers

* The log must stay readable and bounded whatever the router sends.
* An operator must still see that something happened, and how often.
* Legitimate sequences (pending, then approved; the steps of an update) must not be cut.
* No new configuration.

## Considered Options

1. Quote router-supplied text with `%q` after clipping it to 200 bytes; write lines whose cause the router controls at
   most 10 times per kind and minute, and report the withheld count in the next written line of that kind.
2. Quote only, without a limit.
3. Write such lines at debug level only.
4. One line per kind and interval, as the router's audit lines.

## Decision Outcome

Chosen option 1, because quoting removes forged lines and huge lines, and the per-kind limit bounds volume while keeping
the first lines and the counts.

* `peerText` clips to 200 bytes on a character boundary; the call sites print it with `%q`, which escapes line breaks
  and control characters.
* `Logger.PeerInfof` and `PeerWarnf` take a kind, a fixed name chosen at the call site and never text from the router,
  so the table of kinds is as small as the code. At most 10 lines per kind are written in a minute; the next written line
  of that kind ends with `(N similar lines withheld)`.
* Covered: refused passthrough paths (tunnel and Ollama proxy), refusals at the request limit (ADR-0191), status and
  configuration messages, the heartbeat answer's state, update and Ollama update orders, their failures and progress, and
  ignored swap releases. Errors that end a session quote the router's message; their rate is bounded by the reconnect
  backoff.
* Counters stay exact: `refused_at_limit` counts every refusal at the request limit.

Option 2 still lets a router fill the disk. Option 3 hides refusals an operator needs to see by default. Option 4 would
cut the legitimate status sequence and the steps of an update, which can follow each other within seconds.

### Consequences

* Good, because a router can neither forge agent log lines nor fill the disk through them.
* Bad, because a burst beyond 10 lines a minute is visible only as a count, not line by line.
* Neutral, because the quoting changes how some lines look (values in double quotes).

### Confirmation

`agent/logging_peer_test.go`: 1000 lines of one kind write 10 and the next minute's line reports 990 withheld, while
another kind is unaffected; a line break from the router stays escaped in one line, and a 20 MiB value is clipped to valid
UTF-8. Through a real session, 200 refused requests with a forged line in their path are all answered, write 10 lines,
and none of them starts a line of its own. Before the change each refusal wrote a line with the raw path.
