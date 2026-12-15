---
status: proposed
date: 2026-12-15
decision-makers: maintainer
---

# Certificates, node identities and pins stay classical for now

> Part of the post-quantum transition (`design/post-quantum-cryptography.md`). The signature of agent updates is decided
> separately, because its trust anchor is long-lived and controls code execution on every node.

## Context and Problem Statement

Besides the key exchange (ADR-0207), Skirnir uses public-key signatures to authenticate peers:

* the router's TLS certificate (RSA or ECDSA, from a public or private CA), which agents, browsers and API clients verify;
* the agent's identity, an Ed25519 key pair: at every login it signs the router's nonce with its node name and public
  key, and the router recognises the node by the SHA-256 fingerprint of that key (enrollment, ADR-0041, ADR-0136);
* the agent's TLS proxy in front of Ollama, a self-signed ECDSA P-256 certificate whose SHA-256 fingerprint the router
  pins (direct nodes);
* the release provenance attestations, made with a third-party service. The Windows release binary carries no
  Authenticode signature (ADR-0179); an operator's own copy can.

A quantum computer that can run Shor's algorithm could forge these signatures or derive the private keys from the public
ones. Unlike a key exchange, this needs the quantum computer at the time of the attack: recording traffic today does
not help to impersonate a peer today. A node key derived later from a recorded public key would let an attacker log in
as that node from then on, which revocation in the web UI ends.

Post-quantum signatures exist (ML-DSA, FIPS 204): Go 1.27 has `crypto/mldsa` and ML-DSA signature schemes in TLS 1.3,
OpenSSL 3.5 and the `cryptography` package (from 48.0.0 with OpenSSL 3.5) have ML-DSA. But no public CA issues ML-DSA certificates, browsers and the
clients that call Skirnir's API do not accept them, and a router on OpenSSL 3.0 could not verify them.

Should Skirnir move authentication to post-quantum signatures now?

## Decision Drivers

* Spend the transition effort where recording today causes harm later (the key exchange) and where a trust anchor is
  long-lived and hard to replace (the update signature), before the rest.
* Do not break clients: whatever authenticates the router must be accepted by agents, browsers and API clients.
* Do not run a private PKI or new key formats without an ecosystem that verifies them.

## Considered Options

1. **Move now:** ML-DSA certificates for the router (private CA), ML-DSA identities for agents, an ML-DSA certificate for
   the agent's proxy. Rejected: browsers and API clients would refuse the router, and nodes and routers on older
   libraries could not log in; a dual (classical and ML-DSA) certificate chain is not supported by the Python ssl module.
2. **Hybrid node identity now** (Ed25519 plus ML-DSA over the login nonce). Rejected for now: a protocol and registry
   change that protects only against an attacker who already has a quantum computer, and whose harm (logging in as a node)
   revocation ends; it can follow the update signature once that has shown the key handling.
3. **Chosen: keep them classical, record the reasons and the triggers to revisit.**

## Decision Outcome

Chosen option 3: the router's certificate, the agent's identity key, the proxy certificate and pins, and the Windows and
release signatures stay as they are. Pins and fingerprints use SHA-256, which needs no change (ADR-0211).

Revisit when any of these happens:

* a public CA can issue ML-DSA or hybrid certificates and current browsers accept them in TLS;
* the router's supported runtimes all verify ML-DSA in TLS (OpenSSL 3.5 everywhere, Python with a way to load it);
* NIST's deprecation of quantum-vulnerable signatures (IR 8547, final October 2026: deprecated after 2030, disallowed after 2035;
  BSI TR-02102-1 recommends classical signatures until the end of 2035) comes within the planning
  horizon, or a credible estimate brings a quantum computer that can break them closer;
* the hybrid update signature has been in use without problems, which makes a hybrid node identity the next step.

### Consequences

* Good, because nothing breaks for clients, nodes or operators.
* Good, because the reasons and the triggers are recorded, so the next step is a decision, not a rediscovery.
* Bad, because once a quantum computer exists, a forged router certificate or a derived node key allows impersonation
  until the transition is done; the key exchange no longer protects against an active attacker who can forge the
  server's signature at that time.

### Confirmation

Review: a pull request that changes how a peer is authenticated names this ADR and says which trigger it answers.
