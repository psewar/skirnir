---
status: proposed
date: 2026-12-14
decision-makers: maintainer
---

# The agent bounds the requests it carries through the tunnel

> Extends ADR-0073 (what the agent forwards) and TM-14, TM-07 (what a compromised router reaches on a node). Agent 0.44.2.

## Context and Problem Statement

The router sends every request to a node as one REQ frame through the agent's tunnel; the agent reads frames of up to
64 MiB. For each REQ frame the agent started a goroutine that held the whole frame until the upstream answered, and it set
no limit on how many. A compromised or faulty router (trust boundary B3) could therefore make a node hold any number of
open upstream requests and any amount of memory: 100 frames of 64 MiB pin more than 6 GiB, and each held request also
holds a connection to Ollama. The router's own admission (`max_inflight`, default 2 per node) keeps a healthy router far
below that, but the agent did not check it itself.

## Decision Drivers

* The node protects itself; a limit that only lives in the router does not hold against a router that misbehaves.
* Normal operation must never meet the limit: admission, polls, capability lookups and service routes run in parallel.
* The router must understand the refusal without a change, and it must not be an error text it has to parse (ADR-0023).
* Memory is the scarce resource, not the count alone.

## Considered Options

1. A limit on the number of carried requests and a budget for the bytes their frames hold, both fixed in the agent;
   a REQ beyond either is answered at once with the agent's own refusal (RESP 503, reason `request_limit_on_node`, END).
2. The same limits, refused with an ERR frame.
3. A count limit only.
4. Limits as agent settings.
5. Wait for room instead of refusing (stop reading frames until a request ends).

## Decision Outcome

Chosen option 1, because the count bounds open upstream requests and the byte budget bounds memory, and the refusal is a
fixed reason in the format the agent already uses for 403 and 405, which the router handles without a change.

* The agent carries at most 128 requests at a time (`agent_max_requests` in `docs/protocol/index.json`) whose REQ frames
  hold at most 256 MiB together (`agent_max_held_request_bytes`); a single frame stays limited to 64 MiB, so one
  maximal request always fits.
* A REQ beyond either limit gets RESP 503, one DATA frame `{"error":{"reason":"request_limit_on_node"}}` and END, without
  reaching the upstream. The router treats a 5xx before the first byte as a node problem and tries the next candidate
  (`proxy._failed_before_first_byte`), as it does for an overloaded Ollama.
* The refusal is written from the read loop, before the next frame is read: a router that does not take its answers
  cannot keep sending.
* `refused_at_limit` in the agent's status counts every refusal; the log line is limited per minute (ADR-0194).
* The agent's own refusals go through one function with fixed reason constants; the conformance test compares them with
  the enum of `node-refusal.schema.json`.

Option 2 fails the request too, but an ERR carries text only, so the router could tell this case apart only by parsing
it. Option 3 leaves memory unbounded below the count (128 frames of 64 MiB are 8 GiB). Option 4 adds configuration for a
value nobody should need to change; the numbers sit two orders of magnitude above the default admission. Option 5 would
also stall cancellations, heartbeat acknowledgements and status messages behind a full tunnel.

### Consequences

* Good, because a router can no longer make a node hold more than 128 upstream requests or 256 MiB of request frames.
* Good, because the refusal is a documented fixed reason and the router fails over without a change.
* Bad, because an operator who sets a node's `max_inflight` above about 120 (polls and capability lookups also use the
  tunnel) will see `request_limit_on_node` instead of Ollama's own queueing; the troubleshooting page says so.
* Neutral, because the Python test fake agent does not implement the limit; it is not a production agent.

### Confirmation

* `agent/tunnel_limit_test.go`: with a limit of 2, the third request is answered 503 `request_limit_on_node` without
  reaching Ollama and counted; after the first two end, the next request passes. With a byte budget, a frame that would
  exceed it is refused while a small one still passes. The default limits are the documented ones. Before the change every
  request reached the upstream.
* `agent/protocol_conformance_test.go`: the limits equal `index.json`, the refusal reasons equal the schema's enum.
