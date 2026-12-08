"""Answers that fail their request although the node delivered them (ADR-0169).

An answer with status 200 can still be of no use: empty (a model that thinks without showing it spent the token limit on
thinking, and Ollama dropped the thinking text), only a thinking trace, or a tool call written as text the tool call
rescue could not extract. Since router 0.56.0 (ADR-0171) also a structured answer that does not match the format its
request asked for (`format: "json"` or a JSON Schema, schema_check.py). `verdict` judges the native (Ollama-form) answer
with fixed codes; `proxy` decides whether a later tier tries once more (role's `answer_retry`, not streamed, nothing
persisted) and reports the code as a fact.
"""

from dataclasses import dataclass

from . import schema_check

EMPTY = "empty"                   # no text, no tool call, no thinking
THINKING_ONLY = "thinking_only"   # no text, no tool call, but a thinking trace
TOOLCALL_LOST = "toolcall_lost"   # tools offered, a call written as text the rescue could not extract
FORMAT_INVALID = "format_invalid"   # format asked for JSON: the text is not JSON, or breaks a rule of the schema
CODES = (EMPTY, THINKING_ONLY, TOOLCALL_LOST, FORMAT_INVALID)

PATHS = ("/api/chat", "/api/generate")    # the native paths whose answers say something (not embeddings)
NO_ANSWER = ("load", "unload")            # Ollama's done_reason for a call that only loads or unloads a model
CUT = "length"                            # done_reason of an answer the token limit cut (cloud max_tokens/length too)
SKIPPED = "answer_retry"                  # reason of a tier left out of the retry, in the routing record's `skipped`

# Result of a retried request (journal event answer_retry, metric skirnir_answer_retry_total)
RETRIED = "retried"              # the later tier answered
BAD_AGAIN = "bad_again"          # it answered, and its answer failed too (no second retry)
NO_TIER = "no_tier"              # no later tier could serve (no candidate, admission deadline): the first answer goes back
RETRY_FAILED = "retry_failed"    # the retry ended in an error status: the first answer goes back
RESULTS = (RETRIED, BAD_AGAIN, NO_TIER, RETRY_FAILED)


@dataclass(frozen=True, slots=True)
class Retry:
    """The relay's result for a failed first answer that a later tier may replace: its code, and the response that goes
    back to the client when no later tier can serve."""
    code: str
    response: object


def asks_for_answer(path, body):
    """Whether the request asks the model to say something: a chat with messages or a generate with a prompt (without
    them it is Ollama's load or unload call), and not `num_predict: 0`."""
    limit = (body.get("options") or {}).get("num_predict")
    if isinstance(limit, (int, float)) and not isinstance(limit, bool) and limit == 0:
        return False
    if path == "/api/chat":
        return isinstance(body.get("messages"), list) and bool(body["messages"])
    return isinstance(body.get("prompt"), str) and bool(body["prompt"])


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def verdict(path, body, answer, lost=False, format_sent=True):
    """Code of a failed answer (EMPTY, THINKING_ONLY, TOOLCALL_LOST, FORMAT_INVALID), or None for a good answer and for
    one that is not judged. `body` is the request as the node got it, `answer` the node's answer in native form, `lost` whether the tool
    call rescue judged its text a call it could not extract (proxy._Relay._rescue_unary), `format_sent` whether the
    target got the request's `format` (cloud.carries_format: an Anthropic provider does not).

    The format is not judged when the target did not get it, nor for an answer the token limit cut (done_reason
    `length`): the cut is the limit's doing, a later tier gets the same limit, and the client sees the cut in the answer
    (ADR-0171)."""
    if path not in PATHS or not isinstance(answer, dict) or not asks_for_answer(path, body):
        return None
    if answer.get("done_reason") in NO_ANSWER:
        return None
    if path == "/api/chat":
        part = answer.get("message")
        if not isinstance(part, dict):
            return None   # not an Ollama chat answer: nothing to judge
        if part.get("tool_calls"):
            return None
        text = part.get("content")
    else:
        part, text = answer, answer.get("response")
    if lost:
        return TOOLCALL_LOST
    if not _text(text):
        return THINKING_ONLY if _text(part.get("thinking")) else EMPTY
    fmt = body.get("format")
    if not format_sent or answer.get("done_reason") == CUT or not schema_check.asks_for_json(fmt):
        return None
    return FORMAT_INVALID if schema_check.verdict(fmt, text) == schema_check.MISMATCH else None
