# Repository guidance

How Skirnir is developed. This applies to every contributor, human or coding agent. This file is the single
source; tool-specific files such as `CLAUDE.md` only import it.

## Workflow

- Work on a topic branch (`fix/...`, `feat/...`, `docs/...`, `security/...`) and open a pull request against `main`.
  One topic per pull request. Nothing is pushed to `main` directly.
- The maintainer reviews and merges. Do not merge your own pull request, and do not merge with failing CI.
- Commit subjects name the released component and what changes for the user, e.g.
  `Router 0.17.1: an interrupted transaction start drops its connection` or `Docs: ...` for documentation only.
- The pull request description says what changes and why, names its ADRs, lists breaking changes and how they were tested.
- Releases (tag `vX.Y.Z`, agent binaries as assets, release notes with a German summary) are made by the maintainer
  after the merge. A pull request prepares them; see "What a change brings along".

## Public data

- Keep optional services disabled by default and preserve existing inference protocols.
- Use synthetic data only in source, tests, fixtures, documentation, commits and pull requests.
- Never commit personal/family details, real user prompts, private hostnames, network
  layouts, device identifiers, credentials, connection strings or deployment-specific paths.
- Read service addresses and secrets from environment variables or an external secret store.
  Use loopback addresses and reserved example domains/ranges for examples and tests.
- Before every commit/publication, inspect added lines and staged files for identifying
  content and secrets. Keep any private matching rules outside the repository.
  `python test/check_public_changes.py` scans the lines added since `origin/main` for common leaks (CI runs it on pull
  requests); it does not replace the manual review. The same applies to pull request texts and release notes.
- No names of people, host names, domains, devices, workstation paths or dated stories of one installation ("on
  2026-11-16 the node ..."; state what holds, or name the version). Decisions name a role (`decision-makers:
  maintainer`), never a person. `python tools/check_neutral.py` checks every file and the commits of the branch
  against generic rules and a private list of site terms kept outside the repository (`~/.config/neutral/*.txt` or
  `NEUTRAL_SITE_TERMS`); CI runs the generic rules only (ADR-0182). Check pull request texts and release notes with
  `python tools/check_neutral.py --text <file>` before publishing them. Exceptions (the project's name, a supported
  product, synthetic vocabulary) live in the tool with their reason, never as a silent switch.
- The maintainer, the account in the module path of `agent/go.mod`, commits with the account's GitHub no-reply address
  as `user.email`; CI refuses any other author or committer address in the maintainer's pull requests and pushes.
  Everyone else commits under the identity they chose, also in a `Signed-off-by:` line: CI checks only the message of
  their commits (ADR-0215). Without `--by` the tool takes the branch's commits as the maintainer's; a contributor runs
  it locally as `python tools/check_neutral.py --by <their account>`.
- Do not test against personal infrastructure or import real memory/session content.

## What a change brings along

A pull request is complete when it contains, as far as they apply:

- **Tests.** A behaviour change comes with a self-test (`test/selftest_<topic>.py`, runs without router and network) or
  new checks in an existing one; a bug fix with a test that fails without the fix. A new self-test file is added to the
  explicit list in a workflow under `.github/workflows/` (usually the list of the parallel step in `ci.yml`'s job
  `python`); CI does not discover tests by itself. Self-tests run in parallel, in that job and inside the router image
  (ADR-0218): a self-test must not depend on another test or on running alone (no fixed port, no fixed path outside its
  temporary folder, no state another test leaves, no time bound that only holds on an idle machine).
- **Version.** The router version is `VERSION` in `router/skirnir_router/common.py` (patch for fixes, minor for new
  behaviour or breaking changes while below 1.0). The agent version is set at build time (`agent/build.sh <version>`) and
  recorded in the changelog.
- **Changelog.** A new top row in `CHANGELOG.md` with the next tag, router and agent version and what changes for the
  operator, breaking changes first.
- **Documentation.** `README.md` and `README.de.md`, and each `docs/<name>.md` with its `docs/<name>.de.md`, stay in step
  (same sections and facts, English and German); the README keeps the quick start, details live in `docs/`; the
  matching `design/` document describes the new behaviour.
- **ADR** for every decision (next section).
- **Protocol.** A change to what router and agent send each other (frames, messages, fields) updates the schemas in
  `docs/protocol/` and `docs/protocol.md` with its German twin; `test/selftest_protocol.py` and
  `agent/protocol_conformance_test.go` fail until code, schemas and the test fake agent agree (ADR-0107).
- **Configuration.** A new key goes into the schema (`SCHEMA` in `router/skirnir_router/config.py`), the example
  configuration (`router/config.example.yaml`, `agent/config.example.yaml`) and, if the web UI may change it at runtime,
  `EDITABLE` in `router/skirnir_router/settings.py`. In both examples an optional key is a commented line with its
  default and a short explanation; `test/check_config_example.py` fails until every schema key appears in the router's
  (ADR-0203), `agent/config_example_test.go` (part of `go test ./...`) until every key of the agent's `Config` appears
  in the agent's (ADR-0206), and `agent/config_example_defaults_test.go` until each commented switch shows its default
  (ADR-0212). New options default to off or to the previous behaviour; an existing configuration must
  keep working without edits, or the change is marked breaking.
- **Training data.** A change to a template or slot list in `decision-eval/build_dataset.py` or
  `decision-embed/privacy/build_dataset.py` regenerates the data and retrains the models trained on it in the same pull
  request (`router/decision-tfidf.json` in the repository; the embedding and privacy heads where the service runs), and
  quotes the numbers over repeated splits before and after (`repeat_splits.py`, ADR-0079). Templates use the standard
  German spelling and name nothing real (ADR-0077); `test/check_training_data.py` checks data, spelling and model.

## Running the checks

CI runs all of this on every pull request except the end-to-end suite, which runs nightly because it is
timing-sensitive. Run what your change touches before pushing, and the end-to-end suite for router changes.

```bash
ruff check .                                                   # lint (ruff.toml)
python router/router.py --check router/config.example.yaml --pure   # configuration schema
python test/check_config_example.py                            # every schema key is in the example configuration (ADR-0203)
(cd agent && go test -run 'ConfigExample|ConfigKeyWalk' .)     # every agent key is in agent/config.example.yaml, switches show their default (ADR-0206/0212; in go test ./...)
python test/check_adr_index.py                                 # ADR index is current
python test/check_pinned_references.py                         # actions, tools and images pinned (ADR-0055)
python tools/security/lock_requirements.py check               # Python locks consistent (ADR-0074)
python test/check_training_data.py                             # decision data = its builders, spelling, model (ADR-0077)
python test/selftest_control_flow.py && python test/check_control_flow.py   # explicit control flow (below)
python test/selftest_<topic>.py                                # the self-tests your change touches
python test/run_selftests.py test/selftest_*.py                # all self-tests in parallel, one line each (ADR-0218)
python test/run_tests.py       # end-to-end suite, ~3 min; needs the loopback ports 21434/21435 and 210xx free
python test/check_public_changes.py                            # public-data scan of your added lines
python tools/check_neutral.py                                  # personal and site information, files + commits (ADR-0182)
bash test/smoke_container.sh   # router image: build, --init, start, health (Docker or Podman, rootful; Linux or WSL); --selftests too
bash test/smoke_decision_images.sh   # decision service images: build, compile, imports load (Docker or Podman)
bash test/unit_hardening_check.sh    # router under its real systemd unit: install.sh, TLS, API, UI, writes, reload (rootful, Linux or WSL)
```

- Python dependencies are hash-locked (ADR-0074). A change to `router/requirements*.txt`, `requirements-dev.txt` or
  `test/requirements-hindsight.txt` refreshes the locks in the same PR: `lock_requirements.py pin --lock
  router/requirements-lock.txt <name>==<version> ...` for what the router may install on top of the distribution,
  `lock_requirements.py resolve` (on Linux) for `requirements-ci-lock.txt`, and `lock_requirements.py pin --lock
  router/requirements-container-lock.txt` with the router's whole dependency closure at the CI lock's versions for the
  container image (ADR-0121; `test/selftest_container_image.py` compares them); never edit a lock by hand.
  The weekly security run fails when pip would pick a release older than 30 days that the locks do not have yet
  (`lock_requirements.py outdated`, on Linux; ADR-0144): refresh them in a pull request, or bound the version in its
  requirements file with a comment saying why.
- A change to `router/skirnir-router.service` runs `bash test/unit_hardening_check.sh` before the pull request (it starts
  the router under the unit in a throwaway systemd container; not in CI, ADR-0138).
- The router image (`router/Dockerfile`, `router/compose.yaml`) ships the same program files as `router/install.sh`;
  CI's `container` job builds and starts it and runs the router self-tests inside it, in parallel
  (`test/run_selftests.py`, ADR-0218). A new program file goes into both.
- The decision service images (`decision-embed/`, `decision-jevlike/`) are built by `.github/workflows/decision-images.yml`
  when a file that goes into them changes, and weekly (ADR-0127); a red run blocks the merge like any failing check.
  A new directory in Dependabot's docker list, or a new file a Dockerfile copies, needs its entry there;
  `test/selftest_service_images.py` fails until it has one.
- Session store integrations (`test/integration_sessions.py`, `integration_context.py`,
  `integration_deletion_lifecycle.py`, `integration_interoperability.py`) run their contract on SQLite always (no server
  needed) and on PostgreSQL when `SKIRNIR_TEST_SESSION_DSN` points to a disposable test database (ADR-0114). A store
  change passes both engines.
- Agent (Go, in `agent/`): `gofmt -l .` must print nothing; `go vet ./...` also with `GOOS=windows`; `go test ./...`
  on Linux and Windows (the agent runs as a Windows service in production, file locking and `*_windows_test.go` only
  show there). Platform code lives in `*_windows.go` with a `*_other.go` counterpart.

## Language and names

- Code, identifiers, log and error messages, API fields, commit messages, ADRs and design documents are English.
  German exists as a translation (`README.de.md`, `*.de.md`) and in release-note summaries.
- Names follow the product (`skirnir_router`, `skirnir-agent`, see [docs/operations.md](docs/operations.md#names)); `test/selftest_english_names.py`
  guards the transition from the earlier German names.

## Tools check their own preconditions

Scripts and interfaces take the caller's intent and do everything needed for it, including the checks: they verify
their preconditions before acting and refuse with the state and the next step instead of acting halfway. What can be
derived is derived instead of asked for. A rule that only lives in documentation is the weakest protection; when the
same mistake happens twice, the check belongs in the tool (examples: `deploy.py` validates the configuration before it
restarts anything, `check_adr_index.py` and `check_control_flow.py` enforce the rules below in CI). Exceptions are
explicit options with a stated reason, never a silent switch.

## Security

Vulnerabilities are reported privately as described in `SECURITY.md`, not in public issues. Changes to authentication,
the control port, enrollment, data classes or the cloud path need an ADR and tests for the rejected case, not only the
accepted one.

### Security review before every pull request

- Before creating a PR **and after changing a reviewed PR**, execute
  [.agents/skills/skirnir-security-review/SKILL.md](.agents/skills/skirnir-security-review/SKILL.md).
  This also applies to documentation, dependency and review-tooling changes; document a small scope honestly.
  Dependabot's evidence exemption applies only to version changes of existing Go requirements and their
  corresponding checksums, or an existing action's version in the same step (ADR-0050).
  A broader bot update follows the ordinary review path. Require the independent publisher's status on protected main.
- Read the threat model and risk register, trace changed trust boundaries and inspect surrounding callers/controls.
  Fix introduced findings and add rejected-case tests before opening the PR. Unresolved high-impact findings need
  private maintainer triage, not a fabricated clean result. Only the maintainer can accept a risk with an expiry.
- Stage intended files, record the actual review in `docs/security/reviews/current.json`, and run
  `python tools/security/review.py check --base origin/main --head INDEX` before committing/opening the PR.
  The record binds to the merge-base and staged content/modes, excluding only itself; new changes require re-review.
  Include the review record, affected TM IDs, test evidence and limitations in the PR description.
- Follow [the review design](design/continuous-security-review.md). A passing evidence check proves freshness and
  structure, not that the skill was honestly executed or that no vulnerabilities exist. Never use a model verdict
  as permission to publish, execute tools, weaken policy or merge. Review changes to these rules/checkers/CI against
  the previous trusted version and flag them explicitly for maintainer review.

## Architecture decisions are recorded as ADRs

Every architecture or design decision is an ADR in `docs/adr/` (MADR 4.0, rules in
`docs/adr/0001-record-architecture-decisions.md`): technology and protocol choices, interfaces, security boundaries,
data stores, modes of operation, and deliberately rejected options (status `rejected`).

- A PR that makes or changes a decision brings its ADR (`docs/adr/NNNN-title-in-kebab-case.md`, next free number) and
  names it in the PR description. A changed decision is a new ADR that supersedes the old one; accepted ADRs are not
  rewritten, the old one only changes its status to `superseded by ADR-NNNN`.
- Regenerate the index with `python test/check_adr_index.py --write`; CI checks it.
- Design documents in `design/` describe how things work and link to the ADRs for the reasons.

## Explicit control flow: exceptions are not a control signal

Applies to all code in this repository, to every agent and every contributor.

- **Report state as a fact.** A component that knows something about itself or about a
  request reports it as a return value, status or field. Expected conditions (invalid input,
  missing grant, unknown session, conflicting event, full queue, unavailable backend) are
  values: in the router a `Problem` (`router/skirnir_router/outcome.py`) with the HTTP status
  and a fixed message chosen where the condition is detected. Callers test `failed(value)`
  and pass the problem on. Go code returns errors as values, as the language intends.
- **Check first, then act.** Validate format, existence, permission and availability with
  explicit checks (patterns, `isinstance`, ranges, `queue.full()`, `importlib.util.find_spec`),
  not by attempting the operation and catching its failure. Example: match a UUID's text
  form before `UUID(...)`, instead of catching `ValueError`.
- **`try/except` only for real exceptions**: faults that cannot be checked beforehand or whose
  check would race (network, database, OS and file system, external processes, cancellation,
  parsing untrusted JSON). Catch them at that boundary only and turn them into a `Problem`
  there (e.g. `session_types.database`, `hindsight.HindsightClient._exchange`). Nothing above
  the boundary sees the exception.
- **Never parse error text** (`str(exc)`, `repr(exc)`, `exc.args`, substrings of messages) to
  decide anything. If cases must be distinguished, give them a status, a field or a fixed
  category (`Problem.kind`).
- **Allowed exceptions** besides boundaries: programming errors (a violated internal invariant)
  and aborting startup, where aiohttp only accepts an exception from a cleanup context.
- **Mark every remaining site.** Each `except` and `raise` in router code carries
  `# exception-ok: <reason>` on the same line or on the comment line directly above.
  `test/check_control_flow.py` enforces this in CI and also flags error-text comparisons.
  All router code is converted (router 0.8.11), so `test/control_flow_baseline.json` is empty
  and every file must stay at zero findings. The per-file ratchet remains only as a mechanism.
  If a baseline entry is ever added, the count may only go down, and a change that lowers it
  updates the baseline (`python test/check_control_flow.py --update`).
- **Shared helpers** for recurring boundaries live in `common.py` (`load_json_file`, `save_json_file`,
  `read_json`, `basic_credentials`, `tls_fingerprint`) and `values.py` (`number`, `ip_address`).
  Use them instead of writing a new `try` block for the same case.
- **Tests** assert expected outcomes as returned values (`self.assertEqual(result.status, 409)`).
  `assertRaises` is for genuine exceptions only (cancellation, programming errors, startup abort).
