---
status: proposed
date: 2026-12-15
decision-makers: maintainer
---

# Router and agent can require the hybrid key exchange on their links

> Builds on ADR-0207. Settings: `router.control_tls.key_exchange` (router 0.75.0), `router.key_exchange` (agent
> 0.45.0). Tests: `test/selftest_tls_key_exchange.py`, `agent/keyexchange_test.go`.

## Context and Problem Statement

With ADR-0207 the hybrid key exchange is preferred and a peer without ML-KEM falls back to a classical one. For the
links the operator controls at both ends, mainly the tunnel between agent and router, a fallback is not always wanted: a
router moved back to a host with OpenSSL 3.0, a reverse proxy in front of it that lacks ML-KEM, or a client that offers
no hybrid group would get a classical session, and a recording of it stays exposed. TLS 1.3 already prevents an attacker
from downgrading two peers that both offer a hybrid group (the transcript is signed), so the case is a peer that cannot,
not an active attacker. An operator who wants the guarantee needs a way to refuse such a peer instead of finding it later
in a report.

What can enforce it: Go sets the groups per connection (`tls.Config.CurvePreferences`). Python can set them only from 3.15
(`ssl.SSLContext.set_groups`); before that, `set_ecdh_curve` accepts one classical curve and no hybrid group, and
Python cannot even read which group a connection used (`SSLSocket.group`, 3.15). With `set_groups("X25519MLKEM768:...")`
on Python 3.15 with OpenSSL 3.5, a client offering only classical groups fails the handshake (`NO_SUITABLE_KEY_SHARE`).

Should Skirnir offer such a requirement, where, and what happens on a runtime that cannot honour it?

## Decision Drivers

* Existing configurations keep working: a new option defaults to the previous behaviour (AGENTS.md).
* A setting that cannot be honoured must not be silently ignored: the router refuses to start with the state and the
  next step (AGENTS.md, "Tools check their own preconditions").
* Only links the operator controls at both ends; peers outside that control (cloud providers, a hosted PostgreSQL) must
  not be cut off by a router-wide switch.
* The refusal happens in the handshake, before any login data is sent.

## Considered Options

1. **No requirement, preference only (ADR-0207).** Rejected as the only choice: the operator who wants the guarantee
   cannot get it.
2. **Require by default.** Rejected: it would break routers on Debian 12 or Ubuntu 24.04 LTS (OpenSSL 3.0), every router on
   a Python before 3.15 (Debian 13 ships 3.13), browsers and API clients without ML-KEM, and every existing deployment
   behind a reverse proxy.
3. **One switch for all links, outgoing included.** Rejected: cloud providers, PostgreSQL and the MQTT broker decide
   their own TLS; requiring hybrid there would turn their configuration into an outage of the router.
4. **Emulate the requirement on Python before 3.15** by reading the negotiated group through `ctypes` from libssl and
   closing classical connections after the handshake. Rejected: an unsupported binding into the TLS library, and the
   refusal would come after the handshake instead of in it.
5. **Chosen: an opt-in setting on each side of the router-agent links.**

## Decision Outcome

Chosen option 5.

* **Router: `router.control_tls.key_exchange`**, `hybrid_preferred` (default, the library's group list, as before) or
  `hybrid_required`. Required allows only X25519MLKEM768, SecP256r1MLKEM768 and SecP384r1MLKEM1024 and therefore TLS 1.3
  only, on every listener that uses `control_tls`: the control port (tunnels, web UI, `/admin`, enrollment) and the API
  port with `api_tls`. A client or agent without a hybrid group is refused in the handshake.
  * The configuration refuses it without `control_tls.cert` and `key` (no TLS listener to restrict) and behind a reverse
    proxy (`hosting.mode: proxy`, ADR-0153), where TLS ends at the proxy: there the proxy must require it.
  * At start the router checks its own runtime (`tls_policy.refusal`): OpenSSL 3.5 or newer with ML-KEM, and Python
    3.15 or newer (`set_groups`). Otherwise it does not start and says which of the two is missing and what to do (run
    the router image, or set `hybrid_preferred`). Debian 13's system Python (3.13) has the hybrid groups but cannot
    require them; the router image (Python 3.15, OpenSSL 3.5) can.
  * Not in `settings.EDITABLE`: a web UI session cannot loosen it.
* **Agent: `router.key_exchange`**, `hybrid_preferred` (default) or `hybrid_required`. Required sets `CurvePreferences` to
  the three hybrid groups and `MinVersion` to TLS 1.3 for the tunnel and update downloads (`routerTLSConfig`). A router
  or reverse proxy without ML-KEM fails the handshake, so no hello, signature or fact reaches it. An explicit
  `CurvePreferences` is not affected by `GODEBUG=tlsmlkem=0`. An unknown value is refused by `check-config` and at start.
* **Outgoing links of the router** (cloud, Hindsight, privacy and decision services, session store, a node's TLS proxy,
  MQTT) and the agent's MQTT and secret store keep preferring hybrid with fallback (ADR-0207).

### Consequences

* Good, because an operator can rule out a classical tunnel at either end, and a misconfiguration shows as a refused
  connection with a reason instead of a silent downgrade.
* Good, because nothing changes for existing configurations.
* Bad, because `hybrid_required` on the router needs the router image (or another Python 3.15 runtime) today; the
  systemd install on Debian 13 can prefer but not require it until its Python is 3.15.
* Bad, because a required router refuses every client without ML-KEM on the API port too, which may include older
  Home Assistant, curl or SDK builds on OpenSSL 3.0; the operator has to know their clients.
* Neutral: requiring on the agent alone already protects its tunnel, whatever the router runs.

### Confirmation

* `test/selftest_tls_key_exchange.py`: on the router image, a required listener refuses a client offering only a
  classical group and a TLS 1.2 client and serves a hybrid one; stand-in ssl modules for OpenSSL 3.0, OpenSSL 3.5 on
  Python 3.13, OpenSSL 3.5 on Python 3.15, OpenSSL without ML-KEM and LibreSSL decide the refusal at start; on a runtime
  that cannot require it, `router.py` exits with code 2 and the refusal; the configuration refuses unknown values,
  required without a certificate and required behind a reverse proxy.
* `agent/keyexchange_test.go`: required offers only the hybrid groups with TLS 1.3, reaches a router with ML-KEM, and is
  refused by a router with classical groups only before any hello is sent; `validate` refuses an unknown value and
  `hybrid_required` with a plain `http://` router URL, which has no key exchange to require.
