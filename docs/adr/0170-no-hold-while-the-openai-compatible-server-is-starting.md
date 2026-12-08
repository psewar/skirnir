---
status: proposed
date: 2026-12-08
decision-makers: maintainer
---

# No hold while the OpenAI-compatible server is starting

> Extends [ADR-0036](0036-switching-to-the-standby-waits-for-a-gap.md) (the switch to the standby waits for a gap on the
> server). The refusal code follows [ADR-0024](0024-refusals-carry-a-reason-code.md); the server's state is the agent's
> fact ([ADR-0022](0022-components-report-state-as-facts.md)).

## Context and Problem Statement

The router can stop ("hold") a node's OpenAI-compatible server so that the node's standby Ollama serves. While the server
is held, the agent keeps listing the server's models in its report, the ones it last saw the server answer
`/v1/models` with, or the ones remembered in its `upstream.json` when it starts with the server held. With that list a
request for the server's model, by a role's tier or by its concrete name, finds the node and releases the server.

An analysis of what the router could do better for local models (recommendation 9) claimed that a held server lists no
models, so that a concrete model name cannot release it while a role can. Checked on 2026-12-08, the claim held only in
one case, and in that case roles fail as well:

* An agent with a standby starts without remembered models (its first start, or `upstream.json` missing or
  unreadable). It starts the server so it can learn the models, and reports the server `starting`.
* During that start (25 to 60 s for a large model) a request arrives for a model only the standby has.
  `openai_node.ensure_standby` holds the server; until now nothing in the router checked the server's state first.
* The agent has never seen the server answer. It reports the standby's models only, and remembers none for the server.
* Neither a role nor a concrete name can name the server's model any more: a concrete name gets 404, a role 503
  `model_missing` or a lower tier. Only prewarm (the node turning free or coming online) or the night window
  (`modes.upstream_window`) releases the server.

Reproduced with a router-side script over the agent's report shapes, and with an agent test of a watcher held while its
upstream did not answer yet.

## Decision Drivers

* A held server's models must stay reachable by name, whether a role or a concrete model asks.
* A request that switches to the standby should not wait longer than its admission budget.
* The fix should not need a new agent release: agents in the field already report `starting` as a fact.
* A model name the node has not reported must not make the node look like it serves that model.

## Considered Options

* **No hold while the agent reports the server starting and lists none of its models.** `openai_node.order` refuses the
  hold, and the request path waits until the server answers.
* **No hold during any start of the server.** Rejected (found in review before the merge): after a release the agent
  reports `starting` while it still lists the server's models, so a hold then is safe. Blocking it made a request for a
  standby model wait for the server's whole load (25 to 60 s, up to 3 minutes) and then get 503, where it used to get
  the standby.
* **The router remembers per node the server models it last saw reported**, in the node registry, and keeps listing them
  while the server is held. Rejected: on the first start the router has not seen them either. A stored list goes stale
  when the server's model changes. A name that only the router remembers would make the node look like it serves a model
  it may no longer have.
* **Take the server's models from the catalog.** Rejected: the catalog says what a model is, not which node has it.
* **The agent refuses or postpones a hold while its upstream starts.** Rejected for now: it needs an agent release on
  every node, and the router would still not know why its order had no effect (ADR-0022). The router already has the
  fact it needs.

## Decision Outcome

Chosen option: "No hold while the agent reports the server starting and lists none of its models", because a hold then
always comes after the agent has seen the server's models, so the existing list keeps them reachable. The change is the router's alone, and it reuses
the wait that ADR-0036 introduced.

* **The fact.** `openai_node.hold_waits_for(node)` says what a hold has to wait for: `starting` (the agent's
  `upstream_state` is `starting` and the node lists no model with a digest `openai:<id>`, `openai_node.models_unknown`),
  `answering` (requests run on the server, ADR-0036) or nothing. A start after a release lists the server's models and
  is not waited for.
* **The tool checks itself.** `openai_node.order(node, "hold", …)` returns False and logs while the server is starting
  with its models unknown.
  This covers every path that holds: the standby switch, the busy safety net and the night window. The latter two
  already left a starting server alone, because nothing is loaded and `upstream_state` is set.
* **Requests wait.** `proxy.switch_wait` waits before a request switches to the standby, at most until the admission
  deadline. While the server starts, the journal gets the event `wait_server_start`; while answers run, the event stays
  `wait_server_gap`. A request whose wait runs out while the server is still starting gets 503 with the new reason code
  `server_starting` and `Retry-After` 30 s. The node, the model and the wait are in `blockers`.
  `openai_node.ensure_standby` waits the same way within its own timeout (`openai_node.wait_until_holdable`, formerly
  `wait_for_server_gap`).
* **Unchanged.** A release is still sent while the server starts (the agent ignores a repeat). A server that is held, or
  that answers, is held as before.

### Consequences

* Good, because a held server's models stay listed in every case found, so a role and a concrete name both reach and
  release it.
* Good, because the agent stays as it is. The router acts on the fact the agent already reports.
* Bad, because a request for a standby model that arrives during the server's first start (models unknown) waits until
  the server answers. A voice command (60 s budget) can get 503 `server_starting` where it used to get the standby after
  the hold. A node that has the model without switching still ranks first. A start after a release is not affected.
* Bad, because a server that never finishes its first start keeps the standby out of reach: requests that switch get 503
  `server_starting`, and after the agent's start grace (3 minutes) it reports the node down, so the router takes the node
  offline, standby included, until the server answers. Before, a hold during that start kept the standby usable. The
  router cannot hold a node that is offline, and holding a server whose models are unknown is what this decision avoids.

### Confirmation

`test/selftest_hold_waits_for_server_start.py` (in CI) covers:

* `order` refuses a hold while the server is starting with its models unknown, and sends a release;
* a start after a release, which keeps the server's models listed, is held at once (`ensure_standby`, the request path,
  `order`);
* `ensure_standby` sends no hold until the server has answered, and gives up in time;
* after the hold, the server's model is still listed, and a concrete name and a role both find the node;
* the request path returns `server_starting` with `Retry-After` and the journal event `wait_server_start`, goes ahead
  once the server answers, and keeps `server_busy` for running answers;
* the busy safety net and the night window send no hold to a starting server;
* an agent without `upstream_release` is refused as before.

A mutation probe catches each removed part (5 of 5). `test/selftest_switch_waits_for_gap.py` keeps the ADR-0036 cases
under the new function name.
