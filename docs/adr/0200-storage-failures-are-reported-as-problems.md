---
status: proposed
date: 2026-12-14
decision-makers: maintainer
---

# Storage failures are reported as problems

> Threats: TM-12 (deletion journal), TM-15 (audit log). Extends the problem catalogue of
> [ADR-0101](0101-problems-are-structured-records-exported-as-metrics.md); components report state as facts
> ([ADR-0022](0022-components-report-state-as-facts.md)). Router 0.71.0.

## Context and Problem Statement

Several failures of the router's own files need the operator to act, but each showed only as one journal line, often
logged once and then silent, while `/admin/problems`, Home Assistant and `/metrics` stayed clean:

* An unreadable or malformed `nodes.json` gave an error line and an empty node register. The next save then replaced
  the damaged file, so every approved node, its policy and its learned baseline was lost for good, although the file
  might have been repairable (a torn last line, a permission change).
* A failed save of `nodes.json` logged a warning on every retry (every second) and nothing anywhere else.
* An audit log that could not be written was logged once; the security trail continued only in the journal (TM-15).
* A deletion journal that could not be written was logged once; the deletions after that would come back with a
  database restore (TM-12, [ADR-0076](0076-deletion-lifecycle-across-stores-and-restores.md)).
* A cloud provider whose `secrets_file` exists but cannot be read had no key and dropped out as a tier; a file that
  is not UTF-8 text even raised an exception where the router read it.
* A node that did not wake (signal not sent, or not up in time) was a warning line only.

Two related sites already stop the router with the reason and are left as they are: a session store that fails at start,
and a deletion journal that cannot be read at start (nothing may be sent before it is applied). A router that does not
run has no `/admin/problems` to show.

## Decision Drivers

* An operator learns about every condition they must act on through the same channels (ADR-0101), not by reading logs.
* Never destroy data the router cannot read; keep it for the operator to repair.
* State is reported as a fact by the component that knows it (ADR-0022, AGENTS.md "explicit control flow"): no parsing of
  error text, no inference from an exception elsewhere.
* A problem goes away when its condition goes away, where the router can know that; otherwise it says that it stays
  until restart.
* Bounded memory for anything held because a file is not writable.
* No new configuration key; existing installations change nothing.

## Considered Options

1. **Keep the journal lines**, perhaps louder. Rejected: no alert path without reading the journal, the reason ADR-0101
   exists.
2. **A generic "raise/clear" table** that any component writes problems into. Rejected: problems are computed from state
   at the time they are read (ADR-0101); a raised entry nobody clears would outlive its condition.
3. **Chosen: each component keeps the fact about its file and returns problem records from it**, as the update and cloud
   budget producers already do; `problems.compute` collects them after the existing codes.
4. For a damaged `nodes.json`: **refuse to start**. Rejected: the router can still serve configured nodes and accept new
   approvals; stopping would turn a recoverable file into an outage.
5. For a damaged `nodes.json`: **keep running and overwrite on the next save** (the previous behaviour). Rejected: it
   destroys the only copy of the approvals.

## Decision Outcome

Chosen option 3, with these codes in the catalogue (German and English text each; Home Assistant, `/metrics` and the web
UI read them from the same list, after the codes that existed before, so the Home Assistant list keeps its order):

| Code | Severity | Raised | Cleared |
|---|---|---|---|
| `node_register_damaged` | critical | `nodes.json` could not be read or has no mapping `nodes`; it was renamed aside (below) | at restart |
| `node_register_damaged_not_moved` | critical | the same, but the rename failed; the register is not saved | at restart |
| `node_register_not_writable` | warning | the last save failed | the next save that works |
| `audit_log_not_writable` | warning | the last audit line could not be written | the next line written, or a configuration without that file |
| `deletion_journal_not_writable` | warning | deletion lines wait in memory | once they are written |
| `deletion_journal_incomplete` | warning | more than 10000 lines waited; the excess is lost to the journal | at restart |
| `cloud_secrets_file_unreadable` | critical | an enabled provider has no key in its `api_key_env` and its `secrets_file` exists but cannot be read | the next start or configuration reload that reads it |
| `node_wake_failed` | warning | the last wake attempt of a node still offline failed | a wake that works, or the node is online |

**Damaged `nodes.json`.** Before running with an empty register, the router renames the file to
`nodes.json.corrupt-<UTC time>` in the same folder (a suffix `-2`, `-3` ... if that name exists, so an earlier copy is
never replaced). A rename keeps the file's owner and mode, which `open_private` made owner-only. The problem names the
copy; the operator restores it (or a backup) while the router is stopped, or approves the nodes again. If the rename
itself fails, `save()` refuses to write at all, so the damaged file stays in place for repair; the register lives in
memory only and `node_register_damaged_not_moved` says so. The move is the only new file-system boundary (`except
OSError` with `# exception-ok`).

**Deletion journal.** A line that cannot be written waits in memory (at most 10000, an authenticated client deleting in
a loop cannot grow memory without bound) and is written with the next deletion, or by a retry every 60 s from the
router's periodic loop, so the problem clears once the file is writable even without another deletion. A line written
twice (a write that failed halfway) is harmless: replay keeps each deletion once. Beyond the bound a line is counted, not
kept: a database backup taken after those deletions is the only remedy, so `deletion_journal_incomplete` stays until
restart.

**Cloud key.** `common.read_env_entry` reads `KEY=VALUE` and returns the value, nothing, or an `outcome.Problem` with kind
`missing` or `unreadable` (rights, not UTF-8 text); `read_env_value` keeps its contract (value or `None`) for its other
callers. Only `unreadable` is a problem: a missing file is the normal state of a provider nobody set up (the example
configuration enables one with a `secrets_file`), and the cloud table already shows "no key". The key is read at setup,
so the record clears at the reload that reads it.

**Wake.** The node keeps the waker's fixed `kind` and message of the last failed attempt (or `wake_timeout`); the record
appears only while the node is offline. A wake that works and the node's own transition from offline to online (however
it woke) clear the fact, so an old failure does not return when the node sleeps again. An attempt refused by the
cooldown is no failure.

**Why some stay until restart.** `node_register_damaged` and `_not_moved`: the router cannot tell whether the operator
has recovered what the copy holds (re-approving one node of three is not recovery), and a restored file is read only at
start. `deletion_journal_incomplete`: the lost lines cannot be recovered by the router; only the operator's new backup
makes them unnecessary, which the router cannot see.

### Consequences

* Good, because a damaged node register is no longer destroyed by the router itself; the copy is named in the problem.
* Good, because the audit log (TM-15) and the deletion journal (TM-12) failing reach Prometheus and Home Assistant
  alerts; deletions are no longer silently missing from the journal while it is not writable.
* Good, because a failed `nodes.json` save is logged once per outage instead of every second.
* Good, because a non-UTF-8 `secrets_file` or MQTT `password_file` is a reported fact, not an exception.
* Bad, because two problems stay until restart and are cleared by no action in the UI.
* Bad, because the problem texts carry local paths of the router host (the copy, the audit log); they are shown only to
  authenticated operators and Home Assistant, and never become metric labels.
* Bad, because waiting deletion lines are lost if the router restarts before the journal is writable again; the problem
  says so.
* Neutral, because new problem codes appear in Home Assistant's `problems` list for installations with these failures;
  the existing texts and their order are unchanged.

### Confirmation

`test/selftest_storage_problems.py` (in CI): a damaged `nodes.json` (bad JSON, no mapping `nodes`) is kept as a copy
with its bytes, a second copy in the same second gets its own name, the next save writes a new file and leaves the copy,
and `node_register_damaged` names the copy; a failing rename makes `save()` and `maybe_save()` leave the damaged file
untouched (`node_register_damaged_not_moved`); a failed save raises `node_register_not_writable` and the next working
save clears it; the audit log, deletion journal (waiting lines, periodic retry, the bound), cloud `secrets_file`
(unreadable, not UTF-8, missing, disabled provider, reload) and wake codes are raised at their sites and cleared where
clearing is implemented. The `nodes.json` test fails against the code before this decision. `test/selftest_problems.py`
checks that every code has a German and an English text and the severities.
