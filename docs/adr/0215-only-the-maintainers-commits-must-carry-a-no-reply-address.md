---
status: proposed
date: 2026-12-18
decision-makers: maintainer (asked that the no-reply rule hold for the maintainer's own commits only, so that anyone can contribute; proposed by Claude)
---

# Only the maintainer's commits must carry a no-reply address

> Changes [ADR-0182](0182-no-personal-or-site-information-in-the-repository-enforced-by-a-check.md) in one point, the
> check of a commit's author and committer; the rest of ADR-0182 stays. Test: `test/selftest_check_neutral.py`.

## Context and Problem Statement

ADR-0182 lets a commit through only when its author and committer carry a GitHub no-reply address. The rule protects
the maintainer: a machine or tool whose git configuration holds a work or private address must not publish it. CI
applies it to every commit of every pull request, whoever made it. Someone who contributes from their own account with
their own address in `user.email` fails CI, and so does a coding agent working for them: `AGENTS.md` tells it to use a
no-reply address, and it cannot tell whose.

A contributor's address is theirs to publish or to keep private; their GitHub account settings decide that. Whose
commits does the check hold to the no-reply rule?

## Decision Drivers

* No address of the maintainer reaches the public history through a git configuration.
* Anyone can contribute under the identity they chose, without rewriting their commits.
* Whose commits they are follows from what GitHub vouches for, not from commit metadata anyone can write.
* CI runs without the site's term list.

## Considered Options

* Keep ADR-0182: every commit carries a no-reply address.
* Tell the maintainer's commits by their name or address.
* Tell them by the GitHub account that brought them: the author of the pull request, or the account that pushed.

## Decision Outcome

Chosen option: "Tell them by the GitHub account that brought them", because GitHub vouches for that account, and it
needs neither the site's term list nor addresses in the repository. A name or an address in a commit is whatever the
git configuration says, and the maintainer's private addresses are exactly what CI must not know.

* **Whose commits.** `tools/check_neutral.py --by <account>` (the branch's commits, `origin/main..HEAD`) and
  `--commits <range> --by <account>` take the commits as those of `<account>`. CI passes the author of the pull
  request, or the account that pushed. The maintainer is the publishing account, `<account>` in the module path
  `github.com/<account>/…` of `agent/go.mod`, compared without regard to case. Without `--by` the commits are the
  maintainer's, as in a local run before a push.
* **The maintainer's commits** are checked as ADR-0182 says: no-reply addresses, no site term in the names.
* **Someone else's commits** keep their identity: their author and committer are not checked, nor their addresses
  where the message repeats them (`Signed-off-by:`, `Co-authored-by:`). The message is checked as before; any other
  address in it is still a hit.
* **A push** (`--commits <before>..<after> --push`) is checked on the branch's own line (`git log --first-parent`),
  without the commits GitHub committed itself: merges, squashes and rebases of a pull request, and edits on the web.
  The commits of a merged pull request came with it and were checked there, under its author; GitHub takes the address
  of its own commits from the account's settings, not from a git configuration. CI checks every push to `main` this
  way; the branch's commits (`origin/main..HEAD`) are empty there.
* **Refusals** (exit 2): `--by` without a publishing account in `agent/go.mod`, because no commit could be told to be
  the maintainer's; an empty, missing or option-looking account after `--by`; `--push` without `--commits`; any option
  that does not parse.

### Consequences

* Good, because anyone contributes from their own account as they are, and an agent working for them has no address
  to ask about.
* Good, because the maintainer's pull requests and pushes are checked as before, and a direct push to `main` is
  checked too.
* Bad, because a commit the maintainer adds to someone else's pull request is checked as that person's. GitHub's
  account settings "Keep my email addresses private" and "Block command line pushes that expose my email" stop it
  before the push.
* Bad, because the message of a merge or squash that GitHub commits is not checked on the push; the commits it brings
  were checked in their pull request.
* Neutral, because a contributor's message is checked like every file of the repository: an address of a private
  network or someone else's e-mail address in it still fails.

### Confirmation

`test/selftest_check_neutral.py` (in CI) covers the maintainer's and someone else's commits, an own address repeated in
a `Signed-off-by:` line and another address in the message, the full run with `--by`, a push with a merged and a
squashed pull request, a maintainer's push with a private address, and the refusals. CI's neutral check passes `--by`
for every pull request and push, and checks a push to `main` with `--push`.
