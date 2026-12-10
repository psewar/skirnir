"""Stage 4 (design/roadmap.md): Observability - /metrics in Prometheus text format and usage tracking.

No prometheus_client (no new dependency on the CT): counters and histograms live in state.METRICS, gauges
are read from runtime state on access. All names carry the `skirnir_` prefix.

Usage: per day and client (plus per role and model) requests, prompt/response tokens, errors - persisted in
usage.json next to perf.json (90 days), visible under /admin/usage and as HA sensors (requests_today, tokens_today).

Counters and histograms have been persistent since 0.1.9 (metrics.json next to config, all METRICS_SAVE_S and on
stop): a deploy no longer resets them to zero, the UI shows "total" since `since`. For trends over days, a
Prometheus scraping /metrics remains the right place - the router is not a time-series database.
"""

import os
import time

from . import admission, perf, problems, scheduler, state
from . import nodes as nodes_mod
from . import request as request_mod
from .common import VERSION, load_json_file, save_json_file, state_dir

DURATION_BUCKETS = (0.25, 0.5, 1, 2, 5, 10, 30, 60, 120, 300)
TTFT_BUCKETS = (0.1, 0.25, 0.5, 1, 2, 5, 15)
QUEUE_BUCKETS = (0.1, 0.5, 1, 2, 5, 10, 30, 60, 120)
RERANK_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1, 2, 5)
SPEECH_BUCKETS = (0.05, 0.1, 0.2, 0.35, 0.5, 1, 2, 5, 10, 30)
USAGE_DAYS = 90
METRICS_SAVE_S = 60


def _labels(d):
    """Label set in Prometheus text format: backslash, double quote and line feed escaped (router 0.35.0 adds the line
    feed: a model name a node reports must not start a new sample line)."""
    return "{" + ",".join(f'{k}="{str(v).replace(chr(92), chr(92) * 2).replace(chr(34), chr(92) + chr(34)).replace(chr(10), chr(92) + "n")}"'
                          for k, v in d.items()) + "}"


def _dirty():
    if not state.METRICS_DIRTY[0]:
        state.METRICS_DIRTY[0] = time.time()


def _counter(name, labels, inc=1.0):
    c = state.METRICS["counters"].setdefault(name, {})
    key = tuple(sorted(labels.items()))
    c[key] = c.get(key, 0.0) + inc
    _dirty()


def _hist(name, labels, buckets, value):
    h = state.METRICS["hist"].setdefault(name, {"buckets": buckets, "series": {}})
    key = tuple(sorted(labels.items()))
    s = h["series"].setdefault(key, {"counts": [0] * len(buckets), "sum": 0.0, "n": 0})
    for i, b in enumerate(buckets):
        if value <= b:
            s["counts"][i] += 1
    s["sum"] += value
    s["n"] += 1
    _dirty()


def count_event(entry):
    """Called from state.remember: counts events (busy, free, wol, breaker, queued, admission_timeout, no_node, ...)."""
    ev = entry.get("event")
    if not ev or ev == "route":
        return
    labels = {"event": ev}
    if entry.get("node"):
        labels["node"] = entry["node"]
    if entry.get("state"):
        labels["state"] = entry["state"]
    _counter("skirnir_events_total", labels)


def count_context_fit(role, outcome):
    """Context fit (ADR-0160), once per request: skipped (served, at least one tier skipped as too small), refused (400, no
    tier it may use holds it), unavailable (503 while tiers were too small and the others could not serve)."""
    _counter("skirnir_context_fit_total", {"role": role, "outcome": outcome})


def count_answer_retry(role, reason, result):
    """Answer retry (ADR-0169), once per retried request: reason is the failed answer's code (answer_check.CODES), result
    retried, bad_again, no_tier or retry_failed (answer_check.RESULTS)."""
    _counter("skirnir_answer_retry_total", {"role": role, "reason": reason, "result": result})


def observe_rerank(outcome, duration_s):
    """At the end of every request to POST /rerank (rerank.py). outcome: ok, a reason from rerank.REASONS or the class of
    the rejection (disabled, forbidden, invalid, too_large)."""
    _counter("skirnir_rerank_requests_total", {"outcome": outcome})
    _hist("skirnir_rerank_duration_seconds", {"outcome": outcome}, RERANK_BUCKETS, duration_s)


def observe_speech(service, outcome, duration_s, failovers, stage=None, first_audio_s=None):
    """At the end of every STT utterance and TTS synthesis of a speech service (speech.py, ADR-0185). outcome ok or failed;
    stage transcribe (STT round trip) or synthesis (whole TTS exchange); first_audio_s the TTS time to first audio."""
    _counter("skirnir_speech_requests_total", {"service": service, "outcome": outcome})
    if failovers:
        _counter("skirnir_speech_failovers_total", {"service": service}, failovers)
    if stage:
        _hist("skirnir_speech_duration_seconds", {"service": service, "stage": stage}, SPEECH_BUCKETS, duration_s)
    if first_audio_s is not None:
        _hist("skirnir_speech_first_audio_seconds", {"service": service}, SPEECH_BUCKETS, first_audio_s)


def count_speech_refused(service, reason):
    """A speech connection the router closed before or instead of serving it: not allowed, too many sessions, a bound
    exceeded, or no node could serve (refused_<reason>)."""
    _counter("skirnir_speech_refused_total", {"service": service, "reason": reason})


def observe_request(info, outcome, duration_s, ttft_s, prompt_tokens, completion_tokens, queued_s, cost=0.0):
    """At the end of every request from proxy.dispatch. cost is in the catalogue currency (router.cloud.currency); the
    metric and usage field names keep their historical _chf suffix (ADR-0105)."""
    client = info.get("client") or "-"
    base = {"role": info["role"], "node": info["node"], "model": info["model"], "client": client, "via": info["via"], "outcome": outcome}
    _counter("skirnir_requests_total", base)
    if cost:
        _counter("skirnir_cloud_cost_chf_total", {"node": info["node"], "model": info["model"], "client": client, "role": info["role"]}, cost)
    _hist("skirnir_request_duration_seconds", {"role": info["role"], "outcome": outcome}, DURATION_BUCKETS, duration_s)
    if ttft_s is not None:
        _hist("skirnir_ttft_seconds", {"model": info["model"], "node": info["node"]}, TTFT_BUCKETS, max(0.0, ttft_s))
    if queued_s:
        _hist("skirnir_queue_wait_seconds", {"priority": info.get("priority") or "normal"}, QUEUE_BUCKETS, queued_s)
    tl = {"model": info["model"], "node": info["node"], "client": client, "role": info["role"]}
    if prompt_tokens:
        _counter("skirnir_tokens_total", {**tl, "kind": "prompt"}, prompt_tokens)
    if completion_tokens:
        _counter("skirnir_tokens_total", {**tl, "kind": "completion"}, completion_tokens)
    usage_add(client, info["role"], info["model"], outcome, prompt_tokens or 0, completion_tokens or 0, cost)


# ---------------- Usage ----------------

def usage_path():
    return os.path.join(state_dir(state.CFG), "usage.json")


def metrics_path():
    return os.path.join(state_dir(state.CFG), "metrics.json")


def _key_out(key):
    return [list(kv) for kv in key]


def _key_in(rows):
    return tuple(tuple(kv) for kv in rows)


def metrics_load():
    """On start: load counters and histograms from metrics.json. Returns the number of rows (0 = file missing)."""
    state.METRICS.setdefault("since", time.strftime("%Y-%m-%dT%H:%M:%S"))
    d = load_json_file(metrics_path(), "metrics.json")
    if not isinstance(d, dict):
        return 0
    n = 0
    for name, rows in (d.get("counters") or {}).items():
        c = state.METRICS["counters"].setdefault(name, {})
        for labels, v in rows:
            c[_key_in(labels)] = c.get(_key_in(labels), 0.0) + float(v)
            n += 1
    for name, h in (d.get("hist") or {}).items():
        buckets = tuple(h.get("buckets") or ())
        hh = state.METRICS["hist"].setdefault(name, {"buckets": buckets, "series": {}})
        if tuple(hh["buckets"]) != buckets:   # Buckets changed in code: old rows no longer match, discard
            continue
        for labels, s in h.get("series") or []:
            if len(s.get("counts") or []) != len(buckets):
                continue
            hh["series"][_key_in(labels)] = {"counts": [int(x) for x in s["counts"]], "sum": float(s["sum"]), "n": int(s["n"])}
            n += 1
    if d.get("since"):
        state.METRICS["since"] = d["since"]
    return n


def metrics_save():
    """Atomically to metrics.json (tick_loop every METRICS_SAVE_S on change, app on stop)."""
    d = {"since": state.METRICS.get("since"), "saved_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
         "counters": {name: [[_key_out(k), v] for k, v in c.items()] for name, c in state.METRICS["counters"].items()},
         "hist": {name: {"buckets": list(h["buckets"]), "series": [[_key_out(k), s] for k, s in h["series"].items()]}
                  for name, h in state.METRICS["hist"].items()}}
    save_json_file(metrics_path(), d, "metrics.json")


def usage_load():
    d = load_json_file(usage_path(), "usage.json")
    if isinstance(d, dict):
        state.USAGE.update(d)
    state.USAGE.setdefault("days", {})


def usage_save():
    days = state.USAGE.setdefault("days", {})
    for d in sorted(days)[:-USAGE_DAYS]:
        days.pop(d, None)
    save_json_file(usage_path(), state.USAGE, "usage.json", ensure_ascii=False, indent=1)


def _bump(d, outcome, p, c, cost=0.0):
    d["requests"] = d.get("requests", 0) + 1
    d["prompt_tokens"] = d.get("prompt_tokens", 0) + p
    d["completion_tokens"] = d.get("completion_tokens", 0) + c
    if cost:
        d["cost_chf"] = round(d.get("cost_chf", 0.0) + cost, 6)
    if outcome != "ok":
        d["errors"] = d.get("errors", 0) + 1


def usage_add(client, role, model, outcome, p, c, cost=0.0):
    day = state.USAGE.setdefault("days", {}).setdefault(time.strftime("%Y-%m-%d"), {"clients": {}})
    cl = day["clients"].setdefault(client, {"roles": {}, "models": {}})
    _bump(cl, outcome, p, c, cost)
    _bump(cl["roles"].setdefault(role, {}), outcome, p, c, cost)
    _bump(cl["models"].setdefault(model, {}), outcome, p, c, cost)
    state.USAGE_DIRTY[0] = time.time()


def usage_today():
    return state.USAGE.get("days", {}).get(time.strftime("%Y-%m-%d"), {"clients": {}})


def usage_totals(day):
    t = {"requests": 0, "prompt_tokens": 0, "completion_tokens": 0, "errors": 0, "cost_chf": 0.0}
    for cl in day.get("clients", {}).values():
        for k in t:
            t[k] += cl.get(k, 0)
    t["cost_chf"] = round(t["cost_chf"], 6)
    return t


def usage_view():
    days = state.USAGE.get("days", {})
    today = usage_today()
    return {"today": {"date": time.strftime("%Y-%m-%d"), **usage_totals(today), "clients": today.get("clients", {})},
            "days": {d: usage_totals(v) for d, v in sorted(days.items())[-30:]},
            "since": min(days) if days else None}


# ---------------- Prometheus-Text ----------------

def render():
    now = time.time()
    out = []

    def gauge(name, help_, rows):
        out.append(f"# HELP {name} {help_}")
        out.append(f"# TYPE {name} gauge")
        for labels, v in rows:
            if v is None:
                continue
            out.append(f"{name}{_labels(labels) if labels else ''} {v}")

    gauge("skirnir_info", "router version", [({"version": VERSION}, 1)])
    nodes = list(state.NODES.values())
    gauge("skirnir_node_up", "1 = node online (free or busy)", [({"node": n.name}, 1 if n.state != "offline" else 0) for n in nodes])
    gauge("skirnir_node_info", "Ollama version per node", [({"node": n.name, "ollama_version": n.ollama_version or "?"}, 1) for n in nodes])
    from . import ollamaupdate
    _pend = ollamaupdate.pending_nodes()
    gauge("skirnir_node_ollama_update_pending", "1 = a newer Ollama release is available for the node", [({"node": n.name}, 1 if n.name in _pend else 0) for n in nodes])
    gauge("skirnir_node_state", "1 for the current node state",
          [({"node": n.name, "state": s}, 1 if n.state == s else 0) for n in nodes for s in ("free", "busy", "offline")])
    gauge("skirnir_node_inflight", "running requests per node", [({"node": n.name}, n.inflight) for n in nodes])
    gauge("skirnir_node_max_inflight", "admission limit per node", [({"node": n.name}, n.effective_max_inflight()) for n in nodes])
    gauge("skirnir_node_gpu_util_percent", "GPU utilisation (agent)", [({"node": n.name}, n.gpu_util if n.gpu_known(now) else None) for n in nodes])
    gauge("skirnir_node_vram_free_gib", "free VRAM", [({"node": n.name}, round(n.vram_free_gib, 3) if n.gpu_known(now) and n.vram_free_gib is not None else None) for n in nodes])
    gauge("skirnir_node_vram_used_gib", "used VRAM", [({"node": n.name}, round(n.vram_used_gib, 3) if n.gpu_known(now) and n.vram_used_gib is not None else None) for n in nodes])
    gauge("skirnir_node_vram_total_gib", "total VRAM", [({"node": n.name}, n.vram_total_gib) for n in nodes])
    gauge("skirnir_node_vram_foreign_gib", "foreign VRAM (desktop, game) above the baseline", [({"node": n.name}, round(n.foreign_vram_gib(), 3)) for n in nodes])
    gauge("skirnir_node_ollama_vram_gib", "VRAM used by Ollama (measured real footprint where the catalog has it, else /api/ps)", [({"node": n.name}, round(n.ollama_vram_gib(), 3)) for n in nodes])
    runners = {n.name: n.runners_known(now) for n in nodes}   # ADR-0148: absent where the agent cannot tell
    gauge("skirnir_node_ollama_runners", "Ollama runner processes alive (agent); 0 = an unloaded model's memory is released",
          [({"node": name}, r["count"]) for name, r in runners.items() if r is not None])
    gauge("skirnir_node_ollama_runner_private_gib", "main memory Ollama's runner processes hold (private working set, agent)",
          [({"node": name}, round(r["private_mib"] / 1024, 3)) for name, r in runners.items() if r is not None])
    gauge("skirnir_node_breaker", "1 for the breaker state", [({"node": n.name, "state": s}, 1 if n.breaker == s else 0) for n in nodes for s in ("closed", "open", "half_open")])
    # Sensors (Agent >= 0.6.0) and GPU guard (>= 0.7.0)
    sens = lambda n, k: (n.sensors or {}).get(k) if n.gpu_known(now) else None  # noqa: E731
    gauge("skirnir_node_gpu_power_w", "board power draw of the card", [({"node": n.name}, sens(n, "power_w")) for n in nodes])
    gauge("skirnir_node_gpu_power_limit_w", "effective power limit", [({"node": n.name}, sens(n, "power_limit_w")) for n in nodes])
    gauge("skirnir_node_gpu_pin16_power_w", "power through the 16-pin connector (GPU-Z)", [({"node": n.name}, sens(n, "pin16_power_w")) for n in nodes])
    gauge("skirnir_node_gpu_pin16_v", "voltage at the 16-pin connector (GPU-Z)", [({"node": n.name}, sens(n, "pin16_voltage_v")) for n in nodes])
    gauge("skirnir_node_gpu_temp_c", "GPU temperature", [({"node": n.name}, sens(n, "temp_c")) for n in nodes])
    gauge("skirnir_node_gpu_mem_temp_c", "memory temperature (GPU-Z)", [({"node": n.name}, sens(n, "mem_temp_c")) for n in nodes])
    gauge("skirnir_node_gpu_guard", "1 for the GPU guard state", [({"node": n.name, "state": s}, 1 if n.guard_state(now) == s else 0) for n in nodes for s in nodes_mod.GUARD_STATES])
    gauge("skirnir_model_loaded_gib", "loaded models and their VRAM", [({"node": n.name, "model": m}, round(g, 3)) for n in nodes for m, g in n.loaded.items()])
    adm = admission.view()
    gauge("skirnir_admission_waiting", "waiting requests per node", [({"node": k}, v) for k, v in adm["by_node"].items()] or [({}, 0)])
    from .context_ops import snapshot
    services = snapshot()
    gauge("skirnir_context_backend_available", "1 = last known healthy, 0 = disabled/unknown/unavailable",
          [({"backend": k}, 1 if services.get(k) == "available" else 0) for k in ("session_store", "hindsight", "outbox")])
    gauge("skirnir_memory_outbox_oldest_seconds", "age of oldest active durable operation",
          [({}, services.get("outbox_oldest_seconds", 0))])
    gauge("skirnir_memory_deletions_stuck", "deletions requested whose job is dead or revoked (ADR-0076): knowledge may remain",
          [({}, services.get("outbox_stuck_deletions", 0))])
    gauge("skirnir_memory_outbox_jobs", "durable outbox counts, refreshed every ten seconds",
          [({"status": k}, (services.get("outbox_counts") or {}).get(k, 0)) for k in
           ("pending", "processing", "accepted", "completed", "dead", "revoked", "cancelled", "delete_pending", "deleted",
            "awaiting_review", "rejected")])   # the last two: ADR-0145
    # ADR-0090: a count without client label like the other memory metrics; only /admin/context names the clients.
    gauge("skirnir_memory_recall_skipped_for_tools_clients",
          "clients whose recent recalls were all skipped because the request carried tools (ADR-0059, ADR-0090)",
          [({}, len(services.get("recall_skipped_for_tools") or {}))])
    from . import services as services_mod, speech
    service_view = services_mod.view(now, speech.ACTIVE)
    gauge("skirnir_service_available", "1 = at least one node can serve the service now (ADR-0184)",
          [({"service": k}, 1 if v["available"] else 0) for k, v in service_view.items()])
    gauge("skirnir_service_sessions", "open client connections per service (ADR-0185)",
          [({"service": k}, v["sessions"]) for k, v in service_view.items()])
    gauge("skirnir_sessions", "active session affinities", [({}, len(state.SESSIONS))])
    gauge("skirnir_prefix_affinities", "remembered prefix affinities (ADR-0175)", [({}, request_mod.prefix_count())])
    rows = []
    for _exposed, role in state.CFG.roles.items():
        pick = scheduler.choose(role, role["tiers"], None, now)   # View: no probe_breakers, /metrics does not toggle any breaker
        rows.append(({"role": role["name"]}, 1 if pick else 0))
    gauge("skirnir_role_ready", "1 = role could be served right now", rows)
    # Router 0.35.0 (ADR-0101): the problems Home Assistant gets, as a gauge, so Prometheus/Alertmanager can alert without
    # MQTT. Fixed codes; node and subject come from configuration, agent registry or the models a node reports.
    active = problems.compute(now, lang="en")
    gauge("skirnir_problem", "active problem (number with this label set, normally 1); codes in ADR-0101", problems.metric_rows(active))
    gauge("skirnir_problems_active", "number of active problems", [({}, len(active))])
    gauge("skirnir_perf_gen_tps", "EWMA generation speed tok/s per model@node",
          [({"model": e["model"], "node": e["node"]}, (e.get("ewma") or {}).get("gen_tps")) for e in state.PERF.values() if isinstance(e, dict) and e.get("model")])
    gauge("skirnir_perf_error_rate", "share of non-ok outcomes in the last 20 results",
          [({"model": e["model"], "node": e["node"]}, round(perf.error_rate(e["model"], e["node"]), 3)) for e in state.PERF.values() if isinstance(e, dict) and e.get("model")])
    ca = state.CLIENT_STATS
    gauge("skirnir_client_forbidden_total", "rejected requests per client (403)", [({"client": k}, v.get("forbidden", 0)) for k, v in ca["clients"].items()])
    gauge("skirnir_client_rate_limited_total", "rate-limited requests per client (429)", [({"client": k}, v.get("rate_limited", 0)) for k, v in ca["clients"].items()])
    gauge("skirnir_client_inflight", "requests of a client in progress (ADR-0063)", [({"client": k}, v.get("inflight", 0)) for k, v in ca["clients"].items()])
    gauge("skirnir_client_peak_inflight", "highest concurrent requests of a client since start", [({"client": k}, v.get("peak_inflight", 0)) for k, v in ca["clients"].items()])
    gauge("skirnir_client_concurrency_limited_total", "requests refused by the client concurrency limit (429)", [({"client": k}, v.get("concurrency_limited", 0)) for k, v in ca["clients"].items()])
    gauge("skirnir_client_too_large_total", "requests refused for their declared body size (413)", [({"client": k}, v.get("too_large", 0)) for k, v in ca["clients"].items()])
    gauge("skirnir_unauthenticated_total", "requests without a valid identity per source IP", [({"ip": k}, v.get("total", 0)) for k, v in ca["unauth"].items()])
    t = usage_totals(usage_today())
    gauge("skirnir_usage_today_requests", "requests today (all clients)", [({}, t["requests"])])
    from . import cloud
    # ADR-0105: the names keep their historical _chf suffix (dashboards and alerts use them); the amounts are in the catalogue
    # currency, which skirnir_cloud_currency_info names
    gauge("skirnir_cloud_spend_month_chf", "cloud spend in the current month per provider (catalogue currency)", [({"provider": p}, round(cloud.spend_month(p), 4)) for p in state.CLOUD])
    gauge("skirnir_cloud_budget_month_chf", "monthly budget per provider (catalogue currency)", [({"provider": p}, cloud.budget_month(t_.spec)) for p, t_ in state.CLOUD.items()])
    gauge("skirnir_cloud_currency_info", "1, labelled with the currency of cloud prices, budgets and spend (router.cloud.currency)",
          [({"currency": cloud.currency()}, 1)] if state.CLOUD else [])
    gauge("skirnir_cloud_enabled", "1 = provider enabled and has a key", [({"provider": p}, 1 if (t_.spec.get("enabled", True) and t_.api_key) else 0) for p, t_ in state.CLOUD.items()])
    gauge("skirnir_usage_today_tokens", "tokens today", [({"kind": "prompt"}, t["prompt_tokens"]), ({"kind": "completion"}, t["completion_tokens"])])

    for name, series in state.METRICS["counters"].items():
        out.append(f"# TYPE {name} counter")
        for key, v in series.items():
            out.append(f"{name}{_labels(dict(key))} {v:g}")
    for name, h in state.METRICS["hist"].items():
        out.append(f"# TYPE {name} histogram")
        for key, s in h["series"].items():
            lab = dict(key)
            for i, b in enumerate(h["buckets"]):
                out.append(f"{name}_bucket{_labels({**lab, 'le': b})} {s['counts'][i]}")
            out.append(f"{name}_bucket{_labels({**lab, 'le': '+Inf'})} {s['n']}")
            out.append(f"{name}_sum{_labels(lab)} {s['sum']:.3f}")
            out.append(f"{name}_count{_labels(lab)} {s['n']}")
    return "\n".join(out) + "\n"
