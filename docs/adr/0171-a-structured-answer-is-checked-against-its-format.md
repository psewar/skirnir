---
status: proposed
date: 2026-12-08
decision-makers: maintainer
---

# A structured answer is checked against its format

> Extends [ADR-0169](0169-a-failed-answer-is-retried-once-on-a-later-tier.md) (answer retry) by one code. The verdict is
> reported as a fact ([ADR-0022](0022-components-report-state-as-facts.md)). It is switched with the answer retry:
> globally and per role, off by default.

## Context and Problem Statement

A client asks for structured output with `format: "json"` or a JSON Schema in `format` (native API). On `/v1` it uses
`response_format` (`json_object` or `json_schema`), which the router translates to `format`. The router passes the format
on to Ollama, to an OpenAI-compatible node or to a cloud provider. It does not look at the answer.

Ollama enforces a schema with a grammar, but not every target does:
* a cloud provider or an OpenAI-compatible server may ignore the schema, or support only part of it;
* a model can wrap the JSON in a code fence or add a sentence before it;
* a field can be missing.

The client's parser then fails. The router knew what was asked and had another tier that could answer.

## Decision Drivers

* A client that does not stream should get JSON it can parse when the role has another model that can give it.
* No false alarm: an answer must never count as failed because the router misread the schema.
* The client's schema is untrusted input. Checking it must stay cheap whatever it contains (TM-08).
* No new dependency in the router (ADR-0074 locks; the image ships the same program files as the install).
* The retry machinery, its bounds and its facts stay as in ADR-0169.

## Considered Options

* **A new answer check code `format_invalid`, judged by a bounded check of a known subset of JSON Schema**: rules the
  router does not know are not judged.
* A full JSON Schema validator (the `jsonschema` package).
* Check only that the text is JSON, and ignore the schema.
* Repair the answer: strip code fences, cut the text down to the first JSON object.

## Decision Outcome

Chosen: **`format_invalid` with a bounded subset check**, in the new module `router/skirnir_router/schema_check.py`,
called from `answer_check.verdict`.

* **When the check runs:** only where the answer retry already judges an answer. That means the role's `answer_retry` is
  on, the request is not streamed, and it has no memory retain or managed session. An answer that is empty or only
  thinking keeps its code.
* **When an answer fails:**
  * `format: "json"` and the text is not JSON;
  * `format` is a schema, and the text is not JSON or certainly breaks a rule of the schema;
  * `NaN` and `Infinity` do not count as JSON;
  * a code fence or a sentence around the JSON is not JSON.
* **Rules the check knows:**
  * `type` (also as a list), `enum`, `const`;
  * `required`, `properties`, `additionalProperties` (false or a schema), `items`;
  * `minLength`/`maxLength`, `minItems`/`maxItems`, `minimum`/`maximum` and their exclusive forms;
  * `anyOf`, `oneOf` (held to "at least one"), `allOf`;
  * a `false` schema.
* **Rules not judged, so they never fail an answer:** every other keyword (`pattern`, `format`, `$ref`, `not`,
  `prefixItems`, `if`/`then`, ...) and a malformed rule. `pattern` is left out on purpose: a client's regular expression
  could take the router's time.
* **Bounds:** 32 levels of nesting, 10,000 schema/value steps and 4 Mi characters of text. Past a bound the answer is
  not judged.
* **A failed answer** is retried once on a later tier with another model, exactly as in ADR-0169. That tier must also
  support `structured`, as before. The answer carries `X-Skirnir-Answer-Check: format_invalid` or
  `X-Skirnir-Retry: format_invalid`, and the journal and the metric name the code.
* **Nothing is repaired:** the client gets the node's text as it was.

The other options were rejected:
* **The full validator** brings a dependency with its own locks and image changes. It also judges keywords whose meaning
  differs between drafts, and it has no step bound against a hostile schema.
* **JSON alone** misses the missing field, the most common failure after the fence.
* **Repair** changes what the model said. A client could no longer tell a repaired answer from a good one, and a cut
  could drop part of the answer.

### Consequences

* Good, because a fenced or chatty answer to a JSON request, or one with a missing field, becomes an answer from the
  role's next model, without the client doing anything.
* Good, because a schema the router reads only in part never fails an answer, and a hostile schema costs a bounded walk.
* Good, because operators opted in to the answer retry already, and nothing changes for others.
* Bad, because rules outside the subset are not enforced: an answer that breaks only a `pattern` or a `$ref` goes back
  as good.
* Bad, because a retried schema request costs a second answer, like every retry.
* Bad, because streamed structured answers are not checked.

### Confirmation

`test/selftest_answer_retry.py` (in CI) checks:
* the subset check on a synthetic schema, in good and broken cases (missing field, wrong type, `36.5` as integer, `true`
  as integer, extra property, item type, `maxItems`, `enum`, code fence, prose before JSON, `NaN`);
* that unknown and malformed rules are not judged;
* `anyOf`/`allOf`/`const`, and the depth, step and length bounds;
* JSON nested too deep for the parser, without a crash;
* through the request path: retry and journal and metric, the retry failing too, the OpenAI form, and the role switched
  off.

Without the format verdict, six of these checks fail.
