---
status: proposed
date: 2026-12-15
decision-makers: maintainer
---

# Symmetric primitives, hashes and HMACs stay as they are

> Part of the post-quantum transition (`design/post-quantum-cryptography.md`).

## Context and Problem Statement

Skirnir uses symmetric cryptography and hashes in many places:

* SHA-256 digests of client tokens in the configuration (`token_sha256`) and of the token behind each cached Basic login,
  compared in constant time; tokens and nonces of 32 random bytes (`secrets`, `crypto/rand`);
* PBKDF2-HMAC-SHA256 for control-port passwords;
* HMAC-SHA256 with secret keys for memory bank identifiers, signed session handoff packages, the per-process prefix
  affinity key and the agent's upstream profile;
* SHA-256 fingerprints of agent identity keys and of pinned certificates, and SHA-256 hashes of agent binaries, Ollama
  archives and the IIS package's embeddable Python;
* the TLS record protection (AES-GCM, ChaCha20-Poly1305) and DPAPI on Windows.

A quantum computer speeds up brute-force search with Grover's algorithm, at best quadratically and only with long
sequential runs: a 256-bit key or hash preimage keeps about 128 bits of security, a 128-bit key about 64 in theory, which
NIST still counts as adequate for AES-128 (its category 1 is defined by AES-128 key search). It does not break these
primitives the way Shor's algorithm breaks RSA and elliptic curves.

Do any of them need to change for the post-quantum transition?

## Decision Drivers

* Change what a quantum computer actually breaks; avoid churn that adds no security.
* Stored values (client token digests in every configuration, node fingerprints in the register, pinned certificate
  fingerprints) must stay valid: changing their hash would be a breaking change for every operator.

## Considered Options

1. **Move to SHA-384/512 and AES-256-only cipher suites.** Rejected: no meaningful gain (SHA-256 preimages and 256-bit
   keys keep about 128 bits against Grover), every stored digest and fingerprint would have to be re-entered, and TLS
   cipher suites are the libraries' choice (OpenSSL lists AES-256-GCM first already).
2. **Chosen: keep them, and record why.**

## Decision Outcome

Chosen option 2. Hashes, HMACs, PBKDF2, random tokens and the TLS ciphers stay as they are. One note for the record: a
SHA-1 hash in the decision capture (`decision/capture.py`, `group_id`) only labels groups of similar captured prompts
and protects nothing.

### Consequences

* Good, because no operator has to re-enter tokens, re-approve nodes or re-pin certificates.
* Neutral: a new use of symmetric cryptography keeps at least 256-bit keys or SHA-256, as today.

### Confirmation

Review: a pull request that adds a hash or key size below 256 bits for a security purpose names its reason.
