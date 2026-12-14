---
status: proposed
date: 2026-12-14
decision-makers: maintainer
---

# The posture report names an audit log the router does not rotate

> Threat: TM-15. Follows [ADR-0132](0132-the-router-rotates-its-audit-log-by-size.md) (opt-in size rotation of the
> audit log) and [ADR-0064](0064-report-the-security-posture-as-facts.md) (the security posture as facts). Router 0.74.0.

## Context and Problem Statement

The router appends its security events (refused and limited requests, token rotations, mode changes, temporary grants,
contradicting agent reports) to `client_auth.audit_log`. Without the key in the configuration it writes
`/var/log/skirnir-router/audit.jsonl`, so the audit log is on by default. ADR-0132 made size rotation opt-in: with
`client_auth.audit_log_max_mib` at 0 or unset, the state of every configuration written before router 0.42.9 or by hand
without the key, the router never rotates the file, and `docs/configuration.md` says an external tool such as logrotate
then has to bound it. `router/install.sh` ships no logrotate configuration, and the container image and the IIS package
have no logrotate at all.

ADR-0057 and ADR-0134 throttle how fast the file grows, so it grows slowly, but without a bound: over the life of an
installation it fills its partition. Then audit lines are lost (they reach only the journal, and the problem
`audit_log_not_writable` appears), and other writes on that partition fail too. ADR-0132 named this consequence and left
it to the changelog, which an operator reads once, at an upgrade, if at all. The posture report, read at every start and
before every rollout, said nothing.

## Decision Drivers

* The router states what its configuration allows instead of the operator inferring it, on every start (ADR-0064).
* The router cannot see whether a tool outside it bounds the file; a finding must not claim more than the router knows.
* An accepted finding stays visible; no silent switch turns a check off (ADR-0064, AGENTS.md).
* No change in behaviour: an existing configuration keeps working, and no audit line is deleted without an operator
  decision (ADR-0132).
* No new configuration key unless the report cannot do without one.

## Considered Options

1. A posture finding `audit_log_unrotated`, severity info, risk TM-15, with no way to acknowledge it.
2. The same finding at medium.
3. The same finding plus a configuration key that states an external tool rotates the file (for example
   `audit_log_rotation: external`) and silences the finding.
4. Look for a logrotate configuration, or at the file's size, and report only when none is found or the file is large.
5. Turn rotation on by default.
6. Ship a logrotate configuration with `install.sh`.

## Decision Outcome

Chosen option: 1, because it puts the fact where the operator reads the others, says exactly what the router knows and
does not know, and changes nothing else.

* `posture.findings` reports `audit_log_unrotated` when `client_auth.audit_log` names a file (the default path included)
  and `audit_log_max_mib` is 0 or unset. The text names the path, says that the file grows until its disk is full unless
  a tool outside the router bounds it, and that the router cannot see whether one does. The next step names both ways:
  set `client_auth.audit_log_max_mib` (and `audit_log_keep`), or bound the file with logrotate or another external tool
  instead. Two rotators renaming the same file's generations would each count their own, so the documentation advises
  one of the two.
* No finding when the audit log is off (`audit_log: null` or empty) or the router rotates it. The example configuration
  and the `router.py --init` configuration set 64 MiB and report nothing.
* **Severity info.** The router cannot tell an installation whose logrotate bounds the file from one where nothing does.
  At medium, every correctly managed installation with logrotate would carry a medium line forever, and a report whose
  medium lines are noise stops being read; `control_on_network` and `admin_from_any_network` are information for the
  same reason (a fact whose risk depends on something the router cannot see). The growth is throttled (ADR-0057,
  ADR-0134), so this is a slow capacity risk that ends in lost audit lines, not an exposure an attacker opens in minutes.
* **Risk TM-15.** TM-15 is the threat model row and risk register entry that carry the audit log: ADR-0132's rotation
  ("without it the file grows as before"), `audit_log_not_writable`, and the next action "set audit_log_max_mib on
  existing installations (or bound the file with logrotate)". TM-08 (denial of service) was considered: it covers the
  rate of audit lines under a flood, which ADR-0057 and ADR-0134 already bound; what stays unbounded is how long the file
  keeps them, which is TM-15's subject.
* **No acknowledgement.** The posture report has no mechanism for acknowledged findings, by design: ADR-0064 keeps
  accepted risks visible on every start instead of forgotten. An operator who bounds the file with logrotate keeps one
  info line per start. The line goes away only when the router rotates the file itself, the one bound the router can
  see and therefore state.

Option 2 is rejected for the reason under "Severity info". Option 3 is rejected because the key would be a statement the
router cannot verify whose only effect is to silence a finding, and an installation that later loses its logrotate (a
move into the container, a new host, the IIS package) would keep the silence. Option 4 is rejected because the router's
unit and the CLI need not see `/etc/logrotate.d` (the CLI may run on another host; the container and Windows have no
logrotate), a configuration file there proves neither that it matches the configured path nor that logrotate runs, and
the posture report reads the configuration, not the state of files that change while the router runs; a size threshold
would warn only once the disk is filling. Option 5 is rejected as in ADR-0132: it would start deleting audit lines on
existing installations without an operator decision; changing that is a breaking change and a new ADR that supersedes
ADR-0132. Option 6 covers only hosts installed with `install.sh` and the default path, ADR-0132 already rejected it as the
only control, and it would not change what the router can see.

### Consequences

* Good, because an installation without router-side rotation is told so on every start and by `router.py --posture`,
  with both ways out; installations configured before router 0.42.9 learn about the key without reading the changelog.
* Good, because there is no new key and no change in behaviour; the finding prints only the configured path, which is
  no secret.
* Bad, because an operator who bounds the file with logrotate keeps one info line per start; removing it means letting
  the router rotate the file and dropping the logrotate rule for it.
* Neutral, because a hand-written configuration without the key now reports one more info finding; `--posture` still
  exits 0 and its summary counts one more info.

### Confirmation

`test/selftest_posture.py` (in CI): the finding is present (info, TM-15) for the default path without the key, with
`audit_log_max_mib: 0` and with an explicit path; its text names the path and says the router cannot see whether an
external tool bounds the file, and its next step names `audit_log_max_mib`, `audit_log_keep` and an external tool. It is
absent with rotation set and with the audit log off (`null` or empty), and the clean configuration (rotation set as in
the example) still reports `POSTURE: ok`. The presence checks fail against `posture.py` of router 0.73.2.
`test/selftest_init.py` keeps checking that the `--init` configuration has no high or medium finding.
