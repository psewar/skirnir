---
status: proposed
date: 2026-12-14
decision-makers: maintainer
---

# The router's poll counts a node's answer by its HTTP status

> Follows ADR-0191 (the agent's request limit and its 503) and TM-07, TM-08. Router 0.68.2.

## Context and Problem Statement

The router polls nodes whose agent does not push its state: `/api/tags` and `/api/ps` on Ollama, `/v1/models` on an
OpenAI-compatible server. It read the JSON of every answer as the model list, whatever the status. Since agent 0.44.2 a
node at its request limit answers `503` with `{"error":{"reason":"request_limit_on_node"}}` (ADR-0191). That body has no
`models`, so the poll adopted an empty list: the node's models vanished until the next poll, and requests for them got
503 "no node has this model" although the node was only busy. Ollama itself answers 503 when its queue is full. An error
answer with a JSON body (for example Ollama's 500) emptied the list the same way, while one without JSON counted as a
miss. A 2xx answer that was a JSON list or text raised `AttributeError` in the poll; the poll loop swallowed it, so the
node neither counted a miss nor got new state.

## Decision Drivers

* A busy node is there: it must keep its models and must not drift toward offline.
* A node that answers with errors must not keep being offered forever: it counts toward offline as before.
* The case is decided by the status, a fixed field, never by the text of an error (explicit control flow).
* Untrusted node answers (B3) never raise out of the poll.

## Considered Options

1. Count an answer by its status: 2xx with a JSON object is state; 503 keeps the last state and is no miss; any other
   status, or a 2xx that is not a JSON object, is a miss toward offline like a network fault.
2. Treat every non-2xx answer as a miss.
3. Keep the last state on every non-2xx answer.
4. Decide by the refusal's `reason` field.

## Decision Outcome

Chosen option: 1. A 503 means "there, but no capacity now", from the agent's limit and from Ollama's full queue alike;
any other error status means the node does not serve, as a network fault does. Option 2 would take a node offline after
`offline_after_misses` polls at its limit, which also clears its loaded models and planned prewarming, for a state that
passes in seconds. Option 3 would keep offering a node whose upstream fails on every request. Option 4 would cover only
the agent's own refusal, not Ollama's 503, and would read a body the poll does not otherwise need.

The poll also takes from a list only Ollama's entries (a dict with a name), as it does for an agent's report.

### Consequences

* Good: a node at its limit keeps its models and loaded models; its requests fail over (ADR-0191) and return once it
  has capacity.
* Good: an error status from the upstream counts toward offline whether or not its body is JSON.
* Good: no answer of a node raises out of `poll_node`; callers that await it directly get no exception.
* Bad: a node that answers 503 on every poll keeps its last state indefinitely; its requests still fail over, and the
  agent's own reports (when it pushes) replace the state as before.

### Confirmation

`test/selftest_poll_answers.py` drives `poll_node` with 503 on each list, another error status, 2xx answers that are not
objects and lists with foreign entries; every case fails against router 0.68.1.
