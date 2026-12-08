---
status: proposed
date: 2026-12-08
decision-makers: maintainer (proposed by Claude)
---

# An OpenAI-compatible node names the field that turns thinking off

> Extends [ADR-0166](0166-reasoning-levels-are-carried-through-the-router.md) (reasoning levels per target) for the
> value `false` on an OpenAI-compatible node ([ADR-0032](0032-openai-compatible-server-as-node-backend.md)). The cloud
> counterpart is [ADR-0098](0098-a-cloud-model-names-the-value-that-turns-its-reasoning-off.md) (`reasoning_off`).

## Context and Problem Statement

Since router 0.10.0 a request with `think: false` reaches an OpenAI-compatible node as `reasoning_effort: "none"`. That
was measured with Strata in October 2026. Without it, a thinking model spent its whole token budget on thinking and
answered nothing.

Not every server or chat template switches thinking with `reasoning_effort`. Several open-weight chat templates switch
it with a template variable, which an OpenAI-compatible server takes as `chat_template_kwargs: {"enable_thinking":
false}` (llama-server, vLLM). The test bench reports that this field turned thinking off on a model served by Strata,
and that it checked the same switch on llama-server by the drop in latency. How a given server treats
`reasoning_effort: "none"` when its template does not know it is not documented: it may ignore it and keep thinking.

Off is the level the bench cares about most, because there the time to the first token decides. It had no way to send
the switch a model actually reads: ADR-0166 lets the catalog name a field for a level's budget (`think_budget`), but
not for off.

## Decision Drivers

* `think: false` reaches the server in the form its model reads, so off is really off.
* Nothing changes for a configuration that does not ask for it: the default stays `reasoning_effort: "none"`.
* The operator names the field once in the catalog; a client still only says `think: false` or
  `reasoning_effort: "none"`.
* The same bounds as for a budget field: the field cannot replace a field the adapter writes, and the value is a plain
  JSON value, checked at load and on `PUT /admin/config`.

## Considered Options

* **A catalog key `think_off: {field, value}` for a model on an OpenAI-compatible node; with it `think: false` sends that
  field and value instead of `reasoning_effort: "none"`.**
* Always send `chat_template_kwargs.enable_thinking: false` next to `reasoning_effort: "none"`.
* Send both `reasoning_effort: "none"` and the catalog's field.
* A fixed switch `think_off: chat_template` instead of a free field and value.

## Decision Outcome

Chosen option: the first, because it sends exactly the switch the operator has seen working and nothing else, and it
leaves every existing configuration as it is.

* **Key.** `models.<m>.think_off: {field, value}`. `field` is a request field name, at most one level deep
  (`chat_template_kwargs.enable_thinking`), checked like `think_budget.field`. It may not be a field the adapter writes
  itself (`model`, `messages`, `reasoning_effort`, the sampling fields …). `value` is `true`, `false`, a whole number or
  a printable text of at most 64 characters, so `thinking_mode: off` works as well as `enable_thinking: false`.
* **Effect.** On an OpenAI-compatible node `think: false` sends `{field: value}` (nested for `a.b`) and no
  `reasoning_effort`. `true`, a level or no `think` send nothing from this key. A level still follows `think_levels` or
  `think_budget`. A budget and the off switch may share a parent field (`chat_template_kwargs`), because a request is
  either off or a level, never both.
* **Elsewhere.** On an Ollama node the key does nothing: Ollama takes `think: false` natively. On a cloud model the key
  is refused, because the cloud model's off value is `reasoning_off` (ADR-0098).
* **Report.** `X-Skirnir-Think: false` as before; the header says what was asked of the target, not how it was spelled.
* `PUT /admin/config` keeps the key as given for the check to judge; the web UI keeps it when it rewrites a model entry.

Always sending `chat_template_kwargs` was rejected for three reasons. A server that does not know the field may refuse
the whole request. A template may name its variable differently. Ollama's OpenAI endpoint ignores the field (reported by
the test bench). So the router would send a switch it cannot know to work. Sending both was rejected for the same
reason: the router cannot know that a server tolerates `reasoning_effort: "none"`, and the field alone is what was
measured. A fixed `chat_template` switch was rejected because templates name the variable differently
(`enable_thinking`, `thinking`, a mode text); a field and a value cover them, with the same check as `think_budget`.

### Consequences

* Good, because a model whose template switches thinking with a variable now really stops thinking for `think: false`.
* Good, because the default is unchanged, so earlier measurements and configurations stay valid.
* Bad, because the operator has to know the template's variable; a wrong field is sent as given, and the server may ignore
  it and keep thinking. The response then has a long time to the first token and a high `eval_count`, but
  `X-Skirnir-Think: false`; the reasoning text itself is dropped for `false` as before, so it does not show.
* Bad, because with the key the router no longer sends `reasoning_effort: "none"` to that model; a server that needed
  both would need a second mechanism.
* Neutral: the key adds no new destination and no client-controlled field. A client still only chooses off or on, and
  the field and value come from the operator's configuration.

### Confirmation

`test/selftest_reasoning_levels.py` (in `ci.yml`) checks without router or network:
* the node request for `false`: nested and flat fields, a boolean and a text value, no `reasoning_effort`;
* that a level, `true` and no `think` send nothing from the key, and that a level still sends its budget under the same
  parent field;
* that the same model on an Ollama node keeps a native `think: false`;
* the refusals: the key on a cloud model, a missing or extra key, `reasoning_effort` or another adapter field, two levels
  deep, `null`, an object, a fraction, an empty or overlong text, a control character;
* that `PUT /admin/config` keeps the key.

Deliberate breaks of the code each make it fail: key ignored, allowed on a cloud model, field or value unchecked,
control characters allowed, `PUT` drops the key, nested field flattened. In operation: with
`think_off: {field: chat_template_kwargs.enable_thinking, value: false}` on a model on an OpenAI-compatible node, a request
with `reasoning_effort: "none"` answers with a lower `eval_count` (output tokens, thinking included) and a shorter time to
the first token than before. A missing reasoning text proves nothing, because the adapter drops it for `false` anyway.
