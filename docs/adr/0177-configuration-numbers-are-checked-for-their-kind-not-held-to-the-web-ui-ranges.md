---
status: proposed
date: 2026-12-08
decision-makers: maintainer
---

# Configuration numbers are checked for their kind, not held to the web UI's ranges

> Extends [ADR-0015](0015-operations-schema-check-idempotency-canary-shadow.md) (the configuration is checked before it
> goes live). The configuration file stays the trust base of
> [ADR-0016](0016-trust-base-changes-only-in-the-configuration-file.md).

## Context and Problem Statement

The schema check of ADR-0015 knows key names and which keys are mappings, not what their values are. The parsers in
`config.py` converted the plain number keys (`router.request_timeout_s`, `router.wol.*`, `modes.*`, ...) with a bare
`float()` or `int()`. A value that is no number stopped `router.py --check`, the start and a reload with a traceback
(`request_timeout_s: abc` raised ValueError, an integer of 400 digits OverflowError, `null` TypeError) instead of the
configuration error message. The catalogue's `weights_gib`, `kv_gib_per_1k`, `max_parallel` and `price_per_m` and a cloud
provider's `budget_month`, `warn_at_percent`, `timeout_s` and `max_inflight` were not checked at all and failed only in
the first request that read them; a price failed after the provider had answered, so that request was not booked
against the budgets. `mqtt.port` and `interval_s` failed when MQTT started.

The web UI already checks every number it may change with `values.number` and holds it to a range (`min`/`max` in
`settings.EDITABLE`). What should the configuration file be held to?

## Decision Drivers

* A value that cannot be used is refused before it is used, with a message that names the key (AGENTS.md: check first,
  report state as a value), and at `--check` time, before a deploy, not in a request.
* A configuration that loads today and holds numbers keeps loading with the same values.
* One definition of "a number" for the file and the UI.
* The UI's ranges bound what a click may change without a deploy. The file may set values the UI does not offer: the
  end-to-end suite runs with `router.wol.wait_up_s: 4`, `router.agent_missing_problem_s: 8` and
  `modes.prewarm.residency_check_s: 1`, all below the UI's minimum.

## Considered Options

* **Check the kind only:** every number key goes through `values.number` (a whole number for counts) before it is
  converted; the ranges the parsers already had stay, no new ones.
* **Hold the file to the UI's ranges** (`min`/`max` of `settings.EDITABLE`). Rejected: it refuses configurations that load
  today, among them the test configuration, and turns the UI's guard for unreviewed clicks into a limit for the reviewed
  file. It would be a breaking change for every key at once, with no case that needs it.
* **Catch ValueError, TypeError and OverflowError around the conversions.** Rejected: exceptions are not a control signal
  (AGENTS.md), the message would be the parser's text, and the request-time conversions of catalogue and provider numbers
  would stay unchecked.
* **A lower bound of 0 for every duration and size.** Not now: no key gives a negative value a meaning, but refusing one is
  a new range that could refuse a configuration that loads today; it needs its own decision.

## Decision Outcome

Chosen option: "Check the kind only", because it turns every traceback into the configuration error message and moves the
catalogue and provider checks from the request to the load, without refusing a configuration that holds numbers.

A number key of the configuration file is refused, with a Problem 400 that names it, when its value is text that is no
number, `true` or `false`, `null`, `.inf` or `.nan`, or an integer beyond the float range (about 1.8e308). A count (a key
whose parser took `int()`: `offline_after_misses`, `limits.*`, `memory_pressure.polls`, `breaker.failures`,
`admission.max_inflight_default` and `max_queue`, `gpu_guard.throttled_max_inflight`, a client's `requests_per_minute`, a
provider's `max_inflight`, a model's `max_parallel`, `mqtt.port`) also refuses a fraction. `null` keeps the meaning it had where it had
one: a client's `requests_per_minute` (no limit), a provider's `budget_month` (no budget) and `timeout_s` (the router's
`request_timeout_s`, as the UI's "not set"), a model's `max_parallel` (no limit), an unset `decision_engine.policy` key.
Numeric text (`"30"`) and a whole float for a count (`4.0`) load as before. `values.number` refuses an integer beyond the
float range also when it asks for a whole number.

### Consequences

* Good, because `router.py --check` reports a bad number by its key before a deploy, and the start and a reload refuse it
  the same way; no request meets an unconvertible catalogue or provider number any more.
* Good, because the file and the UI share one definition of a number (`values.number`).
* Bad, because a few values that loaded before are refused now: `true` or `false` (read as 1 or 0), `.inf` or `.nan` (an
  `.inf` timeout or delay meant "never"), a fraction for a count (cut to the whole number below), and `null` for a key that
  had no meaning for it (that one raised TypeError before, or failed in a request). Such a configuration has to write the
  number it meant, so the change is released as breaking (router 0.63.0, decided by the maintainer on 2026-12-08).
* Neutral, because the file and the UI still accept different ranges, as before; the UI's ranges stay a guard for clicks.

### Confirmation

`test/selftest_config_load.py` sets every number key of `settings.EDITABLE`, the catalogue and `mqtt`, in turn, to
text, a boolean, `null`, infinity, NaN, an integer of 400 digits and (for counts) a fraction, and requires a Problem 400
that names the key; a number key added to the UI later whose parser converts with a bare `float()` fails it. It also checks
that numeric text and whole floats still load, that `config.example.yaml` keeps its types, and that `router.py --check`
prints the message instead of a traceback.
