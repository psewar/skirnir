---
status: proposed
date: 2026-12-09
decision-makers: maintainer (proposed by Claude)
---

# No personal or site information in the repository, enforced by a check

> Complements the public-data rules in `AGENTS.md` and `test/check_public_changes.py`, which stays as it is.
>
> Changed by [ADR-0215](0215-only-the-maintainers-commits-must-carry-a-no-reply-address.md) in one point: only the
> maintainer's commits must carry GitHub no-reply addresses; someone else's keep the identity they chose.

## Context and Problem Statement

The repository is public. It is written while the router and the agent run in one real installation, so ADRs, code
comments, tests and commit messages easily pick up names of people, host names, devices, paths of a workstation and
dated stories of what happened there ("on 2026-11-16 the fallback evicted the first model"). Each of them tells
strangers something about the people and the infrastructure behind the project. A list of forbidden words inside the
repository would give the same information away.

`test/check_public_changes.py` already scans the lines a pull request adds for credentials, private addresses, private
host names and user paths. It cannot know the names of one installation, it does not look at the files that are already
there, and it does not read commit messages.

## Decision Drivers

* Nothing in the repository, its commits or its pull request texts may identify people or allow conclusions about the
  installation it was developed on.
* The check has to run without anyone remembering to do it, locally and in CI.
* The list of forbidden words is itself private and never enters the repository.
* Words that are site terms elsewhere but ordinary here (the project's own name, a supported product, vocabulary of the
  synthetic training data) must not drown the real hits.

## Considered Options

* Rely on careful writing, review and `check_public_changes.py`.
* A check over the whole repository with generic rules in the code plus a list of site terms kept outside the
  repository, with explicit, reasoned exceptions in the code.
* Remove every site term from the repository, including the project's name, the supported product and the room words of
  the training data.

## Decision Outcome

Chosen option: "A check with generic rules plus an outside list", because a rule in a text is the weakest protection,
and removing ordinary words would change the training data and the documented integrations without hiding anything.

`tools/check_neutral.py` checks every tracked file and the branch's commits (`origin/main..HEAD`) in one run, any other
revision range (`--commits`) and any text (`--text`, for pull request descriptions and release notes).

* A commit is checked by its message and by its author and committer. Their addresses must be GitHub no-reply
  addresses (the account's `<id>+<account>@users.noreply.github.com`, a bot's, or GitHub's own for merges), and
  their names hold no site term. A commit made with a work or private address would otherwise publish that address
  and the full name with it, whatever its message says. The address rule is generic, so CI applies it to the commits
  of every pull request; GitHub's own test merge commit carries the author's and GitHub's no-reply addresses.

* Generic rules live in the code: private and carrier-grade NAT addresses, global IPv6 addresses outside the
  documentation prefixes, host names in URLs that are neither placeholders nor a listed public site, e-mail addresses
  other than GitHub's, placeholders and loopback (a version pin such as `tool@v1.9.0` is no address), paths outside the
  repository, the wording of an operations log, and the date of a run or an observation. The date of a proposal, an
  acceptance, a decision or of reading a source stays allowed; elsewhere a version replaces the date.
* Site terms (people, hosts, domains, devices) come from `~/.config/neutral/*.txt` or `$NEUTRAL_SITE_TERMS` (files or
  directories). Without a list the check refuses with the next step, unless a reason for running the generic rules only
  is given; CI does that, because it has no list.
* Exceptions are in the code, each with its reason: the publishing account where it is the publishing location (URLs,
  merge commits, the noreply address, the copyright line), the project's own name (both derived from the Go module path
  in `agent/go.mod`), the product name of Hermes Agent (a supported client with an official Hindsight plugin), and the
  German room words of the synthetic training templates and privacy corpus. Files of made-up user text (decision
  training data, privacy corpus) skip only the operations-log and date rules.
* Decisions name a role ("maintainer"), never a person.

Removing personal or site information from an accepted ADR, a changelog entry or a comment is an editorial correction,
like fixing a typo: the decision itself does not change, so it needs no superseding ADR. The history that is already
published stays as it is; this decision cleans the current state and keeps new commits clean.

### Consequences

* Good, because one command covers files and commit messages, locally with the full list and in CI with the generic
  rules.
* Good, because the list never enters the repository, and the exceptions are visible with their reasons.
* Bad, because CI only runs the generic rules; the full check depends on the maintainer's machine.
* Bad, because a list can only find what it names, and the date and wording rules are heuristics that sometimes need a
  rephrasing that is not strictly necessary.
* Neutral, because older commits keep what they said; rewriting the published history was decided against.

### Confirmation

CI runs `python test/selftest_check_neutral.py` and `python tools/check_neutral.py` with
`NEUTRAL_SITE_TERMS="none: <reason>"` on every pull request. The maintainer runs the tool with the full list before
merging, and checks pull request texts with `python tools/check_neutral.py --text <file>`. The self-test covers each
generic rule, the site terms, the account and project exceptions, the allowed terms and the refusal without a list.
