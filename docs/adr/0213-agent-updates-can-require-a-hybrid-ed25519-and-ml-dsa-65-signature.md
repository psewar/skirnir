---
status: proposed
date: 2026-12-15
decision-makers: maintainer
---

# Agent updates can require a hybrid Ed25519 and ML-DSA-65 signature

> Extends ADR-0020 (agent update through the router), ADR-0058 (key rotation), ADR-0066 (no implicit key) and ADR-0068
> (standalone key tool). Tests: `test/selftest_update_signature.py`, `agent/updater_mldsa_test.go`.

## Context and Problem Statement

An agent installs a new binary only when the release manifest carries a valid Ed25519 signature by the operator's key
(ADR-0020); the router cannot sign. The public key sits in every node's configuration and is slow to replace: a node
without remote access needs someone at the machine, and a lost key means every node refuses releases until each one is
changed (ADR-0066). A forged manifest runs code on every node.

Ed25519 falls to Shor's algorithm once a cryptographically relevant quantum computer exists. Unlike a recorded key
exchange, a forgery needs that computer at the time of the attack. But the trust anchor has to be in place on every node
*before* then, and rolling a new one out takes long. NIST IR 8547 deprecates quantum-vulnerable signatures after 2030
and disallows them after 2035. BSI TR-02102-1 recommends post-quantum signatures in hybrid use only for now.

The libraries Skirnir already uses can do ML-DSA (FIPS 204):

* Go 1.27 (the agent's toolchain) has `crypto/mldsa` with `Verify`, `NewPublicKey` and deterministic key generation from
  a 32-byte seed.
* `cryptography` has `MLDSA65PrivateKey` from 47.0.0, usable with the OpenSSL its wheels bundle from 48.0.0; 50.0.2 (CI
  and router image) reports `backend.mldsa_supported()`. Debian 13's `python3-cryptography` 43.0.0 has no ML-DSA.
* A signature made by Python's `cryptography` verifies in Go, and the same seed derives the same public key in both
  (vector in `agent/testdata/mldsa65-vector.json`, checked from both sides).

Should the agent-update signature move to post-quantum, and how, without breaking nodes or the operator's key handling?

## Decision Drivers

* The update trust anchor is the longest-lived and most valuable signature in Skirnir: start the transition there.
* No node may break: existing configurations, older agents and older routers keep working.
* No loss of today's security if ML-DSA or its implementation turns out weak (it is young).
* The agent verifies; the router only passes data through (a compromised router must not gain anything).
* State as a fact: the router knows what a node requires before it sends an order.
* Tools check their own preconditions: the signer refuses what nodes would refuse.

## Considered Options

1. **Keep Ed25519 only.** Rejected: the anchor would have to change on every node later under time pressure.
2. **Chosen: an optional hybrid signature.** A second key, ML-DSA-65, signs the same canonical manifest bytes. A node
   with `update.mldsa_public_keys` requires both signatures; a node without that setting behaves as before.
3. **ML-DSA alone, replacing Ed25519.** Rejected: no classical safety net if ML-DSA or an implementation breaks. Every node
   would also have to switch at once.
4. **SLH-DSA (FIPS 205, hash-based).** Rejected for now: very conservative assumptions, but signatures of 7.8 to 49 KB
   and slow signing, and no support in Go's standard library. ML-DSA is what the libraries and BSI's hybrid
   recommendation cover.
5. **ML-DSA-44 or ML-DSA-87 instead of ML-DSA-65.** ML-DSA-65 (NIST category 3) matches the ML-KEM-768 of the hybrid
   TLS key exchange; 44 (category 2) would make the long-lived update anchor the weakest post-quantum part of the
   system, and 87 (category 5) grows the signature by 40 % (4627 bytes) and the key by a third for a margin the classical half does not have
   either. The parameter set is part of the field name (`signature_mldsa65`), so a later change is a new
   field, not a reinterpretation.
6. **A composite signature format** (one encoded value holding both, as IETF LAMPS drafts define for X.509). Rejected:
   a separate field keeps the Ed25519 path byte for byte as before, older agents ignore the new field, and there is no
   certificate here that would need the composite encoding.
7. **Router pre-check of the ML-DSA signature** (like the optional Ed25519 self-check, `modes.agent_update.public_key`).
   Rejected: the router on Debian 13 has no ML-DSA in its `cryptography`, and the agent is the trust point anyway. The
   router checks only the form (base64 of exactly 3309 bytes) and drops a malformed value.
8. **Require ML-DSA by default on new agents.** Rejected: an agent without a configured ML-DSA key has nothing to verify
   against; the requirement follows from configuring a key.

## Decision Outcome

Chosen option 2.

* **Signer** (`deploy/agent_keys.py`): an optional ML-DSA-65 key `agent-update.mldsa65.key` (base64 seed, 0600) with
  the same lifecycle as the Ed25519 key (`create`, `next`, `use-next`, `replace-lost` with `--mldsa`; own retired and
  recovery files). It is never created without the Ed25519 key. `sign-release` and `deploy.py --agent` sign with both
  keys once the ML-DSA key exists (`signature_mldsa65` in `manifest.json`, pure ML-DSA, empty context). They refuse
  before writing or connecting when the key exists but the installed `cryptography` cannot use it.
* **Router 0.76.0**: keeps a well-formed `signature_mldsa65` and passes it on in the update order. It refuses an order,
  sending nothing, when the node's facts say it requires `mldsa65` and the manifest has no ML-DSA signature, naming the
  fix. The updates view shows whether the stored release is hybrid-signed.
* **Agent 0.46.0**: `update.mldsa_public_keys` (list, rotation as with `public_keys`). Set, an order needs the Ed25519
  signature and an ML-DSA-65 signature valid under one of these keys; each half alone is refused. `check-config` refuses
  a malformed key with its position, and ML-DSA keys without an Ed25519 key. The hello reports
  `update_signatures` (`["ed25519"]` or `["ed25519", "mldsa65"]`).
* **Protocol**: optional `signature_mldsa65` in the update order, optional `update_signatures` in the facts.

### Consequences

* Good, because a node can trust a post-quantum anchor today, while Ed25519 still guards it if ML-DSA fails.
* Good, because nothing changes for a node or release without ML-DSA keys; older agents ignore the new field, and
  older routers leave it out, which a requiring node refuses (it then keeps its binary).
* Good, because the router learns the requirement as a fact and refuses before sending, instead of reading the agent's
  refusal.
* Bad, because the manifest and the order grow by about 4.4 KB, and each node's configuration by 2.6 KB per ML-DSA key.
* Bad, because the operator now keeps two keys and two rotations. `Set-UpdateKey.ps1` (Windows) does not handle ML-DSA
  keys yet: on Windows nodes `update.mldsa_public_keys` is edited in the configuration file, followed by `check-config`
  and a service restart.
* Neutral: node identities, the router certificate and the TLS proxy pins stay classical
  ([ADR-0210](0210-certificates-node-identities-and-pins-stay-classical-for-now.md)); this ADR moves only the update
  anchor.

### Confirmation

* `agent/updater_mldsa_test.go`: a hybrid order is accepted. A missing, foreign, malformed or swapped ML-DSA signature
  is refused, and so is a valid ML-DSA signature with a foreign Ed25519 one. A second listed key works (rotation).
  Without `mldsa_public_keys` the order is judged by Ed25519 alone, as before. The configuration refuses malformed
  keys and ML-DSA without Ed25519. The Python vector verifies in Go. Removing the ML-DSA check makes the test fail.
* `test/selftest_update_signature.py`: key lifecycle with `--mldsa`, both signatures in a signed release, Ed25519-only
  without the key, refusal with a `cryptography` that cannot use ML-DSA, the vector from the Python side, and the router:
  form check, pass-through, refusal for a requiring node, update view. Removing the router's refusal makes it fail.
* `test/selftest_protocol.py` and `agent/protocol_conformance_test.go`: the new fields are in the schemas.

## More Information

* FIPS 204 (ML-DSA); Go `crypto/mldsa` (Go 1.27); `cryptography` ML-DSA documentation and changelog (47.0.0 module,
  48.0.0 OpenSSL 3.5 support).
* NIST IR 8547 (final, October 2026); BSI TR-02102-1 (version 2026-01).
* Inventory and the key exchange part of the transition: `design/post-quantum-cryptography.md` and
  [ADR-0207](0207-tls-links-prefer-a-hybrid-post-quantum-key-exchange-with-a-classical-fallback.md) to
  [ADR-0211](0211-symmetric-primitives-hashes-and-hmacs-stay-as-they-are.md).
