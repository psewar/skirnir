---
status: proposed
date: 2026-12-14
decision-makers: maintainer
---

# The agent's example configuration lists every key, checked by a Go test

> Extends ADR-0203 (the router's example configuration) to the agent. Router and agent behaviour do not change. Test:
> `agent/config_example_test.go`.

## Context and Problem Statement

AGENTS.md asks that a new configuration key goes into the example configuration, for the agent
`agent/config.example.yaml`: it is the file operators copy to a new node and read to discover keys. ADR-0203 added a
check for the router's example and left the agent's out of scope: reading nested Go struct tags from Python is not
cheap, and a rough comparison of tag names cannot tell configuration from reported facts. Nothing checked the agent's
example, and 20 of the 108 keys the agent reads appeared nowhere in it: 13 of the 15 keys of `gpu_guard` (only
`enabled` and `power_limit_pct` were shown), the three keys of `tunnel.upstream_fallback`, and `mqtt.device_name`,
`manufacturer`, `model` and `stt_fallback_port`, named only in prose at the end of another key's comment.

Which keys must the agent's example show, in what form, and how is that kept true without mistaking runtime state or
reported facts for configuration?

## Decision Drivers

* An operator finds every key of the agent, its default and its effect in one file.
* The example keeps decoding exactly as before; showing a key must not change what a node does.
* The check must know what the agent reads, not guess it from tag names: the agent's packages also hold heartbeat,
  status and protocol types with tags of their own.
* A rule that only lives in AGENTS.md is the weakest protection (AGENTS.md, "Tools check their own preconditions").
* No silent switch: what the check leaves out is listed with its reason, and a stale entry is a finding.
* It runs where the agent's tests already run (`go test ./...`, on Linux and Windows), without a router or network.

## Considered Options

1. **Keep the rule in AGENTS.md only.** Rejected: it is how 20 keys went missing.
2. **Extend `test/check_config_example.py` to read the Go sources.** Rejected: matching struct tags with patterns has to
   rebuild Go's type graph (named and anonymous structs, pointers, slices, maps, `,inline`) and still cannot tell which
   structs the configuration decoder reaches (ADR-0203's reason for leaving the agent out).
3. **Generate the example from the structs.** Rejected for the reason ADR-0203 gives for the router: defaults and ranges
   live in code (`applyDefaults`, `mqttDefaults`, `GuardCfg.resolved`, the `validate` functions), not in the types, and
   the example's grouping and comments are written for people.
4. **Chosen: a Go test in the agent's package walks the configuration type by reflection and requires every key path
   in the example, as a real key or as a commented line at the right nesting.**

## Decision Outcome

Chosen option 4.

* **What counts as configuration.** The walk starts at `Config`, the type `loadConfig` decodes the file into, so only
  what the YAML decoder can reach counts. Keys are named by yaml.v3's rules: the tag's name, else the lower-cased Go
  name; `yaml:"-"` is skipped, `,inline` lifts a struct's keys into its parent (an inlined map stands for any key),
  `,omitempty` and `,flow` change nothing. Pointers are followed; a struct is a block of keys, a slice of structs a list
  whose items have them (`children[].name`), a map with struct values a set of named entries (`*`); anything else is
  one value (a list of strings, `tunnel.upstream_profile.args`).
* **What is not configuration, by structure rather than by a list.** Unexported fields are skipped because yaml.v3
  never sets them; that is how the runtime state in the configuration structs (`Config.path`, the loaded file's path)
  stays out. Reported facts (`Facts`, `GuardStatus`, `UpstreamProfile`) and the router's bundle (`ProvisionMQTT`,
  ADR-0190) have types of their own that `Config` does not contain, so the walk never meets them. No exemption is needed
  for either.
* **Types with their own `UnmarshalYAML`** decide their YAML shape in code, which reflection cannot see. Each one the
  walk meets must be listed in the test as a block (the method checks the mapping and then decodes the fields:
  `UpstreamProfileCfg`) or as one value (`ProfileArgType`, written as `number`, `flag` or a list of words), with the
  reason. An unlisted one, or a listing the walk no longer meets, fails the test.
* **The walk is checked against the decoder.** A document holding every derived path decodes into `Config` with
  unknown keys refused (yaml.v3 `KnownFields`), and the walk's top-level keys equal `knownTopLevelKeys`, the list
  `loadConfig` accepts (ADR-0051). A naming rule the walk got wrong fails there, not silently in the comparison.
* **How the example is read**, as in ADR-0203: real keys from yaml.v3, so their nesting is exact; commented keys from a
  tolerant line scanner that uncomments a line as an editor does (`#` and one space, repeated for a comment inside a
  commented block), reads `key: value` or `- key: value` and nests the key under the nearest line above with a smaller
  indentation. A key named only in prose, in a trailing comment or inside a commented flow mapping does not count: each
  key gets its own line. A stray prose match can only add a path nobody asks for, never hide a missing key.
* **Exemptions** are a table in the test, each with its reason. It is empty: every key the agent reads can be shown with
  its default. An exemption that names no key of `Config`, or a key the example shows, fails the test.
* **The example now names all 108 keys**, the missing 20 as commented lines with their default and effect taken from the
  code (`GuardCfg.resolved` for the GPU guard, `applyDefaults` and `validateFallback` for the fallback child and its
  50 to 99 percent range, `mqttDefaults` and the discovery payload for the device fields). `gpu_guard.enabled` is shown
  with its default `true` and the meaning of `false`, instead of `false` as the sample; the two commented `logging:`
  blocks are one, as uncommenting both would have given a duplicate key. New comments are English, like the recent
  ones in the file. The parsed example is unchanged.

### Consequences

* Good, because operators find every agent key with its default in the example, and an omission fails `go test` on
  both platforms with the missing paths and the next step.
* Good, because runtime state and reported facts are told apart by the type graph the decoder uses, not by a list that
  would have to follow every new field.
* Good, because node behaviour and the parsed example stay exactly as they were (only comments change).
* Bad, because a new key needs one more line in the pull request, and a new custom decoder one entry in the test.
* Bad, because the walk restates yaml.v3's naming rules; the decoder cross-check catches a divergence, but a yaml.v3
  upgrade that changed them would need the walk adjusted.
* Bad, because the scanner relies on the example's comment conventions, and the example's comments are now partly
  German, partly English.
* Neutral: the check proves a key is named at the right place, not that its comment is correct; review still reads it.

### Confirmation

* `go test ./...` in the CI jobs `go` (Linux) and `go-windows` runs `TestConfigExampleListsEveryKey`, the walk's
  cross-check against yaml.v3 (`TestConfigKeyWalkMatchesDecoder`) and the self-tests of the walk and the scanner
  (`TestConfigKeyWalkRules`, `TestConfigExampleScanner`: real and commented keys, wrong nesting, list items, a comment
  inside a commented block, prose and trailing comments that must not count, unlisted and stale decoders, exemptions
  and stale exemptions). No workflow change was needed.
* The existing example tests keep passing (`TestConfigExampleTopLevelKeysKnown`, `TestRoutesExampleConfig`).
* AGENTS.md names the test next to `test/check_config_example.py` in "What a change brings along" and "Running the
  checks".
