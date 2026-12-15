# Post-quantum cryptography

> Decisions and reasons:
> [ADR-0207](../docs/adr/0207-tls-links-prefer-a-hybrid-post-quantum-key-exchange-with-a-classical-fallback.md) (hybrid key
> exchange with fallback),
> [ADR-0208](../docs/adr/0208-router-and-agent-can-require-the-hybrid-key-exchange-on-their-links.md) (requiring it),
> [ADR-0209](../docs/adr/0209-the-key-exchange-of-the-runtime-and-of-each-tunnel-is-reported-as-a-fact.md) (reporting it),
> [ADR-0210](../docs/adr/0210-certificates-node-identities-and-pins-stay-classical-for-now.md) (authentication stays
> classical for now),
> [ADR-0211](../docs/adr/0211-symmetric-primitives-hashes-and-hmacs-stay-as-they-are.md) (symmetric parts stay),
> [ADR-0213](../docs/adr/0213-agent-updates-can-require-a-hybrid-ed25519-and-ml-dsa-65-signature.md) (hybrid agent-update
> signature).
> Operator guide: [install-router](../docs/install-router.md#post-quantum-key-exchange),
> [install-agent](../docs/install-agent.md#post-quantum-key-exchange). Code: `router/skirnir_router/tls_policy.py`,
> `agent/routertls.go`.

This document lists every place where Skirnir uses cryptography, sorts it by what a quantum computer would break, and
describes what Skirnir does about each. A cryptographically relevant quantum computer does not exist today; the risk
that matters now is that traffic recorded today can be decrypted once one does.

## Three classes of risk

| Class | What a quantum computer does | When it hurts | Urgency |
|---|---|---|---|
| **Key exchange** (X25519, ECDH, RSA key transport) | Shor's algorithm recovers the session key from a recorded handshake | Traffic recorded **today** is decrypted later ("harvest now, decrypt later") | High: protect now |
| **Signatures and authentication** (RSA, ECDSA, Ed25519) | Shor's algorithm forges signatures or derives private keys from public ones | Only once the quantum computer exists, at the time of the attack; long-lived trust anchors must be replaced before then | Medium: plan, start with long-lived anchors |
| **Symmetric primitives and hashes** (AES, ChaCha20, SHA-256, HMAC, PBKDF2) | Grover's algorithm at most halves the security level, with long sequential runs | Practically not: 256-bit keys and SHA-256 keep about 128 bits | Low: no change |

## Inventory

Each entry was confirmed in the code. "Hybrid by default" means: the library's default offers a hybrid group
(X25519MLKEM768 first) and falls back to a classical one for a peer without it.

### Key exchange (TLS and SSH)

| # | Link | Side, code | Library | Status |
|---|---|---|---|---|
| K1 | Control port 11435: agents' tunnels (`wss`), web UI, `/admin`, enrollment, `/metrics` | router server, `app.py` → `tls_policy.server_context` | Python `ssl` / OpenSSL | hybrid by default on OpenSSL ≥ 3.5; `hybrid_required` opt-in (Python ≥ 3.15) |
| K2 | API port 11434 with `api_tls` (Ollama, OpenAI, Anthropic, Responses APIs) | router server, same context as K1 | Python `ssl` | as K1 |
| K3 | Agent → router tunnel and agent update downloads | agent client, `tunnel.go`, `updater.go`, `routertls.go` | Go `crypto/tls` | hybrid by default; `router.key_exchange: hybrid_required` opt-in; negotiated group reported as `tunnel_key_exchange` |
| K4 | Router → agent TLS proxy in front of Ollama (direct nodes, certificate pinned by fingerprint) | router client `nodes.py` (aiohttp, unverified context + pin); agent server `proxy.go` | OpenSSL / Go | hybrid by default when the router has OpenSSL ≥ 3.5 |
| K5 | Router → cloud providers | `cloud.py`, shared aiohttp session | Python `ssl` | hybrid by default; the provider decides |
| K6 | Router → Hindsight memory, privacy classifier and decision services (when given `https://` URLs) | `hindsight.py`, `privacy.py`, `decision/` | Python `ssl` | hybrid by default; the service's TLS decides |
| K7 | Router → PostgreSQL session store (`sslmode` in the DSN) | `session_store.py` (asyncpg) | Python `ssl` | hybrid by default; the server's OpenSSL decides |
| K8 | Router → MQTT broker (Home Assistant) | `ha.py` (paho, `tls_set`) | Python `ssl` | hybrid by default; the broker decides |
| K9 | Router → Ollama release sources (GitHub API and downloads) | `ollamaupdate.py` (aiohttp) | Python `ssl` | hybrid by default |
| K10 | Agent → MQTT broker, secret store (Universal Auth API), Ollama release source | `mqtt.go`, secret store client, `ollamaupdate.go` | Go `crypto/tls` | hybrid by default |
| K11 | Browsers → web UI | router server (K1) | | hybrid when browser and router support it (current browsers offer X25519MLKEM768) |
| K12 | Behind a reverse proxy or IIS (`hosting.mode: proxy`) | TLS ends at the proxy; loopback HTTP to the router | the proxy's | the proxy decides; posture `tls_key_exchange_at_proxy` |
| K13 | Router self-calls (UI *Try it*, decision engine's local LLM) | `admin.py`, `decision/local_llm.py`, loopback, `ssl=False` | Python `ssl` | loopback only; same server context |
| K14 | Container health check | `router/container/healthcheck.py`, loopback | Python `ssl` | loopback only |
| K15 | Maintainer's deploy tool → router host (SSH) | `deploy/deploy.py` (paramiko) | paramiko | paramiko 5.1 (the CI lock) offers `mlkem768x25519-sha256` first; the server's OpenSSH decides |
| K16 | Speech services (Wyoming) | `speech.py` | none | no TLS at all (posture `speech_listener_on_network`); not a cryptographic question |

### Signatures and authentication

| # | What | Code | Algorithm | Status |
|---|---|---|---|---|
| S1 | Router's TLS certificate, verified by agents, browsers and clients | `control_tls`, agents' `router.ca_file` | RSA or ECDSA (public or private CA) | classical (ADR-0210) |
| S2 | Agent update manifest, signed by the operator, verified by the agent (and checked by the router) | `deploy/agent_keys.py`, `agentupdate.py`, `updater.go` | Ed25519, several trusted keys (ADR-0020, ADR-0054, ADR-0058); optionally hybrid with ML-DSA-65 | hybrid once a node lists an ML-DSA key (`update.mldsa_public_keys`, agent 0.46.0, ADR-0213); Ed25519 alone otherwise |
| S3 | Agent identity, login signature over the router's nonce, node fingerprint | `identity.go`, `registry.py` | Ed25519, SHA-256 fingerprint | classical (ADR-0210) |
| S4 | Agent TLS proxy certificate, pinned by the router | `proxy.go`, `nodes.py` | self-signed ECDSA P-256, SHA-256 pin | classical (ADR-0210) |
| S5 | Release provenance of the agent binaries; the Windows release binary has no Authenticode signature (ADR-0179) | `release-provenance.yml` | Sigstore (ECDSA) | third-party service; classical (ADR-0210) |
| S6 | Hindsight image in the live memory smoke | ADR-0197 (cosign) | ECDSA | third party |
| S7 | Ollama archives | `ollamaupdate.go` | SHA-256 from the release's `sha256sum.txt` over TLS (K10) | authenticity rests on TLS to the source (its certificate: S1-like) |

### Symmetric primitives and hashes

| # | What | Code | Primitive | Status |
|---|---|---|---|---|
| H1 | Client tokens, cached Basic logins | `auth.py`, `setup_init.py` | SHA-256 digest of a 256-bit random token, constant-time compare | stays (ADR-0211) |
| H2 | Control-port passwords | `auth.py` | PBKDF2-HMAC-SHA256 | stays |
| H3 | Memory bank identifiers, signed session handoffs, prefix affinity, upstream profile | `memory.py`, `memory_skills.py`, `session_exchange.py`, `request.py`, `upstreamprofile.go` | HMAC-SHA256 with secret keys | stays |
| H4 | Fingerprints and file hashes | `registry.py`, `nodes.py`, `deploy/`, `router/iis/package.py`, `supervisor.go` | SHA-256 | stays |
| H5 | Tokens, nonces, request ids | `secrets`, `crypto/rand` | CSPRNG, 32 bytes for secrets | stays |
| H6 | TLS record protection, Windows key storage | OpenSSL/Go defaults, DPAPI | AES-GCM, ChaCha20-Poly1305 | stays |
| H7 | Decision capture group label | `decision/capture.py` | SHA-1, not a security use | stays |

## What the runtimes can do

Measured with real handshakes between a Go 1.27.5 client or server and each Python runtime, all TLS 1.3:

| Runtime | Library | Hybrid group by default | Can require it (`set_groups`) | Can name a connection's group |
|---|---|---|---|---|
| Agent, Go 1.27.5 | Go | yes: X25519MLKEM768, SecP256r1MLKEM768, SecP384r1MLKEM1024 | yes (`CurvePreferences`) | yes (`ConnectionState().CurveID`) |
| Router image, Python 3.15.2 | OpenSSL 3.5.9 | yes | yes | yes |
| Debian 13 system Python 3.13.5 (`install.sh`) | OpenSSL 3.5.9 | yes | no | no |
| IIS package, CPython 3.14.10 (embeddable) | OpenSSL 3.5.9 | yes | no | no |
| Python with OpenSSL 3.0 (Debian 12, Ubuntu 24.04 LTS) | OpenSSL 3.0 | no | no | no |

Distribution packages: Debian 13 ships OpenSSL 3.5, Debian 12 3.0. Ubuntu 24.04 LTS ships 3.0 and 25.04 3.4; 26.04 LTS
is the oldest supported Ubuntu with 3.5.

* Go enables X25519MLKEM768 by default from 1.24 and the two NIST-curve hybrids from 1.26; `GODEBUG=tlsmlkem=0` and
  `tlssecpmlkem=0` turn them off, an explicit `CurvePreferences` is not affected. From 1.27.5 the client sends key
  shares for X25519MLKEM768 and P-384, and the process-wide `GODEBUG=tlskex=pq` allows post-quantum groups only (not
  used, ADR-0207). Go 1.27 adds `crypto/mldsa` and ML-DSA signature schemes in TLS 1.3; 1.24 added `crypto/mlkem`.
* OpenSSL 3.5 (a long-term support release) is the first release with ML-KEM (and ML-DSA,
  SLH-DSA) and puts X25519MLKEM768 first in its default group list, sending key shares for it and for X25519. 3.0 to
  3.4 have none. Python's `ssl` module writes no group list unless told to, so every context the router and its
  libraries build (aiohttp, asyncpg, paho) inherits that default.
* Python 3.15 adds `SSLContext.set_groups`, `SSLContext.get_groups` (needs OpenSSL 3.5) and `SSLSocket.group`. Before
  3.15, `set_ecdh_curve` accepts one classical curve; a hybrid name is "unknown elliptic curve name".
* `cryptography` has `mldsa` and `mlkem` from 47.0.0, usable with the OpenSSL its wheels bundle from 48.0.0. 50.0.2
  (the router image and the CI lock) has both; Debian 13's `python3-cryptography` 43.0.0 has neither.
* Windows' Schannel, which ends TLS for IIS, has the hybrid groups on Windows 11 and Windows Server 2025 with current
  updates, for TLS 1.3 only and not enabled by default (`Enable-TlsEccCurve -Name X25519_MLKEM768 -Position 0`).
* The hybrid groups are standardised in RFC 10024 (codepoints 4587 to 4589); IANA marks X25519MLKEM768 recommended.
  NIST IR 8547 deprecates quantum-vulnerable public-key algorithms after 2030 and disallows them after 2035; BSI
  TR-02102-1 recommends post-quantum methods in hybrid use only.

## Key exchange: how it works

**Default, everywhere: hybrid preferred, classical fallback** (ADR-0207). Skirnir writes no group list for the default;
the libraries negotiate. A peer with ML-KEM gets X25519MLKEM768, every other peer the classical group it got before.

**Requiring it on the router-agent links** (ADR-0208):

* Router `router.control_tls.key_exchange: hybrid_required` restricts the control port and, with `api_tls`, the API port
  to X25519MLKEM768, SecP256r1MLKEM768 and SecP384r1MLKEM1024 and so to TLS 1.3. The configuration refuses it without
  `control_tls` and behind a reverse proxy; the start refuses it on a runtime without ML-KEM or without `set_groups`
  (`tls_policy.refusal`), naming what is missing.
* Agent `router.key_exchange: hybrid_required` offers only those groups on the tunnel and update downloads; a router
  or reverse proxy without them fails the handshake before any login data is sent.

**Reporting** (ADR-0209):

* Start log: `TLS key exchange: hybrid post-quantum X25519MLKEM768 preferred, classical fallback (Python … with OpenSSL
  …)` or `classical only (…)`; with `hybrid_required` also which groups the listeners require.
* Posture (start and `router.py --posture`): `tls_key_exchange_classical` (medium) for a runtime without ML-KEM,
  `tls_key_exchange_at_proxy` (info) behind a reverse proxy.
* Per node: the agent's `tunnel_key_exchange` fact (agent 0.45.0) in `/admin/state` and, for a group without ML-KEM,
  the node finding `tunnel_key_exchange_classical` (medium) in the node view and the log.

## Hybrid agent-update signature (S2)

The update trust anchor sits in every node's configuration and is slow to replace, and a forged update runs code on
every node, so it is the first signature to move ([ADR-0213](../docs/adr/0213-agent-updates-can-require-a-hybrid-ed25519-and-ml-dsa-65-signature.md)).

* **Signer** (`deploy/agent_keys.py`, `deploy.py --agent`): an optional ML-DSA-65 key next to the Ed25519 key, the
  same lifecycle with `--mldsa`. Once it exists, every release carries `signature_mldsa65` over the same canonical
  manifest bytes (pure ML-DSA, empty context). Needs `cryptography` 48 or newer; the tool refuses to sign otherwise.
* **Agent** (`updater.go`, agent 0.46.0): with `update.mldsa_public_keys` it verifies the Ed25519 signature first, then
  the ML-DSA-65 one with Go's `crypto/mldsa`, before it reads the manifest; either half alone is refused. It reports
  what it requires as the fact `update_signatures`.
* **Router** (`agentupdate.py`, router 0.76.0): checks only the form of `signature_mldsa65` (Debian 13's
  `cryptography` has no ML-DSA), passes it on, and refuses to send a release without it to a node that requires it.
* **Interoperability**: `agent/testdata/mldsa65-vector.json`, signed by Python's `cryptography`, verifies in Go
  (`updater_mldsa_test.go`) and in Python (`selftest_update_signature.py`).

## Next steps and open points

* **Agent update signature (S2)**: hybrid on nodes that list an ML-DSA key (ADR-0213). `agent/Set-UpdateKey.ps1`
  does not set ML-DSA keys yet; on Windows the key goes into the configuration file by hand.
* **Routers on OpenSSL 3.0** (Debian 12, Ubuntu 24.04 LTS) stay classical until their host moves to a release with
  OpenSSL 3.5 or the router moves to the router image; the posture report names it on every start. After such an upgrade
  `install.sh` creates the router's venv again for the new Python version (ADR-0214).
* **`hybrid_required` on the systemd install** needs Python 3.15; Debian 13 ships 3.13. The router image has it.
* **Reverse proxies and IIS** decide the key exchange of their clients; the tunnel fact shows the result for agents.
  nginx or HAProxy on OpenSSL 3.5 offer the hybrid group by default; IIS only once the group is enabled in Schannel.
* **Authentication (S1, S3, S4)** stays classical until the triggers in ADR-0210.
