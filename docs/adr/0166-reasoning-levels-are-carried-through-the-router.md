---
status: proposed
date: 2026-12-08
decision-makers: maintainer (proposed by Claude)
---

# Reasoning levels are carried through the router

> Extends [ADR-0098](0098-a-cloud-model-names-the-value-that-turns-its-reasoning-off.md) (which value turns a cloud
> model's reasoning off) from off to every level. Works with
> [ADR-0032](0032-openai-compatible-server-as-node-backend.md) (OpenAI-compatible server as a node backend) and
> [ADR-0093](0093-sampling-defaults-per-role.md) (fields that reach such a server). The context size is a separate
> decision: [ADR-0167](0167-the-request-num-ctx-does-not-reach-an-openai-compatible-node.md). Threat: TM-08 (a client
> can now ask for more thinking, so a longer and, on a cloud model, more expensive answer).

## Context and Problem Statement

Clients ask for different amounts of thinking in two vocabularies. Ollama's native `think` is `false`, `true` or a level
(`low`, `medium`, `high`; Ollama 0.40.21 also takes `xhigh`, for models such as qwen3.8 as well as gpt-oss). The OpenAI
API's `reasoning_effort` is `none`, `minimal`, `low`, `medium`, `high` or `xhigh`. Inside the router every client format is
translated into a native Ollama body, and the target is either an Ollama node, an OpenAI-compatible server behind an agent
(Strata, llama-server, vLLM; ADR-0032) or a cloud provider.

Up to router 0.52 the router collapsed this to on and off:

* `/v1` turned every `reasoning_effort` except `none` into `think: true`, so `low`, `medium` and `high` were lost before
  the request reached Ollama. Any value was accepted, including typos.
* Toward an OpenAI-compatible node or an OpenAI cloud model only `think: false` was translated (into `reasoning_effort:
  "none"`, or the model's `reasoning_off`). A level from a native client was dropped.
* A native `think` was passed to Ollama unchecked; a value Ollama does not know came back as Ollama's own error.

A model test bench runs comparison series on a large mixture-of-experts model served by Strata through the router. It
could not pin a run to a reasoning level, so runs at different (unknown) levels could not be compared.

The servers differ in what they take, and a value a server does not know is often an HTTP 400 (vLLM validates
`reasoning_effort`; OpenAI's models take different subsets). Strata is not publicly documented. What the repository
records about its `/v1/chat/completions`: it takes `reasoning_effort: "none"` (measured 2026-10-23, router 0.10.0) and
the sampling fields of ADR-0093. Whether it takes other `reasoning_effort` values is not known. The test bench reports
(from documentation research, not measured): a thinking budget in tokens under `reasoning_budget_tokens`; thinking off
also through `chat_template_kwargs: {"enable_thinking": false}` on one model; one model's official chat template has no
`high` and fails on it; how Strata treats an unknown field or value is unknown. Its earlier runs all used the server's
default, and it wants that default kept so they stay comparable, with off, `medium` and `high` pinnable. The router must
not guess any of this.

## Decision Drivers

* A level a client asks for reaches the target as that level where the target takes it.
* Nothing is sent to a server that it might refuse unless the catalog says the model takes it.
* An unknown value is refused with a clear 400 at the router, not guessed and not passed on.
* Existing clients and configurations keep working: a request that worked before still gets an answer.
* The client can see which level the target actually got (state as a fact, AGENTS.md).

## Considered Options

* **One scale inside the router (`false`, `true`, `minimal` … `xhigh`), checked at the entry; per target the level it
  takes, the nearest level when it takes a different set, declared in the catalog (`think_levels`, `think_budget`).**
* Pass every level through to every target as it came.
* Keep collapsing levels to `true`; add only a per-role fixed level.
* Refuse a known level that the serving model does not take (400), or skip that tier.
* Fall back to `true` (the target's default effort) for a level the target does not take, instead of the nearest level.

## Decision Outcome

Chosen option: the first, because it carries the level wherever the target is known to take it, refuses only what no
target could take, and keeps every request that worked before working.

* **Scale.** Inside the router `think` is absent (no wish), `false`, `true` (the target's default effort) or one of
  `minimal`, `low`, `medium`, `high`, `xhigh`, lowest first. `none` means `false`.
* **Entry.** Native `/api/chat` and `/api/generate`: `think` must be a boolean, `none` or a level; `null` is no wish.
  `/v1/chat/completions` and `/v1/completions`: `reasoning_effort` must be `none` or a level (not a boolean); the
  non-standard `think` takes the native values and wins over `reasoning_effort`. Anything else (`max`, `High`, `"false"`,
  a number, a list) is refused with 400 and the reason `think must be true, false or one of none, minimal, low, medium,
  high, xhigh, not '…'` (or `reasoning_effort must …`), before routing. Values are lower case, as Ollama and OpenAI take
  them. The Anthropic API's `thinking` stays on or off (`router.anthropic.think`); its `budget_tokens` is not a level.
* **Ollama node.** The level goes out as `think: <level>`. Without a catalog entry Ollama takes `low`, `medium`, `high`
  and `xhigh`; `models.<m>.think_levels` narrows that (for example a node whose Ollama predates `xhigh`).
* **OpenAI-compatible node and OpenAI cloud model.** The level goes out only where the catalog says the model takes it:
  `think_levels` sends it as `reasoning_effort`; `think_budget: {field, tokens: {<level>: <tokens>}}` sends the level's
  token budget under `field` (a request field, at most one level deep, such as `chat_template_kwargs.thinking_budget`)
  and no `reasoning_effort`. Without either key a level sends nothing, as before (`true`: the server's default).
  `think: false` is unchanged: `reasoning_effort: "none"` on a node, the model's `reasoning_off` on a cloud model with
  `reasoning: true` (ADR-0098). On a cloud model both keys need `reasoning: true` and a provider of kind `openai`.
* **Anthropic cloud model.** No level is sent (the adapter sends no thinking settings, as before); a level counts as
  `true`.
* **A level the target does not take** becomes the nearest level it takes, the lower one on a tie (`minimal` on Ollama
  becomes `low`; `xhigh` on a model listing `low, medium, high` becomes `high`), or `true` when it takes no level.
  The proxy decides this per tier (`_backend_body`), so a role whose tiers take different sets gives each tier its own.
* **Report.** The value the serving target got is in the response header `X-Skirnir-Think` (`false`, `true` or the
  level), the `routing` block (`think`) and the journal's `route` entry, as `X-Skirnir-Offload` reports RAM use
  (ADR-0161).
* **Configuration check.** Unknown or duplicate levels, an empty list, both keys on one model, a key on a cloud model
  without `reasoning: true` or with an Anthropic provider, a budget field that the adapter writes itself (`model`,
  `messages`, `max_tokens`, `reasoning_effort`, the ADR-0093 sampling fields …), a malformed field name and budgets outside
  1 to 1,048,576 tokens are refused. `PUT /admin/config` keeps both keys as given for the check to judge; the web UI
  keeps them when it rewrites a model entry.

Passing every level through was rejected because a server that does not know a value refuses the whole request; with an
unknown server (Strata) that turns a working request into a 400. Keeping `true` plus a per-role fixed level was rejected
because the test bench needs the level per request, and per-role levels would need one role per level. Refusing a known
level the serving model does not take was rejected because existing OpenAI clients send `reasoning_effort` today and
got an answer (`true`); a 400 would break them, and skipping the tier would let a reasoning level decide which model
answers. Falling back to `true` was rejected as the general rule because `true` is the target's default effort, which may
be far from what was asked (a client asking `minimal` could get a server's high default); the nearest level keeps the
direction of the request and is still reported.

### Consequences

* Good, because a level from an OpenAI client reaches Ollama as that level, and a native level reaches an
  OpenAI-compatible server or OpenAI cloud model as `reasoning_effort` or a budget once its catalog entry says so.
* Good, because the test bench can pin a run and read the level that went out in `X-Skirnir-Think`.
* Good, because a typo such as `reasoning_effort: "hihg"` is a 400 with the reason instead of silently thinking at the
  default effort.
* Bad, because this is breaking for a client that sends a value outside the scale: it got an answer before and gets a 400
  now. `think: "false"` as a string (it meant thinking on before, for `/v1`) is refused as well.
* Bad, because the operator has to know what a server takes before a level reaches it; until then an OpenAI-compatible
  server keeps thinking at its default effort for every level, as before. For Strata the entry can only be written once
  its accepted values are known.
* Bad, because a nearest level is a mapping the client did not ask for; the header and the journal show it, an answer
  body does not.
* Bad, because a client can now make a model think longer than its default: `xhigh` on an Ollama node, or a high level on
  a cloud model whose entry lists it, costs time and, in the cloud, money. The existing bounds apply unchanged: the
  request timeout, `max_concurrent` per client and the monthly cloud budgets (TM-08); a client could already ask for
  `think: true` and, natively, for Ollama's levels.
* Neutral: `think: null` on `/v1` is now no wish (the configured default applies) instead of `false`; with the default
  `router.openai.default_think: false` the result is the same.

### Confirmation

`test/selftest_reasoning_levels.py` (in `ci.yml`) checks without router or network: the entry for every value of the
scale and the refused ones (unknown level, upper case, string `"false"`, number, list, object, a boolean
`reasoning_effort`), native and `/v1`; the capability `thinking` derived from a level; which level an Ollama node, an
OpenAI-compatible node and an OpenAI and Anthropic cloud model get with and without catalog keys, including the nearest
level and the tie; the request fields the OpenAI adapter sends (`reasoning_effort`, a flat and a nested budget field,
`none` and `reasoning_off` for `false`); the configuration check's refusals and `PUT /admin/config`; `X-Skirnir-Think`.
Each of nine deliberate breaks of the code (tie rule, entry check, proxy mapping, adapter, configuration check, old `/v1`
collapse, header, `PUT` keys, budget) makes it fail. `test/run_tests.py` sends `reasoning_effort` `high`, `minimal` and
`max` and a native `think` level through the router to a fake Ollama node. In operation: a request with
`reasoning_effort: "high"` to a role on an Ollama node answers with `X-Skirnir-Think: high`, and the node's request log
shows `think: "high"`.
