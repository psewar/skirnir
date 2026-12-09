---
status: proposed
date: 2026-12-09
decision-makers: maintainer (decided the design; drafted by Claude)
---

# A secret store that is not ready is a state of its own, and the timer's unit retries it

> Refines [ADR-0104](0104-the-secrets-renderer-checks-its-source-and-renders-every-key-on-its-own.md) (the renderer
> checks its source and ends with a state line): that decision stands, this one splits one of its states and gives it an
> exit code. Related: [ADR-0022](0022-explicit-control-flow.md) (state is reported as a fact),
> [ADR-0073](0073-close-router-paths-to-host-privileges.md) (the root helper units and their hardening).

## Context and Problem Statement

`router/render-env.sh` renders `secrets.env`. Since ADR-0104 it checks whether its source answers and ends with
`STATE: written | unchanged | kept | not-configured | refused`. Two things were left open:

* `kept` covered two different facts. "The secret store gave no answer or answered with a server error" passes by
  itself, typically when the secret store starts after the router host (both come up after a power cut, or the store
  runs on a machine that boots more slowly). "The store refused the login", "a name could not be fetched for another
  reason", "the source file is missing" and "the source holds none of the names" stay until somebody changes something.
* The script ended with exit code 0 in every state, so systemd saw every run as a success. The timer's unit
  (`skirnir-router-secrets-refresh.service`, 40 s after boot and daily) ran once, kept the old file and was done. A
  secret rotated while the router host was down, or a `secrets.env` that did not exist yet, stayed that way until the
  next daily run.

How does a run that met a secret store that is not ready get repeated soon, without delaying the router start and
without retrying cases a retry cannot change?

## Decision Drivers

* The cases must be told apart by a fact the script reports (ADR-0022): a state and an exit code, taken from the HTTP
  status, never from the text of a message.
* The router start must not wait for the secret store and must not fail because of it: the router starts with the
  `secrets.env` it has, as before.
* An existing installation keeps working without edits: no new configuration key, and every state that ended with 0
  still does.
* No retry where it cannot help (wrong credentials, wrong project, an unsafe file), and no endless retry.
* The units must load on the systemd of the supported distributions.

## Considered Options

* **A state `not-ready` with exit code 75, counted as success in front of the router start and retried by the timer's
  unit.**
* **A retry loop inside `render-env.sh`.** Rejected: the unit in front of the router start would have to wait in it (or
  get a switch to skip it), a long-running root script holds the login secret in memory for the whole time, and systemd
  already has the mechanism, its limits and its log.
* **Every state except `written` and `unchanged` fails the unit.** Rejected: `kept` and `refused` would turn a unit red
  that is green today in installations that work, and retrying a refused login every 30 s only fills the store's log.
* **Run the timer more often** (every few minutes instead of daily). Rejected: it asks the store hundreds of times a day
  for a case that matters after a boot, and still leaves a gap of one interval.
* **Order the units after the secret store.** Not possible in general: the store usually runs on another machine.

## Decision Outcome

Chosen option: "a state `not-ready` with exit code 75".

* **`STATE: not-ready`** is the secret store giving no answer (curl reports status `000`) or answering with a 5xx
  status, at the login or at the fetch of a name. The existing file is kept exactly as with `kept`. `kept` keeps the
  rest: a login answered with a status below 500, a fetch that failed with another status or a 200 without a value, a
  missing `SECRET_FILE`, a source without any of the names. The `file` source never ends as `not-ready`.
* **Per name**, `fetch` now reports `not-ready` beside `present`, `missing` and `failed`. One name that is `not-ready`
  makes the run `not-ready`, also when another name failed for a reason a retry does not change: a new attempt can
  still get further, and it ends as `kept` once only such failures remain.
* **Exit code 75** (`EX_TEMPFAIL` of `sysexits.h`: a temporary failure, try again later) for `not-ready`; 0 for every
  other state, as before. The state line stays the last line.
* **`skirnir-router-secrets.service`** (wanted by the router unit and ordered before it) gets `SuccessExitStatus=75`
  and no retry. `not-ready` is a success there, and the router starts at once with the file it has.
* **`skirnir-router-secrets-refresh.service`** (started by the timer) gets `Restart=on-failure`,
  `RestartPreventExitStatus=1`, `RestartSec=30`, and in `[Unit]` `StartLimitIntervalSec=3600` and
  `StartLimitBurst=40`: a new attempt every 30 s, at most 40 starts an hour, so 20 to 30 minutes. Then the run counts
  as failed, which `systemctl status` and `systemctl --failed` show, and the next timer run starts anew. A run that
  gets through restarts the router when the file changed, as every timer run does.
* **Why not `RestartForceExitStatus=75`**, which would name the case directly: systemd 252 refuses it for
  `Type=oneshot` and does not load the unit; systemd 257 accepts it. `Restart=on-failure` is accepted by both. With it
  every non-zero exit code is retried except the one excluded; excluding 1 keeps the common fault of the script itself
  (`set -e` ends it with the status of the failing command, usually 1) from being retried 40 times.
* The container image has no secrets renderer (ADR-0121); nothing changes there. `deploy.py` and `install.sh` do not
  read the renderer's exit code or state line; `deploy.py` runs it once before the restart and prints its output.

### Consequences

* Good, because after a boot in which the secret store comes up later than the router host, the secrets are current
  within about half a minute of the store answering, and the router is restarted only if they changed.
* Good, because "not ready" and "refused" are separate states with separate next steps, readable from the state line
  and from the exit code.
* Good, because the router start is as fast and as independent of the store as before.
* Bad, because a store that stays away makes the timer's unit end as failed after 40 attempts, where it ended as
  successful with `kept` before. That is the intended signal, but monitoring that alerts on failed units will now
  report it.
* Bad, because a run of the timer's unit can now last 20 to 30 minutes (in the state `activating`), and during
  it the journal gets one block of lines every 30 s.
* Bad, because a caller that treats every non-zero exit code of `render-env.sh` as an error now sees 75. Nothing in
  the repository does; a script of the operator's that calls it directly has to accept 75.
* Bad, because a fault that ends the script with an exit code other than 0, 1 and 75 is retried as well, up to the
  limit.
* Neutral, because without the timer nothing retries: the unit in front of the router start runs once per start.
* Neutral, because `monitoring/render-monitoring.sh` is unchanged; it keeps the old file for a name it does not get.

### Confirmation

`test/selftest_render_env.py` (in CI) runs `render-env.sh` against its fake store: a closed port, a login answered
with 500 or 503 and one name answered with 500 each end as `STATE: not-ready` with exit code 75 and leave the existing
file the same file (content, inode, modification time); a login answered with 400, 401, 403 or 404 and a name answered
with 403 end as `STATE: kept` with exit code 0; every run of the test checks that only `not-ready` has a non-zero exit
code. The same file reads the two unit files: `SuccessExitStatus=75` and no `Restart=` in front of the router start;
`Restart=on-failure`, `RestartPreventExitStatus=1`, `RestartSec=30`, the two start limits, no `SuccessExitStatus=` and
no `RestartForceExitStatus=` for the timer's unit; every hardening option of ADR-0073 still present in both.
`test/unit_hardening_check.sh` (not in CI, ADR-0138) starts both units under the real systemd with a secret store that
gives no answer: the unit in front of the router start succeeds with exit status 75 and the router restarts; the
timer's unit is left waiting for its next attempt (`activating`, `auto-restart`).
