---
status: proposed
date: 2026-12-14
decision-makers: maintainer
---

# A relayed stream that ends before its final chunk is an error

> The end of a stream is reported as a fact ([ADR-0022](0022-components-report-state-as-facts.md)), through the response
> shapes' error events ([ADR-0120](0120-response-shapes-share-a-base-class-with-default-methods.md)). Streamed answers
> stay outside the answer retry ([ADR-0169](0169-a-failed-answer-is-retried-once-on-a-later-tier.md)). Router 0.72.0.

## Context and Problem Statement

The router relays streamed answers from three kinds of upstream: an Ollama node (NDJSON, the last line has
`"done": true`), an OpenAI-compatible node and a cloud provider (SSE, translated into Ollama chunks by a generator in
`cloud.py`). Until router 0.71 none of these paths checked that the answer was complete:

* An Ollama stream whose body ended without the done chunk (the node or its agent stopped, the tunnel ended the
  stream) got the client format's normal tail: `data: [DONE]` for OpenAI clients, `message_delta` and `message_stop`
  for Anthropic clients, nothing for Ollama clients. The outcome was `ok`, the decision journal and the metrics counted a
  success, and the client could not tell that the answer was cut off.
* A connection that failed while the body was read raised out of the relay. The native format ended the handler with
  an HTTP 502 exception after the stream had already begun (the asymmetry ADR-0120 recorded); that status cannot reach
  the client any more, and in the self-test the client was left waiting for the end of the body, even when the done
  chunk had already arrived. The outcome stayed unset (`aborted`) and the breaker never heard of it.
* The translated backends appended a final chunk whenever the provider's SSE body ended, with or without `[DONE]`,
  `finish_reason`, `message_stop` or `stop_reason`. A cut answer looked complete, and a managed turn on an
  OpenAI-compatible node committed it to the session store.
* The provider's request is sent on the generator's first read, so a refused connection on a streamed cloud request
  raised there too: the client got HTTP 502 instead of the next candidate.

Newer Ollama client libraries treat a stream that ends before its done chunk as an error. The router should report the
same as a fact, in every client format, instead of hiding it behind a clean ending.

## Decision Drivers

* A client must be able to tell a complete answer from a cut one, in its own format.
* The journal, the metrics and the perf statistics count what happened; a cut answer is not a success.
* A managed turn never commits an incomplete answer.
* Expected conditions are values, exceptions are caught only at the network boundary (AGENTS.md).
* Complete streams, keep-alive pings and the native format's bytes stay exactly as they were.
* Lenient where providers legitimately differ, strict where nothing can be known.

## Considered Options

1. Keep relaying the normal tail (status quo). Rejected: a cut answer is indistinguishable from a complete one.
2. Let each response shape decide in its `tail()` whether the answer was complete (the Responses shape already did
   this, ADR-0189). Rejected as the only measure: the shape writes bytes, it does not know the outcome, the breaker or
   the managed commit, so the request still counted as `ok`.
3. **Chosen: the relay knows whether the upstream's final chunk arrived; a stream without it is a cut, reported as an
   error everywhere.**
4. Retry or resume a cut stream on another tier. Rejected: see "Streamed answers are not retried" below.
5. Let the generators raise for a cut stream. Rejected: an expected condition, so a value; only network faults are
   exceptions, and they become values at the read boundary.

## Decision Outcome

Chosen option 3.

* **The end is a fact.** For an Ollama node the stream is complete when a chunk with `done` arrived, or when Ollama's
  own error line arrived (its last line, already reported as `stream_error`). For the translated backends the generator
  decides: OpenAI-compatible SSE is complete with `data: [DONE]` or a `finish_reason` (some servers send no `[DONE]`; a
  finish reason means the model ended its answer), Anthropic SSE with `message_stop` or a `stop_reason` (nothing is
  read after `message_stop`). Otherwise the generator yields a `stream_end.StreamCut` (kind `incomplete`) in place of
  the final chunk.
* **Network faults become values at one boundary.** `stream_end.guarded` reads the upstream body (Ollama lines, the
  managed reader, the generators) and turns `ClientError`, `TimeoutError` and `OSError` into a `StreamCut` (kind
  `dropped`, or `timeout` when the request's time ran out; the log names the error's class, never its text). Faults of
  the consumer, such as a write to a client that went away, do not pass through it. A fault after the done chunk (a
  chunked body without its terminator) loses nothing: the answer stands.
* **After the first byte a cut is an error.** The relay (`_stream_cut`) sets the outcome `error` (`timeout` for kind
  `timeout`, as before the first byte), writes a warning log line and the journal event `stream_cut` (node, model,
  role, client, request id, `reason` = kind, `fault` = error class), and ends the client's stream with its format's
  error event through `_end_with_error(502, "upstream <node>: <fixed text>")`: Ollama clients get an
  `{"error": ...}` line as Ollama itself writes one, OpenAI clients an error object without `[DONE]`, Anthropic clients
  `event: error` without `message_stop`, Responses clients `error` and `response.failed`. The format's normal tail is
  not written, and a managed turn does not reach its commit. Neither log nor journal carries response text, so a
  context-sensitive request needs no redaction there.
* **Before the first byte a cut is a failed candidate.** On the translated paths nothing reaches the client until the
  first chunk; a cut there (a refused connection, an empty body) is handled like any error before the first byte: the
  breaker counts it and the route loop takes the next candidate. The Ollama path opens the client's stream as soon as
  the node's headers arrive, so even an empty body is after the first byte there.
* **The breaker counts a cut.** A node that stops sending or a connection that drops is a node or network fault, like a
  failed connection before the first byte, so `breaker_fail` counts it (reason `stream <kind>`). Ollama's error line
  stays outside the breaker: the node works, the model's output was broken.
* **Streamed answers are not retried.** The answer retry of ADR-0169 judges an answer before anything of it is sent. A
  stream that is cut has already delivered part of the answer, which the client may have shown, spoken or acted on;
  the router cannot take those bytes back, and a second answer from another model could not be spliced onto the first
  without duplicated or contradictory text. The client learns that the answer failed and decides whether to ask again.
* `reports_abort_in_stream` keeps its meaning for the faults the relay still catches outside the body read; for a cut
  while the body is read, every format now gets its error event. That retires the native format's asymmetry ADR-0120
  recorded, for this case.

### Consequences

* Good, because a cut answer is visible to the client in its own format, to the journal (`stream_cut`), to the metrics
  (`requests_total{outcome="error"}`) and to the perf statistics, instead of counting as a success.
* Good, because a managed turn on any node kind keeps an incomplete answer out of the session store, and memory retain
  skips it (it retains only `ok` answers).
* Good, because a node whose streams keep breaking opens its breaker and stops being chosen for a while.
* Good, because a refused connection on a streamed cloud or OpenAI-compatible request now falls over to the next
  candidate instead of ending with HTTP 502.
* Bad, because a provider that ends its SSE body without `[DONE]` and without any `finish_reason` (not seen in the
  supported providers and servers) now produces an error instead of an answer.
* Bad, because Ollama clients now see an error line after a cut where the body used to end without one (or not end);
  a client that took whatever arrived as the answer now gets an explicit error.
* Neutral, because three cuts within the breaker window open it like three failed connections; a node that is merely
  slow and hits the request timeout mid-stream counts too, as it already did before the first byte.

### Confirmation

`test/selftest_stream_truncation.py` (in CI) checks the read boundary (a dropped connection, a timeout, a broken tunnel
stream, and that a consumer's fault is not swallowed), the generators (OpenAI-compatible SSE without `[DONE]` and
`finish_reason`, with only one of them, a fault mid-body and after the finish reason; Anthropic SSE without
`message_stop` and `stop_reason`, with each, and a fault after `message_stop`), and the router app against a synthetic
Ollama upstream: a stream without done and a dropped connection end with the error event of the Ollama, OpenAI,
Anthropic and Responses formats, outcome `error`, journal `stream_cut` and one breaker failure; a complete stream ends
with each format's tail and outcome `ok`; a drop after the done chunk loses nothing; Ollama's error line stays a single
error outside the breaker; on the cloud path a cut after the first chunk ends with the error event and a cut before it
goes to the next candidate. `test/selftest_context.py` checks that a managed turn on an OpenAI-compatible node does not
commit an answer whose SSE ended without its end, and commits a complete one. The wire tests and the managed test fail
against router 0.70.0.

## More Information

`router/skirnir_router/stream_end.py` holds the cut value, its kinds and the boundary; `proxy._Relay._complete_stream`,
`_cloud_stream` and `_stream_cut` use it; `cloud._sse` reports `[DONE]` through a flag the generator checks. The request
handling is described in [design/routing-algorithm.md](../../design/routing-algorithm.md#a-stream-that-ends-before-its-final-chunk-router-0720-adr-0201).
