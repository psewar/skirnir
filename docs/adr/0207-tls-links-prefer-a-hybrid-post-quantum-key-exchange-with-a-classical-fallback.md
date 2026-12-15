---
status: proposed
date: 2026-12-15
decision-makers: maintainer
---

# TLS links prefer a hybrid post-quantum key exchange, with a classical fallback

> Part of the post-quantum transition described in `design/post-quantum-cryptography.md`. Related: ADR-0208 (requiring
> it), ADR-0209 (reporting it), ADR-0210 (authentication stays classical), ADR-0211 (symmetric primitives stay).
> Tests: `test/selftest_tls_key_exchange.py`, `agent/keyexchange_test.go`.

## Context and Problem Statement

Every link Skirnir builds or accepts that crosses a network is TLS (ADR-0007): the control port with the agents' tunnels,
the web UI and enrollment; the API port with `api_tls`; the router's own connections to cloud providers, Hindsight, the
privacy and decision services, the session store, a node's TLS proxy and MQTT; the agent's connections to the router, to
MQTT and to a secret store. Prompts, answers, session content, memory and login data travel over them.

Their key exchange is X25519 or ECDH over a NIST curve. A recording of such a session can be decrypted once a quantum
computer large enough for Shor's algorithm exists ("harvest now, decrypt later"). Unlike a forged signature, this
attack works on traffic recorded today, so the key exchange is the urgent part of the transition. The libraries already
offer a fix: hybrid groups that combine a classical ECDH share with ML-KEM (FIPS 203), so a session key stays secret as
long as either part holds.

What the runtimes do, measured with real handshakes between a Go 1.27.5 client or server and each Python runtime (TLS
1.3 in every case):

| Runtime | TLS library | Default key exchange with a peer that has ML-KEM | Without ML-KEM at the peer |
|---|---|---|---|
| Agent, Go 1.27.5 (`crypto/tls`, `CurvePreferences` unset) | Go | X25519MLKEM768 | classical (X25519, P-384) |
| Router image, Python 3.15.2 | OpenSSL 3.5.9 | X25519MLKEM768 | classical |
| Debian 13 system Python 3.13.5 (`install.sh`) | OpenSSL 3.5.9 | X25519MLKEM768 | classical |
| IIS package, embeddable CPython 3.14.10 | OpenSSL 3.5.9 | X25519MLKEM768 | classical |
| Python 3.12 with OpenSSL 3.0.16 (like Debian 12) | OpenSSL 3.0 | classical only (P-384, X25519) | classical |

Go enables X25519MLKEM768 by default from 1.24 and SecP256r1MLKEM768 and SecP384r1MLKEM1024 from 1.26
(`crypto/tls/defaults.go`); OpenSSL from 3.5 puts X25519MLKEM768 first in its default group list and sends key shares
for it and for X25519. So the agent and every router runtime with OpenSSL 3.5 already negotiate a hybrid key exchange
with a peer that offers one, and fall back for one that does not. Behind a reverse proxy (the IIS package, nginx;
ADR-0153) the proxy ends the clients' and agents' TLS and its library decides; Windows' Schannel has X25519MLKEM768 on
Windows 11 and Windows Server 2025 with current updates, for TLS 1.3 only and not enabled by default. Nothing in Skirnir showed or protected that: a router on
OpenSSL 3.0 runs classical without a word, and a future change that set a group list (Python's `set_ecdh_curve`, Go's
`CurvePreferences`) would silently drop the hybrid groups.

How should Skirnir use hybrid key exchange on its TLS links without breaking peers that do not have it?

## Decision Drivers

* Confidentiality of recorded traffic against a future quantum computer, first on the links that carry prompts and
  answers (tunnel, API port) and logins (control port).
* Every existing configuration keeps working without edits; a peer without ML-KEM (OpenSSL 3.0, an old client, a cloud
  provider or PostgreSQL server outside the operator's control) must still connect.
* No cryptography of our own and no third-party crypto provider: the TLS libraries' defaults are maintained by their
  security teams and improve with each release.
* State is reported as a fact (AGENTS.md); a runtime without ML-KEM is a visible finding, not silence.
* Works on every supported router runtime (systemd install on Debian or Ubuntu, router image, IIS package) and on the
  agent on Windows and Linux.

## Considered Options

1. **Document only.** Rejected: nothing would tell an operator on OpenSSL 3.0 that every link is classical, and
   nothing would catch a change that drops the hybrid groups.
2. **Chosen: keep the libraries' defaults everywhere (hybrid first, classical fallback), write no group list in code
   for the default, test that the defaults negotiate the hybrid group, and report a runtime without ML-KEM.**
3. **Write an explicit group list in code** (Python `SSLContext.set_groups`, Go `CurvePreferences`) for the default.
   Rejected: Python before 3.15 cannot set a hybrid group at all (`set_ecdh_curve` takes one classical curve; `X25519MLKEM768`
   is "unknown elliptic curve name" on 3.13), a list in code freezes today's choice and would hold back a later
   library default, Go ignores the order of `CurvePreferences` anyway, and OpenSSL's default already sends the right key
   shares (an explicit list risks an extra round trip).
4. **Pure ML-KEM** (`MLKEM768`, `MLKEM1024`) instead of hybrid groups. Rejected: no classical safety net if ML-KEM or its
   implementation turns out weak; hybrid is what the IETF standardised (RFC 10024), what browsers and the libraries deploy
   by default, and what BSI TR-02102-1 recommends for the transition (post-quantum methods in hybrid use only).
5. **Ship a post-quantum provider (oqs-provider) or our own OpenSSL build for OpenSSL 3.0 to 3.4.** Rejected: a crypto
   provider outside the distribution and outside the hash-locked dependencies (ADR-0074, ADR-0121), maintained by us;
   the supported route is a runtime with OpenSSL 3.5 (Debian 13, Ubuntu 26.04 LTS, the router image, the IIS package).
6. **Go's process-wide `GODEBUG=tlskex=pq`** for the agent. Rejected for the default: it removes the fallback for all of
   the agent's connections (MQTT broker, secret store), not only the router link; ADR-0208 restricts per connection.

## Decision Outcome

Chosen option 2.

* **Router.** Listeners (`tls_policy.server_context`) and outgoing connections (aiohttp's contexts, asyncpg, paho) keep
  OpenSSL's group list. With OpenSSL 3.5 or newer the router offers and prefers X25519MLKEM768 to every client, agent and
  backend, and falls back to classical groups for a peer without ML-KEM. TLS 1.2 stays allowed by default, as before.
* **Agent.** The tunnel, update downloads, the TLS proxy in front of Ollama, MQTT and the secret store keep Go's
  default curve preferences (X25519MLKEM768, SecP256r1MLKEM768, SecP384r1MLKEM1024 first, then classical).
  `routerTLSConfig` still returns no configuration when nothing is set, as before.
* **Router runtime.** A router whose OpenSSL lacks ML-KEM (before 3.5) logs `TLS key exchange: classical only` at start,
  and the posture report has the finding `tls_key_exchange_classical` (medium, TM-18) with the next step: run it on
  OpenSSL 3.5 or newer. `install.sh` still accepts Debian 12; the finding makes the trade visible.
* **Guarded by tests**, not by convention: the self-test handshakes the router's real contexts, the Go tests the agent's.

### Consequences

* Good, because every link between components on OpenSSL 3.5 and Go 1.27 already gets a hybrid key exchange, and the
  tests keep it so.
* Good, because no configuration changes and no peer is cut off: fallback is the libraries' own negotiation.
* Good, because a later library default (more hybrid groups, different key shares) reaches Skirnir without a release.
* Bad, because protection depends on both ends: a classical peer (Debian 12's OpenSSL, an older client, a provider)
  still gets a classical session. The posture report and the tunnel fact (ADR-0209) show it; ADR-0208 can refuse it.
* Bad, because a hybrid ClientHello is about 1.2 KB larger, which a few old middleboxes mishandle; the fallback does
  not cover a middlebox that drops the packet.
* Neutral: authentication (certificates, the agent's key) stays classical (ADR-0210); symmetric parts need no change
  (ADR-0211).

### Confirmation

* `test/selftest_tls_key_exchange.py` (CI job `python` on OpenSSL 3.0, and on the router image in the `container` job
  on OpenSSL 3.5): the router's listener serves a default client with X25519MLKEM768 where the runtime has ML-KEM and a
  classical client and a TLS 1.2 client with a classical group; aiohttp's verified and unverified contexts offer the
  hybrid group; `tls_key_exchange_classical` for a runtime without ML-KEM.
* `agent/keyexchange_test.go` (`go test ./...` on Linux and Windows): the tunnel's dialer negotiates X25519MLKEM768 with
  a Go router stand-in by default and a classical group with one that has none.

## More Information

* Go: `crypto/tls` `Config.CurvePreferences` documentation and `defaults.go` (GODEBUG `tlsmlkem`, `tlssecpmlkem`).
* OpenSSL 3.5 release notes (ML-KEM, default groups with X25519MLKEM768).
* OpenSSL release strategy: 3.5 is a long-term support release; 3.0 is out of upstream support.
* RFC 10024 (hybrid ECDHE-MLKEM key agreement for TLS 1.3, codepoints 4587 to 4589; IANA marks X25519MLKEM768
  recommended); FIPS 203 (ML-KEM).
* NIST IR 8547 (final, October 2026): quantum-vulnerable public-key algorithms deprecated after 2030 and disallowed
  after 2035. BSI TR-02102-1 (version 2026-01): post-quantum methods recommended in hybrid use only.
* Microsoft: Schannel supports TLS 1.3 with the ML-KEM hybrid groups (generally available in July 2026, off by default,
  enabled with `Enable-TlsEccCurve`).
