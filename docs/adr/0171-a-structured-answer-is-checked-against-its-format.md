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
on to Ollama, to an OpenAI-compatible node or to an OpenAI-kind cloud provider (the Anthropic adapter has no
translation for it). It does not look at the answer.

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
* **When it does not judge the format** (added after the follow-up review, router 0.62.0):
  * an answer the token limit cut (`done_reason: length`, a cloud `length` or `max_tokens`): the limit caused the cut,
    a later tier gets the same limit, and the client sees the cut in the answer;
  * an answer of a provider of kind `anthropic`, whose adapter never sends the format. An operator keeps schema
    requests away from such a model with `capabilities: {structured: false}`.
* **When an answer fails:**
  * `format: "json"` and the text is not JSON;
  * `format` is a schema, and the text is not JSON or certainly breaks a rule of the schema;
  * `NaN` and `Infinity` do not count as JSON;
  * a code fence or a sentence around the JSON is not JSON.
* **Rules the check knows:**
  * `type` (also as a list), `enum`, `const`;
  * `required`, `properties`, `additionalProperties` (false or a schema), `items`;
  * beside `prefixItems`, `items` judges only the elements after the prefix (a `prefixItems` that is not a list means
    `items` is not judged); beside `patternProperties`, `additionalProperties` is not judged; OpenAPI's
    `nullable: true` lets `null` pass;
  * `minLength`/`maxLength`, `minItems`/`maxItems`, `minimum`/`maximum` and their exclusive forms;
  * `anyOf`, `oneOf` (held to "at least one"), `allOf`;
  * a `false` schema.
* **Rules not judged, so they never fail an answer:** every other keyword (`pattern`, `format`, `$ref`, `not`,
  `prefixItems`, `if`/`then`, ...) and a malformed rule. `pattern` is left out on purpose: a client's regular expression
  could take the router's time.
* **Bounds:** 32 levels of nesting (also inside `const` and `enum` values), 20,000 steps and 4 Mi characters of text.
  A step is a schema/value pair visited, a rule entry read (`required`, a type list, the properties scan) or a value
  compared (`enum`, `const`). Past a bound the answer is not judged, and so is valid JSON the parser cannot hold as
  a value: an integer longer than Python's digit limit, a number beyond the float range (`1e400`), nesting too deep
  for the parser. The follow-up review raised the bound from 10,000: with every comparison counted, 10,000 steps no
  longer covered an array of 1,000 small objects; 20,000 cost under 20 ms in the worst case measured.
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
* that unknown and malformed rules are not judged, `items` beside `prefixItems`, `additionalProperties` beside
  `patternProperties`, `nullable`, and a type list with an entry that is no name;
* `anyOf`/`allOf`/`const`, and the depth, step and length bounds, also for large `enum`/`required` lists and a deep
  `const`; an over-long integer and `1e400` are not judged;
* an answer cut by the token limit and an answer of an Anthropic provider are not judged; an OpenAI-kind provider is;
* JSON nested too deep for the parser, without a crash;
* through the request path: retry and journal and metric, the retry failing too, the OpenAI form (`json_schema` and
  `json_object` through the `/v1` translation), tool calls with a format, a cut answer, and the role switched off.

Without the format verdict, six of these checks fail.
