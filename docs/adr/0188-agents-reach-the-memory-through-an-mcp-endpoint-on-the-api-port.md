---
status: proposed
date: 2026-12-13
decision-makers: maintainer (proposed by Claude)
---

# Agents reach the memory through an MCP endpoint on the API port

> Builds on the shared scopes of [ADR-0030](0030-shared-memory-scopes-and-agent-interoperability.md), their writers
> ([ADR-0060](0060-shared-memory-scopes-name-their-writers.md)) and the review queue of
> [ADR-0145](0145-writes-into-a-shared-memory-scope-can-wait-for-a-reviewer.md). Adds no data path and no permission.

## Context and Problem Statement

The router's long-term memory has private banks per client project, shared scopes that list their writers, a review
queue for writes into a shared scope, and explicit REST APIs (`/v1/skirnir/memory/recall`, `/retain`, the Hindsight
gateway). A shared memory only helps when agents actually read and write it. Coding agents, chat agents and home
automation assistants speak the Model Context Protocol (MCP) to reach tools; each would otherwise need its own REST code
for the memory API, and most never get it.

The goal is a shared-learning loop: an agent proposes a generalised lesson for a shared scope, the write waits for a
reviewer when the scope asks for review, and every client that may read the scope recalls it afterwards. It must use the
same client identity and grants as the REST API, and it must not open a way around the review queue.

MCP clients pass tool results into a model. Whatever an MCP tool recalls is therefore untrusted input for the calling
model, and a shared scope can carry text that another client's agent wrote (prompt injection persisted in memory).

## Decision Drivers

* No new data path, no new permission, no bypass of the content filter, the outbox or the review queue.
* The same authentication as the REST API: a client without access is refused as on `/v1/skirnir/memory/recall`.
* Off by default; an existing configuration keeps working without edits.
* Works with current MCP clients of both protocol eras without a session store or a long-lived stream.
* Explicit control flow: refusals are values with fixed texts; no error text from below reaches a client.

## Considered Options

1. **An MCP endpoint on the router's API port** whose tools call the REST API's own functions.
2. **A separate MCP server process** that calls the REST API with a client token.
3. **Streamable HTTP with SSE streams** (server-to-client stream, resumable streams, sessions).
4. **A write path for MCP that skips the review queue** (an agent's lesson reaches the shared bank at once).
5. **Automatic distilling**: the router turns private memories into generalised shared lessons by itself.

## Decision Outcome

Chosen option 1: `POST /v1/skirnir/mcp` on the API port, enabled by `router.hindsight.mcp_enabled` (default `false`;
loading refuses it without `hindsight.enabled`). Options 2 to 5 are rejected (below).

### Protocol

Streamable HTTP, implemented after the specification revision 2026-07-28 (the "latest" revision on
modelcontextprotocol.io when this was written) and compatible with the initialize-based revisions 2025-11-25 and
2025-06-18 ("dual-era" in the specification's terms):

* One JSON-RPC message per POST, answered with `application/json`; no SSE. `GET` and `DELETE` answer 405, which the
  2026-07-28 transport asks of a server that has no stream and no session. No `Mcp-Session-Id` is ever issued; one a
  client sends is ignored. A notification gets 202 without a body.
* No handshake is required. A modern request carries its version in `_meta` (`io.modelcontextprotocol/protocolVersion`)
  and the `MCP-Protocol-Version` header; it must also send `Mcp-Method` and, for `tools/call`, `Mcp-Name`. Headers that
  disagree with the body are refused (400, -32020), also on a legacy request, because an intermediary may route on
  them. An unsupported version gets 400 and -32022 with the supported versions.
* A legacy client may send `initialize`; it is answered (protocol version, `capabilities.tools`, `serverInfo`,
  instructions) and never required before other calls. `ping` and `server/discover` are answered. Every result carries
  `resultType: "complete"` and the server's identity in `_meta`; `tools/list` and `server/discover` carry `ttlMs` and
  `cacheScope: "private"`.
* JSON-RPC errors: parse error -32700, invalid request -32600 (also a batch array: 2025-06-18 removed batching and the
  2026-07-28 transport takes one message), method not found -32601 with HTTP 404 (as the 2026-07-28 transport asks),
  invalid params -32602 (an unknown tool) with HTTP 200, so a dual-era client does not read it as a legacy server. A
  tool's own refusal is a normal result with `isError: true` and a fixed text.

### Tools

`tools/list` names only the tools the calling client can use, read from its grants with the REST API's checks
(`memory.scope_for_principal`); each input schema lists the client's allowed projects as an enum and has
`additionalProperties: false`.

* **`memory_recall`** `{query, project?}`: `MemoryService.recall_merged`, so `recall_with`, the content filter,
  `recall_max_bytes` and `recall_max_facts` apply exactly as on REST recall. The facts go out behind the same
  untrusted-data notice and escaping that inference uses (`memory.packed`), after one line with the recall's state.
* **`memory_retain`** `{content, project?}`: into a **private** project the client may write.
* **`memory_share`** `{content, project?}`: into a project bound to a **shared scope** that lists the client as a
  writer. Its description asks the model for a generalised lesson without names of people, hosts, addresses,
  credentials or private details, and names per project whether a reviewer approves each lesson.

Retain and share are one function over the REST API's write path (`memory.admit`, which calls `MemoryService.submit`):
grants, the content filter, the outbox and the review queue. `memory_share` is a thin wrapper that differs only in the
projects it accepts and in its description. The two never cross: `memory_retain` refuses a shared project and
`memory_share` a private one, so a private fact cannot land in a shared bank by a model's choice of project name. A
model's write is stored as `confirmed: false`, kind `assistant_derivation`, with the source reference
`mcp:<tool>`; the event id is derived from the content, so the same text is one operation, also after a restart. The
result says `Accepted` (with operation and state), `Pending review` (state `awaiting_review`, with the operation) or
`Refused` with the REST API's fixed wording, never the content.

No review tools. Approving a held write through MCP would put the decision into a model's loop, where the held text
itself (untrusted, possibly an injection) could ask for its approval; listing held writes would feed unreviewed text
into a model. Review stays with `POST /v1/skirnir/memory/review` and `tools/memory_review.py`.

### Security boundary

* Identity: `memory.principal_of`, the REST API's rule (bearer, Basic or `x-api-key` credentials; never a source address
  or the router's UI identity), checked first. 401 and 403 have the REST API's status, body and `WWW-Authenticate`. A
  client with no usable grant gets 403 for every message. The client middleware's rate limit, concurrency limit and
  body limit apply; the body is read within the session API's 1 MiB.
* Origin: a request with an `Origin` header is refused with 403 unless the origin is listed in
  `router.hindsight.mcp_origins` (default empty). Browsers always send Origin; native MCP clients do not. This stops
  DNS rebinding and cross-site requests, also those that would carry credentials a browser holds for the router. The
  API port still sets no CORS header. A body that is not `application/json` is refused (415).
* Threat (TM-10): recalled facts are untrusted input for the calling model, and a shared scope can carry text that
  another client's agent wrote. Mitigations: the writers list (only listed clients write a scope), the review queue
  (`review: true` holds every non-reviewer's write until a reviewer approves it), the untrusted-data notice around every
  recalled fact, the content filter on what is written and recalled, and provenance that marks MCP writes as
  unconfirmed assistant output. **`review: true` is recommended for every shared scope reachable through MCP**; the
  posture report names each shared scope with writers but without review while the endpoint is on
  (`memory_mcp_unreviewed_scope`, medium).

### Consequences

* Good, because any MCP client reaches the memory with a URL and its existing client token, without bespoke code.
* Good, because the endpoint adds no data path: every check is the REST API's own function, so a fix there applies here.
* Good, because the shared-learning loop is explicit and reviewed: an agent proposes, a reviewer decides, readers recall.
* Good, because it is stateless: no session table, no stream, nothing to expire or resume.
* Bad, because a model now decides what to write. Without review, a listed writer's agent can put a wrong or injected
  lesson in front of every reader of the scope; review and the posture finding are the answer, not a guarantee.
* Bad, because two protocol eras are spoken at once; the header and version rules are code that follows a moving
  specification.
* Neutral: clients that need streaming progress or server-to-client requests do not get them; none of the tools needs
  them.

### Confirmation

`test/selftest_memory_mcp.py` (in CI) covers: off means 404; initialize answered but not required; discover, ping and
notifications (202); GET and DELETE 405; a wrong Origin 403; 401/403 exactly as REST recall; `tools/list` filtered by
grants; recall, retain and share; a write into a reviewed scope that waits for its reviewer; a reader of scope A asking
for scope B, a non-writer sharing, retain into a shared project and share into a private one; the content filter
without echo; malformed JSON-RPC, batches, wrong content type, oversized bodies; version and header mismatches. The
posture finding is tested there too.

## Pros and Cons of the Options

### A separate MCP server process

* Good, because the router stays unchanged.
* Bad, because it needs its own deployment, its own token for every client (or one shared token, which loses the
  per-client grants), and it would duplicate the request checks or see only what the REST API answers.
* Bad, because a second process is a second place for authentication mistakes.

### Streamable HTTP with SSE streams

* Good, because a tool could stream progress.
* Bad, because none of the tools needs it, and streams, resumability and sessions need state the router would have to
  keep and bound. The 2026-07-28 revision removed sessions and resumable streams; GET answers 405 instead.

### A write path that bypasses review

* Good, because a lesson would be visible at once.
* Bad, because a model's write would reach every reader unreviewed: the main way to persist an injection. Rejected; an
  operator who wants immediate visibility sets `review: false` on that scope, and the posture report names it.

### Automatic distilling of private memories into shared lessons

* Good, because shared knowledge would grow without anyone deciding to share.
* Bad, because private memory would leave its bank without its owner's decision, and no filter reliably removes
  personal details from free text. Rejected for privacy: sharing through MCP is an explicit tool call by the writer's
  agent, into a scope that lists the writer, and reviewed where the scope asks for review.

## More Information

Specification pages read: changelog, Streamable HTTP transport, versioning and compatibility, server/discover and tools
of revision 2026-07-28 on modelcontextprotocol.io. The legacy 2025-11-25 and 2025-06-18 pages were not re-read for this
decision; the legacy behaviour follows what the 2026-07-28 pages say about them (initialize-based, Mcp-Session-Id
optional for servers, GET may answer 405) and the 2025-06-18 rules as remembered (initialize result shape, version
answer). The authorization page was not read: the endpoint uses the router's pre-shared client tokens, not OAuth.
Design: [shared memory](../../design/shared-memory-interoperability.md#mcp-endpoint), client setup:
[docs/clients.md](../clients.md#mcp-clients-memory-tools).
