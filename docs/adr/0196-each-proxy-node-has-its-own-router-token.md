---
status: proposed
date: 2026-12-14
decision-makers: maintainer
---

# Each proxy node has its own router token

> Follows the agent security review behind ADR-0190 to ADR-0194 (TM-07, boundary B3). Router 0.69.0; the agent is unchanged.

## Context and Problem Statement

A node can be reached without the tunnel through its agent's TLS proxy in front of Ollama (`ollama_proxy`, an `https://`
`ollama` URL in the router's `nodes:`). The proxy accepts a request only with the router token in `X-Router-Token`, which
the agent compares with `router.token` in its own configuration. The router had one such token, `router.heartbeat_token`,
and sent it to every proxy node. The same value opens `POST /v1/heartbeat/<node>`, the heartbeat injection for tests and
diagnostics, for every node.

So every proxy node held a secret that is valid for all of them. Whoever reads one node's agent configuration (a
compromised node, a backup, a support copy) can call every other node's proxy and use its GPU outside the router's
grants, and can inject heartbeats for any node: wrong GPU state that steers routing, and in `auto` TLS mode a certificate
fingerprint of their choice. The heartbeat injection also compared the token with `!=`, not in constant time.

## Decision Drivers

* A secret found on one node opens nothing on another node (TM-07: a compromised approved agent).
* Secrets live in the router's environment, rendered by `render-env.sh` (ADR-0080), never in `config.yaml`.
* An existing configuration keeps working without edits; the operator sees what is still shared.
* No change to the agent and to what router and agent send each other.
* State is reported as a fact; an unusable token never silently falls back to the shared one.

## Considered Options

1. A token per node, named by an environment variable: `nodes.<name>.proxy_token_env`.
2. Per-node tokens derived from one router secret (`HMAC(secret, node name)`), printed by a router command.
3. Mutual TLS: the agent's proxy checks a client certificate of the router.
4. Keep the shared token and only document the risk.

## Decision Outcome

Chosen option: 1. The router reads the node's token from the variable that `proxy_token_env` names and sends it to that
node only; a node with the key never gets `heartbeat_token`. Rotating one node's token touches that node and one variable.
Option 2 needs one secret less, but rotating it, or dropping one node's token, changes every node's token at once, and a
command that prints tokens adds a path that reveals them. Option 3 needs certificates, their issuance and renewal on every
node and a change to the agent; the token in a pinned TLS connection already authenticates the router to the proxy, and
what was missing was only that each proxy has its own. Option 4 leaves the lateral path open.

Details:

* `proxy_token_env` must name a variable in capitals that ends in `_PROXY_TOKEN`: `render-env.sh` renders names ending
  in `_TOKEN` through `EXTRA_SECRET_KEYS`, and the longer ending keeps another secret of the router (such as
  `SKIRNIR_HINDSIGHT_TOKEN`) from being named by mistake and sent to a node. Each node names its own variable; a second
  node on the same one is refused, since it would share the token again. The key is allowed only on a node with an
  `https://` `ollama` URL; elsewhere it would protect nothing, so the configuration is refused rather than the key
  ignored.
* When the variable is not set or empty, the router does not reach the node over its proxy (`NodeNotReady`, like a missing
  certificate fingerprint) and never sends the shared token instead.
* A proxy node without the key keeps getting `heartbeat_token`, as before.
* `/admin/state` reports per node `proxy_token`: `own`, `missing`, `shared`, `none`, or `null` for a node not reached over
  a proxy.
* The posture report (ADR-0064) names a proxy node on the shared token (`node_proxy_token_shared`), a variable that is not
  set where the check runs (`node_proxy_token_missing`), and an own token shorter than 32 characters or an example value
  (`node_proxy_token_weak`), all medium under TM-07. No finding prints a value.
* The heartbeat injection opens only with `heartbeat_token`, never with a node's own token, and compares in constant time
  over SHA-256 digests (`auth.token_matches`).

### Consequences

* Good: a node's agent configuration opens only that node's proxy. Once every proxy node has its own token, no node needs
  `heartbeat_token`; it stays on the router for the heartbeat injection, or is removed to switch that off.
* Good: no breaking change; the posture report shows which nodes still share the token.
* Bad: one more secret per proxy node for the operator to create, render and rotate.
* Bad: the posture command run outside the service environment reports `node_proxy_token_missing` for every own token,
  as it does for the session store's DSN; run it where the environment is loaded.
* Neutral: nodes behind the tunnel are unchanged; they authenticate with their Ed25519 key and approval (ADR-0009).

### Confirmation

`test/selftest_node_proxy_token.py` checks the configuration's refusals (a foreign or borrowed name, a shared
variable, a node without proxy), the token `nreq` sends (own, refused when unset,
shared without the key), the state field, the posture findings without values, and the heartbeat injection's refusal of a
node's own token and of near-miss tokens; it fails against router 0.68.2.
