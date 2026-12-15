---
status: accepted
date: 2026-12-15
decision-makers: maintainer
---

# The Windows agent binary stays unsigned for now

> Proposed on 2026-12-08 as "The Windows agent binary is Authenticode-signed as a release step", with a certificate on a
> hardware token as the proposed option. Decided on 2026-12-15 the other way. Leaves the release path of
> [ADR-0075](0075-release-provenance-by-reproducible-rebuild.md) and
> [ADR-0141](0141-an-agent-shipped-again-is-rebuilt-from-the-release-that-first-published-it.md) and the update trust of
> [ADR-0020](0020-signed-agent-updates-through-the-router.md), [ADR-0054](0054-agent-refuses-signed-downgrades.md) and
> [ADR-0068](0068-standalone-agent-key-and-release-tool.md) unchanged. Threats: TM-13 and TM-16, boundaries B8 and B9.

## Context and Problem Statement

The agent runs as a Windows service. It is installed by starting the binary (`setup`) and then updates itself: it
downloads `<exe>.new`, checks the operator's Ed25519 manifest and the hash, and starts the new file once (`version`)
before it swaps. Windows can refuse that start.

Smart App Control first asks Microsoft's cloud service whether the app is safe. When the service cannot make a
confident prediction, Smart App Control lets the app run only if it has a valid signature from a certificate authority
in the Microsoft Trusted Root Program. An unsigned app is blocked. There are no per-app exceptions; the documented ways
out are turning Smart App Control off or having the developer sign the app. A release binary is new on the day of the
release, so it usually has no cloud reputation yet.

That is what happened with release v0.67.1 (router 0.62.1, agent 0.41.0). The release asset, which
*Release provenance* had rebuilt and attested, was blocked on a Windows node with Smart App Control. The update ended
as `failed` with kind `app_control` (agent 0.19.1 and later report the kind from the Windows error code; the router
then retries every 30 minutes), and the old agent kept running. To get the new agent onto the node, the operator
deployed a binary built locally from the same commit. Its hash differs from the release asset, so no attestation
covers what runs there.

A block is not the rule. The unsigned release binaries of agent 0.42.0, 0.44.2 and 0.46.0 started on a Windows node with
Smart App Control. It depends on the verdict at that moment, so any later release can be blocked again.

The repository was inconsistent on this point when this record was proposed:

* It has had `agent/sign.ps1` (signtool, SHA-256, RFC 3161 timestamp, a certificate from the user's
  store, a smart card or a cloud key provider). `deploy.py --agent` also refuses an unsigned Windows binary once
  `AGENT_SIGN_THUMBPRINT` is set. ADR-0020 and `docs/operations.md` said the release binary is signed after the build.
* Since provenance by rebuild (ADR-0075, v0.31.0), the release notes of every release from v0.32.0 to v0.67.1 instead
  say "The Windows binary is not Authenticode-signed".

As the workflow stands, a signed asset could not pass anyway. An Authenticode signature is a PKCS#7 `SignedData` that
is stored in the attribute certificate table at the end of the PE file. Signing therefore also sets the Certificate
Table entry in the optional header's data directories and changes the `CheckSum` field, which covers the whole file. The
rebuild compares SHA-256 over all bytes, so a signed asset would fail it. Re-signing in CI would not help either: the
timestamp makes every signature different, so a signed file can never be rebuilt.

The question is whether and how the Windows release asset is signed.

## Decision Drivers

* A fresh release binary should start on a Windows node with Smart App Control on. The operator should not have to turn
  the protection off, and should not have to replace the release asset with a local build that no attestation covers.
* Keep the provenance rule of ADR-0075: CI attests only bytes it reproduced, and a difference fails visibly. "Roughly
  equal" is not acceptable.
* The Ed25519 operator signature stays the trust anchor of the self-update. Authenticode only decides whether Windows
  starts the file; it never authorises an update.
* Key custody: who can sign under the project's or the maintainer's name, what CI can do, and what a stolen key allows.
* Cost and effort for a single-maintainer open-source project (MIT licence), and who is eligible.
* The project publishes nothing that identifies a person (AGENTS.md, "Public data";
  [ADR-0182](0182-no-personal-or-site-information-in-the-repository-enforced-by-a-check.md)). The publisher name of a
  certificate is public in every signed binary.
* Fit with today's release: the maintainer builds on a workstation from `git archive` of the tag, signs the manifest
  and uploads the files; CI rebuilds and attests.

## Considered Options

1. **Keep the binary unsigned** (status quo) and document the workaround.
2. **A signing service called from a release workflow:**
   * 2a. Azure Artifact Signing (formerly Trusted Signing).
   * 2b. SignPath Foundation's free code signing for open-source projects.
3. **An OV code-signing certificate on a hardware token held by the maintainer.** The maintainer signs after the build
   and before the manifest (for example with Certum's open-source certificate on a smart card).
4. **A self-signed certificate.**
5. **Sign only the operator's own deployment copy, not the release asset** (what `deploy.py --agent` with
   `AGENT_SIGN_THUMBPRINT` allows today).

| | Cost (2026-12-08) | Who holds the key | CI fit | Eligibility / publisher shown |
|---|---|---|---|---|
| 1 Unsigned | none | nobody | unchanged | – / none; blocked when the cloud has no verdict |
| 2a Artifact Signing | Basic about USD 9.99 per month (5,000 signatures), Premium 100,000; billing starts when the account is created; no free, trial or sponsored subscriptions | Microsoft, in FIPS 140-3 level 3 HSMs; certificates valid 3 days, never handed out | `azure/artifact-signing-action` (v2), **Windows runners only**, OpenID Connect recommended; the release workflow can obtain signatures | organisations in listed countries, individuals in the USA and Canada only / the validated organisation or person |
| 2b SignPath Foundation | free for OSS | SignPath, in its HSM; the project never holds it | `signpath/github-action-submit-signing-request`; every job before the request on GitHub-hosted runners (origin verification); manual approval of every release | OSI licence, no proprietary component, maintained and released, a verifiable reputation for executable programs, MFA for all members, roles and a code-signing policy page with attribution / **"SignPath Foundation"** |
| 3 Hardware token | Certum open-source set EUR 69 (smart card and reader); other OV certificates are priced per year by the CA (not compared) | the maintainer, on a smart card (CC EAL6+ for Certum's card) | no new CI permission; signing stays on the workstation, where `agent/sign.ps1` already works | Certum: individual open-source developers / the person's name, prefixed "Open Source Developer" |
| 4 Self-signed | none | the maintainer | as 3 | anyone / not trusted by Smart App Control |
| 5 Deployment copy | as 3 | the maintainer | unchanged | – / signed copy runs, release asset still blocked |

## Decision Outcome

Chosen option: **1, the Windows release binary stays unsigned for now.** A block delays one update and leaves the node
working, and no signing option fits the project today:

* **2b, SignPath Foundation,** is the best fit in principle: no cost, and no person named as publisher. Its terms require
  a verifiable reputation for executable programs. A young project with a single maintainer and no known outside users
  does not have that yet, so no application is made now.
* **3, a certificate on a hardware token,** was the option this record proposed at first. An individual certificate
  shows its holder's legal name in every published binary. The project publishes nothing that identifies a person, and
  a published signature cannot be taken back.
* **2a, Azure Artifact Signing,** is a monthly subscription whose eligibility depends on country and legal form, and it
  gives a release workflow the ability to obtain signatures.
* **4 and 5** are rejected; the reasons are under "Pros and Cons of the Options".

This means:

* **Releases** ship the Windows binary as it is built. The release notes say that it is not Authenticode-signed and that
  Smart App Control may block it.
* **Provenance** stays as it is: CI rebuilds the file and attests it only if every byte is equal (ADR-0075, ADR-0141).
* **A blocked self-update** does not stop the node. The old agent keeps running, the update is reported as `failed` with
  kind `app_control`, and for a node with automatic updates the router tries again every 30 minutes.
* **A blocked first installation** has no automatic retry. The installation guide lists what an operator can do; the
  project does not recommend turning Smart App Control off.
* **Operators with their own code-signing certificate** can still sign their own copy before the manifest
  (`agent/sign.ps1`; `deploy.py --agent` refuses an unsigned Windows binary once `AGENT_SIGN_THUMBPRINT` is set). The
  sentence in ADR-0020 that the binary is signed "where Smart App Control blocks unsigned code" describes this copy, not
  the release asset. Its hash differs from the attested file.

The decision is reconsidered when one of these changes:

* the project has outside users, contributors or independent references: then option 2b;
* blocks become frequent, or a block lasts so long that a node misses a security update;
* the terms, the price or the eligibility of an option change.

A later decision to sign is a new ADR that supersedes this one.

### Consequences

* Good, because there is no second signing key: nothing to keep, renew or revoke, and nobody can sign programs under the
  project's name.
* Good, because the release path and its check stay simple: one SHA-256 over the whole file, and no CI job that can
  obtain signatures.
* Good, because no published file names a person.
* Bad, because a release can be blocked on a Windows node with Smart App Control until the cloud service has a verdict,
  and nobody can say in advance whether or for how long.
* Bad, because an operator may be tempted to turn the protection off or to use a local build that no attestation covers.
* Bad, because Windows shows an unknown publisher at the first installation. `gh attestation verify` shows the file's
  origin instead, but the operator has to run it.

### Security

Nothing changes in the trust boundaries. The self-update still trusts only the operator's Ed25519 manifest (ADR-0020),
optionally with ML-DSA-65 (ADR-0213); Authenticode never authorised an update. TM-13 and TM-16 keep their controls and
gain no second key. What remains is an availability risk: a node can stay on an older agent while a new one is blocked.
The update state makes that visible.

### Confirmation

* *Release provenance* compares the published Windows binary byte for byte with the rebuild. A signed asset would fail
  it, so a release cannot become signed without a change to that check.
* The release notes carry the sentence about the missing signature.
* `docs/operations.md` and `docs/install-agent.md` (with their German versions) describe the release binary as unsigned
  and say what to do when Windows blocks it.

### If signing is reconsidered

These rules were worked out for the signing options. They are **not in force**. They are kept as the starting point for
the ADR that would introduce signing, which decides on them.

* **What is signed.** Only `skirnir-agent-<version>-windows-amd64.exe`: Authenticode with a SHA-256 digest and an
  RFC 3161 timestamp (SHA-256), with a certificate that chains to a CA in the Microsoft Trusted Root Program with the
  Code Signing usage. The Linux binary is unchanged and keeps the plain byte-for-byte rule.
* **Order.** Build → Authenticode signature → Ed25519 manifest over the **signed** bytes (`agent_keys.py sign-release`,
  or `deploy.py --agent`) → upload → publish → *Release provenance*. Agents and the router only ever see the signed
  file, and its hash is the one in the manifest. A release that was published unsigned is not signed afterwards in
  place; the fix is a new release.
* **What the rebuild compares.** CI rebuilds the unsigned binary exactly as today. The published file must equal it byte
  for byte, except in the three regions that the Authenticode image hash itself leaves out:
  * the `CheckSum` field;
  * the Certificate Table entry of the data directories;
  * the attribute certificate table at the end of the file, with at most 7 zero bytes of 8-byte alignment before it.

  The excluded table is constrained as well, so that it cannot carry anything extra:
  * it must start where the rebuild ends (after that alignment);
  * it must hold exactly one `WIN_CERTIFICATE` (revision 2.0, type `PKCS_SIGNED_DATA`) whose `SignedData` has exactly one
    signer and no nested signature;
  * nothing may follow except zero padding to 8 bytes.

  These constraints close the gap that CVE-2013-3900 describes: Windows by default does not check padding in the
  certificate table. Comparing hashes after stripping the signature with a tool was rejected, because it depends on how
  that tool rewrites the checksum and the padding, and it does not constrain the table. A signed rebuild is impossible
  because of the timestamp.
* **Signature check in CI.** *Release provenance* verifies the published file's signature on a Windows runner
  (`Get-AuthenticodeSignature`, which uses the same Microsoft root store). The status must be `Valid`, a timestamp must
  be present, and the signer must match an expected identity recorded in the repository (certificate subject and
  issuer; with option 2a the validated identity, because its certificates change every few days). Changing the expected
  signer is a reviewed change in the repository. If any of these fails, the job fails and nothing is attested, as with a
  differing byte today. A release without a signature needs an explicit reason given to the workflow, recorded in the
  step summary; there is no silent skip.
* **Attestation and SBOM.** The build provenance attests the **published, signed** file, because that is what people
  download and what `gh attestation verify <file>` hashes. The step summary records the SHA-256 of the unsigned rebuild,
  the signer and the timestamp. The SBOM is written from the published file: `go version -m` reads the build information,
  which the signature does not touch. Its component hash is therefore the hash of the signed file, and it is attested
  against that file. The Linux binary is attested as today.
* **Release notes** name the signer instead of saying "not Authenticode-signed". `docs/operations.md` and its German
  twin describe the signed release, which makes the sentence in ADR-0020 true for the release asset as well.
* **No new agent behaviour.** The agent does not check Authenticode; Windows does that when the file starts. The update
  trust stays with the Ed25519 manifest.
* **Earlier releases** are not signed retroactively; their attestations cover their unsigned bytes.

What signing would mean for security:

* **What a signature allows.** Smart App Control, and App Control policies that trust the Microsoft roots, start the
  file. A signature proves who signed, not that the file is safe.
* **Key custody.** Option 3: the maintainer's card. The CA/Browser Forum has required a hardware module for subscriber
  keys since June 2023, so the key cannot be exported. A workstation compromised while the card is inserted and
  unlocked can still use it as a signing oracle, the same exposure as the Ed25519 key on that workstation. Options 2a
  and 2b: the service holds the key; whoever can run the signing job, or approve the request, can sign. Bind that to
  release events, a protected GitHub environment with the maintainer as required reviewer, and (2a) a federated
  credential whose subject names that environment. 2b additionally requires a manual approval for every release.
* **A stolen key or signing capability** lets an attacker sign any program under the publisher's name, and Smart App
  Control then runs it on any Windows machine, not only on Skirnir nodes. The harm can fall on third parties and on the
  publisher's reputation.

  It does **not** let the attacker update an agent: the self-update still needs the Ed25519 manifest and the router
  (ADR-0020). Nor does such a file pass *Release provenance*, because its bytes differ from the rebuild. It could make a
  fake setup file look genuine at first installation; `gh attestation verify` refuses that file.
* **Revocation.** A CA revokes within 24 hours of evidence that the key was compromised. For a key compromise, the
  revocation date should be the earliest suspected date of compromise. Signatures timestamped after it become invalid,
  genuine releases included; those are replaced by a new release signed with a new certificate, delivered through the
  update path while the old agent still runs. The pages read for this record do not say whether Windows then refuses an
  installed binary at its next start (service restart, reboot); the runbook has to assume it might. With option 2a the
  certificates live 3 days, which narrows the window; with 2b, revoking the foundation's certificate would affect every
  project it signs for.

The implementing pull request would bring:

* the region comparison in `tools/security/` (called by `rebuild_agent.sh`), with a self-test on synthetic PE files that
  covers the rejected cases:
  * a byte changed outside the three regions;
  * data inserted between the last section and the table, or appended after it;
  * two certificates, a nested signature, or non-zero padding;
  * an unsigned asset;
  * a signer other than the expected one;
* the signature check on a Windows runner in `.github/workflows/release-provenance.yml`, which fails without attesting;
* the expected signer recorded in the repository;
* the updated documentation (`docs/operations.md` and `.de.md`) and threat model entries.

## Pros and Cons of the Options

### 1. Keep the binary unsigned

* Good, because nothing changes and nothing costs.
* Good, because a blocked update leaves the old agent running and is reported.
* Bad, because every release can stall on nodes with Smart App Control. The workarounds are:
  * waiting for a cloud verdict (the router retries every 30 minutes; with few downloads a verdict may never come);
  * turning Smart App Control off (recent Windows updates allow turning it back on where the device supports it);
  * an App Control policy for managed devices that allows each release's hash;
  * a local build that no attestation covers, as with release v0.67.1.

  All but waiting weaken a protection or the provenance chain, or need managed devices. A first installation by starting
  the file is blocked in the same way.

### 2a. Azure Artifact Signing

* Good, because no key is ever handed out, certificates last 3 days, and the official GitHub Action authenticates by
  OpenID Connect without a stored secret.
* Bad, because it is a monthly subscription, and public trust is limited: individuals only in the USA and Canada,
  organisations in a list of countries (two Microsoft pages give different lists).
* Bad, because the action runs only on Windows runners, and the release workflow gains the ability to obtain signatures.
* Neutral: no special terms for open-source projects.

### 2b. SignPath Foundation

* Good, because it is free for open-source projects, the key stays in SignPath's HSM, and every release needs a manual
  approval.
* Good, because the publisher is "SignPath Foundation": no person is named.
* Bad, because the foundation requires "a certain verifiable reputation" for executable programs, which a young project
  with a single maintainer does not have yet.
* Bad, because the publisher shown is not the project.
* Bad, because origin verification requires the binary to be built on GitHub-hosted runners in the workflow that asks
  for the signature. The release build moves into CI, and the maintainer's local build becomes the cross-check (both are
  reproducible).
* Bad, because the conditions add work to the repository: MFA for every member, the roles and a code-signing policy page
  with attribution. Product name and version metadata must also be enforced, and the Go binary has no version resource
  today. Part of the terms (the code of conduct) is marked as a draft, and SignPath may pause or end the service without
  notice.

### 3. OV certificate on a hardware token held by the maintainer

* Good, because it fits the current release flow and tooling, CI stays without any signing capability, and the cost is
  low (Certum's open-source set: EUR 69; Certum's roots are in the Microsoft program with the Code Signing usage).
* Bad, because every release needs the card in the maintainer's hands, which makes the maintainer a single point of
  failure. Renewal is due at least every 460 days.
* Bad, because an individual open-source certificate names a natural person as publisher, publicly and for good.

### 4. Self-signed certificate

* Bad, because it does not help. Smart App Control requires a certificate from a CA in the Microsoft Trusted Root
  Program; Microsoft documents no way to make it accept a locally trusted certificate, and no per-app exceptions. A
  self-signed certificate only works under a custom App Control policy that allows that signer. That means replacing
  Smart App Control with a managed policy on every node, which is more work than turning it off, and it helps nobody
  else. Rejected.

### 5. Sign only the operator's deployment copy

* Good, because release provenance stays untouched.
* Bad, because what runs on the nodes is not the attested asset, and other operators still get a binary that Smart App
  Control may block. Rejected as the project's answer; the tools stay for operators who have a certificate.

## More Information

Sources, read on 2026-12-08 (the SignPath Foundation terms again on 2026-12-15):

* Smart App Control: [FAQ](https://support.microsoft.com/en-us/topic/smart-app-control-frequently-asked-questions-285ea03d-fa88-4d56-882e-6698afdb7003)
  (cloud verdict first, then the signature; no per-app exceptions; can be turned back on after recent updates where
  available) and [guidance for developers](https://learn.microsoft.com/en-us/windows/apps/develop/smart-app-control/overview)
  (certificate from a CA in the Trusted Root Program).
* [Code signing options for Windows app developers](https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/code-signing-options):
  EV no longer bypasses SmartScreen since 2024; SignPath Foundation for open-source projects; Artifact Signing
  eligibility (USA, Canada, EU, UK for organisations).
* Azure Artifact Signing: [overview](https://learn.microsoft.com/en-us/azure/artifact-signing/overview),
  [FAQ](https://learn.microsoft.com/en-us/azure/artifact-signing/faq),
  [quickstart](https://learn.microsoft.com/en-us/azure/artifact-signing/quickstart) (organisations in twelve countries,
  individuals in the USA or Canada), [signing integrations](https://learn.microsoft.com/en-us/azure/artifact-signing/how-to-signing-integrations)
  (3-day certificates, timestamping), [pricing](https://azure.microsoft.com/en-us/pricing/details/artifact-signing/),
  [GitHub Action](https://github.com/azure/artifact-signing-action).
* SignPath Foundation: [home](https://signpath.org/), [terms](https://signpath.org/terms),
  [GitHub integration](https://docs.signpath.io/trusted-build-systems/github).
* Certum: [Open Source Code Signing](https://shop.certum.eu/open-source-code-signing.html); Microsoft's included roots
  in the [CCADB report](https://ccadb.my.salesforce-sites.com/microsoft/IncludedCACertificateReportForMSFT).
* CA/Browser Forum [Baseline Requirements for Code Signing Certificates](https://cabforum.org/working-groups/code-signing/requirements/),
  version 3.11.0, by section: 460 days for certificates issued from 2026-03-01 (6.3.2), a hardware crypto module for
  subscriber keys since June 2023 (6.2.7, subscriber private key protection), revocation within 24 hours of a key
  compromise (4.9.1), a revocation date set to the earliest suspected compromise (4.9.5).
* [PE format](https://learn.microsoft.com/en-us/windows/win32/debug/pe-format): the attribute certificate table at the
  end of the file, not loaded into memory; the regions excluded from the Authenticode image hash (Appendix A).
* [CVE-2013-3900](https://msrc.microsoft.com/update-guide/vulnerability/CVE-2013-3900): padding in the certificate
  table not checked by default.
* [osslsigncode](https://github.com/mtrojnar/osslsigncode) (sign, verify, extract, attach and remove signatures on
  Linux): a possible tool for the implementation.

Not verified:

* Artifact Signing: which list of countries for organisations is current (the two Microsoft pages differ), whether a
  minimum business history applies, the price beyond the included signatures (the pricing page did not render its
  amounts), and whether the maintainer qualifies.
* SignPath: signing quotas (none stated), and whether the missing version resource would block signing (to be confirmed
  with SignPath).
* Certum: the certificate's validity period and renewal price (not on the product page). Prices of other CAs' OV
  certificates were not compared.
* Whether Windows refuses an installed binary after its certificate is revoked, and whether Smart App Control accepts a
  certificate trusted only locally: neither is documented on the pages read, and neither was tested.
* The region comparison has not been implemented or run against a real signed release.
