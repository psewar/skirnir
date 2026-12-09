---
status: proposed
date: 2026-12-08
decision-makers: maintainer (proposed by Claude)
---

# The agent reports a declared profile of its OpenAI-compatible upstream

> Extends the heartbeat of the versioned protocol ([ADR-0107](0107-versioned-router-agent-protocol-with-a-written-specification.md))
> like [ADR-0162](0162-the-agent-reports-an-allowlist-of-its-ollama-childs-runtime-settings.md) did for the Ollama child;
> values are checked like the other heartbeat facts ([ADR-0137](0137-the-router-uses-only-plausible-gpu-numbers-from-an-agent.md));
> state as a fact ([ADR-0022](0022-components-report-state-as-facts.md)). Threat: TM-07.

## Context and Problem Statement

Some nodes front an OpenAI-compatible server through the agent (`tunnel.upstream_api: openai`), run as the agent's child
`tunnel.upstream_child`. The same server can run in different configurations: a mixture-of-experts server with an expert
budget (say 12 active experts) or with all experts, another context size, another KV cache type. Which configuration runs
is visible in no answer and on no endpoint: `/v1/models` names the model, not how the server was started. A measurement
through the router (speed, quality) therefore cannot tell which configuration it measured, and two measurements of
different configurations look alike.

The configuration lives in the child's start arguments (`children[].args`), its environment (`children[].env`) or a run
file the server reads. All three can also carry API keys, tokens, deployment-specific paths and addresses, which must not
leave the node.

## Decision Drivers

* A measurement can tell from the answer which configuration of the server produced it.
* Nothing but what the operator declared leaves the node, and not even that when it looks like a secret, a path or an
  address.
* A configuration that changes without the operator updating the declaration is still noticed.
* State as a fact: absent when the agent cannot tell, never a guess; the router treats every value as untrusted input
  from an approved agent.
* Off by default; an older agent or router keeps working.

## Considered Options

* **An operator-declared profile: a label, start argument names each with the kind of value it may report (a number, a
  flag or one of listed words), and a digest of the whole start configuration keyed with a secret of the node, as the
  heartbeat field `upstream_profile`; the router shows it per node, in the routing block and as a response header on the
  server's answers.**
* The same profile with untyped values: any value of a listed name that passes the shape rules (length, character set, no
  long run of letters and digits) is reported. Rejected (it was the first draft of this ADR): a short secret under an
  innocent-looking name (`--alias s3cr3t-pw`) passes every shape rule. Declaring the kind closes that hole for everything
  but a numeric secret, at the cost of one word per name.
* Send the declared kinds along so that the router checks each value against them too. Rejected: the router cannot verify
  the operator's declaration; an agent that sent a wrong value would send a matching wrong kind. The router keeps the shape
  rules as the outer bound of what reaches the header.
* Report every listed value as a keyed hash instead of in clear. Rejected as the default: the point is a readable profile
  (`--n-cpu-moe 12`); the label and the digest already cover what should not be read. Could be added later for values of
  no declared kind.
* Report the raw start arguments (argv), or the run file. Rejected: argv and run files carry API keys (`--api-key`),
  tokens, model paths and listen addresses. A filter in the router comes too late (the secret has left the node), and a
  denylist in the agent misses every secret it does not know the name of.
* A fixed allowlist of argument names in the agent, like `ollama_env`. Rejected: OpenAI-compatible servers (llama.cpp
  server, vLLM, Strata, ...) name the same setting differently and add new ones with every release; the agent would need a
  release for every server and option.
* Read keys from the run file. Rejected for now: run files come in several formats (YAML, JSON, TOML, INI, shell); a parser
  per format is a large surface for a fact the label and the digest already give. Can be added later as a new ADR.
* An unkeyed content digest (plain SHA-256). Rejected: it covers arguments and files that may hold a short secret, and the
  header reaches every API client; an unkeyed digest would let anyone who knows the rest of the configuration test guesses
  of the secret offline.
* A label only. Rejected as the only part: it drifts when the operator changes the configuration and forgets the label;
  the digest catches that.
* Ask the server. Rejected: OpenAI-compatible servers have no common endpoint for their start configuration.

## Decision Outcome

Chosen option: the first, because the operator decides what leaves the node, the agent refuses what looks unsafe before it
starts, and the keyed digest notices every change without revealing anything.

* **Configuration (agent 0.40.0).** New optional block `tunnel.upstream_profile` (needs `tunnel.upstream_child`):
  * `label`: the operator's name for the configuration, 1 to 64 characters from `A-Z a-z 0-9 . _ , : + = * -`.
  * `args`: a mapping of up to 16 names of start arguments (`--n-cpu-moe`, `-c`) to the kind of value each may report:
    `number` (`-?[0-9]+(.[0-9]+)?`, e.g. `12`, `-1`, `0.95`), `flag` (given without a value or not at all) or a list of 1 to
    16 allowed values (`[on, off, auto]`, each following the label's rule). Each name is `-x` or `--name` of at most 48
    characters; a name listed twice is a YAML error. Since agent 0.41.0 a name may list the server's other spellings
    of the same argument, separated by `|` (`--ctx-size|-c: number`): the value given under any of them is reported
    under the first, so the heartbeat's form does not change; every spelling follows the name rules, and a spelling
    listed under two names is refused. Refused: a name that names a secret, a path or an address (it contains `token`, `secret`, `passw`,
    `apikey`, `api-key`, `api_key`, `auth`, `credential`, `cookie` or `bearer`, or one of its words split at `-`, `_`, `.`
    is `key`, `keys`, `keyfile`, `keystore`, `pass`, `cert`, `certs`, `certfile`, `cafile`, `host`, `hostname`, `addr`,
    `address`, `url`, `uri`, `endpoint`, `path`, `file`, `filename`, `filepath`, `logfile`, `dir`, `logdir` or `folder`).
  * `run_files`: up to 8 absolute paths of files the server reads (its run file); their content counts into the digest
    and never leaves the node. At load only their number and that each path is absolute are checked; whether a file
    exists, is a regular file and holds at most 1 MiB is checked at each start of the server (see Digest), and
    `skirnir-agent check-config` prints a note for each one it cannot read now without failing (agent 0.41.0; before,
    a missing run file stopped the configuration from loading, so the profile, which is information, kept the whole
    agent off).
  * The block refuses a key it does not have (`arg:`, `run_file:`), since agent 0.41.0: a misspelt `run_files` would
    leave a run file out of the digest without a word.
  * The agent resolves each listed name in `children[<upstream_child>].args` when it loads the configuration: `--name value`
    or `--name=value`; the last occurrence counts; a following element that starts with `-` and a letter (or `--`) is the
    next option, so the name was given without a value (`""`); a flag takes no value, so the element after it is the
    server's next argument; a name not given is `null` (the server's default). A value must be of its declared kind (a
    number of at most 20 characters, which holds every 64-bit integer, since agent 0.41.0; `""` for a flag; exactly one
    of the listed words), and in any case have at most 64 characters from the label's
    set and no run of more than 24 letters and digits (a token or a key); a slash, a backslash, a space or a quote (a path,
    a URL, an address with a scheme) is refused. **A configuration that breaks one of these rules does not load**, with the
    field and the reason but never the refused value, so an unsafe declaration never runs.
* **Digest.** At every start of the upstream child the agent computes HMAC-SHA-256 over the child's command, its folder
  (`children[].cwd`, since agent 0.41.0; a child without one keeps its agent 0.40.0 digest), its arguments, its
  `children[].env` entries and the path and SHA-256 of each run file, keyed with a key derived from the
  agent's identity seed (domain-separated SHA-256), and sends the first 16 hex characters. Same configuration on the same
  node, same digest, also across agent restarts and updates; any change, a different digest. Without the node's secret the
  digest cannot be tested against guesses. A run file that cannot be read at the start (removed, grown over 1 MiB) leaves
  the digest absent and is logged; the label and the arguments are still sent. Not covered: the environment the child
  inherits (the agent's own or the service account's; it holds per-session values such as a terminal's session id, so
  it would split one configuration into many digests; put the variables the server reads into `children[].env`) and
  files the server reads that are not listed, such as a model replaced under its path.
* **Protocol.** `heartbeat.schema.json` gains `upstream_profile` (object: `label`, `args` {name: string or null},
  `digest`; `additionalProperties: false`), since agent 0.40.0. It is sent from the upstream child's first start on, also
  while it is held, and absent without the block or before the first start. Older routers ignore it; with older agents the
  router shows `null`.
* **Router (0.57.0).** `poll.note_upstream_profile` keeps the label, each argument and the digest only when it follows the
  agent's rules (same patterns, same name refusals, at most 16 arguments); anything else is dropped and named
  `upstream_profile` in `implausible_fields`. The node view in `/admin/state` shows `upstream_profile` (`null` = unknown).
  An answer from the node's OpenAI-compatible server (not from its standby Ollama) carries the header
  `X-Skirnir-Upstream-Profile` with the profile as compact JSON (sorted keys), and the routing block has the same object
  as `upstream_profile`. The web UI shows it in the node view as text.

### Consequences

* Good, because a measurement can group its results by label, by argument value or by digest, from the header alone.
* Good, because only what the operator declared leaves the node, checked by the agent before it starts and by the router
  again; secrets, paths and addresses are refused by name, by shape and by the declared kind: an argument's value leaves
  the node only as a number, as a flag or as a word the operator wrote down to be shown.
* Good, because the digest notices a changed run file, argument or environment even when the label was not updated.
* Bad, because a numeric secret (a PIN) under an argument declared as `number` would still be sent, and so would a secret
  the operator types into the label or the list of allowed values. This residual risk was accepted by the maintainer on 2026-12-08:
  it can only be closed by sending nothing readable. Since agent 0.41.0 it is bounded to a number of at most 20
  characters; a longer numeric token is refused.
* Bad, because a server binary replaced in place under the same path keeps the digest; name the server version in the
  label when it matters.
* Bad, because the digest changes with a new agent identity (re-enrollment), and two nodes with the same configuration have
  different digests; compare digests per node.
* Bad, because a name declared as a number or as words and given without a value but followed by a positional argument
  reads that argument as its value (the check then refuses it unless it fits the kind); declare such names as `flag`.
  Attached short values (`-c4096`) are not recognised.
* Bad, because the operator writes one more word per argument, and an argument whose values change often (a model alias)
  is better named in the label.
* Neutral: API clients of that node see the declared profile in a header; it carries nothing the checks would refuse.

### Confirmation

`agent/upstreamprofile_test.go` (Linux and Windows CI): the configuration refuses a block without `upstream_child`, a
secret-looking, path-like, overlong or non-printable label or value, an unlisted shape of name, a secret, path or address
name, too many names, a name listed twice, an unknown kind, an empty, overlong or unsafe list of allowed values, a value
of the wrong kind (a short secret declared as a number or missing from the words, a number or words given without a value,
a flag given a value) without showing the value, a relative run file path, too many run files, an unknown key in the
block, a number longer than 20 characters, a spelling listed under two names; a missing, oversized or non-regular run
file does not stop the configuration (only the digest is left out); arguments resolve
as `--n value`, `--n=value`, a name without a value, a flag that does not take the next element, a negative number and a
name not given (`null`), the last occurrence counting, under every listed spelling; the digest is
stable, keyed, changes with every input including the folder, keeps the 0.40.0 value for a child without a folder, and
is absent when a run file cannot be read; a real child start through the
supervisor records the profile and the heartbeat carries it only then. `agent/protocol_conformance_test.go` and
`test/selftest_protocol.py` keep agent, router, schema and `test/fake_agent.py` in step. `test/selftest_upstream_profile.py`
(in CI): kept and dropped parts (secret-looking, overlong, non-printable, path-like value; unlisted and secret-looking
names; wrong types; too many arguments; a bad digest), `null` versus `{}`, the node view, and the header and routing block
on unary and streamed answers from an OpenAI-compatible node, and their absence on an Ollama node and on a node without a
profile. Without the change the new tests fail.
