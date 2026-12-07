---
status: proposed
date: 2026-12-07
decision-makers: maintainer (proposed by Claude)
---

# The router reports each loaded model's share in system RAM

> Extends the spill fact of router 0.9.2 (`ram_spill`, problem `ram_spill`) and applies the plausibility rules of
> [ADR-0137](0137-the-router-uses-only-plausible-gpu-numbers-from-an-agent.md) to `/api/ps`. Threat: TM-07. Companion of
> [ADR-0161](0161-the-agent-reports-an-allowlist-of-its-ollama-childs-runtime-settings.md), which reports why a model
> may need more memory than expected.

## Context and Problem Statement

Ollama's `/api/ps` gives, per loaded model, `size` (everything it occupies) and `size_vram` (the part on the GPU). The
difference sits in system RAM and runs on the CPU. The router turned it into one node-level fact: `ram_spill_gib` for
models with at least 0.05 GiB there, and the problem `ram_spill` above `ram_spill_problem_gib`. Nothing told a client
which answer came from a model in that state. On the test bench a 27B model sat with 5 GiB in system RAM and generated
41 instead of about 150 tokens per second; the run looked normal, and only a manual look at `/api/ps` showed why. A
measurement taken in that state is invalid, and an ordinary client only sees slow answers.

The same numbers reach the router from an approved agent (its OLLAMA report, or the router's poll through the agent's
tunnel) and were used as sent: a value of the wrong type stopped `apply_ollama_state` half-way, and an invented
`size_vram` made Ollama's own models look larger, which gives the node room in the VRAM budget.

## Decision Drivers

* The client and the operator see, per answer and per model, that a model ran partly from system RAM.
* State as a fact, not as something a reader has to work out from rates (AGENTS.md: explicit control flow).
* Numbers from an agent are used only within the ranges the schema states (ADR-0137); one bad value does not stop the
  rest of the report.
* No change for clients that do not look: no new field in answer bodies.

## Considered Options

* **Per-model `loaded_memory` in the node view, a response header `X-Skirnir-Offload` from the router's latest
  `/api/ps` view when the node answers, and the ADR-0137 rules for `size`, `size_vram` and `context_length`.**
* A field in the answer body (`routing` block). Rejected as the only channel: only clients that send a `routing` block
  see it, and a streamed answer carries it at the end, after the client has measured.
* Ask Ollama for `/api/ps` before every answer. Rejected: one more round trip through the tunnel per request; the agent
  already reports a change of `/api/ps` within about a second (it polls it every second).
* Header on every local answer, `0` when the model fits. Rejected: noise on every answer; absent stays unambiguous
  because the node view says whether the router knew the sizes.

## Decision Outcome

Chosen option: the first, because it puts the fact where each reader looks (the answer for the client, `/admin/state` for
the operator) without a new round trip, and closes the unchecked path for agent numbers.

* **Plausibility.** `poll.plausible_ps` keeps `size` and `size_vram` only as finite numbers from 0 to 4 TiB (the
  heartbeat's VRAM range) and `size_vram` only up to 256 MiB above `size` (the heartbeat's slack); `context_length` only
  as a whole number from 1 to 16 Mi tokens (0 counts as not reported, as before); `digest` only as a string (it
  becomes a dictionary key; a list stopped the report). A value outside is unknown (`None`):
  for the VRAM budget a dropped `size_vram` counts as 0, as for an entry without sizes. The node lists the dropped fields
  as `ps.<field>` in `implausible_fields`; a warning names the models at most every ten minutes per node.
* **Node view.** `/admin/state` → `nodes.<name>.loaded_memory`: `{model: {size_gib, vram_gib, ram_gib}}` for every
  loaded model, `ram_gib` = `size - size_vram` (not below 0), each `null` when unknown. On a node without a GPU
  (ADR-0102) `ram_gib` is the whole model, which is how such a node runs, not a slowdown; `ram_spill_gib` and the
  problem stay as they were.
* **Header.** `X-Skirnir-Offload: <GiB>` (two decimals) next to `X-Skirnir-Model` and `X-Skirnir-Tier`, when the
  answering local model (or a loaded alias with its digest) has at least 0.05 GiB in system RAM on a node with a GPU per
  the router's latest `/api/ps` view at the moment the node answers. Then the model is loaded, so the report from a cold
  load arrives in time when Ollama takes longer than about a second to the first token. A stream opened before the node
  answered (keep-alive pings to Anthropic clients during a long prefill) has sent its headers already; the router's
  `done` log line still names the GiB. Cloud tiers and OpenAI-compatible servers (no sizes) never carry it.

### Consequences

* Good, because a test bench, a client or an operator sees per answer and per model that a model ran partly on the CPU.
* Good, because `/api/ps` numbers from an agent pass the same checks as its GPU numbers; a wrong type no longer stops the
  report half-way.
* Bad, because the header reflects the router's view, not Ollama at the instant of the answer: the first answer of a cold
  load can lack it when the agent's report has not arrived yet, and a stream opened for keep-alive never carries it. The
  node view and the next answer show it.
* Bad, because a plausible lie (a believable `size_vram`) still passes, as for the heartbeat (TM-07).
* Neutral: the existing `ram_spill_gib`, problem `ram_spill` and the spill gate of ADR-0159 read the same, now checked,
  numbers.

### Confirmation

`test/selftest_ollama_offload.py` (in CI): out-of-range, wrong-type, NaN and infinite sizes and context lengths and a
digest that is not a string are unknown, `size_vram` above `size` beyond the slack is dropped, the rest of the report applies, the dropped fields are
named and logged once per interval and cleared by a good report; `loaded_memory` per model with unknown parts; requests
through the router's real API app to a stand-in Ollama carry the header on `/api/chat`, `/v1/chat/completions` and
`/v1/messages`, unary and streamed, also after a cold load whose report arrives during the load; none when the model fits,
for a rounding difference, for another model in RAM, for implausible sizes and on a node without a GPU. Without the change
the new tests fail. `test/selftest_protocol.py` checks that the router reads only documented `/api/ps` fields.
