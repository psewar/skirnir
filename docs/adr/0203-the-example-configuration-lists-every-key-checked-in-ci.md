---
status: proposed
date: 2026-12-14
decision-makers: maintainer
---

# The example configuration lists every key, checked in CI

> Router 0.73.1; router behaviour does not change. Tool: `test/check_config_example.py`, self-test
> `test/selftest_check_config_example.py`.

## Context and Problem Statement

AGENTS.md asks that a new configuration key goes into the schema (`SCHEMA` in `router/skirnir_router/config.py`) and
into `router/config.example.yaml`, because the example is the reference operators read to discover keys
([docs/configuration.md](../configuration.md#files) calls it "the full reference with every option"). Nothing checked
the second half. The schema grew to about 400 leaf keys, and 98 of them appeared nowhere in the example: among them
`router.idempotency_ttl_s`, `router.toolcall_rescue`, `router.hindsight.allow_http_loopback`, `router.hindsight.retries`,
`modes.unload_on_busy_interval_s`, most fields of a static node and of a client's memory grant. Some of them were also
explained nowhere in `docs/`. `router.py --check` cannot notice: it rejects unknown keys, it does not ask for absent ones.

Which keys must the example show, in what form, and how is that kept true?

## Decision Drivers

* An operator finds every key, its default and its effect in one file.
* The example keeps loading as a valid configuration with the defaults; showing a key must not change behaviour.
* A rule that only lives in AGENTS.md is the weakest protection (AGENTS.md, "Tools check their own preconditions");
  the same omission had happened many times.
* No silent switch: what the check leaves out is listed with its reason.
* Cheap enough to run on every pull request, without a router or network.

## Considered Options

1. **Keep the rule in AGENTS.md only.** Rejected: it is how 98 keys went missing.
2. **Generate the example from the schema.** Rejected: the schema holds names, not defaults, explanations or
   sensible sample values (those live in parsers, `settings.EDITABLE` and dataclasses), and the example's grouping and
   comments are written for people.
3. **Require every key as a real YAML key.** Rejected: many keys are optional sections or alternatives (proxy hosting,
   speech services, wakers, a static node, a shared memory scope); set for real, they would change the example's
   behaviour or make it invalid.
4. **Chosen: every schema key appears as a real key or as a commented line at the right nesting, checked in CI.**

## Decision Outcome

Chosen option 4.

* **What counts.** Every leaf path of `SCHEMA` must appear in `router/config.example.yaml`. A path through a wildcard
  (`nodes.*.weight`, `roles.*.tiers[].model`) is covered by any entry that has the key, so an empty section such as
  `nodes: {}` carries one commented sample entry. A key the example does not set is a commented line in the section
  where it belongs: `# key: value   # what it does`, with the default as the value (or a clearly synthetic sample where
  the default is "absent").
* **Keys the router writes itself** (a measurement's record in the catalogue, the web UI's `created` and
  `token_rotated` times of a client) are shown too, marked as written by the router: operators meet them in
  `roles.yaml` and `/admin/config` and should be able to read them.
* **Exemptions** are a list in the tool, each with its reason. Today only the old names `budget_month_chf` and
  `price_chf_per_m` (ADR-0105): showing them would invite new configurations to use them. An exemption that no longer
  names a schema key, or names a key the example shows, is a finding, so the list stays current.
* **How the example is read.** Real keys come from YAML, so their nesting is exact. Commented keys come from a tolerant
  line scanner: it uncomments each comment line as an editor would (`#` plus one space, repeated for a comment inside
  a commented block), reads `key: value` or `- key: value`, and nests the key under the nearest line above with a
  smaller indentation; a flow mapping in a comment contributes its keys. A key named only in prose or in a trailing
  comment does not count. The scanner is approximate on purpose: a stray prose match can only add a path nobody asks
  for, not hide a missing key.
* **Undocumented keys** get a short entry in `docs/configuration.md` and its German twin ("Keys without a section of
  their own"), so every key is explained in the example and, where nothing else describes it, in the documentation.
* **Scope.** The router's example only. `agent/config.example.yaml` against the agent's Go configuration structs is left
  out: reading nested Go struct tags reliably is not cheap, and a rough comparison of tag names cannot tell configuration
  from reported facts. A later ADR can add it.

### Consequences

* Good, because operators find every key with its default in the example, and the omission cannot come back unnoticed.
* Good, because the check names each missing path with the next step, and `--list` shows where each key is covered.
* Good, because router behaviour and the parsed example stay exactly as they were (only comments change).
* Bad, because a new key needs one more line in the pull request, and the example grows (about 150 lines here).
* Bad, because the scanner relies on the example's comment conventions; an unusual layout (a key named only in prose)
  is reported as missing until it gets its own line.
* Neutral: the check proves a key is named at the right place, not that its comment is correct; review still reads it.

### Confirmation

* CI job `python` runs `python test/selftest_check_config_example.py && python test/check_config_example.py`; the
  container job runs the self-test inside the router image as well.
* The self-test covers real and commented keys, wrong nesting, wildcards (also below an empty section), list items,
  flow mappings in comments, a comment inside a commented block, prose that must not count, exemptions and stale
  exemptions, and the repository's own schema and example.
* `python router/router.py --check router/config.example.yaml --pure` keeps passing; the parsed example is unchanged.
* AGENTS.md names the check in "What a change brings along" and "Running the checks".
