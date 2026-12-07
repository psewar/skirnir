---
status: proposed
date: 2026-12-07
decision-makers: maintainer
---

# Tier selection skips tiers too small for the prompt

> Extends [ADR-0003](0003-roles-with-ranked-tiers-as-model-names.md) (roles with ranked tiers) and
> [ADR-0108](0108-one-pure-node-assessment-for-selection-and-explanation.md) (one assessment for selection and
> explanation); the new reason code follows [ADR-0024](0024-refusals-carry-a-reason-code.md). Uses the estimate of
> `context_check.py` and the tier sizes of [ADR-0156](0156-every-role-tier-names-its-context-size.md).

## Context and Problem Statement

The scheduler chose a tier by node state alone: `candidates_for` and `choose` used only
`ctx = min(client num_ctx, tier num_ctx)` and never looked at the prompt. The prompt was estimated afterwards, for the tier
already chosen (`context_check.before_request`), and after the answer the router could only log `context_truncated`
when Ollama had received less than was sent. Ollama does not refuse a prompt longer than `num_ctx`: its chat layer drops
whole messages from the front and answers normally.

A common layout is a first tier with a large context (for example 196k tokens) and fallback tiers with 16k to 65k. When
the first model is busy (a game on its node, no VRAM, an open breaker, the interactive fallback, warm-first picking a
loaded smaller model), a long agent conversation goes to a fallback and silently loses its beginning: the system prompt,
the task, the first tool results. The client cannot tell. The context manager does not help here: it only fits explicit
managed sessions, and ordinary clients do not use them.

## Decision Drivers

* A prompt is never cut silently by a tier the router chose. A refusal or a wait is better than an answer to a
  conversation the model never saw in full.
* A tier that can hold the prompt is still used; only tiers that cannot are left out.
* Existing configurations behave exactly as before (AGENTS.md: new options default to off).
* No tokenizer, no extra round trip to a node per request: the router already has an estimate, measured against real
  agent texts.
* Selection and explanation agree (ADR-0108): a client that gets 503 learns that a tier was too small, with numbers.
* The refusal is a fact with a fixed code, not a message to parse (AGENTS.md: explicit control flow).

## Considered Options

* **Estimate before the selection, skip tiers too small, refuse when none fits** (switchable globally and per role).
* **Fit every conversation to the chosen tier** (compaction as the context manager does for managed sessions). Rejected:
  it changes what the model sees without the client asking, needs a summary model or rules per client, and the managed
  session path already offers it to clients that opt in.
* **Larger `num_ctx` for the fallback tiers.** Rejected: the context ladder exists because the large contexts do not fit
  into VRAM next to other models; it moves the problem, it does not close it.
* **Exact token counts from the node** (tokenize on the node before choosing). Rejected for now: one more request to a
  node per inference request, before the router even knows which node; Ollama has no stable tokenize endpoint, and the
  tokenizer differs per tier. The estimate's error is bounded and documented.
* **Keep warning after the fact** (`context_truncated`). Rejected as the only measure: it reports the damage, it does
  not prevent it.
* **Use OpenAI's code `context_length_exceeded`** for the refusal. Not chosen: the router's codes are one vocabulary
  across all API forms (ADR-0024); a mapping in the OpenAI form can follow if a client needs it.

## Decision Outcome

Chosen option: "Estimate before the selection, skip tiers too small, refuse when none fits", because it prevents the
silent truncation where it happens, keeps every tier that can hold the request, and costs one estimate per long request.

* **Measure once.** `proxy._prepare` computes `req.context_need` with `context_check.fit_need` on the final body (after
  memory recall) and the final tier list (canary, cloud order): the estimated prompt tokens (same estimator as the
  context check: digits one token each, the rest UTF-8 bytes / 3.5; images do not count) plus a reserve for the answer.
  The cheap upper bound comes first: if it plus the reserve fits the smallest tier, there is no need and nothing is
  checked, as for most requests.
* **Reserve.** The request's positive `num_predict` (OpenAI `max_tokens`, Anthropic `max_tokens` arrive as it), at most
  `max_output_reserve_tokens` (default 8192); without one, or with -1/-2, `output_reserve_tokens` (default 2048). The cap
  keeps clients that always send a large `max_tokens` (32000) from losing every smaller tier for a short prompt.
* **A tier's context.** The tier's `num_ctx`, lowered by the request's own `num_ctx` on a local tier (as the scheduler's
  `ctx`). A cloud tier never receives `num_ctx`; its `num_ctx` is the provider's context (ADR-0156), and the client's
  value does not shrink it.
* **Skip.** `scheduler.choose` skips a tier whose context cannot hold prompt plus reserve before any node is judged; the
  routing record's `skipped` carries it with reason `context_too_large` and the numbers. A cloud tier with enough context
  stays eligible. `probe_breakers` does not probe the nodes of a skipped tier, and the request waits for a loading
  model or wakes a node only for tiers that can hold it.
* **Refuse when no tier fits.** If no tier the request may use (after `tier_blocked`: capabilities, `min_context`, cloud
  guards) can hold it, the router answers **400** with code `context_too_large` at once, in the client's error form
  (Ollama `code`, OpenAI `error.code`, Anthropic `error.skirnir.code` with type `invalid_request_error`), with one blocker
  per tier, no `Retry-After` (waiting does not help) and a text naming prompt, reserve and the largest context. Journal
  event `context_too_large`; metric `skirnir_context_fit_total{role, outcome}` with `refused`.
* **Explain a 503.** When a tier that could hold the request exists but cannot serve now (the big model busy),
  `blockers()` adds one entry per tier too small (`code: context_too_large`, `node: null`, prompt and reserve tokens);
  the overall code comes from the tiers that could hold the request (for example `gpu_busy` with `Retry-After`), and the
  detail text names the skipped tiers. Only when nothing else is left is the code `context_too_large`. Metric outcome
  `unavailable`; a request served after skipping a tier counts as `skipped`.
* **Left alone.** Managed sessions (the context manager fits their history to the chosen tier), embeddings (no prompt the
  estimate reads), requests for a concrete model, and the views without a request (availability, Home Assistant,
  `/metrics`). The context check after the answer stays as it is.
* **Configuration.** `modes.context_fit: {enabled: false, output_reserve_tokens: 2048, max_output_reserve_tokens: 8192}`,
  editable in the web UI; `roles.<r>.context_fit: true | false` overrides `enabled` for one role (empty = global), like
  `latency_first` overrides `warm_first`. Default off: nothing changes for an existing configuration.

### Consequences

* Good, because a long conversation no longer loses its beginning on a fallback tier without anyone knowing; it waits for
  the tier that holds it, goes to a cloud tier that holds it, or is refused with the numbers.
* Good, because the client can act on the refusal (shorten or compact its history) instead of trusting a wrong answer.
* Good, because tiers that can hold the request keep serving it; the check costs nothing for short prompts.
* Bad, because the estimate is not exact: measured against real agent texts the real count was up to 1.26 times the
  estimate, and whitespace-heavy texts were overestimated (down to 0.46). Near the boundary a tier can be skipped that
  would have fitted, or used although it truncates a little; the reserve is the margin. The context check after the
  answer still reports a truncation.
* Bad, because images do not count: a vision request with large images can still exceed a tier's context. Their cost
  depends on the model and is not in the bytes.
* Bad, because text a role appends per model (`system_append`, ADR-0094) is not counted; it is at most 8000 characters.
* Bad, because a client that relied on Ollama's truncation (sending its whole history and a small `num_ctx`) gets 400
  for long histories once the role has context fit on. That is the point, but it is a behaviour change for that role.
* Bad, because thinking and long answers beyond the reserve can still make Ollama shift its context; the reserve covers
  the usual answer, not every one.

### Confirmation

`test/selftest_context_tiers.py` (in CI): the fitting tier is chosen and a too-small tier is skipped, also when it is the
warm one; the boundary (prompt plus reserve equal to the context); no tier fits gives the 400 refusal with journal event
and metric, through the whole request path in the Ollama, OpenAI and Anthropic error forms; a busy big tier gives a 503
whose code comes from that tier and whose blockers and detail name the skipped tiers; `probe_breakers`, waiting and
waking leave the skipped tiers alone; images do not count; the reserve follows `num_predict` with its cap; a cloud tier
with enough context stays eligible and is not capped by the client's `num_ctx`, one too small is skipped, a blocked one
does not count; managed sessions, embeddings and concrete models are left alone; the default configuration has context
fit off everywhere, the per-role override works both ways, and invalid values are refused.
