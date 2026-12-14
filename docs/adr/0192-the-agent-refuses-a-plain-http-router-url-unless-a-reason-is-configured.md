---
status: proposed
date: 2026-12-14
decision-makers: maintainer
---

# The agent refuses a plain-http router URL unless a reason is configured

> Extends ADR-0070 (trusting the router's certificate) for TM-07. Agent 0.44.2.

## Context and Problem Statement

The agent's tunnel is its only link to the router: the login, the configuration bundle (with the MQTT credentials),
update orders, and every prompt and answer of the node travel through it. The agent turned `https://` into `wss://` and
`http://` into `ws://`, and its configuration check accepted any `router.url` that was not empty. The Linux setup asked
only for `https://`, but the Windows setup also took `http://`, and a hand-written configuration could use it. Over
`ws://` the tunnel is neither encrypted nor is the router authenticated: anyone on the path reads the traffic and can pose
as the router, approve the node and send it requests or a bundle.

## Decision Drivers

* A safe default: an unencrypted tunnel should not be one typo away.
* A local test against a router on loopback must stay possible.
* Exceptions are explicit options with a stated reason, never a silent switch (AGENTS.md).
* The check belongs in the agent's configuration check, so `check-config` reports it before a start.

## Considered Options

1. Require `https://` with a host; accept `http://` only when `router.allow_plain_http` states a reason, and warn at
   every start.
2. Refuse `http://` without any exception.
3. Accept `http://` only for loopback addresses.
4. Keep accepting `http://` and warn.

## Decision Outcome

Chosen option 1, because it closes the default while keeping a deliberate test setup possible, and the reason stays
visible in the file and in every start log.

* `check-config` and the start refuse a `router.url` that is not `https://` or `http://` with a host (`ws://`, `wss://`,
  a bare host name and other schemes included); `http://` only with a non-blank `router.allow_plain_http`.
* An accepted `http://` is logged at every start with the reason.
* The Windows setup asks for `https://` only, like the Linux setup.

Option 2 removes local tests against a plain router. Option 3 still needs an exception for a test router in a container
network and would hide the decision in an address rule. Option 4 is the status quo, which a warning alone does not
change.

### Consequences

* Good, because a node can no longer be configured into an unencrypted, unauthenticated tunnel by accident.
* Bad, because a configuration with `http://` no longer loads until it switches to `https://` or states the reason:
  breaking for such configurations, named in the changelog and the installation guide.
* Neutral, because tests build their tunnels directly and are not affected.

### Confirmation

`agent/config_router_url_test.go`: `https://` URLs load; `http://` without a reason, with a blank reason, `ws://`,
`wss://`, `ftp://`, a bare host, `https://` without a host and an opaque URL are refused; `http://` with a reason loads
and is reported as plain http. Before the change every non-empty URL loaded.
