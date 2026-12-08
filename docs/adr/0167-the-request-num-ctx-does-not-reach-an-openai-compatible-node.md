---
status: proposed
date: 2026-12-08
decision-makers: maintainer (proposed by Claude)
---

# The request's num_ctx does not reach an OpenAI-compatible node

> Records a behaviour that exists since router 0.10.0 (ADR-0032) and was never decided explicitly. Raised together with
> [ADR-0166](0166-reasoning-levels-are-carried-through-the-router.md): a model test bench asked to pass thinking levels
> and `num_ctx` to Strata. Related: [ADR-0156](0156-every-role-tier-names-its-context-size.md) (every tier names its
> context size), [ADR-0160](0160-tier-selection-skips-tiers-too-small-for-the-prompt.md) (context fit).

## Context and Problem Statement

On an Ollama node the context size is per request: the router sets `options.num_ctx` from the tier (or the smaller value
a client sends, or the larger context the model is already loaded with), and Ollama loads the model with it. Clients use
that to ask for a small or large context.

An OpenAI-compatible server behind an agent (Strata, llama-server, vLLM; ADR-0032) has no such field. Its context is set
when the server starts (llama-server `--ctx-size`, vLLM `--max-model-len`) and sizes the KV cache it allocates once. Strata
reports it in `/v1/models` as `meta.n_ctx`; the agent and the router read it as the model's loaded context
(`openai_node.models_to_ollama`). The repository has no record of a per-request context field for Strata. The router's
OpenAI adapter therefore never sent `num_ctx`, but nothing said whether that was a gap or the intent, and the test bench
asked for it.

## Decision Drivers

* A request must not be refused, or silently do something else, because of a field the server does not know.
* The context the router plans with (tier choice, context fit) should be the one the server really has.
* A request must not restart a server that takes about a minute to load and holds most of a GPU and tens of GiB of RAM.

## Considered Options

* **Do not send `num_ctx` to an OpenAI-compatible node; the server's start setting is its context, and the tier's
  `num_ctx` names it.**
* Send it under a field the catalog names (like `think_budget` in ADR-0166).
* Have the agent restart the server with the requested context.

## Decision Outcome

Chosen option: the first.

* The OpenAI adapter sends no context size to an OpenAI-compatible node or a cloud provider, whatever the request or the
  tier says (`num_ctx` never reaches a provider, ADR-0160).
* The router still uses the request's `num_ctx` the way it does for every local tier: it bounds the context the router
  plans with (context fit, ADR-0160), so a client that asks for a small context is planned as one. For a role, a server
  whose reported context lies between the planned context and the tier's `num_ctx` is used with its reported context,
  as a loaded Ollama model is (`proxy._backend_body`).
* The operator writes the tier's `num_ctx` to match the server's start setting. A larger tier value makes the router plan
  with a context the server does not have.

A catalog-named field was rejected because the servers in question size the KV cache at start; a per-request value
would at best be ignored and at worst refused, and there is nothing to send it to. It can become a catalog key if a
server ever takes one. A restart per request was rejected: Strata needs 25 to 60 s to load, a stop breaks off running
answers (router 0.16.4), and requests with different sizes would restart it over and over.

### Consequences

* Good, because no request fails over a field the server does not know, and the behaviour is now written down.
* Good, because the context fit and the tier choice keep working with the same rules as for Ollama nodes.
* Bad, because a client cannot change the context of such a server; it gets the server's context or, if its request does
  not fit the planned context, the router's 400 `context_too_large`.
* Bad, because the router does not check that the tier's `num_ctx` matches the server's reported context. A check that
  names a tier larger than its server's context (a posture finding or a problem) is possible later and is not part of
  this decision.

### Confirmation

`test/selftest_reasoning_levels.py` sends a request with `options.num_ctx` through the OpenAI adapter to a fake
OpenAI-compatible node and checks that no context field (`num_ctx`, `n_ctx`, `context_length`, `max_model_len`) is in
the request. In operation: a request to a role on such a node shows in the node's server log no context field.
