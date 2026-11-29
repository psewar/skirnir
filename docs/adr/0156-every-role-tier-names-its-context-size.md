---
status: proposed
date: 2026-11-29
decision-makers: maintainer (drafted by Claude)
---

# Every role tier names its context size

> Context: [ADR-0093](0093-sampling-defaults-per-role.md) (checks of a role when the configuration loads).
> Threats: none (configuration loading only).

## Context and Problem Statement

A role tier is `{model, num_ctx, busy_ok}`. For a local tier `num_ctx` is the context the model is loaded with. A cloud
tier never sends it to the provider: there it only decides which requests with `routing.min_context` the tier takes,
and it appears in logs, the journal and `GET /admin/config`. The configuration loader read `t["num_ctx"]` and
`int(...)` without checking, so a tier without `num_ctx`, with a non-number, without `model`, a role without `tiers`
and a canary or shadow with a non-numeric value stopped `router.py --check` and the start with a Python traceback
instead of a configuration error. A cloud tier written as `{model: "openai:gpt-5-mini"}` was the case met in practice.
Should a cloud tier be allowed to leave `num_ctx` out?

## Decision Drivers

* A configuration error names its place and cause, as every other check of the loader does.
* The configuration file and the web UI (`POST /admin/config`, which already requires `num_ctx` on every tier) accept
  the same tiers.
* An existing configuration keeps loading without edits.

## Considered Options

* **Every tier names `num_ctx`, a cloud tier too**; a malformed tier is a configuration error naming
  `roles.<r>.tiers[<i>]`.
* **A cloud tier without `num_ctx` takes the catalogue's `context_tokens`.** Rejected: the web UI would still refuse
  such a tier, so the two ways of writing a role would disagree; and it adds a second source for the same value, while
  the operator may want a cloud tier to take only requests up to a smaller context than the model's maximum.
* **A cloud tier without `num_ctx` gets no context bound** (always passes `min_context`). Rejected: a request asking for
  more context than the provider allows would be sent there instead of being refused or routed elsewhere.

## Decision Outcome

Chosen option: "Every tier names `num_ctx`, a cloud tier too", because it keeps one rule for both ways of writing a role
and changes nothing for configurations that load today.

* `roles.<r>` must be a mapping with a list `tiers`. Each tier needs `model` (text, in the catalogue) and `num_ctx` (a
  whole number; numeric text such as `"8192"` is taken as before). A missing or malformed value is a `Problem` 400:
  `roles.code.tiers[3]: num_ctx missing - ...`.
* A canary or shadow candidate is checked the same way. Without `num_ctx` it keeps taking the context of the role's first
  tier; in a role without tiers it must name one. `percent` must be a number.
* A fractional `num_ctx` (`8192.5`), which `int()` silently truncated, is now refused.

### Consequences

* Good, because `router.py --check` and the start report the place instead of a traceback.
* Good, because file and web UI accept the same tiers.
* Neutral: a cloud tier repeats a number the catalogue may already hold in `context_tokens`.

### Confirmation

`test/selftest_role_tiers.py` loads the example configuration with each malformed tier, role, canary and shadow and
expects a `Problem` 400 naming the place; valid tiers (cloud with `num_ctx`, numeric text, a canary inheriting the first
tier's context) load as before. It fails with the earlier loader.
