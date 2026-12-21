---
status: accepted
date: 2026-12-21
decision-makers: maintainer (asked to parallelise the self-tests in the container job and in the python job; proposed
  by Claude)
---

# Self-tests run in parallel, each in its own process and temporary folder

> Concerns the CI job `python` (router lint, config check, self-tests), the CI job `container` and
> `test/smoke_container.sh --selftests` of
> [ADR-0121](0121-the-router-image-installs-its-own-complete-hash-lock-on-the-official-python-image.md), and every
> self-test (`test/selftest_*.py`). Supersedes nothing. Runner: `test/run_selftests.py`; its test:
> `test/selftest_run_selftests.py`.

## Context and Problem Statement

Two CI jobs run the router's self-tests one after another. The job `container` builds the router image and runs about
120 of them inside it, on the image's Python and packages, in a shell loop: 200 to 220 seconds of a job of about four
minutes, the longest of the pull request checks, so every pull request waited for it. The job `python` runs about 140
files (self-tests, the checks without arguments, the SQLite store integrations) as one workflow step each, on Python
3.11: about two and a half minutes, the next longest. The tests themselves mostly wait for short timeouts and
subprocesses; the runners' CPUs stayed idle.

Each self-test already runs as its own `python test/selftest_<topic>.py` process, without router and network, on
ephemeral loopback ports, with temporary files from `tempfile`. Nothing in them depends on another test having run
before. Running them at the same time is possible if that stays true.

## Decision Drivers

* The pull request checks should not wait for a step whose CPUs are idle.
* A failure must stay as readable as before: which test, and its output, not lines of several tests mixed.
* The list of tests stays the explicit list in the workflow (AGENTS.md: CI discovers no tests by itself), and the
  container step keeps counting passed and failed tests per file.
* No new dependency in the image or in CI (the image has only the router's own packages).
* Tests must not start to influence each other unnoticed.

## Considered Options

1. **A small runner in the repository** (`test/run_selftests.py`, standard library only) that starts each file as its
   own process, as many at a time as the container may use CPUs, each with a temporary folder of its own, and reports
   one file at a time.
2. **`xargs -P` in the container's shell loop.** No new file, but the output of parallel tests interleaves unless each
   writes to its own file, and collecting those in `sh` is about as long as the runner, without a test of its own.
3. **pytest with pytest-xdist.** The self-tests are plain scripts, not pytest tests, and the image would need two
   packages that the router does not use (ADR-0121: the image installs exactly the router's lock).
4. **Split the jobs into several CI jobs** (a matrix over parts of the list). Each part installs the packages or builds
   the image again, and the list would have to be divided by hand.
5. **Keep the loop.**

## Decision Outcome

Chosen option: 1, because it uses the CPUs the job already has, keeps the explicit list and the per-file report, and
needs nothing in the image.

* **Job `python`:** one step runs `python test/run_selftests.py` over an explicit list in `ci.yml` (a shell array, one
  file per line, the former step names as comments): every step that only ran test files without arguments, `&&`
  pairs included. Steps with arguments, environment, conditions or PowerShell stay steps of their own.
* **Job `container`:** `test/smoke_container.sh --selftests` runs `python test/run_selftests.py <files>` inside the
  image instead of the shell loop: the same files (every `test/selftest_*.py` that `ci.yml` names, minus `TOOLING`), the
  same container (uid 10001, read-only root, source read-only, `/tmp` as tmpfs).
* The runner starts at most as many files at a time as the CPUs the process may use (`os.sched_getaffinity`, so a
  container's cpuset counts), or `--jobs N`. `smoke_container.sh --selftests --jobs N` passes it on; `--jobs 1` runs
  one file at a time, as before, for example to rule out an interaction.
* Each file gets its own temporary folder (`TMPDIR`, `TEMP`, `TMP`), removed afterwards, so two tests cannot meet in
  the temporary folder even when one uses a fixed name in it.
* Per file, as it finishes: `SELFTEST ok <file> (<s>s)`, or its whole output and `SELFTEST FAILED <file> (<s>s)`,
  lines of one file together; then the five slowest files and a summary line. The container step counts the
  `SELFTEST` lines as before; the step in the job `python` fails when one file fails.
* **Rule for self-tests:** a self-test must not depend on another test or on running alone: no fixed port, no fixed
  path outside its temporary folder, no state another test leaves, and no time bound that only holds on an idle machine.
  AGENTS.md says so.
* **Found while measuring:** the memory harness in `test/selftest_memory.py`, which four more files use, gave its fake
  Hindsight 0.2 s to answer on loopback (`test/selftest_isolation_rotation.py` the same). With 24 files at a time some
  replies took longer, and those tests failed with `unavailable:timeout`. They now allow 2 s; the one test that needs
  the timeout to fire sets 0.2 s itself.

### Consequences

* Good, because both steps take a fraction of their time; the measured times are in the pull request.
* Good, because the per-file time in the report shows which tests are slow.
* Good, because anyone can run all self-tests of a checkout locally in the same way (`python test/run_selftests.py
  test/selftest_*.py`).
* Neutral: the report lists files in the order they finish, not in the list's order.
* Bad, because GitHub's step list no longer shows one line per test in the job `python`; the step's log does, with the
  time of each file, and a failing file's output stands together before its line.
* Bad, because a test that checks a time bound (a call that must end within a second) shares the CPUs with others. Such
  bounds have headroom over the timeouts they check; if one becomes flaky, `--jobs 1` shows whether parallel load is the
  cause.
* Bad, because a hidden dependency between two tests, which the serial order masked, can now show as a failure that does
  not repeat in a single run. That is a fault of the tests and is fixed there.

### Confirmation

`test/selftest_run_selftests.py` (in CI, and inside the image with the others) checks the report lines, a failing
file's whole output kept together, the exit codes, that two jobs run two files at the same time (each waits for the other's
mark, so no time limit decides), the temporary folder of each file's own and its removal, and the refused arguments.
Both CI jobs run their self-tests with the runner on every pull request; the pull request compared the lists before
and after (no file left out) and ran the CI jobs several times.
