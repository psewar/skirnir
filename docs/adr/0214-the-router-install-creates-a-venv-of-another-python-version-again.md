---
status: proposed
date: 2026-12-15
decision-makers: maintainer
---

# The router install creates a venv of another Python version again

> Complements ADR-0069 (install script) and ADR-0074 (hash-locked Python packages). Test: `test/selftest_install.py`.

## Context and Problem Statement

The router runs in `/opt/skirnir-router/venv`, a venv that sees the distribution's packages. `router/install.sh` and
`deploy/deploy.py` created it only when `venv/bin/python` was missing. That file is a link to the system's `python3`,
while pip and the packages of the lock (on Debian `asyncpg`) sit in `lib/pythonX.Y` of the Python that made the venv.

An in-place upgrade from Debian 12 to 13 changes `python3` from 3.11 to 3.13. The link still works, so the venv was
kept, but its Python sees neither pip nor `asyncpg`. Measured in a container: both tools then refused with the hint to
install `python3-packaging`, which is not the cause, and `install.sh --check` reported nothing. A router with a
PostgreSQL session store has no driver until someone removes the venv by hand. The move to Debian 13 is what gives a
router the hybrid key exchange (ADR-0207), so operators will meet this.

What do the tools do with a venv that another Python version made?

## Decision Drivers

* Install and upgrade stay one command; the tool recognises the state itself and names it.
* The state is asked of the venv, not derived from a failed pip run.
* A venv that works is never touched; packages still come only from the hash lock.

## Considered Options

1. Ask the venv's Python whether its package folder exists; if not, create the venv again (`python3 -m venv --clear`)
2. `python3 -m venv --upgrade`
3. Compare the version in `pyvenv.cfg` with `python3`
4. Refuse and tell the operator to remove the venv
5. Create the venv again on every run

## Decision Outcome

Chosen option: 1. The venv is *ready* when its Python runs and the folder it installs packages into exists in the venv.
Otherwise it is *outdated* and created again with `--clear`; `pydeps.py` and pip then fill it from the lock as on a
first install (ADR-0074).

* `install.sh` names both Python versions when it does so, and `install.sh --check` reports an outdated venv without
  changing it. `deploy.py` applies the same test in its venv step, before it replaces any router file.
* Nothing usable is lost: what `--clear` removes is invisible to the Python the venv runs.

Option 2 works in place but leaves the old version's packages behind. Option 3 is wrong for a venv made with a
specific `python3.X` that is still installed and works. Option 4 leaves a step to the operator that the tool can do.
Option 5 needs the network on every run and removes a working environment before its replacement is complete.

### Consequences

* Good, because a distribution upgrade needs only the usual `install.sh` or deploy run.
* Good, because a venv whose Python is gone is repaired the same way.
* Bad, because packages an operator added to the venv by hand are not carried over; the old Python's copies would not
  load in the new one anyway.
* Bad, because between the distribution upgrade and the next `install.sh` run the router still lacks those packages;
  the installation guide says to run it before the router is started again.
* Neutral, because the test is written twice, in the shell script and in the command `deploy.py` sends; the self-test
  runs both.

### Confirmation

`test/selftest_install.py` (Linux, in CI) makes a venv look as after a distribution upgrade: `--check` reports it and
changes nothing, `install.sh` and `deploy.py`'s venv step create it again, and a venv of the current Python is kept.
