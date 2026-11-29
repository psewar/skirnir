---
status: accepted
date: 2026-11-29
decision-makers: maintainer (drafted by Claude, accepted with the implementation in router 0.45.0)
---

# The router can run behind a reverse proxy on one loopback port

> Refined by [ADR-0155](0155-a-forwarded-client-address-may-carry-a-port.md) (forwarded entries with a port); IIS
> package: [ADR-0154](0154-the-router-runs-on-iis-as-a-self-contained-package.md); base path:
> [ADR-0157](0157-the-router-can-run-under-a-base-path-behind-a-proxy.md).
> Design: [design/proxy-hosting.md](../../design/proxy-hosting.md). Threats: TM-01 (IP identities), TM-02 (local reverse
> proxy), TM-03 (admin access). Related: [ADR-0007](0007-tls-on-every-link.md),
> [ADR-0053](0053-control-port-requires-users-even-on-loopback.md),
> [ADR-0136](0136-new-agents-enroll-only-from-configured-networks.md),
> [ADR-0143](0143-the-admin-part-of-the-control-port-answers-only-configured-networks.md).

## Context and Problem Statement

The router owns its network edge: two listeners (inference 11434, control 11435), its own TLS certificate, and a
service manager that sends it signals (systemd, or a container runtime). That fits a dedicated host or container.

Many organisations run their internal services on shared web servers instead, for example IIS on Windows next to
other applications, or behind nginx or a Kubernetes ingress. There the web server owns the public port and the
certificate, starts and stops the application process, and gives it one local port. The router could not run there
safely:

* It needs two ports; a hosted application gets one. On one port, the API's `/v1/{rest}` catch-all would also match
  the control paths `/v1/tunnel` and `/v1/agent/binary/...`.
* Every check that uses the source address sees the proxy, which is loopback: IP client identities, the admin networks
  (ADR-0143), the enrollment networks (ADR-0136), the login failure counter, and the development switch that opens the
  control port to unauthenticated loopback requests (ADR-0053). Behind a local proxy that switch would open the control
  port to everyone the proxy serves, and one client's failed logins would lock out every operator.
* On Windows the router installed no stop handler, so a stop skipped the final save, and `router.state_dir` had to
  start with `/`.

## Decision Drivers

* Routing, roles, the agent protocol and the clients' APIs stay as they are; only how the router is hosted changes.
* Nothing changes for an existing configuration.
* Behind a proxy, every address-based check sees the client's address, never the proxy's.
* A proxy setup that would weaken a check is refused when the configuration loads, not discovered later.
* The hosting product (IIS, nginx, an ingress) stays replaceable: the router does not depend on one of them.

## Considered Options

* **A hosting profile `proxy`** (`router.hosting.mode`): one loopback listener for both apps, the control app under a
  fixed path prefix, the client address taken from a forwarded header only when the socket peer is a configured
  trusted proxy, TLS left to the proxy, one instance per state folder, and a stop handler on Windows.
* **Keep two ports, let the proxy publish both.** Rejected: the process manager of a shared web server gives an
  application one port, and the address problem stays the same.
* **Trust `X-Forwarded-For` whenever it is present.** Rejected: any client that reaches the listener could choose its
  own address and pass the admin and enrollment networks.
* **Port the router to ASP.NET Core** so it runs natively in IIS. Rejected for this purpose: it rewrites the whole
  router to change how it is hosted, and it would still need the same address and port rules.
* **Leave segmentation to the proxy** (ADR-0143's advice behind a proxy). Kept as an additional layer, rejected as the
  only control: the router's own checks would stay blind.

## Decision Outcome

Chosen option: "A hosting profile `proxy`", because it keeps the router's logic and protocols unchanged, isolates
everything host-specific in one module (`hosting.py`), and turns the proxy topology into checked configuration instead
of an operator's assumption.

* `standalone` stays the default and behaves as before. A `router.hosting` block with `mode: standalone` and any other
  key is refused, so a half-written proxy block is not silently ignored.
* `proxy` listens on one literal loopback address (`listen`, its port optionally from the environment variable
  `listen_env` that a hosting module sets). The API keeps its paths at the root; the control app is mounted under
  `control_prefix` (default `/control`) with its own middlewares, and the API's client authentication lets that prefix
  through. Agents use `router.url: https://<host>/control`; the agent already appends `/v1/tunnel` to that URL, and the
  router builds agent download links from `public_url`. The prefix must be one path segment the API does not use; the
  router also refuses to start when a built API route lies under it.
* The client address is the socket peer, unless the peer lies in `trusted_proxies`; then it is the right-most entry of
  `client_address_header` that is not itself a trusted proxy. No header, an entry that is no plain address (port,
  brackets, `unknown`), or only trusted entries give no address, which matches no IP identity and no network list. The
  login failure counter, IP identities, the unauthenticated-source statistics, the admin networks, the enrollment
  networks and the tunnel's logged address use it. A request a trusted proxy forwarded never gets the internal identity
  of the UI's self-call, which reaches the listener directly.
* In `proxy` the configuration refuses a non-loopback listener, `api_tls` or `control_tls`,
  `allow_unauthenticated_loopback`, missing control users, empty or invalid `trusted_proxies`, and an IP client
  identity on loopback or a trusted proxy. ADR-0143's rule that a loopback listener needs a loopback admin network does
  not apply, because the list is checked against the forwarded address.
* The router takes an exclusive lock on `router.lock` in `state_dir` and refuses to start as a second instance.
* On Windows, Ctrl+C and Ctrl+Break set the stop event, so the closing steps run in either mode; `state_dir` accepts a
  drive path.
* The posture report gives `tls_terminated_by_proxy` (info, TM-02) with the trusted proxies instead of
  `api_without_tls`, and `admin_from_any_network` while `admin_networks` is empty, although the listener is loopback:
  the proxy publishes the admin part to everyone it serves.
* How IIS attaches the process (a process-managing module or ARR in front of a Windows service) is an operating choice
  per installation, documented with the requirements the proxy must meet; it is not part of this decision.

### Consequences

* Good, because the router can run on shared web servers and behind any reverse proxy with the same profile.
* Good, because admin networks, enrollment networks, IP identities and the login failure counter work behind a proxy,
  where before they saw only the proxy.
* Good, because ADR-0053's development switch can no longer meet a local proxy.
* Bad, because the hop from the proxy to the router is plain HTTP on loopback; ADR-0007's "TLS on every link" then
  holds up to the proxy, and the host itself is part of the trust boundary.
* Bad, because the address checks are only as good as the proxy's header: a proxy that passes a client's
  `X-Forwarded-For` through without setting or appending its own entry lets the client choose its address. This is an
  operating requirement the router cannot check.
* Bad, because local scripts that call the control app directly on the listener have no client address; with
  `admin_networks` set they must go through the proxy.
* Neutral: agents and UI bookmarks of a `proxy` installation use the prefix.

### Confirmation

`test/selftest_proxy_hosting.py` runs in CI, with the rejected cases first: a forwarded header from an untrusted peer
is ignored; a spoofed left-most address does not win; no header, a port, brackets, a network or only trusted entries
give no address; admin and enrollment networks refuse such requests before the login; two clients behind one proxy
have separate failure counters; a forwarded request does not get the internal identity; each refused configuration is
refused with its reason; `/control/v1/tunnel` reaches the tunnel handler, `/v1/tunnel` does not, and dot segments or
encoded slashes under the prefix reach no admin handler; an API route under the prefix stops the start; a second lock
on a state folder is refused; a console stop event sets the stop event; the posture report names the proxy.
`selftest_admin_networks.py`, `selftest_enrollment_networks.py`, `selftest_posture.py` and `selftest_security.py`
still pass.
