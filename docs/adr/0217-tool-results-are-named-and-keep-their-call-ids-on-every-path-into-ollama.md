---
status: proposed
date: 2026-12-21
decision-makers: maintainer (asked to keep the IDs, to derive the name and to cover the native API; proposed by Claude)
---

# Tool results are named and keep their call IDs on every path into Ollama

> Concerns the native `/api/chat`, the translations of `/v1/chat/completions` and `/v1/messages`, the Responses API of
> [ADR-0189](0189-the-router-speaks-a-stateless-subset-of-the-openai-responses-api.md) and the managed sessions of
> [ADR-0029](0029-optional-managed-session-context.md). Supersedes nothing. Test: `test/selftest_tool_call_ids.py`.

## Context and Problem Statement

A tool turn has two parts: the assistant's tool calls, and one tool message per result. Ollama's chat templates
(renderers) pair them either by the tool's name (`tool_name` on the result) or by the call's ID (`id` on the call,
`tool_call_id` on the result). Some templates refuse a tool message that has neither, with HTTP 500.

The router passed on neither in the most common cases:

* **`/v1/chat/completions`, `/v1/messages`, `/v1/responses`.** Each assistant tool call was rebuilt as
  `{function: {name, arguments}}`, so its `id` was lost. A result's `tool_call_id` was kept only with a managed session
  (`routing.session`); it was added for the session store's pairing, and nothing required leaving it out otherwise. On
  `/v1/chat/completions` a result got `tool_name` only when the client sent `name`, and clients that follow the OpenAI
  API send `tool_call_id` and no `name`. The other two APIs already took the name from the call with the same ID.
* **Native `/api/chat`.** The router passed tool messages through unchanged. Home Assistant's Ollama integration sends
  tool calls without `id` and results without `tool_name`, so there was nothing to pair them by. Only a managed session
  filled in names.

With such a model every follow-up turn after a tool result failed with HTTP 500, on the OpenAI API and from Home
Assistant alike. With either the name or both IDs the same turn passed.

## Decision Drivers

* A client's tool turn must reach the model as the model's template expects it, whatever API the client speaks.
* Only IDs tell apart several calls of the same tool in one turn; a name alone cannot.
* What a client sends explicitly is not overwritten.
* An existing deployment keeps working: older Ollama versions ignore fields they do not know, and managed sessions keep
  their behaviour.
* A client's ID now reaches cloud providers and OpenAI-compatible servers in more requests; none of them may refuse
  the history over its form, and the credential scan before a cloud request must see it.

## Considered Options

1. **Keep the IDs on every client API, and name every unnamed tool result in one step for every `/api/chat` body**, by
   call ID or, where the calls carry no IDs, by position.
2. **Only derive the tool name on `/v1/chat/completions`**; IDs and the native API stay as they were.
3. **Leave the native API untouched** and fix only the translations.
4. **The router issues its own IDs** for calls and results instead of the client's.
5. **Keep everything as it is** and leave such models out of tool use.

## Decision Outcome

Chosen option: 1, because it gives the model both references the client sent, and a name where the client sent none,
on every path alike.

* **IDs on the client APIs.** Each assistant tool call keeps its `id` and each result its `tool_call_id`: from the
  OpenAI fields, from `tool_use.id` and `tool_result.tool_use_id`, and from `call_id`. An ID that is not a nonempty
  string is left out, since Ollama decodes the field as text and would refuse the whole request (`common.tool_call_ref`).
  The native API passes the client's fields as before.
* **Names for every Ollama node.** One step names the chat body for a node, on every path (native, the three client
  APIs, a managed session's composed history; `common.name_tool_results`, called in `proxy._backend_body`). A tool
  result without `tool_name` takes the name of the call it answers in the assistant turn before it: the call with the
  same `tool_call_id`, or, where the calls carry no IDs to compare, the first call not answered yet that has no ID (else
  the first open call). A result that has a name answers the first open call of that name, so the next unnamed one gets
  the right remaining call. A result whose ID matches none of the calls, where they carry IDs, gets no guess, nor does a
  result beyond the last call. A name the client sent is never changed, and nothing else in the message changes.
* **Not by position before the privacy check.** The body for a cloud target is not named this way. Its privacy check
  redacts tool results by tool name (`redact_tools`, the `generic_json` rules for named tools); a name guessed from the
  position could point a rule at the wrong result. Before that check the client APIs name by ID only, as
  `/v1/messages` and `/v1/responses` did already; on `/v1/chat/completions` a `name` the client sends wins.
* **Managed sessions** behave as before: they already kept `tool_call_id` and named results from the stored calls, and
  they accept no assistant history.
* **Towards a cloud provider** (`cloud._oa_messages`, `cloud._an_body`, `cloud._CallPairs`) an ID passes unchanged when
  it consists of letters, digits, `_` and `-` and has at most 40 characters (the alphabet the Anthropic API requires of
  `tool_use` ids; the IDs the router, Ollama and the providers issue fit it). Any other ID is replaced by one derived
  from it (`call_`/`toolu_` and 24 hex digits of its SHA-256), identically for the call and its result, so they still
  pair and the next turn names the same call. An OpenAI-compatible server gets the client's IDs as they are: it accepts
  any text, and its template may render the ID (some name the function in it).
* **Pairing towards both.** A call without an ID, or with an ID it shares with an earlier call of the same turn, gets a
  new ID that no ID of the request uses. A result names the open call of the last assistant turn with its ID; without
  an ID, or with one where the open calls carry none, the first open call that has no ID, else the first open call.
  Before, generated IDs counted up from `call_1` and a result without ID took the first call of the turn, answered or
  not; with the client's IDs now present, that could repeat an ID or pair the wrong call.
* **Credential scan.** The scan before a cloud request (`cloud.scan_secrets`) also reads the IDs of tool calls and
  results, because they are now part of what the provider receives.

### Consequences

* Good, because tool use works with models whose template needs the name or the ID, from OpenAI-compatible clients and
  from Home Assistant.
* Good, because a template that renders call IDs sees them, which tells apart two calls of the same tool.
* Good, because the four paths and the managed sessions hand the model the same references.
* Good, because a tool call that is not an object, `tool_calls` that are not a list and IDs that are lists, objects or
  carry a lone surrogate no longer end in an error 500.
* Neutral for privacy, by design: on `/v1/chat/completions` a result named by its call ID now reaches the privacy check
  with that name, as on `/v1/messages` and `/v1/responses`. A rule for that tool then applies: its result is redacted,
  or the request stays local when the result cannot be redacted. Names by position never reach the check.
* Neutral: the body sent to the node is a few bytes longer per tool call.
* Bad, because the router now adds a field to native requests for a node. It is Ollama's own `tool_name`, set only where
  the client left it out.
* Bad, because a position can name the wrong call when a client answers calls without IDs in another order. Without
  IDs there is nothing better to go by; before, such a turn reached the model unnamed or failed. Such a name reaches
  only the local model, never the privacy check.
* Bad, because a template that renders IDs now gets them in requests that did not carry them before, so the prompt text
  of such a turn changes once. That is the format the model was trained on.
* Bad, because a client's odd ID reaches a cloud provider in a replaced form. The router does not return the replaced
  form to the client.

### Security

Client-chosen IDs were already passed to the node with a managed session and on the native API; the router uses them
and the names only to pair a call with its result. They now reach the node (B3) and, for cloud requests, the provider
(B6) without a session. Towards providers they are limited to a fixed alphabet and length or replaced, and the
credential scan reads them. A derived name is the name of a call the same client put into the same request, so it
carries nothing the request did not already contain. The privacy check before a cloud request (B7) sees only names the
client sent or that a call ID gives, so a guessed name cannot steer a redaction rule. IDs and names grant nothing and
select nothing in the router. The body size limit bounds them.

### Confirmation

`test/selftest_tool_call_ids.py` (in CI) checks:

* client-style transcripts on the three client APIs: calls with IDs, results with `tool_call_id` and no `name`,
  answered out of order; both IDs and the names reach the native body without a managed session, and a client's name
  wins;
* a Home Assistant style transcript (calls without IDs, results without names, two assistant turns): the body for an
  Ollama node names each result by position, the client's messages are not changed in place, and the body for a cloud
  node or cloud tier gets no names by position (rejected case);
* the naming rules: a named result takes the open call of its name, IDs before position, a result without ID takes the
  open call without ID, an unmatched ID and a result beyond the last call get no name, and the client APIs name by ID
  only;
* rejected cases: IDs and names that are numbers, empty, lists or objects are left out, and a tool call or `tool_calls`
  of the wrong type does not crash;
* towards cloud targets: replaced IDs, their pairing and stability, a lone surrogate, new IDs that never repeat a
  client's ID, an ID repeated in one turn, mixed calls with and without IDs, results with IDs for calls without, the
  OpenAI-compatible server keeping the client's IDs, and the credential scan of IDs.

Without the change these checks fail. The end-to-end suite (`test/run_tests.py`) checks what the node receives for a
native tool round without names or IDs and for a tool round on `/v1/chat/completions` and `/v1/messages`.

## Pros and Cons of the Options

### 1. IDs on the client APIs, names on every path

* Good, because both references reach the model, and the same holds on all paths.
* Bad, because the router changes native requests (one field), and IDs reach cloud providers in more requests, which
  needs the replacement and the scan above.

### 2. Only derive the name on `/v1/chat/completions`

* Good, because it is the smallest change that makes the failing OpenAI turn pass.
* Bad, because Home Assistant on the native API keeps failing, and two calls of the same tool stay indistinguishable.

### 3. Leave the native API untouched

* Good, because native requests reach Ollama exactly as the client sent them.
* Bad, because Home Assistant, the most common native client, cannot use such models with tools.

### 4. The router issues its own IDs

* Good, because every ID would have one known form.
* Bad, because the client's ID is the reference the client and the managed session store know; a replaced ID would have
  to be mapped back on every answer.

### 5. Keep everything as it is

* Bad, because tool use with such models would not work from the most common clients.
