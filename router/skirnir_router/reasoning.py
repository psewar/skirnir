"""Reasoning levels (ADR-0166): one scale for how much a model thinks, checked where a request enters and spelled for
the target that serves it.

Inside the router a request's `think` (the native Ollama field every client format is translated into) is
- absent: no wish, the target's default;
- false: no thinking;
- true: thinking at the target's default effort;
- one of LEVELS, lowest first.

Entry (`parse`, `parse_effort`): native `think`, and on the OpenAI API `reasoning_effort` and its non-standard `think`,
must be one of these; `"none"` means false. Anything else is refused with 400, never guessed. The Anthropic API's
thinking switch stays on/off (anthropic_api.think_for).

Target (`effective`, `accepted`): a level the target does not take becomes the nearest level it takes, the lower one on
a tie, or true when it takes no level at all (its default effort). What a target takes comes from the model's catalog
entry: `think_levels` (levels it takes), or for the OpenAI API `think_budget` (a level becomes a token budget in a named
request field instead of `reasoning_effort`). Without them an Ollama node takes OLLAMA_LEVELS and an OpenAI-compatible
server or cloud model no level, so nothing it might refuse is sent (`openai_fields`).

Off on an OpenAI-compatible node is `reasoning_effort: "none"`, or with the catalog's `think_off: {field, value}` that
request field instead (ADR-0168; e.g. `chat_template_kwargs.enable_thinking: false` for a chat template that switches
thinking with it). A cloud model names its off value in `reasoning_off` (ADR-0098).
"""

import re

from .common import REASONING_OFF
from .outcome import failed, invalid

LEVELS = ("minimal", "low", "medium", "high", "xhigh")   # lowest first: the order `effective` measures distance in
OFF = "none"                                             # reasoning_effort's and think's word for false
SCALE = ", ".join((OFF, *LEVELS))                        # the words a 400 reason lists
OLLAMA_LEVELS = ("low", "medium", "high", "xhigh")       # what Ollama takes as `think` (0.40.21; xhigh newer than the rest)
BUDGET_MAX_TOKENS = 1_048_576
OFF_VALUE_MAX = 64   # characters of a text think_off.value
# A catalog-named request field (think_budget, think_off), optionally one level deep (chat_template_kwargs.thinking_budget).
REQUEST_FIELD = re.compile(r"[a-z][a-z0-9_]{0,63}(\.[a-z][a-z0-9_]{0,63})?")
# Top-level fields the OpenAI adapter writes itself (cloud._oa_body, openai_exchange): a catalog field must not replace one.
ADAPTER_FIELDS = frozenset({"model", "messages", "stream", "stream_options", "tools", "tool_choice", "response_format",
                            "temperature", "top_p", "seed", "stop", "max_tokens", "max_completion_tokens", "reasoning_effort",
                            "top_k", "min_p", "presence_penalty", "frequency_penalty", "repetition_penalty", "n", "user"})
SHOWN = 40   # characters of a refused value echoed in the 400 reason


def _shown(value):
    text = repr(value)
    return text if len(text) <= SHOWN else text[:SHOWN] + "..."


def _word(value):
    """A word of the scale: false for "none", the level for a level, None for anything else."""
    if isinstance(value, str):
        if value in LEVELS:
            return value
        if value == OFF:
            return False
    return None


def parse(value):
    """A request's `think` as false, true or a level; None when it says nothing (null). A Problem 400 otherwise."""
    if value is None or isinstance(value, bool):
        return value
    word = _word(value)
    if word is None:
        return invalid(f"think must be true, false or one of {SCALE}, not {_shown(value)}")
    return word


def parse_effort(value):
    """The OpenAI API's `reasoning_effort` as false or a level; None when absent. A Problem 400 otherwise (also for a
    boolean, which the OpenAI API does not take there)."""
    if value is None:
        return None
    word = None if isinstance(value, bool) else _word(value)
    if word is None:
        return invalid(f"reasoning_effort must be one of {SCALE}, not {_shown(value)}")
    return word


def effective(value, levels):
    """The `think` a target gets for `value`, given the levels it takes (`levels`, lowest first)."""
    if value not in LEVELS or value in levels:
        return value
    if not levels:
        return True
    at = LEVELS.index(value)
    return min(levels, key=lambda level: (abs(LEVELS.index(level) - at), LEVELS.index(level)))


def accepted(entry, api):
    """Levels a target takes, lowest first. api: "ollama" (an Ollama node), "openai" (an OpenAI-compatible node or cloud
    provider) or "anthropic" (no levels: its adapter sends no thinking settings)."""
    entry = entry or {}
    if api == "anthropic":
        return ()
    if api == "ollama":
        return _ordered(entry.get("think_levels")) or OLLAMA_LEVELS
    if entry.get("cloud") and not entry.get("reasoning"):
        return ()
    budget = entry.get("think_budget")
    if isinstance(budget, dict):
        return _ordered(budget.get("tokens"))
    return _ordered(entry.get("think_levels"))


def _ordered(levels):
    return tuple(level for level in LEVELS if level in (levels or ()))


def target_api(node, model):
    """Which API the request reaches on `node`: "ollama", "openai" or "anthropic"."""
    if node.is_cloud:
        return "anthropic" if node.spec.get("kind") == "anthropic" else "openai"
    return "openai" if node.serves_openai(model) else "ollama"


def openai_fields(think, entry, local_server):
    """Request fields that carry `think` to an OpenAI-API target (cloud provider or, with local_server, an
    OpenAI-compatible node): false -> on a node think_off's field and value (ADR-0168), else reasoning_effort "none"
    (router 0.10.0); on a cloud model its reasoning_off (ADR-0098). A level the target takes -> reasoning_effort, or its
    token budget under think_budget.field; true, absent, or a level the target takes none of -> nothing (the server's
    default)."""
    entry = entry or {}
    if think is False:
        if local_server:
            off = entry.get("think_off")
            if isinstance(off, dict):
                return _request_field(off["field"], off["value"])
            return {"reasoning_effort": OFF}
        if entry.get("reasoning"):
            return {"reasoning_effort": entry.get("reasoning_off") or REASONING_OFF[0]}
        return {}
    level = effective(think, accepted(entry, "openai"))
    if level not in LEVELS:
        return {}
    budget = entry.get("think_budget")
    if isinstance(budget, dict):
        return _request_field(budget["field"], budget["tokens"][level])
    return {"reasoning_effort": level}


def _request_field(path, value):
    """The request fields for a catalog-named field: {head: value}, or {head: {leaf: value}} for "head.leaf"."""
    head, _, leaf = path.partition(".")
    return {head: {leaf: value}} if leaf else {head: value}


def check_entry(name, spec, provider_kind):
    """Configuration check of a catalog entry's think_levels, think_budget and think_off: a Problem 400 or None.
    provider_kind is the cloud provider's kind for a cloud model, else None."""
    where = f"models.{name}"
    if spec.get("think_off") is not None and failed(problem := _check_off(f"{where}.think_off", spec)):
        return problem
    levels, budget = spec.get("think_levels"), spec.get("think_budget")
    if levels is None and budget is None:
        return None
    if levels is not None and budget is not None:
        return invalid(f"{where}: think_levels and think_budget exclude each other - with think_budget its tokens name the "
                       "levels the model takes (ADR-0166)")
    if spec.get("cloud") and (provider_kind != "openai" or spec.get("reasoning") is not True):
        key = "think_levels" if levels is not None else "think_budget"
        return invalid(f"{where}.{key} on a cloud model needs a provider of kind openai and reasoning: true - otherwise "
                       "the adapter sends no reasoning settings and the key would do nothing (ADR-0166)")
    if levels is not None:
        return _check_levels(f"{where}.think_levels", levels)
    return _check_budget(f"{where}.think_budget", budget)


def _check_levels(where, levels):
    if not isinstance(levels, list) or not levels:
        return invalid(f"{where} must be a non-empty list of levels ({', '.join(LEVELS)})")
    unknown = [level for level in levels if not isinstance(level, str) or level not in LEVELS]
    if unknown:
        return invalid(f"{where}: unknown level {_shown(unknown[0])}; known: {', '.join(LEVELS)}")
    if len(set(levels)) != len(levels):
        return invalid(f"{where} names a level twice")
    return None


def _check_budget(where, budget):
    if not isinstance(budget, dict) or set(budget) != {"field", "tokens"}:
        return invalid(f"{where} must be a mapping with field (the request field) and tokens (level -> tokens)")
    tokens = budget["tokens"]
    if failed(problem := _check_field(f"{where}.field", budget["field"])):
        return problem
    if not isinstance(tokens, dict) or not tokens:
        return invalid(f"{where}.tokens must map levels ({', '.join(LEVELS)}) to token budgets")
    for level, count in tokens.items():
        if level not in LEVELS:
            return invalid(f"{where}.tokens: unknown level {_shown(level)}; known: {', '.join(LEVELS)}")
        if not isinstance(count, int) or isinstance(count, bool) or not 1 <= count <= BUDGET_MAX_TOKENS:
            return invalid(f"{where}.tokens.{level} must be a whole number of tokens from 1 to {BUDGET_MAX_TOKENS}")
    return None


def _check_off(where, spec):
    """think_off (ADR-0168): only for a model on an OpenAI-compatible node, a request field and a plain value."""
    off = spec["think_off"]
    if spec.get("cloud"):
        return invalid(f"{where} is for a model on an OpenAI-compatible node; a cloud model names its off value in "
                       "reasoning_off (ADR-0098)")
    if not isinstance(off, dict) or set(off) != {"field", "value"}:
        return invalid(f"{where} must be a mapping with field (the request field) and value (what turns thinking off)")
    if failed(problem := _check_field(f"{where}.field", off["field"])):
        return problem
    value = off["value"]
    if isinstance(value, str):
        plain = 0 < len(value) <= OFF_VALUE_MAX and value.isprintable()
    else:
        plain = isinstance(value, int)   # bool is an int: true, false or a whole number
    if not plain:
        return invalid(f"{where}.value must be true, false, a whole number or a printable text of at most "
                       f"{OFF_VALUE_MAX} characters, not {_shown(value)}")
    return None


def _check_field(where, field):
    """A catalog-named request field: a name, at most one level deep, that the adapter does not write itself."""
    if not isinstance(field, str) or not REQUEST_FIELD.fullmatch(field):
        return invalid(f"{where} must be a request field name (a-z, 0-9, _), at most one level deep (a.b), "
                       f"not {_shown(field)}")
    if field.split(".", 1)[0] in ADAPTER_FIELDS:
        return invalid(f"{where} {field!r} is a field the router writes itself")
    return None
