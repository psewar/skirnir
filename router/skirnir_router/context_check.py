"""Pre-check of context: does a request fit into num_ctx at all?

Ollama silently truncates overly long prompts. In chat, its Go layer removes whole messages from the front before the prompt
reaches llama-server - this only appears in the log with OLLAMA_DEBUG (Evidence 2026-09-24 02:29:19: 350k characters arrived as
`task.n_tokens = 2477`, without a single log line). The client receives a normal response, just missing part of the history. The node agent
does not see this; the router sees both: what was sent and what arrived according to Ollama (prompt_eval_count = full prompt length, even with cached prefix).

Two tiers, so a rough estimate does not trigger a false alarm:
  before  - Estimate "every digit 1 token, rest Bytes/3.5" (Qwen splits numbers into single digits). Measured against 80
            real agent texts (tool outputs, user messages) vs qwen3.6: real/estimate median 0.99,
            p90 1.10, max 1.26. If it exceeds
            num_ctx, the request is a candidate.
  after   - If less than CONFIRMED x estimate arrived according to Ollama, truncation is confirmed: journal event
            `context_truncated`, metric, warning, HA event. If roughly the estimate arrived, only the estimate
            overshot - no alarm, just an info line (calibration aid).
Cloud tiers are excluded: providers reject overly long prompts with an error instead of silently truncating.

Context fit (router 0.50.0, ADR-0160, off by default): the same estimate made BEFORE the scheduler picks a tier. A tier
whose context cannot hold the prompt plus a reserve for the answer is skipped (`TOO_LARGE`), and a request that no tier it
may use can hold is refused instead of truncated. `fit_need` measures the request once, `short` judges one tier.
"""
import json

from . import state
from .common import log

BYTES_PER_TOKEN = 3.5
MESSAGE_OVERHEAD = 4   # Roles and separators of the chat template per message
CONFIRMED = 0.8          # arrived < 0.8 x estimated -> likely truncated
CERTAIN = 0.45             # arrived < 0.45 x estimated -> definitely truncated (worst overestimation measured: 0.46)
# Bounds, measured 2026-09-24 on 80 real texts (real/estimate): p10 0.85, min 0.46 - 4 of 80 were below 0.8,
# all with lots of whitespace (indented outputs; whitespace sequences are nearly free for the tokenizer). Finer rules
# (counting whitespace separately) only won in the sample, not in 5-fold cross-validation. Consequence: a
# truncation of less than ~25% is indistinguishable from an estimation error and remains invisible.
_DIGITS = "0123456789"


def estimate_text(text):
    """Tokens eines Texts: ASCII-Ziffern je 1, alles andere ceil(UTF-8-Bytes / 3,5)."""
    if not text:
        return 0
    if not isinstance(text, str):
        text = json.dumps(text, ensure_ascii=False, separators=(",", ":"))
    digits = sum(map(text.count, _DIGITS))
    rest = len(text.encode("utf-8", "replace")) - digits
    return digits + int(-(-rest // BYTES_PER_TOKEN))


def _upper_bound(body):
    """Cheap upper bound: no byte becomes more than one token (digits exactly 1, CJK 3 bytes per token)."""
    n = sum(len(body.get(k) or "") for k in ("system", "prompt", "suffix") if isinstance(body.get(k), str))
    for m in body.get("messages") or []:
        c = m.get("content")
        n += MESSAGE_OVERHEAD + (len(c.encode("utf-8", "replace")) if isinstance(c, str) else len(json.dumps(c or "")))
        if m.get("tool_calls"):
            n += len(json.dumps(m["tool_calls"]))
    if body.get("tools"):
        n += len(json.dumps(body["tools"]))
    return n


def estimate_body(body):
    """Estimated prompt tokens of an Ollama body (/api/chat or /api/generate). Images do not count -
    their cost depends on the model and is not in the bytes."""
    n = sum(estimate_text(body.get(k)) for k in ("system", "prompt", "suffix"))
    for m in body.get("messages") or []:
        n += MESSAGE_OVERHEAD + estimate_text(m.get("content"))
        if m.get("tool_calls"):
            n += estimate_text(m["tool_calls"])
    if body.get("tools"):
        n += estimate_text(body["tools"])
    return n


def before_request(body, ctx, is_cloud=False):
    """Estimate if the request might exceed num_ctx, else None (also for cloud/no ctx)."""
    if is_cloud or not ctx:
        return None
    if _upper_bound(body) < ctx:
        return None   # fits safely - the vast majority of requests end here without estimation
    est = estimate_body(body)
    return est if est > ctx else None


def after_request(estimated, received, ctx, info):
    """Comparison after the response. Returns True if truncation was confirmed and reported."""
    if not estimated or not received:
        return False
    if received >= CONFIRMED * estimated:
        log.info("context check: estimated %d > num_ctx %d, received %d - estimate too high, no truncation (%s)",
                 estimated, ctx, received, info.get("model"))
        return False
    ratio = received / estimated
    e = {"event": "context_truncated", "role": info.get("role"), "model": info.get("model"), "node": info.get("node"),
         "client": info.get("client"), "path": info.get("path"), "num_ctx": ctx, "estimated": estimated,
         "received": received, "ratio": round(ratio, 2), "certain": ratio < CERTAIN, "request_id": info.get("request_id")}
    log.warning("context %s truncated: %s sent ~%d tokens to %s (%s, num_ctx %d), received %d (%.0f %%) - Ollama truncates silently (req=%s)",
                "certainly" if e["certain"] else "probably", e["client"] or "-", estimated, e["model"], e["node"], ctx,
                received, ratio * 100, e["request_id"])
    state.remember(e)
    state.TRUNCATIONS["count"] += 1
    state.TRUNCATIONS["last"] = {k: v for k, v in e.items() if k not in ("event", "t")}
    state.MQTT_EVENTS.append({"event_type": "context_truncated", **state.TRUNCATIONS["last"]})
    del state.MQTT_EVENTS[:-20]
    return True


def conservative_bound(body):
    """Reusable text/tool byte bound; excludes model-specific image token costs."""
    return _upper_bound(body)


# --- Context fit before the selection (ADR-0160) ---------------------------------------------------------------------
TOO_LARGE = "context_too_large"            # fixed reason: skipped tier, 503 blocker, 400 refusal (wire format)
FIT_PATHS = ("/api/chat", "/api/generate")   # the paths whose prompt the estimate reads; embeddings carry `input`


def tier_context(tier, client_ctx):
    """The context a request gets on `tier`: its num_ctx, lowered by the client's own num_ctx on a local tier (as the
    scheduler's ctx). A cloud tier never receives num_ctx, so there the tier's figure (the provider's context) holds."""
    if client_ctx and not tier.get("cloud"):
        return min(client_ctx, tier["num_ctx"])
    return tier["num_ctx"]


def output_reserve(body, fit):
    """Tokens kept free for the answer: a positive num_predict of the request, at most fit[max_output_reserve_tokens];
    otherwise fit[output_reserve_tokens] (no num_predict, or -1/-2 = until the context is full)."""
    opts = body.get("options")
    n = opts.get("num_predict") if isinstance(opts, dict) else None
    if isinstance(n, int) and not isinstance(n, bool) and n > 0:
        return min(n, fit["max_output_reserve_tokens"])
    return fit["output_reserve_tokens"]


def fit_need(body, path, role, tiers, client_ctx, managed=False):
    """What the request needs from a tier's context, {prompt_tokens, reserve_tokens, client_ctx}, or None when no tier
    can be too small for it: the role has context fit off (default), the path carries no prompt the estimate reads, a
    managed session fits its own history to the chosen tier (context manager), or the cheap upper bound plus the reserve
    fits even the smallest tier. Images do not count (their cost depends on the model, as in estimate_body)."""
    if not role.get("context_fit") or managed or path not in FIT_PATHS or not tiers:
        return None
    reserve = output_reserve(body, state.CFG.context_fit)
    if _upper_bound(body) + reserve <= min(tier_context(t, client_ctx) for t in tiers):
        return None   # fits every tier - most requests end here without the estimate
    return {"prompt_tokens": estimate_body(body), "reserve_tokens": reserve, "client_ctx": client_ctx}


def short(tier, need):
    """{num_ctx, prompt_tokens, reserve_tokens} when `tier` cannot hold `need` (fit_need), else None - also for no need."""
    if need is None:
        return None
    ctx = tier_context(tier, need["client_ctx"])
    if need["prompt_tokens"] + need["reserve_tokens"] <= ctx:
        return None
    return {"num_ctx": ctx, "prompt_tokens": need["prompt_tokens"], "reserve_tokens": need["reserve_tokens"]}
