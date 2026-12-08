---
status: proposed
date: 2026-12-08
decision-makers: maintainer
---

# A failed answer is retried once on a later tier

> Extends [ADR-0003](0003-roles-with-ranked-tiers-as-model-names.md) (roles with ranked tiers); the verdict is reported as
> a fact ([ADR-0022](0022-components-report-state-as-facts.md)). Switched like context fit
> ([ADR-0160](0160-tier-selection-skips-tiers-too-small-for-the-prompt.md)): globally and per role, off by default.

## Context and Problem Statement

The router moves to the next candidate only when a node fails before the first byte: a connection error, 5xx or 404
(`proxy._failed_before_first_byte`). An answer the node delivered with status 200 goes to the client as it is, even
when it is of no use:

* **empty**: no text, no tool call. A model that thinks without showing it (thinking hidden, or `think: false` on a
  model that thinks anyway) can spend the whole token limit on thinking; Ollama drops the thinking text and the client
  gets `""` with `done_reason: length`. The test bench saw this with a small reasoning model.
* **only thinking**: the thinking text arrives, the answer text does not.
* **a lost tool call**: tools were offered, the model wrote a call as text in a dialect the tool call rescue cannot
  extract. The router logs `toolcall_lost`; the client gets text instead of a call.

A voice assistant speaks nothing, an agent stops or loops. The router knows the role's other tiers and could ask one of
them, but it only wrote the case to the log.

## Decision Drivers

* A client that does not stream should get a usable answer when the role has another model that can give one.
* The cost is bounded: at most one more attempt per request, only when the first answer failed.
* Nothing already sent can be taken back: streamed answers are out of reach.
* Answers that are persisted (memory retain, managed sessions) are not produced twice.
* The verdict and the retry are facts in the answer, the journal and the metrics (ADR-0022), not only log lines.
* Existing configurations behave exactly as before (AGENTS.md: new options default to off).

## Considered Options

* **Retry once on a later tier with another model, for answers that are not streamed** (switchable globally and per
  role).
* **Retry on the same tier.** Rejected: the same model with the same prompt and limits mostly fails the same way (the
  hidden thinking uses the token limit again); it doubles the cost for little gain.
* **Buffer streamed answers to judge them before sending.** Rejected: it removes what streaming is for (the first token
  early), and with keep-alive the headers are already out before the node answers.
* **Change the request for the retry** (raise `num_predict`, turn thinking off). Rejected: it changes what the client
  asked for, and the right change depends on the model.
* **Count failed answers into the model's error rate or breaker.** Rejected for now: a model that answers is not a
  broken node, and it would change the routing of every later request. A separate decision if the numbers ask for it.
* **Leave it to the client.** Rejected as the only measure: many clients take an empty answer as the answer, and only
  the router knows which other models the role has.

## Decision Outcome

Chosen option: "Retry once on a later tier with another model, for answers that are not streamed", because it turns the
failure into an answer from the role's next model where that is possible, costs nothing when the first answer is good,
and leaves streams and persisted answers alone.

* **Which answers are judged.** Requests to a role (not to a concrete model) on `/api/chat` and `/api/generate`, also in
  the OpenAI and Anthropic forms that arrive as them, that are not streamed, with the role's `answer_retry` on, and
  without memory retain or a managed session. On Ollama nodes, OpenAI-compatible nodes and cloud tiers alike; the
  answer is judged in the native form before it is translated for the client. Not judged: a request without messages or
  prompt (Ollama's load and unload calls), `done_reason` `load` or `unload`, `num_predict: 0`.
* **Verdict** (`answer_check.verdict`, fixed codes): `empty` (no text after trimming whitespace, no tool call, no
  thinking), `thinking_only` (no text, no tool call, thinking present), `toolcall_lost` (tools offered, no tool call,
  and the tool call rescue judged the text a call it could not extract; Ollama nodes with the rescue on, as the existing
  `toolcall_lost` log).
* **Retry.** Once per request. The next candidate comes only from tiers after the failed one whose model differs from the
  failed model; the routing record's `skipped` lists the others with reason `answer_retry`. The node that answered is
  healthy, so every node is eligible again; the breaker is not touched and the first attempt counts as delivered
  (`outcome: ok`). Nothing is woken for a retry; waiting for a slot or a loading model stays within the request's
  admission deadline.
* **What the client gets.** The retry's answer, also when it fails too (no second retry). If no later tier can serve
  (no candidate, deadline reached) or the retry ends in an error status, the first answer goes back: a failed answer is
  still better than an error the client did not cause.
* **Facts.** Header `X-Skirnir-Answer-Check: <code>` on every answer the router judged failed; header
  `X-Skirnir-Retry: <code>` on the answer of a retry (the code of the answer it replaces); the same as `answer_check`
  and `retry` in the `routing` block. Journal event `answer_retry` once per retried request with the code, the failed
  tier, model and node, and the result: `retried` (the retry answered), `bad_again` (it answered and failed too),
  `no_tier` (no later tier could serve), `retry_failed` (the retry ended in an error status). Metric
  `skirnir_answer_retry_total{role, reason, result}`.
* **Configuration.** `modes.answer_retry: false`, editable in the web UI; `roles.<r>.answer_retry: true | false`
  overrides it for one role (empty = global), like `context_fit`. Off: nothing is judged, nothing changes.

### Consequences

* Good, because an empty answer, a bare thinking trace or a lost tool call from one model becomes an answer from the
  role's next model where one is available, without the client doing anything.
* Good, because every retry is visible: in the answer's headers, the journal and the metric, with a fixed code.
* Good, because a good first answer costs nothing extra, and a retry never replaces an answer by an error.
* Bad, because a failed answer costs up to twice the time and tokens (and money on a cloud tier) of a single attempt.
* Bad, because streamed answers are not covered, and many agent clients stream.
* Bad, because the verdict is a rule, not an understanding: a model that legitimately says nothing is retried, and a
  lost tool call is recognised only where the tool call rescue's pattern sees one.
* Bad, because a batch request may wait up to its admission deadline for the later tier before its first answer goes
  back.

### Confirmation

`test/selftest_answer_retry.py` (in CI): the verdict for each code and for the answers it must leave alone (text, tool
call, load and unload, no prompt, `num_predict: 0`, embeddings); through the whole request path an empty answer, a bare
thinking trace and a lost tool call are retried once on the later tier with another model, on the same node too, with
headers, routing block, `skipped`, journal and metric; a failing retry is not retried again; no later tier and a retry
ending in an error give back the first answer; streamed requests, concrete models, memory retain and the default
configuration are left alone; the per-role override works both ways and invalid values are refused.
