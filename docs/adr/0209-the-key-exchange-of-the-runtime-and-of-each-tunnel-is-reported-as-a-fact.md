---
status: proposed
date: 2026-12-15
decision-makers: maintainer
---

# The key exchange of the router's runtime and of each tunnel is reported as a fact

> Builds on ADR-0207 and ADR-0064 (posture as facts) and ADR-0162 (node findings). Protocol: `facts.tunnel_key_exchange`
> (agent 0.45.0, `docs/protocol/facts.schema.json`). Tests: `test/selftest_tls_key_exchange.py`,
> `agent/keyexchange_test.go`.

## Context and Problem Statement

Whether a link got a hybrid post-quantum key exchange depends on both ends and on whatever terminates TLS in between.
The router can tell what its own TLS library offers. It cannot always tell what a connection negotiated: Python names the
group of a connection only from 3.15 (`SSLSocket.group`), and behind a reverse proxy (ADR-0153) the router sees no TLS at
all. The agent, in contrast, always knows: Go's `ConnectionState().CurveID` names the group of its tunnel's handshake,
including when a proxy terminates it, and that is the hop that crosses the network.

How does the operator learn which links are protected, without guessing it from versions or error messages?

## Decision Drivers

* Report state as a fact at the place that knows it (AGENTS.md, "Explicit control flow").
* Works with every router runtime (Python 3.11 to 3.15) and with a reverse proxy in front of the router.
* Shown where operators already look: the start log and posture report, and the node view with its findings.
* A fact from a peer is data: validated, bounded, never interpreted as anything but a name.

## Considered Options

1. **Nothing; operators read versions.** Rejected: the effective result depends on both peers and on proxies.
2. **The router reads the group of each connection** (`SSLSocket.group`). Rejected as the source: only on Python 3.15,
   and not behind a reverse proxy, where the hop that matters ends at the proxy.
3. **Chosen: the router reports its runtime's capability; the agent reports what its tunnel negotiated.**

## Decision Outcome

Chosen option 3.

* **Runtime.** At start the router logs one line, e.g. `TLS key exchange: hybrid post-quantum X25519MLKEM768 preferred,
  classical fallback (Python 3.15.2 with OpenSSL 3.5.9)`, or `classical only (... has no ML-KEM)`
  (`tls_policy.support`: OpenSSL 3.5 or newer, and on Python 3.15 the library's group list naming X25519MLKEM768). The
  posture report (start and `router.py --posture`, which describes the Python that runs it) adds:
  * `tls_key_exchange_classical` (medium, TM-18) for a runtime without ML-KEM;
  * `tls_key_exchange_at_proxy` (info, TM-18) behind a reverse proxy: the proxy's key exchange decides.
* **Tunnel.** The agent adds `tunnel_key_exchange` to the facts of its hello: Go's name of the negotiated group
  (`X25519MLKEM768`, `X25519`, `CurveP384`, ...), `none` for a plain `ws://` tunnel (`router.allow_plain_http`), `rsa` for
  a legacy RSA key exchange. It logs it with `tunnel: connected`. The router keeps it with the node
  (`/admin/state` `tunnel_key_exchange`) and reports a value without ML-KEM as the node finding
  `tunnel_key_exchange_classical` (medium, TM-18) in the node view, logged once when it appears (as ADR-0162's findings).
  An absent value (agents before 0.45.0) claims nothing.
* **Validation.** The router accepts a name of at most 32 letters, digits and underscores starting with a letter
  (`^[A-Za-z][A-Za-z0-9_]{0,31}$`) and drops anything else as unknown. It is a display fact: no routing decision depends
  on it. An agent can only misstate its own link, which it could expose anyway.

### Consequences

* Good, because an operator sees per node whether the tunnel is post-quantum protected, also behind a reverse proxy
  and whatever Python the router runs.
* Good, because a router on OpenSSL 3.0 is named in every start log and posture report.
* Bad, because one more optional field in the hello facts (protocol change: schema, protocol docs, conformance test).
* Bad, because the API port's clients are not reported per connection: only the runtime capability is known there,
  until the router runs on Python 3.15 everywhere.
* Neutral: the fact describes the tunnel's TLS hop; a reverse proxy's own link to the router is loopback (ADR-0153).

### Confirmation

* `agent/keyexchange_test.go`: the hello a TLS router stand-in receives carries `tunnel_key_exchange` X25519MLKEM768
  (hybrid router) or X25519 (classical router) and conforms to `hello.schema.json`; a connection without TLS is `none`.
* `test/selftest_tls_key_exchange.py`: posture findings for each runtime and for a reverse proxy; the node finding for
  classical names, none for hybrid, absent or implausible ones; the fact from the registry entry reaches the node view;
  through the heartbeat path the finding is logged once and leaves the view after a hybrid login.
* `test/selftest_protocol.py` and `agent/protocol_conformance_test.go`: code, schema and fake agent agree.
