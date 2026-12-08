---
status: proposed
date: 2026-12-08
decision-makers: maintainer
---

# A conversation without a session id keeps its warm node by a keyed hash of its prefix

> Extends the session affinity of the routing block (`routing.session_id`, `design/routing-algorithm.md`) to clients that
> send no session id. The fact that it applied is reported, not the key
> ([ADR-0022](0022-components-report-state-as-facts.md)). Switched like context fit
> ([ADR-0160](0160-tier-selection-skips-tiers-too-small-for-the-prompt.md)) and the answer retry
> ([ADR-0169](0169-a-failed-answer-is-retried-once-on-a-later-tier.md)): globally and per role, off by default.

## Context and Problem Statement

A node's prompt cache holds the start of the conversations it served: Ollama, llama.cpp and vLLM reuse the computed
prefix when the next request begins with the same tokens, so a long system prompt and history are not computed again.
The router keeps a conversation on that node only when the client sends `routing.session_id` (`request.affinity`,
`state.SESSIONS`). Most clients do not: OpenAI-compatible SDKs, coding agents and chat front ends send the whole history
each turn and nothing else. With two nodes that hold the same model warm, the selection's rank (running requests, free
VRAM, speed) can send turn after turn of one conversation to the other node, which computes the whole prefix again.

The router sees every message of the request. It could recognise the conversation by its start, but that start is
user content: it must not be stored, logged or reported, and one client must not be able to steer or probe another
client's routing with it.

## Decision Drivers

* Keep a conversation on the node whose prompt cache holds its start when the client sends no session id.
* No message content in memory beyond the request, and nothing derived from it in logs, headers or the journal.
* One client cannot steer or probe another client's affinity.
* An explicit session id keeps its meaning.
* The derived affinity never overrides what decides quality and correctness: tier order, required capabilities, context
  fit, the answer retry.
* It never makes a request slower than the selection would have made it.
* Bounded memory, the same expiry as session affinity.
* Existing configurations behave exactly as before (AGENTS.md: new options default to off). With one or two GPU nodes
  the gain is small, so the operator switches it on where agents with long prompts share a model on several nodes.

## Considered Options

Which messages form the prefix:

* **The messages up to and including the first user message** (the system prompt, any priming, the first question).
* **The system message alone.** Rejected: every conversation of a client with the same system prompt gets the same key,
  so all of them stick to one node; the prompt cache would then be shared, but the load is no longer spread, and one
  conversation cannot be told from the next.
* **The whole history except the last message.** Rejected: it changes every turn, so the next turn never finds it unless
  every turn is stored.
* **A hash at every message boundary, longest match wins** (radix-tree style, cache-aware routing as in SGLang's
  router). Rejected for now: it stores one entry per turn and conversation and does a lookup per message, for a gain
  that is small with one or two GPU nodes. A separate decision if more nodes ask for it.
* **Including the tool list.** Rejected: clients send the same list each turn, hashing large lists costs on every
  request, and a conversation whose tools change only loses some of the cache, not correctness.

How the key is formed and scoped:

* **HMAC-SHA256 with a random key per process over the client's identity and the prefix**; no client identity, no key.
* **A plain SHA-256 of the prefix.** Rejected: whoever sees a hash can confirm a guessed short prompt ("turn on the
  light") by hashing it; the router's key makes a hash worthless outside the process.
* **A persistent key.** Rejected: nothing gains from comparing hashes across restarts, and a stored key is one more
  secret to protect.
* **The source address as identity for unauthenticated requests.** Rejected: addresses are shared behind NAT and
  proxies and change; requests without a client identity take no part.
* **One table for all clients with one bound.** Rejected: a client with many short conversations would push every
  other client's entries out; one table per client, each with its own bound, keeps them apart.

How it interacts with the selection:

* **The remembered node serves the tier the selection chose, if it holds that tier's model warm with a context the request
  can use without a reload, is a candidate, has a free slot, and none of the selection's signals speaks against it.**
* **The same, without the context and signal checks.** Rejected (found in review before the merge): a node warm at
  another context reloads the model for the request, which throws away the cache the affinity keeps, and a node the GPU
  guard reports under high load or throttled, whose breaker probes or whose model failed recently, would serve every
  turn of the conversation against the selection's own judgement. Both made a request slower than the selection would.
* **Like the session id: the first tier whose model is the remembered one, on the remembered node if warm.** Rejected
  for a derived affinity: a conversation that once fell to a later tier (the first was busy) would stay there for as long
  as it is active, against the role's order, without the client asking for it.
* **Wait for the warm node when it is busy**, as a session id does. Rejected: the cache saves the prefix's computation,
  which is less than waiting behind another running answer.

## Decision Outcome

Chosen options: "the messages up to and including the first user message", "HMAC-SHA256 with a random key per process
over the client's identity and the prefix", and "the remembered node serves the tier the selection chose", because
together they keep a conversation on its cache-holding node, keep nothing readable, keep clients apart and never change
which model answers.

* **Which requests take part.** Chats (`/api/chat`, also the OpenAI chat and Anthropic messages forms that arrive as it)
  to a role with `prefix_affinity` on, from a request with a client identity (`client_auth`), without
  `routing.session_id` and without a managed session, with at least one message of role `user`. Not: `/api/generate`
  (no conversation), embeddings, concrete models (they have no role and no switch), anonymous requests. With the
  switch on for a role while `client_auth.clients` is empty, no request has an identity: the router reports the
  problem `prefix_affinity_without_clients` (warning, the roles as parameter) instead of doing nothing without a word
  (router 0.62.0, after the follow-up review).
* **Prefix.** Every message up to and including the first message of role `user`, as the client sent it, before recall
  or a managed session changes the body. Later turns of the same conversation carry the same start, so they find the
  entry. A changed system prompt (or first question) is a new conversation: the node's cached prefix no longer matches it
  either, so there is nothing to stay for.
* **Key.** `HMAC-SHA256(process key, JSON [client, prefix messages])`, keys sorted, ASCII; the process key is 32 random
  bytes made at start and kept only in memory. The client's name is part of the input, so one client's prefix never
  yields another client's key; the same prefix from two clients gives two entries.
* **Table.** `state.PREFIX_AFFINITY`: one table per client, hash → {node, model, time}; nothing else. At most 1,000
  entries per client, least recently used first out, so one client's many conversations (a batch job of one-shot
  prompts) never push out another client's entries; the number of tables is bounded by the configured client identities.
  An entry older than `router.session_affinity_ttl_s` (default 30 min) is not used and is dropped, at the latest when the
  next conversation is remembered. Written when a local node starts serving the request; not for a cloud tier (no prompt
  cache of ours) and not for the answer retry's one-off attempt (ADR-0169: the next turn starts again from the role's
  order). The key object's printed form leaves the hash out, so a stray log line cannot show it.
* **Selection.** The selection runs as before over the tiers the request may use (requirements, `prefer`, context fit,
  the answer retry's blocked tiers, canary). If the chosen tier is local, its model is the remembered model, and the
  remembered node is a candidate for it (not offline, draining, failing or already tried), holds the model warm with a
  context the request can use as it is (the request's context up to the tier's `num_ctx`, as `proxy._backend_body`
  reuses it; otherwise Ollama would reload), has a free slot, and none of the selection's signals speaks against it
  (the GPU guard's `high_load` or `throttled`, a breaker probing, recent errors of the model there), that node serves;
  the routing record's `reason` is `affinity`. Otherwise the selection's own node serves.
  The derived affinity never changes the tier and never makes the request wait.
* **Explicit session id wins.** With `routing.session_id` no key is derived; the session affinity decides as before.
* **Facts.** The `routing` block and the journal's `route` entry carry `affinity: "prefix"` when the key was derived;
  `reason: affinity` says the remembered node served. `/admin/state` has `prefix_affinities` (a count) and `/metrics` the
  gauge `skirnir_prefix_affinities`. The key never appears in a log line, header, body, the journal or a metric.
* **Configuration.** `modes.prefix_affinity: false`, editable in the web UI; `roles.<r>.prefix_affinity: true | false`
  overrides it for one role (empty = global). Off: no key, no entry, nothing changes.

### Consequences

* Good, because agent clients that send no session id keep a conversation on the node whose prompt cache holds it, when
  two nodes hold the same model warm.
* Good, because nothing readable is kept: a hash under a key that never leaves the process, bounded and expiring.
* Good, because a client can neither steer nor probe another client's routing, and a session id keeps its meaning.
* Good, because the tier, and so the model that answers, is the same as without it, and no request waits for its cache.
* Bad, because the gain is small with one or two GPU nodes: most requests land on the only warm node anyway.
* Bad, because a client identity shared by several people (one token for a chat front end) is one scope: a person could
  learn from `reason: affinity` that someone with the same identity began a conversation with the same system prompt
  and first message on that node. Give such users their own identities.
* Bad, because a client that changes its system prompt every turn (a time stamp in it) never finds its entry; such a
  prompt also defeats the node's cache, so nothing is lost but the entries.
* Bad, because the table is lost on restart; the next turn of each conversation goes by the selection once.
* Bad, because the hashing reads the prefix once more per request (an image in the first message included).

### Confirmation

`test/selftest_prefix_affinity.py` (in CI): which requests get a key and which do not (switch off, concrete model,
explicit session id, managed session, no client identity, `/api/generate`, embeddings, no user message); later turns
give the same key, a changed system prompt, another first message or another client a different one; expiry, front
expiry, expired entries left out of the count and dropped by it (router 0.62.0: the count runs with every metrics
scrape, so they do not stay in memory once traffic stops), the bound per client (one client cannot push out another's entries); the selection keeps the tier and takes the
remembered node only when it is a warm candidate with a free slot, loaded at a context it can use without a reload,
and not under the GPU guard's high load or throttling, a breaker probe or recent errors; through the whole request path the same prefix goes
to the same warm node, another client gets no affinity from it, the switch off changes nothing, an explicit session id
wins, the answer retry's tier and a cloud tier are not remembered, concrete models take no part; no content and no hash
in logs, headers, bodies, journal or metrics; default off, the per-role override both ways, invalid values refused, the
web UI key and `PUT /admin/config` keeping it. `test/selftest_problems.py` raises `prefix_affinity_without_clients`
and checks it goes once a client is configured or the switch is off.
