---
status: proposed
date: 2026-11-29
decision-makers: maintainer (proposed by Claude for hosting the router next to other web applications)
---

# The router can run behind a reverse proxy on one loopback port

> Design: [design/proxy-hosting.md](../../design/proxy-hosting.md). Threats: TM-02 (local reverse proxy), TM-03 (admin
> access). Related: [ADR-0007](0007-tls-on-every-link.md), [ADR-0053](0053-control-port-requires-users-even-on-loopback.md),
> [ADR-0136](0136-new-agents-enroll-only-from-configured-networks.md),
> [ADR-0143](0143-the-admin-part-of-the-control-port-answers-only-configured-networks.md).

## Context and Problem Statement

The router owns its network edge: two listeners (inference 11434, control 11435), its own TLS certificate, and a
service manager that sends it signals (systemd, or a container runtime). That fits a dedicated host or container.

Many organisations run their internal services on shared web servers instead, for example IIS on Windows next to
other applications, or behind nginx or a Kubernetes ingress. There the web server owns the public port and the
certificate, starts and stops the application process, and gives it one local port. Today the router cannot run
there safely:

* It needs two ports; a hosted application gets one. On one port, the API's `/v1/{rest}` catch-all would also match
  the control paths `/v1/tunnel` and `/v1/agent/binary/...`.
* Every check that uses the source address sees the proxy, which is loopback: IP client identities, the admin networks
  (ADR-0143), the enrollment networks (ADR-0136), the login failure counter, and the development switch that opens the
  control port to unauthenticated loopback requests (ADR-0053). Behind a local proxy that switch would open the control
  port to everyone the proxy serves.
* On Windows the router installs no stop handler, so a stop by the hosting process skips the final save.

## Decision Drivers

* Routing, roles, the agent protocol and the clients' APIs stay as they are; only how the router is hosted changes.
* Nothing changes for an existing configuration.
* Behind a proxy, every address-based check sees the client's address, never the proxy's.
* A proxy setup that would weaken a check is refused when the configuration loads, not discovered later.
* The hosting product (IIS, nginx, an ingress) stays replaceable: the router does not depend on one of them.

## Considered Options

* **A hosting profile `proxy`** (`router.hosting.mode`): one loopback listener for both apps, the control app under a
  fixed path prefix, the client address taken from a forwarded header only when the socket peer is a configured
  trusted proxy, TLS left to the proxy, and a stop handler on Windows.
* **Keep two ports, let the proxy publish both.** Rejected: the hosting process manager of a shared web server gives an
  application one port, and the address problem stays the same.
* **Trust `X-Forwarded-For` whenever it is present.** Rejected: any client that reaches the listener could choose its
  own address and pass the admin and enrollment networks.
* **Port the router to ASP.NET Core** so it runs natively in IIS. Rejected for this purpose: it rewrites the whole
  router to change how it is hosted, and it would still need the same address and port rules. It can be reconsidered
  on its own merits.
* **Leave segmentation to the proxy** (ADR-0143's current advice behind a proxy). Kept as an additional layer, rejected
  as the only control: the router's own checks would stay blind.

## Decision Outcome

Proposed option: "A hosting profile `proxy`", because it keeps the router's logic and protocols unchanged, isolates
everything host-specific in one place, and turns the proxy topology into checked configuration instead of an
operator's assumption.

* `standalone` stays the default and behaves exactly as today.
* `proxy` listens on one loopback address. The API keeps its paths at the root; the control app moves under
  `/control` (UI, `/control/admin/*`, `/control/metrics`, `/control/v1/tunnel`, ...). Agents use
  `router.url: https://<host>/control`; the agent already appends `/v1/tunnel` to that URL.
* The client address is the socket peer, unless the peer is in `router.hosting.trusted_proxies`; then it is the
  right-most address in the configured header that is not itself a trusted proxy. A request from a trusted proxy
  without the header has no client address: it matches no IP identity and no network list.
* The configuration refuses `proxy` with a non-loopback listener, with `api_tls` or `control_tls`, with
  `allow_unauthenticated_loopback`, without control users, without trusted proxies, and with an IP client identity
  that is a trusted proxy or loopback.
* The posture report states that TLS ends at the proxy and which proxies are trusted.

### Consequences

* Good, because the router can run on shared web servers and behind any reverse proxy with the same profile.
* Good, because admin networks, enrollment networks, IP identities and the login failure counter work behind a proxy,
  where today they see only the proxy.
* Good, because ADR-0053's development switch can no longer meet a local proxy.
* Bad, because the hop from the proxy to the router is plain HTTP on loopback; ADR-0007's "TLS on every link" then
  holds up to the proxy, and the host itself is part of the trust boundary.
* Bad, because agents and UI bookmarks of a `proxy` installation use a path prefix, unlike a `standalone` one.
* Bad, because the proxy's own settings (buffering, timeouts, WebSockets, one process) become operating requirements
  the router cannot fully check itself.

### Confirmation

Planned: `test/selftest_proxy_hosting.py` in CI, with the rejected cases first: a forwarded header from an untrusted
peer is ignored; a spoofed left-most address does not win; a trusted proxy without the header gives no address and
fails a network list; each refused configuration is refused with its reason; `/control/v1/tunnel` reaches the tunnel
handler and no API route; API paths outside `/control` never reach a control handler. `selftest_admin_networks.py` and
`selftest_security.py` gain the proxy cases. A spike on the first target (IIS) checks streaming, the WebSocket tunnel,
request timeouts and stop behaviour before the ADR is accepted.
