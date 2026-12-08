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

* **An operator-declared profile: a label, a list of start argument names whose values the agent reports, and a digest
  of the whole start configuration keyed with a secret of the node, as the heartbeat field `upstream_profile`; the router
  shows it per node, in the routing block and as a response header on the server's answers.**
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
  * `args`: up to 16 names of start arguments (`--n-cpu-moe`, `-c`) whose values are reported, each `-x` or `--name` of at
    most 48 characters. Refused: a name that names a secret, a path or an address (it contains `token`, `secret`, `passw`,
    `apikey`, `api-key`, `api_key`, `auth`, `credential`, `cookie` or `bearer`, or one of its words split at `-`, `_`, `.`
    is `key`, `keys`, `keyfile`, `keystore`, `pass`, `cert`, `certs`, `certfile`, `cafile`, `host`, `hostname`, `addr`,
    `address`, `url`, `uri`, `endpoint`, `path`, `file`, `filename`, `filepath`, `logfile`, `dir`, `logdir` or `folder`).
  * `run_files`: up to 8 absolute paths of files the server reads (its run file); their content counts into the digest
    and never leaves the node. Each must exist, be a regular file and hold at most 1 MiB.
  * The agent resolves each listed name in `children[<upstream_child>].args` when it loads the configuration: `--name value`
    or `--name=value`; the last occurrence counts; a following element that starts with `-` and a letter (or `--`) is the
    next option, so the name was given without a value (`""`); a name not given is `null` (the server's default). A value
    must have at most 64 characters from the label's set and no run of more than 24 letters and digits (a token or a key);
    a slash, a backslash, a space or a quote (a path, a URL, an address with a scheme) is refused. **A configuration that
    breaks one of these rules does not load**, with the field and the reason, so an unsafe declaration never runs.
* **Digest.** At every start of the upstream child the agent computes HMAC-SHA-256 over the child's command, its
  arguments, its `children[].env` entries and the path and SHA-256 of each run file, keyed with a key derived from the
  agent's identity seed (domain-separated SHA-256), and sends the first 16 hex characters. Same configuration on the same
  node, same digest, also across agent restarts and updates; any change, a different digest. Without the node's secret the
  digest cannot be tested against guesses. A run file that cannot be read at the start (removed, grown over 1 MiB) leaves
  the digest absent and is logged; the label and the arguments are still sent.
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
  again; secrets, paths and addresses are refused by name and by shape.
* Good, because the digest notices a changed run file, argument or environment even when the label was not updated.
* Bad, because the checks are heuristics: a short secret in an allowed shape under an innocent name (a label the operator
  types, an argument such as `--alias`) would still be sent. The operator declares; the checks catch the common mistakes.
* Bad, because a server binary replaced in place under the same path keeps the digest; name the server version in the
  label when it matters.
* Bad, because the digest changes with a new agent identity (re-enrollment), and two nodes with the same configuration have
  different digests; compare digests per node.
* Bad, because a flag without a value followed by a positional argument reads that argument as its value; write such flags
  as `--flag=value` or after the positional arguments. Attached short values (`-c4096`) are not recognised.
* Neutral: API clients of that node see the declared profile in a header; it carries nothing the checks would refuse.

### Confirmation

`agent/upstreamprofile_test.go` (Linux and Windows CI): the configuration refuses a block without `upstream_child`, a
secret-looking, path-like, overlong or non-printable label or value, an unlisted shape of name, a secret, path or address
name, too many names, a relative, missing, oversized or non-regular run file; arguments resolve as `--n value`, `--n=value`,
a flag without a value, a negative number and a name not given (`null`), the last occurrence counting; the digest is
stable, keyed, changes with every input and is absent when a run file cannot be read; a real child start through the
supervisor records the profile and the heartbeat carries it only then. `agent/protocol_conformance_test.go` and
`test/selftest_protocol.py` keep agent, router, schema and `test/fake_agent.py` in step. `test/selftest_upstream_profile.py`
(in CI): kept and dropped parts (secret-looking, overlong, non-printable, path-like value; unlisted and secret-looking
names; wrong types; too many arguments; a bad digest), `null` versus `{}`, the node view, and the header and routing block
on unary and streamed answers from an OpenAI-compatible node, and their absence on an Ollama node and on a node without a
profile. Without the change the new tests fail.
