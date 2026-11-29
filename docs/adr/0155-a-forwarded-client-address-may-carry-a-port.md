---
status: accepted
date: 2026-11-29
decision-makers: maintainer (drafted by Claude, accepted after the implementation in router 0.46.0 was merged)
---

# A forwarded client address may carry a port

> Refines [ADR-0153](0153-the-router-can-run-behind-a-reverse-proxy-on-one-loopback-port.md) (the client address
> behind a proxy). Context: [ADR-0154](0154-the-router-runs-on-iis-as-a-self-contained-package.md) (IIS package).
> Threats: TM-01, TM-03.

## Context and Problem Statement

ADR-0153 takes the client address from the right-most forwarded entry that is no trusted proxy, and treats an entry that
is no plain address, a port included, as no address. IIS writes the client's port by default: Application Request
Routing appends `X-Forwarded-For` as `203.0.113.9:52786` unless the server-wide `includePortInXForwardedFor` is switched
off, and the ASP.NET Core Module forwards the same form. Behind IIS every request would then have no address: IP
identities and network lists would never match, and all clients would share one login failure counter. Switching the
setting off is a server-wide change on a shared web server.

## Decision Drivers

* The router works behind IIS with its default settings.
* An entry still yields an address only when it is unambiguous; anything else stays no address (fail closed).
* The trust rules of ADR-0153 (trusted peer, right-most untrusted entry) do not change.

## Considered Options

* **Accept `IPv4:port`, `[IPv6]:port` and `[IPv6]`** as their address; a bare IPv6 address stays as it is.
* **Keep refusing ports** and require `includePortInXForwardedFor=false`. Rejected: a server-wide change on shared
  servers, and the ASP.NET Core Module variant would still send ports.
* **Strip anything after the last colon.** Rejected: ambiguous for bare IPv6 addresses (`2001:db8::1` would lose its
  last group).

## Decision Outcome

Chosen option: "Accept `IPv4:port`, `[IPv6]:port` and `[IPv6]`", because these forms are unambiguous and are what IIS
writes, while every other form keeps giving no address.

* `hosting.forwarded_host` maps `a.b.c.d:port` to `a.b.c.d`, `[v6]:port` and `[v6]` to `v6`, then requires a valid IP
  address in normal form. A port above 65535, a bracket without its partner, a name, a network or `unknown` gives no
  address. A bracketed or ported entry is then treated exactly like a plain one: a trusted proxy entry is skipped, the
  first other entry from the right is the client.

### Consequences

* Good, because IIS's default `X-Forwarded-For` works without a server-wide change.
* Good, because the forms that remain refused are the ambiguous or non-address ones.
* Neutral: the port itself is not used; two clients behind the same NAT address still count as one.

### Confirmation

`test/selftest_proxy_hosting.py`: entries with ports and brackets give their address (also in a chain with a trusted
proxy that writes its own port), and malformed forms (port above 65535, empty port, unbalanced brackets, a name) give no
address. `test/smoke_iis_package.py` sends a ported entry to the packaged router.
