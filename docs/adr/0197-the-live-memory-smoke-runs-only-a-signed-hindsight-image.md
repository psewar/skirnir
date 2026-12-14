---
status: proposed
date: 2026-12-14
decision-makers: maintainer
---

# The live memory smoke runs only a signed Hindsight image

> Refines the opt-in real-service test of ADR-0028 and ADR-0115 (`.github/workflows/live-memory.yml`). TM-16, boundary
> B9. CI only; router and agent are unchanged.

## Context and Problem Statement

The manual workflow *Opt-in real Hindsight memory smoke* starts a Hindsight container and hands it the repository secret
`SKIRNIR_LIVE_TEST_LLM_KEY` for the extraction model. Whatever image runs there can read that key. The workflow accepted
only `ghcr.io/vectorize-io/hindsight` by tag or digest, a check on the name alone.

Hindsight's project moved: the repository is now `hindsightai/hindsight`, and its README pulls
`images.hindsight.ai/hindsight`. Its release workflow states that images are still published to `ghcr.io/vectorize-io`
and served to users under `images.hindsight.ai/<name>`; that host answers as a registry front for GHCR and returns the
same digests (1.3.2 and `latest` resolve to the same manifest under both names). So the documented name was refused,
and neither name said anything about who built the image. Hindsight signs each release image with cosign, keyless,
from its release workflow at the version tag (`release.yml@refs/tags/vX.Y.Z` of `hindsightai/hindsight`).

## Decision Drivers

* The image that receives the test key is Hindsight's own release build, whichever name it is pulled by.
* The name operators find in Hindsight's documentation works.
* What is verified is exactly what runs: a tag that moves between check and start cannot swap the image.
* Tools are pinned (ADR-0055); the verifier itself has no known advisories.

## Considered Options

1. Accept both official names, resolve the tag to a digest, verify the cosign signature of that digest against
   Hindsight's release workflow, and start the container by that digest.
2. Add `images.hindsight.ai/hindsight` to the name allowlist and keep trusting names.
3. Keep `ghcr.io/vectorize-io/hindsight` only.
4. Require the operator to enter a digest and trust it without a signature check.

## Decision Outcome

Chosen option: 1. The registry name is no longer the trust anchor; the signature is. The name check stays as a first
filter, so the workflow pulls nothing from an unrelated registry. Option 2 widens the allowlist without telling anyone
whose image runs. Option 3 refuses the name Hindsight documents and breaks when it stops publishing there. Option 4 pins
content but not origin: a mistyped or planted digest would still get the key.

Details:

* Accepted names: `images.hindsight.ai/hindsight` and `ghcr.io/vectorize-io/hindsight`, each with a tag or with
  `@sha256:<64 hex>`; anything else, including a tag and a digest together, is refused before anything is pulled. The
  default input is `images.hindsight.ai/hindsight:latest`.
* A tag is resolved to its digest with `docker buildx imagetools inspect`. `cosign verify` checks that digest with the
  issuer `https://token.actions.githubusercontent.com` and the identity
  `^https://github\.com/hindsightai/hindsight/\.github/workflows/release\.yml@refs/tags/v[0-9]+\.[0-9]+\.[0-9]+$`. The
  next step starts `<name>@<digest>` and refuses a reference without a digest.
* cosign comes from `sigstore/cosign-installer` pinned to a commit, with `cosign-release: v3.1.6`: that release fixes four
  advisories in `cosign verify`, and the installer's default at the pinned commit is older. cosign falls back to the
  signature format Hindsight uses (a `.sig` tag) when no Sigstore bundle is attached.

### Consequences

* Good: the test key reaches only an image signed by Hindsight's release workflow at a version tag.
* Good: Hindsight's documented name works, and so does the GHCR name; a later move behind `images.hindsight.ai` needs no
  change here.
* Bad: images signed before the repository moved (identity `vectorize-io/hindsight`), release candidates and images
  signed by Hindsight's manual re-signing workflow do not pass; the smoke is meant for current releases.
* Bad: the check depends on Sigstore's public services (Fulcio roots, Rekor) being reachable from the runner.
* Neutral: a signature proves who built the image, not that the image is free of faults (ADR-0028's grants still limit
  what the test service can do; the key is a test-only key).

### Confirmation

`test/selftest_live_memory_image.py` (in CI) checks the shipped workflow: the installer is pinned to a commit and installs
cosign v3.1.6 or later, the verify step runs before the container starts, checks the resolved digest with the issuer and
the anchored identity above, hands that digest on, and is the only step that reads the input; the start step uses the
verified reference and refuses one without a digest; the name check accepts the two official names and refuses other
registries, other repositories, suffixes, injected commands and malformed digests. It also rejects thirteen weakened
variants of the workflow. The signature check itself runs only when the maintainer dispatches the workflow.
