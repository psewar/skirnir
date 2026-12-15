---
status: proposed
date: 2026-12-15
decision-makers: maintainer
---

# The agent's example configuration shows each switch's default, checked by a Go test

> Extends ADR-0206. Node behaviour does not change: only comments of `agent/config.example.yaml` change. Test:
> `agent/config_example_defaults_test.go`.

## Context and Problem Statement

AGENTS.md asks that an optional key in an example configuration is a commented line with its default and a short
explanation, so that a reader can take the commented value for what the agent does when the key is absent. ADR-0206
checks that every key of the agent appears in its example, but not the value it shows ("the check proves a key is named
at the right place, not that its comment is correct").

Eight of the 13 boolean keys of the agent showed the other value. `game.enabled`, `gpuz.enabled`, `update.enabled`,
`ollama_update.enabled`, `mqtt.enabled` and `children[].enabled` were shown as `false` although each is on when the key
is absent. `update.allow_downgrade` and `ollama_proxy.enabled` were shown as `true` although each is off. A reader who
takes the commented value for the default concludes, for instance, that the GPU-Z reader or the self-update is off
unless switched on. ADR-0206 had corrected `gpu_guard.enabled` by hand. The same mistake in eight more places is where
AGENTS.md wants the check in the tool rather than in a rule.

How is the shown value of a switch kept equal to its default?

## Decision Drivers

* A commented line can be read as the default, as the rule intends.
* A boolean key has a default that only code knows. A `*bool` key's absence is read by a method of its block (`on()`,
  `requireToken()`), not by a struct tag or a default-filling step.
* A new switch must not escape the check unnoticed.
* The parsed example and node behaviour stay exactly as they are.

## Considered Options

1. Compare each commented boolean value with the key's default. The `*bool` defaults are listed in a table that asks
   the agent's own methods, and the table must cover every `*bool` key.
2. Correct the eight lines by hand and add no check.
3. Read the defaults from a `Config` decoded from an empty file.
4. Show switches as a placeholder such as `true|false`.
5. Compare every value of the example (numbers, strings, paths), not only booleans.

## Decision Outcome

Chosen option: 1, because it reads each default from the code the agent runs and fails on the mistake that recurred.
Option 2 already failed once: `gpu_guard.enabled` was corrected by hand and the other eight stayed wrong. Option 3 does not
work: the agent keeps `nil` in its `*bool` fields and resolves it where it uses them, and `applyDefaults` fills only
some keys, so the decoded struct does not hold the effective default. Option 4 gives a line that is not valid YAML
when uncommented, and the rule asks for the default. Option 5 is rejected for now: the defaults of other keys live in
`applyDefaults`, `GuardCfg.resolved`, validation and platform-dependent paths. Booleans are where the mistake happened,
and their defaults can be read exactly and cheaply.

* **What is compared.** Every commented line of a boolean key whose value is `true` or `false` must show the value the
  agent uses when the key is absent. Real (uncommented) lines are an operator's settings and are not compared. Neither
  are other values.
* **Plain `bool` keys** default to `false`: yaml.v3 leaves Go's zero value.
* **`*bool` keys** are listed in `configSwitchDefaults` in the test. Each path maps to a function that calls the method
  the agent itself uses on a zero value, for example `(&GPUZCfg{}).on()` or `(&ProxyCfg{}).requireToken()`. A `*bool` key
  without an entry fails the test, and so does an entry that names no `*bool` key.
* **`game.enabled` depends on the platform.** It is on where the platform detects games (Windows) and off elsewhere.
  The example documents Windows, and elsewhere the agent never scans whatever the key says. So the example shows `true`,
  and the test expects the Windows default on every platform; in the Windows CI job it is read through `GameCfg.on`.
* **The tools of ADR-0206 learn one thing each.** The walk records the declared Go type of each single-value key. The
  comment scanner returns the value shown with each commented key, without its trailing comment.
* The eight lines show their default and say in the comment what the other value does.

### Consequences

* Good, because the commented value of every switch is its default, as the rule says.
* Good, because a new switch fails `go test` until its default is listed, and a changed default (a switch made opt-in,
  say) fails until the example follows.
* Good, because node behaviour and the parsed example's settings are unchanged; only commented lines change.
* Bad, because a new `*bool` key needs one table line in the test.
* Bad, because the case for `game.enabled` restates a platform rule in the test. A second platform with game detection
  would need it revised; the comment there says so.
* Neutral: values other than booleans are still reviewed by hand. The router's example (ADR-0203) is not compared for
  values.

### Confirmation

`go test ./...` in the CI jobs `go` (Linux) and `go-windows` runs `TestConfigExampleShowsSwitchDefaults` and the check's
self-test `TestConfigExampleSwitchDefaultsCheck`. Without the corrected example, the first fails and names the eight
lines.

## More Information

* ADR-0206: the agent's example lists every key (walk and scanner reused here).
* ADR-0203: the router's example lists every schema key.
* ADR-0103 (game detection), ADR-0054 (agent downgrade), ADR-0190 (Ollama proxy): the switches whose lines changed.
