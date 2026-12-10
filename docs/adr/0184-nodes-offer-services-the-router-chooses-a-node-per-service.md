---
status: proposed
date: 2026-12-10
decision-makers: maintainer (proposed by Claude)
---

# Nodes offer services; the router chooses a node per service

> Generalises the tunnel route of [ADR-0031](0031-rerank-through-the-tunnel-failing-fast-with-424.md) (reranking) to
> any local service a node offers. Builds on the outbound tunnel ([ADR-0008](0008-outbound-tunnel-from-the-agent.md)) and
> the agent's own forwarding decision ([ADR-0073](0073-close-router-paths-to-host-privileges.md)). Speech services use it
> first, see [ADR-0185](0185-the-router-speaks-wyoming-and-fails-over-between-nodes.md).

## Context and Problem Statement

Every agent is a node, and the router chooses a node for every inference request: by role, model, GPU state, game and
admission. Nodes also run other services as the agent's children: a reranker, a speech-to-text server, and now a
text-to-speech server. Only the reranker is reachable through the router (ADR-0031), and it has its own fixed route
name, its own node list and its own code. The speech services are reached directly: the client (Home Assistant) is
configured with one node's address and port, and that node needs an inbound firewall rule.

That has three costs:

* every service on every node is one more open port in the LAN, against the idea of ADR-0008 that nodes only dial out;
* the client decides which node serves, so a second node with the same service brings nothing until someone
  reconfigures the client, and a failed node is a failed service;
* each new service type would copy the reranker's special case.

## Decision Drivers

* Nodes stay closed: no inbound rule for any service (ADR-0008).
* The client configures one address per service, never per node.
* A service that fails on one node continues on another one that offers the same thing.
* State is reported as a fact by the node, not guessed by the router from failed requests.
* The agent alone decides what it forwards; a compromised router reaches only what the node's configuration names.
* One mechanism for every service; reranking can move onto it without changing its behaviour.

## Considered Options

1. **Service routes**: a tunnel route can declare that it offers a service of a kind; the router keeps, per service, an
   ordered list of nodes and chooses the first usable one per request.
2. **Raw port forwarding**: the router listens on a port per service and forwards a byte stream through a new
   bidirectional tunnel stream to a port the agent allows.
3. **Direct access as today**, one firewall rule per service and node, the client chooses the node.

## Decision Outcome

Chosen option 1, "service routes".

**On the node.** A tunnel route (`tunnel.routes`, ADR-0031) can carry `service: {kind, compat}`:

* `kind` names what the route offers (`tts`, `stt`, `rerank`, ...). The router knows how to use a kind; an unknown kind
  is reported and ignored.
* `compat` is a string the operator sets for "these nodes give the same result": same engine, model and voices. The
  router only fails over between nodes with an equal `compat` within one session (ADR-0185); a node with a different
  value can still serve new sessions.

The agent reports the health of each route in the heartbeat as today (`routes: {name: {up, reason}}`) and adds the
declared `service`. A route's health check is the service's own (`health` path, ADR-0031); a route whose child is not
running is down. Forwarding stays as it is: exact path, listed methods, loopback target only.

**In the router.** A `services:` section names each service the router offers, its kind and an ordered node list,
like `rerank.nodes` today. For each request (or session, for streaming kinds) the router chooses the first node that is
online, has its tunnel, reports the service's route up and is not excluded by the service's busy policy, and tells the
caller the reason for the preferred node when none is usable. Per service:

* `busy: keep | yield`: whether a node with a running game still serves it (`keep`, as for a speech service that holds
  little GPU memory) or is passed over (`yield`). With `keep` a free node is still preferred when one exists.
* availability is published as a fact: in `/admin/state`, in `/metrics`, and as a Home Assistant binary_sensor
  "<service> available" on the router's device, ON while at least one node can serve. A client's fallback (for example
  a cloud speech service) keys on this entity. The per-child entity of
  [ADR-0183](0183-a-child-can-have-its-own-home-assistant-service-entity.md) stays a diagnostic fact of one node.

The router never wakes a node for a service request (like reranking): a sleeping node is unusable for a voice request,
and the caller's fallback is faster than any wake-up.

Reranking keeps its current configuration and answers; it becomes the first service of kind `rerank` when it is next
changed.

### Why not option 2

Raw forwarding needs a new tunnel stream type with flow control in both directions, and it leaves the router blind to
the content: it can choose a node only once, at connection time, and a node that fails mid-session takes the session
with it. Option 1 uses the request streams the tunnel already has (request, streamed response, cancel), and a router
that understands the protocol can retry a request on another node (ADR-0185). Option 3 is today's state with all three
costs above.

### Consequences

* Good: no inbound rule on any node for any service; the client has one address per service.
* Good: a second node with the same service adds capacity and failover without touching the client.
* Good: the router's existing choice of node (online, tunnel, health fact, busy) and its fail-fast answers apply to every
  service.
* Bad: the router becomes the single entry point for these services. Its outage is covered only by the client's own
  fallback, which the availability entity drives.
* Bad: the operator keeps `compat` equal on nodes that should be interchangeable; a wrong value makes a session continue
  with a different voice or model. The router shows each node's value next to the service.
* Neutral: a service kind needs code in the router (how to speak to it). New kinds are added by ADR, not by
  configuration alone.

### Confirmation

* Router tests: node choice per service (offline, tunnel down, route down, busy with keep and yield, order), the
  availability fact, unknown kinds ignored with a report.
* Agent tests: `service` on a route is validated and reported in the heartbeat; forwarding is unchanged.
* Protocol: the heartbeat schema and `test/selftest_protocol.py` carry the new field; older agents without it keep
  working (no service, no change).
* On a node: with the service's child stopped, the router's availability entity goes OFF within one heartbeat.
