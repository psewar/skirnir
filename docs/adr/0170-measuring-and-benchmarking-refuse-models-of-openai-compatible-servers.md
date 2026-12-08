---
status: proposed
date: 2026-12-08
decision-makers: maintainer
---

# Measuring and benchmarking refuse models of OpenAI-compatible servers

> Narrows [ADR-0146](0146-a-measurement-takes-the-contexts-the-caller-names.md) (measuring through the control API) to
> Ollama. A refusal names its reason as a fact ([ADR-0022](0022-components-report-state-as-facts.md)). OpenAI-compatible
> nodes and their standby are described in `router/skirnir_router/openai_node.py`.

## Context and Problem Statement

`POST /admin/measure` and `POST /admin/bench` speak Ollama's API on the node:
* the measurement uses `/api/ps`, and it loads and unloads with `/api/generate`;
* the benchmark uses `/api/chat` and reads Ollama's `eval_duration` and `prompt_eval_duration`.

`perf._free_node_for` chose any free node that lists the model, including a node whose agent fronts an OpenAI-compatible
server (`tunnel.upstream_api: openai`). Such a node lists the server's models, and it keeps listing them while its
standby Ollama stands in (digest `openai:<id>`), so that a request can release the server.

On such a node a measurement or benchmark started anyway (`{"started": true}`). It then failed in the background with
an error from a server that has none of these endpoints. While the standby Ollama served, the measurement also
unloaded everything on the node first; with the server answering, its first `/api/ps` failed before anything was
unloaded.
Where a model sat on an OpenAI-compatible server with a larger card and also on an Ollama node, the larger card won and
the run failed, though the Ollama node could have run it.

A per-context memory profile is also the wrong question for such a server. It sizes itself to the card and has a fixed
context from its start ([ADR-0167](0167-the-request-num-ctx-does-not-reach-an-openai-compatible-node.md)).

## Decision Drivers

* Check first, then act (AGENTS.md): refuse before anything is unloaded or started, not after a background failure.
* A caller can tell this refusal from "busy, try later" without reading the message.
* Where an Ollama node has the model, the run takes place there.
* No new measuring path for a server type whose memory the router does not control.

## Considered Options

* **Refuse with 409 and `reason: openai_upstream`, and choose only nodes that serve the model with Ollama.**
* Benchmark through the OpenAI API (`/v1/chat/completions` with `usage`) and leave the measurement refused.
* Measure through the agent (it knows nvidia-smi), with the server stopped and started per context.
* Leave it as it is and document that these nodes cannot be measured.

## Decision Outcome

Chosen: **refuse, and choose only Ollama-served nodes.**
* `perf._free_node_for` skips nodes for which `serves_openai(model)` is true. This includes the held server's models
  while the standby Ollama serves. The standby's own models stay measurable on that node.
* While a measurement or benchmark runs on a node whose server is held, the scheduler does not release that server
  (`scheduler.assess`: reason code `node_measuring`, `Retry-After` 60 s). The release would stop the standby with
  the model under the run. Added after the follow-up review, router 0.62.0.
* When every node that has the model, or the node named in `node`, serves it through an OpenAI-compatible server, both
  endpoints answer **409** before anything starts, with:
  * `error`: the text;
  * `reason: "openai_upstream"`: the fixed category;
  * `nodes`: the names of those nodes.
* A busy or missing Ollama node keeps its previous answer (409 without `reason`).

The other options were rejected:
* **The OpenAI API benchmark** has only wall-clock time. It has no load or prompt durations, so its tokens per second
  would sit beside Ollama's numbers without being comparable to them.
* **Measuring through the agent** would stop and start the server once per context. The result would describe a server
  that sizes itself to the card, not a model the router places.
* **Leaving it as it is** keeps a call that unloads a node and then fails.

### Consequences

* Good, because nothing is unloaded or started for a run that cannot succeed. The caller learns why from a field.
* Good, because a model on both kinds of node is measured and benchmarked where that works.
* Bad, because models of OpenAI-compatible servers still have no benchmark in `/admin/state`. Their speed is visible
  only in the passive numbers of real requests.
* Bad, because a request for the held server's model waits for a run of a standby model on that node, or goes to
  another node; it gets 503 `node_measuring` when no other node can serve it.

### Confirmation

`test/selftest_bench_api.py` (in CI) checks:
* both endpoints refuse a model that only an OpenAI-compatible server has, with `reason`, `nodes` and nothing started;
* the held server's model is refused while the standby's own model is measured on the same node;
* the held server is not released while a measurement or benchmark runs on its node (`node_measuring`), and a run
  on another node does not hold it;
* an Ollama node is chosen over a larger OpenAI-compatible server, and naming the server node is refused;
* a busy Ollama node keeps the previous answer.
