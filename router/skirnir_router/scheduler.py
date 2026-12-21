"""Selection: role -> tiers -> matching nodes -> rank.

Whether a node can serve a tier is judged in one place, assess(): candidates_for keeps the nodes it finds nothing against,
blockers() explains the others to the client. The selection is pure; the one state change it used to make on the way (an
expired open breaker moving to half_open) is the caller's step, probe_breakers(), run right before choose() (ADR-0108).
With context fit (ADR-0160) a tier whose context cannot hold the request (req.context_need, context_check.short) is
skipped before any node is judged, and the explanation names it as context_too_large."""

import time

from . import admission, cloud, context_check, perf, wakers
from . import request as request_mod
from . import state
from .nodes import empty_room_gib


def known_concrete(name):
    """Specific model name held by any node (current or last seen). Returns the name with tag."""
    for cand in (name, f"{name}:latest"):
        if any(cand in n.models or cand in n.last_known_models or n.standby_switch(cand) for n in state.NODES.values()):
            return cand
    return None


def excluded(exclude, name, model):
    """Whether a request leaves node `name` out for `model`: the node altogether (its name in `exclude`), or only this
    model on it ((name, model) in `exclude`) after an attempt that failed for the model alone (proxy._Acquire, ADR-0219)."""
    return name in exclude or (name, model) in exclude


def resolve_tiers(name, body):
    if name.startswith("workload:"):   # Alias from spec (§1): workload:standard == standard:latest
        base = name[len("workload:"):]
        name = next((c for c in (base, f"{base}:latest") if c in state.CFG.roles), name)
    if name in state.CFG.roles:
        return state.CFG.roles[name], state.CFG.roles[name]["tiers"]
    if state.CFG.expose_concrete:
        concrete = known_concrete(name)
        if concrete:
            ctx = int((body.get("options") or {}).get("num_ctx") or 8192)
            return ({"name": concrete, "exposed": concrete, "latency_first": True},
                    [{"model": concrete, "num_ctx": ctx, "busy_ok": concrete in state.CFG.busy_ok_models}])
    return None, None


def candidates_for(tier, client_ctx, now, exclude=()):
    """(ctx, candidates) for a tier: the local nodes offering its model that assess() finds nothing against, or the cloud
    provider whose breaker lets a request through. Pure: changes no node (breaker transitions: probe_breakers)."""
    ctx = min(client_ctx, tier["num_ctx"]) if client_ctx else tier["num_ctx"]
    if tier.get("cloud"):   # Stage 5: the provider is the only "node" of this tier (guard checks request.tier_blocked)
        t = cloud.target_for(tier)
        return ctx, ([t] if t is not None and not excluded(exclude, t.name, tier["model"]) and t.breaker_would_allow(now) else [])
    return ctx, [n for n in state.NODES.values()
                 if not excluded(exclude, n.name, tier["model"]) and n.offers(tier["model"]) and assess(n, tier, ctx, now)[0] is None]


def probe_breakers(tiers, now, exclude=(), req=None):
    """The one state change of a selection, made by the caller right before choose() or candidates_for (proxy._Acquire,
    ops.run_shadow): every target the selection is about to judge whose open breaker has run out (open_s over) moves to
    half_open, with log and journal entry, so it is ranked with its probe penalty. Same targets as the selection reaches
    the breaker check for: tiers the request does not block, targets not excluded, local nodes offering the model and
    passing the state gate (offline, draining, busy); a model's breaker on a node (ADR-0219) once the node's breaker lets
    requests through. Views (HA, /metrics, availability, observation) do not call it.
    Before router 0.37.1 candidates_for(mutate=True) made this transition while judging (ADR-0108)."""
    for t in tiers:
        if req is not None and (req.tier_blocked(t) or context_check.short(t, req.context_need)):
            continue
        if t.get("cloud"):
            target = cloud.target_for(t)
            if target is not None and not excluded(exclude, target.name, t["model"]):
                target.breaker_probe(now)
            continue
        for n in state.NODES.values():
            if not excluded(exclude, n.name, t["model"]) and n.offers(t["model"]) and _state_gate(n, t, now)[0] is None:
                n.breaker_probe(now)
                mb = n.model_breaker(t["model"])
                if mb is not None and n.breaker_would_allow(now):
                    mb.breaker_probe(now)


def score(node, model):
    """Stage 3: weighted score (modes.score). The defaults mirror the old order - warm (100) before few
    running requests (10 per request; full node additionally -50) before free VRAM (share x2) before weight (x1) -
    and add measured speed (EWMA tok/s / 100 x2), recent error rate (x20) and breaker probe (-5; the node's or, since
    router 0.79.0, the model's on this node, ADR-0219)."""
    w = state.CFG.score
    s = w["warm"] if node.is_loaded(model) else 0.0
    s -= w["inflight"] * node.inflight
    if admission.saturated(node, model):   # Node full or model at its max_parallel limit
        s -= w["saturated"]
    gg = state.CFG.gpu_guard   # GPU guard: node under high load/stage 2 yields to a second node that can carry the tier
    if gg["enabled"] and node.guard_policy and node.guard_state() in ("high_load", "throttled"):   # CloudTarget: guard_policy False
        s -= gg["score_penalty"]
    if node.vram_total_gib and node.vram_free_gib is not None:
        s += w["vram_free"] * (node.vram_free_gib / node.vram_total_gib)
    s += w["weight"] * node.weight
    tps = perf.ewma_gen_tps(model, node.name)
    if tps:
        s += w["speed"] * tps / 100.0
    s -= w["errors"] * perf.error_rate(model, node.name)
    if node.breaker == "half_open" or _model_probe(node, model):
        s -= w["half_open"]
    if not node.is_cloud and node.standby_switch(model):   # 0.15.0: the server must be held first (1-3 min both ways)
        s -= w["switch"]
    return round(s, 3)


def _model_probe(node, model):
    """The model's breaker on this local node probes (half_open, ADR-0219). A cloud target has one breaker."""
    if node.is_cloud:
        return False
    mb = node.model_breaker(model)
    return mb is not None and mb.breaker == "half_open"


def rank(nodes, model, req=None):
    scored = sorted(((score(n, model), n) for n in nodes), key=lambda x: (-x[0], x[1].name))
    if req is not None:
        req.candidates = [{"node": n.name, "score": s, "warm": n.is_loaded(model), "inflight": n.inflight, "state": n.state}
                          for s, n in scored]
    return [n for s, n in scored]


def loading_for(tiers, now, exclude=()):
    """A node that could be a candidate for one of the tiers and is currently loading a model (unexpired claim from
    announce_load): reason to wait instead of 503. Returns (node, loading model) or None."""
    return _claimed_load(tiers, now, exclude, own_model=False)


def tier_loading(tiers, now, exclude=()):
    """A node loading the model of one of these local tiers itself (unexpired claim from announce_load, same model or
    blob): (node, model) or None. Unlike loading_for, a load of some other model on the node does not count - the request
    waits only for a load that will serve one of these tiers (ADR-0095 before a cloud tier, ADR-0096 before a cold one)."""
    return _claimed_load(tiers, now, exclude, own_model=True)


def _claimed_load(tiers, now, exclude, own_model):
    """First (node, model) with an unexpired load claim on a node not offline, not excluded and not busy for a tier that
    does not allow busy. own_model=False (loading_for): the node has the tier's model installed and loads anything;
    own_model=True (tier_loading): the node loads the tier's model (or its blob) itself."""
    for t in tiers:
        if t.get("cloud"):
            continue
        for n in state.NODES.values():
            if excluded(exclude, n.name, t["model"]) or n.state == "offline" or (n.state == "busy" and not t["busy_ok"]):
                continue
            if not own_model and t["model"] not in n.models:
                continue
            for m, (_gib, deadline) in n.loading.items():
                if now < deadline and not n.is_loaded(m) and (not own_model or n.same_blob(m, t["model"])):
                    return n, m
    return None


def _fits_beside_answering(n, model, ctx, now):
    """A cold load of `model` on node n fits without evicting a model that is answering there (0.32.1, ADR-0097)."""
    return state.CFG.need_gib(model, ctx, n) <= n.budget_gib(now, model) - n.answering_vram_gib()


def _interactive_pick(per_tier, req, now):
    """Interactive requests (voice commands) do not wait behind a running request if another local tier can serve
    immediately. Warm-first otherwise sticks to the busy warm node: with max_parallel 1 (qwen3.8, since 0.6.5) a
    voice command waited up to 60 s behind a minute-long agent request, although a free tier was ready on a second node.
    Order: free warm tier (tier rank), then free cold tier. Never cloud tiers (cost, data class -
    handled by the normal path). None = no free tier: proceed normally, then wait at the warm node.
    A cold tier on the busy node only if it fits beside the answering model (ADR-0097): a cold fallback
    loaded next to the busy first model evicted it as soon as its request ended, and the requests waiting for it went
    to the cloud."""
    local = [pt for pt in per_tier if not pt[1].get("cloud")]
    busy = {n.name for _i, t, _c, cands in local for n in cands if n.is_loaded(t["model"]) and admission.saturated(n, t["model"])}
    if not busy:
        return None   # nothing warm is busy: the normal path (warm first) decides as before
    # Other nodes first: a fallback model on the busy node shared the GPU with the running request (both
    # slower) and occupied VRAM that the warm model might need - only if it is the only one that can, it may
    for other_only in (True, False):
        for warm_only in (True, False):
            for i, t, ctx, cands in local:
                free = [n for n in cands if not admission.saturated(n, t["model"]) and (n.is_loaded(t["model"]) or not warm_only)
                        and (n.name not in busy or not other_only)
                        and (n.is_loaded(t["model"]) or n.name not in busy or _fits_beside_answering(n, t["model"], ctx, now))]
                if free:
                    req.reason = "fallback"
                    return i, t, ctx, rank(free, t["model"], req)[0]
    return None


def choose(role, tiers, client_ctx, now, exclude=(), req=None):
    """Returns (tier_index, tier, ctx, node) or None. `req` (request.Routing) filters tiers by requirements,
    prefers tiers with desired capabilities and keeps a session on its warm node. Changes no node; a request path runs
    probe_breakers() with the same arguments first (ADR-0108). Writes only the routing record of `req`."""
    per_tier = _per_tier(tiers, client_ctx, now, exclude, req)
    pick = _pick(role, per_tier, now, req)
    if pick is not None and req is not None and req.prefix_key is not None:
        pick = _prefix_node(pick, per_tier, req)
    return pick


def _serves_without_reload(node, t, ctx):
    """The node's loaded copy of the tier's model takes `ctx` as it is: proxy._backend_body keeps a larger loaded context
    up to the tier's num_ctx, anything else makes Ollama load the model again. An unknown context counts as fitting."""
    lc = node.loaded_context(t["model"])
    return not lc or ctx <= lc <= t["num_ctx"]


def _steered_away(node, model):
    """The selection's own signals against the node (as in score): the GPU guard reports high load or throttling, the
    breaker probes, or the model failed there recently. The conversation's cache does not outweigh them."""
    gg = state.CFG.gpu_guard
    return ((gg["enabled"] and node.guard_policy and node.guard_state() in ("high_load", "throttled"))
            or node.breaker == "half_open" or _model_probe(node, model) or perf.error_rate(model, node.name) > 0)


def _prefix_node(pick, per_tier, req):
    """ADR-0175: the node of a derived (prefix) affinity serves the tier the selection chose, when it holds that tier's
    model warm with a context the request can use without a reload, is a candidate for it, has a free slot, and none of
    the selection's signals (GPU guard, breaker probe, recent errors) speaks against it. The tier stays the one the role's
    order and its rules (warm first, context fit, requirements, the answer retry's blocked tiers) chose; a busy warm node
    never makes the request wait - then the selection's own node serves."""
    i, t, ctx, _node = pick
    if t.get("cloud"):
        return pick
    aff = request_mod.prefix_affinity(req.prefix_key)
    if aff is None or aff["model"] != t["model"]:
        return pick
    cands = next(c for j, _t, _ctx, c in per_tier if j == i)
    warm = next((c for c in cands if c.name == aff["node"]), None)
    if (warm is None or not warm.is_loaded(t["model"]) or admission.saturated(warm, t["model"])
            or not _serves_without_reload(warm, t, ctx) or _steered_away(warm, t["model"])):
        return pick
    req.reason = "affinity"
    return i, t, ctx, warm


def _per_tier(tiers, client_ctx, now, exclude, req):
    """[(tier_index, tier, ctx, candidates)] of the tiers the request may use; records the others in req.skipped."""
    per_tier = []
    if req is not None:
        req.skipped = []
    for i, t in enumerate(tiers):
        if req is not None:
            why = req.tier_blocked(t)
            if why:
                req.skipped.append({"tier": i, "model": t["model"], "ctx": t["num_ctx"], "reason": why})
                continue
            short = context_check.short(t, req.context_need)
            if short is not None:   # ADR-0160: the prompt plus the answer's reserve does not fit - never truncate silently
                req.skipped.append({"tier": i, "model": t["model"], "ctx": short["num_ctx"], "reason": CONTEXT_TOO_LARGE,
                                    "prompt_tokens": short["prompt_tokens"], "reserve_tokens": short["reserve_tokens"]})
                continue
        ctx, cands = candidates_for(t, client_ctx, now, exclude)
        per_tier.append((i, t, ctx, cands))
    return per_tier


def _pick(role, per_tier, now, req):
    """The selection proper over the usable tiers: canary, preferred capabilities, session affinity, interactive
    fallback, warm first, rank. (tier_index, tier, ctx, node) or None."""
    if req is not None and req.canary:
        # Stage 6: triggered canary tier gets traffic even cold - otherwise a candidate model next to a
        # warm primary model would never see a request. If no node can serve it, proceed normally.
        for i, t, ctx, cands in per_tier:
            if t.get("canary") and cands:
                req.reason = "canary"
                return i, t, ctx, rank(cands, t["model"], req)[0]
    if req is not None and req.prefer:
        pref = [pt for pt in per_tier if not request_mod.lacks(pt[1]["model"], sorted(req.prefer))]
        if any(pt[3] for pt in pref):
            per_tier = pref
    if req is not None and req.session_id:
        aff = request_mod.affinity(req.session_id)
        if aff:
            for i, t, ctx, cands in per_tier:
                if t["model"] != aff["model"]:
                    continue
                n = next((c for c in cands if c.name == aff["node"]), None)
                if n is not None and n.is_loaded(t["model"]):
                    req.reason = "affinity"
                    rank(cands, t["model"], req)
                    return i, t, ctx, n
    if role.get("latency_first") and req is not None and req.priority == "interactive":
        pick = _interactive_pick(per_tier, req, now)
        if pick is not None:
            return pick
    if role.get("latency_first"):
        local_cands_seen = False
        for i, t, ctx, cands in per_tier:
            if t.get("cloud"):
                # Stage 5: a cloud tier has no load time but is never "warm". It counts as warm as long as no
                # local tier BEFORE it has candidates - so a cold local model still wins over cloud (cost),
                # a cloud tier at the top (role selection or routing.execution: cloud) but before a warm local one.
                if cands and not local_cands_seen:
                    if req is not None:
                        req.reason = "cloud"
                    return i, t, ctx, rank(cands, t["model"], req)[0]
                continue
            if cands:
                local_cands_seen = True
            warm = [n for n in cands if n.is_loaded(t["model"])]
            if warm:
                if req is not None:
                    req.reason = "warm-first"
                return i, t, ctx, rank(warm, t["model"], req)[0]
    for i, t, ctx, cands in per_tier:
        if cands:
            if req is not None:
                req.reason = "rank"
            return i, t, ctx, rank(cands, t["model"], req)[0]
    return None


def wakeable_for(tiers):
    for t in tiers:
        for n in state.NODES.values():
            if n.state == "offline" and wakers.can_wake(n) and t["model"] in n.last_known_models:
                if time.time() - n.last_wake >= state.CFG.wol_cooldown_s:
                    return n
    return None


def any_online_node_with(model):
    ns = [n for n in state.NODES.values() if n.state != "offline" and n.offers(model)]
    if not ns:
        return None
    return rank(ns, model)[0]


def role_possible_when_free(role):
    """Could any online node serve the role if it were not busy? (Model present and
    tier fits into total VRAM minus free reserve.) Distinguishes 'game running' from 'role broken'. Shares the empty-card
    test with assess() (MODEL_TOO_LARGE); the rest of assess does not apply here, since busy, draining and breaker are
    exactly what this question looks past."""
    for t in role["tiers"]:
        if t.get("cloud"):
            ct = cloud.target_for(t)
            if ct is not None and ct.spec.get("enabled", True) and ct.api_key:
                return True
            continue
        for n in state.NODES.values():
            if n.state == "offline" or not n.offers(t["model"]):
                continue
            if not n.capacity_gib() or not _too_large(n, state.CFG.need_gib(t["model"], t["num_ctx"], n)):
                return True
    return False


# --- Why no node: base codes for the client ------------------------------------------------------------------
# The router knows why a request gets no node; the client should not guess from the error text.
# Trigger 2026-09-29: a game occupied 5 GiB on gpu-desktop, qwen3.6@131k no longer fit the budget, the agent client got only
# "no node available" and reported "model provider failed". With code and Retry-After a client can wait and
# honestly state the cause. The codes are wire format (503 response, /v1/skirnir/availability).
GPU_BUSY = "gpu_busy"                 # Node busy (game) or foreign VRAM takes the space: temporary
NODE_OFFLINE = "node_offline"
NODE_DRAINING = "node_draining"       # Agent update running
NODE_FAILING = "node_failing"         # the node's breaker is open
MODEL_FAILING = "model_failing"       # 0.79.0 (ADR-0219): this model's breaker on the node is open, its other models serve
VRAM_FULL = "vram_full"               # Space missing, without foreign VRAM being the cause (tail, reserve)
MODEL_TOO_LARGE = "model_too_large"   # does not fit on the empty card either: configuration error, waiting does not help
MODEL_MISSING = "model_missing"       # no node has the model
ATTEMPT_FAILED = "attempt_failed"     # Node was candidate, attempt failed (tried)
MEMORY_PRESSURE = "memory_pressure"   # Agent >= 0.17.0: RAM tight, router does not load cold there
SERVER_BUSY = "server_busy"           # 0.16.4: switching to the standby would break off answers of the OpenAI server
SERVER_STARTING = "server_starting"   # 0.59.0 (ADR-0174): the switch to the standby waits until the OpenAI server answered
NODE_MEASURING = "node_measuring"     # releasing the held server would stop a measurement or benchmark on the standby
CONTEXT_TOO_LARGE = context_check.TOO_LARGE   # 0.50.0 (ADR-0160): the tier's context cannot hold prompt + answer reserve
NO_NODE = "no_node"

# When a client should retry (Retry-After). No entry: waiting does not help.
RETRY_AFTER_S = {GPU_BUSY: 30, NODE_DRAINING: 60, NODE_FAILING: 30, MODEL_FAILING: 30, VRAM_FULL: 10, ATTEMPT_FAILED: 10, NODE_OFFLINE: 60,
                 MEMORY_PRESSURE: 60, SERVER_BUSY: 30, SERVER_STARTING: 30, NODE_MEASURING: 60}


def server_busy(node, tier, waited_s, tier_idx=0):
    """0.16.4: verdict for a request that waited in vain for a gap on the node's OpenAI server (proxy): same shape as
    unavailable(), so the client gets code, Retry-After and the node as with any other refusal. `tier_idx` is the
    tier's index in the role, as in every other blocker (router 0.62.0; before, always 0)."""
    b = {"tier": tier_idx, "model": tier["model"], "num_ctx": tier["num_ctx"], "node": node.name, "code": SERVER_BUSY,
         "inflight": node.server_inflight(), "waited_s": round(waited_s)}
    return {"code": SERVER_BUSY, "retry_after_s": RETRY_AFTER_S[SERVER_BUSY], "blockers": [b], "detail": _detail(SERVER_BUSY, [b])}


def server_starting(node, tier, waited_s, tier_idx=0):
    """0.59.0 (ADR-0174): verdict for a request whose switch to the standby waited in vain for the node's OpenAI server to
    answer after its start (proxy.switch_wait); same shape as server_busy."""
    b = {"tier": tier_idx, "model": tier["model"], "num_ctx": tier["num_ctx"], "node": node.name, "code": SERVER_STARTING,
         "waited_s": round(waited_s)}
    return {"code": SERVER_STARTING, "retry_after_s": RETRY_AFTER_S[SERVER_STARTING], "blockers": [b],
            "detail": _detail(SERVER_STARTING, [b])}


def assess(n, t, ctx, now):
    """The one judgement whether local node `n` can serve tier `t` at context `ctx` right now: (None, {}) if it can,
    otherwise (base code, facts for the client). candidates_for keeps the nodes without a code, blockers() explains the
    others, so selection and explanation cannot drift apart (ADR-0108; until router 0.37.1 they were two mirrored
    functions, candidates_for and _node_block). Pure: reads the node, changes nothing. The caller has checked that `n`
    offers the model (n.offers) and handles exclusion itself. Order of the checks: state gate, the node's breaker, the
    model's breaker on the node (ADR-0219), then the way the model is reached (release of the held server, switch to the
    standby, already loaded, cold load)."""
    code, info = _state_gate(n, t, now)
    if code is not None:
        return code, info
    if not n.breaker_would_allow(now):   # Stage 3: open breaker stays out (half_open or open_s over: one probe)
        return NODE_FAILING, {"breaker": n.breaker}
    model = t["model"]
    if not n.model_breaker_allows(model, now):   # ADR-0219: this model failed here; the node's other models stay candidates
        return MODEL_FAILING, {"breaker": n.model_breaker(model).breaker}
    if n.releases_server_for(model):
        # 0.16.3: the release stops the standby with all its models, and the server sizes itself to the card (its
        # own reserve) as it did before the hold - no budget to check, only a game (busy, above) or memory pressure.
        # 2026-10-24: with a budget the catalog's planning figure refused the release (28.8 > 28.5 GiB).
        running = n.jobs_running()
        if running:   # the release would stop the standby under a measurement or benchmark of its models
            return NODE_MEASURING, {"running": running}
        if n.mem_pressure:
            return MEMORY_PRESSURE, _memory_facts(n)
        b = n.upstream_blocked
        if b:   # 0.17.0: the agent judges the RAM itself and keeps the server held (no 180-s wait for nothing)
            return MEMORY_PRESSURE, {"ram_available_gib": b.get("ram_available_gib"), "ram_total_gib": b.get("ram_total_gib"),
                                     "need_gib": b.get("need_gib"), "limit_percent": b.get("limit_percent"), "agent": True}
        return None, {}
    if n.standby_switch(model):
        # 0.15.0: reachable only by holding the OpenAI-compatible server for the standby Ollama - a cold candidate
        # whose budget is the card once the server has stopped (score: modes.score.switch penalty)
        if n.mem_pressure:
            return MEMORY_PRESSURE, _memory_facts(n)
        return _fit(n, model, ctx, n.standby_budget_gib())
    lc = n.loaded_context(model)
    if n.is_loaded(model) and (lc is None or lc >= ctx):
        # Already loaded with sufficient context: needs no extra VRAM, so no budget check.
        # The Heartbeat during/shortly after a response shows little free VRAM (compute buffer, KV); with the
        # Budget check once failed for the warm primary node 0.2 s after its own response,
        # and the follow-up request ran on the fallback tier of the other node.
        return None, {}
    if n.mem_pressure:   # Agent >= 0.17.0: RAM tight - do not load cold (the loaded one above keeps answering)
        return MEMORY_PRESSURE, _memory_facts(n)
    return _fit(n, model, ctx, n.budget_gib(now, model))


def _state_gate(n, t, now):
    """The node-state part of assess(), checked before the breaker: offline, draining (agent update running, no new
    requests), busy for a tier that does not allow busy. probe_breakers() moves a breaker only past this gate."""
    if n.state == "offline":
        return NODE_OFFLINE, {}
    if now < n.draining_until:
        return NODE_DRAINING, {}
    if n.state == "busy" and not t["busy_ok"]:
        info = {"busy_reason": n.busy_reason, "gpu_util": n.gpu_util, "foreign_vram_gib": round(n.foreign_vram_gib(), 2)}
        if n.busy_reason == "game" and n.game:
            info["game"] = n.game.get("name")
        return GPU_BUSY, info
    return None, {}


_node_block = assess   # the explanation's name before router 0.37.1; tests written against it keep working (ADR-0108)


def _memory_facts(n):
    return {k: v for k, v in (n.memory or {}).items() if k in ("ram_available_gib", "commit_free_gib")}


def _too_large(n, need):
    """`need` does not fit even on the empty node (card, or main memory without a GPU, minus the free reserve): a
    configuration error, waiting does not help. Unknown capacity (0) is never too large."""
    return bool(n.capacity_gib()) and need > empty_room_gib(n, "free")


def _fit(n, model, ctx, budget):
    """Cold load of `model` at `ctx` against `budget`: (None, {}) if it fits, otherwise why not, with the numbers."""
    need = state.CFG.need_gib(model, ctx, n)
    if need <= budget:
        return None, {}
    foreign = n.foreign_vram_gib()
    info = {"need_gib": round(need, 2), "budget_gib": round(budget, 2), "foreign_vram_gib": round(foreign, 2)}
    if _too_large(n, need):
        return MODEL_TOO_LARGE, info
    if foreign > 0 and need <= budget + foreign:
        return GPU_BUSY, dict(info, busy_reason="foreign_vram", gpu_util=n.gpu_util)
    return VRAM_FULL, info


def blockers(tiers, client_ctx, now, exclude=(), need=None):
    """Per local tier x node with the model: why it is not serving. Pure view (no breaker changes). With `need`
    (req.context_need, ADR-0160) a tier too small for the request - local or cloud - is one entry with code
    context_too_large and node None: no node can change that, so its nodes are not judged."""
    out = []
    for i, t in enumerate(tiers):
        short = context_check.short(t, need)
        if short is not None:
            out.append({"tier": i, "model": t["model"], "num_ctx": short["num_ctx"], "node": None, "code": CONTEXT_TOO_LARGE,
                        "prompt_tokens": short["prompt_tokens"], "reserve_tokens": short["reserve_tokens"]})
            continue
        if t.get("cloud"):
            continue
        ctx = min(client_ctx, t["num_ctx"]) if client_ctx else t["num_ctx"]
        for n in state.NODES.values():
            if not n.offers(t["model"]):
                continue
            code, info = assess(n, t, ctx, now)
            if code is None:
                if not excluded(exclude, n.name, t["model"]):
                    continue   # Could serve (e.g. became free): no blocker
                code = ATTEMPT_FAILED
            out.append(dict({"tier": i, "model": t["model"], "num_ctx": ctx, "node": n.name, "code": code}, **info))
    return out


def unavailable(tiers, client_ctx, now, exclude=(), need=None):
    """Overall verdict for a request without a node: {code, retry_after_s, blockers, detail}. gpu_busy takes precedence because it
    is the only one that resolves on its own and can be cleared by the human at the machine. A tier too small for the
    request (ADR-0160) is named in the blockers; the code comes from the tiers that could hold it, so the client learns why
    those do not serve, and is context_too_large only when no other blocker is left."""
    bl = blockers(tiers, client_ctx, now, exclude, need)
    codes = [b["code"] for b in bl if b["code"] != CONTEXT_TOO_LARGE]
    if not codes and bl:
        code = CONTEXT_TOO_LARGE
    elif not codes:
        code = MODEL_MISSING if not any(n.offers(t["model"]) for t in tiers for n in state.NODES.values()) else NO_NODE
    elif GPU_BUSY in codes:
        code = GPU_BUSY
    elif all(c == NODE_OFFLINE for c in codes):
        code = NODE_OFFLINE
    else:
        code = next(c for c in (ATTEMPT_FAILED, NODE_DRAINING, NODE_MEASURING, NODE_FAILING, MODEL_FAILING, MEMORY_PRESSURE,
                                VRAM_FULL, MODEL_TOO_LARGE, NODE_OFFLINE)
                    if c in codes)
    detail = _detail(code, bl)
    shorts = [b for b in bl if b["code"] == CONTEXT_TOO_LARGE]
    if shorts and code != CONTEXT_TOO_LARGE:
        detail += f"; {_too_small(shorts)}"
    return {"code": code, "retry_after_s": RETRY_AFTER_S.get(code), "blockers": bl, "detail": detail}


def _too_small(shorts):
    """Plain text for the tiers skipped as too small (ADR-0160), numbers as in the blockers."""
    b = shorts[0]
    tiers = ", ".join(f"{x['model']}@{x['num_ctx']}" for x in shorts)
    return (f"prompt of about {b['prompt_tokens']} tokens plus {b['reserve_tokens']} reserved for the answer does not fit "
            f"the context of {tiers}")


def _detail(code, bl):
    """Short plain text for the code (English like all API texts); numbers are machine-readable in `blockers`."""
    b = next((x for x in bl if x["code"] == code), None)
    if code == GPU_BUSY and b is not None:
        if b.get("busy_reason") == "foreign_vram" and "need_gib" in b:
            return (f"GPU busy on {b['node']}: another program uses {b['foreign_vram_gib']:.1f} GiB, "
                    f"{b['model']} needs {b['need_gib']:.1f} GiB, {b['budget_gib']:.1f} GiB available")
        if b.get("busy_reason") == "game":
            return f"GPU busy on {b['node']}: a game is running" + (f" ({b['game']})" if b.get("game") else "")
        return f"GPU busy on {b['node']} ({b.get('busy_reason') or 'busy'}, util {b.get('gpu_util')} %)"
    if code == MEMORY_PRESSURE and b is not None and b.get("agent"):
        return (f"not enough RAM on {b['node']} to start {b['model']}: it needs {b.get('need_gib')} GiB, "
                f"{b.get('ram_available_gib')} of {b.get('ram_total_gib')} GiB are available, limit {b.get('limit_percent')} %; "
                f"the agent keeps it held")
    if code == MEMORY_PRESSURE and b is not None:
        return (f"memory pressure on {b['node']}: {b.get('ram_available_gib')} GiB RAM and {b.get('commit_free_gib')} GiB commit "
                f"free, the router loads nothing there")
    if code == SERVER_BUSY and b is not None:
        return (f"{b['node']} answers {b['inflight']} request(s) on its OpenAI-compatible server; switching to the standby "
                f"would break them off (waited {b['waited_s']} s)")
    if code == SERVER_STARTING and b is not None:
        return (f"{b['node']} is starting its OpenAI-compatible server; switching to the standby waits until the server "
                f"answers (waited {b['waited_s']} s)")
    if code == NODE_MEASURING and b is not None:
        return (f"a measurement or benchmark runs on {b['node']} ({', '.join(b['running'])}); its OpenAI-compatible server "
                f"is released once it has finished")
    if code == CONTEXT_TOO_LARGE and b is not None:
        return _too_small([x for x in bl if x["code"] == CONTEXT_TOO_LARGE]) + "; no tier with enough context can serve now"
    if code == MODEL_FAILING and b is not None:
        return f"{b['model']} is failing on {b['node']} (its breaker is {b['breaker']}); the node's other models still serve"
    if code == MODEL_MISSING:
        return "no node has this model"
    if b is not None:
        return f"{code.replace('_', ' ')} on {b['node']}"
    return code.replace("_", " ")
