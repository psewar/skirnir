"""Node polling, free/busy state machine, prewarming, and safety net."""

import asyncio
import re
import time

from aiohttp import ClientError, ClientTimeout, web

from . import agentupdate, auth, deletion_journal, grants, llama_server, nodes, ollamaupdate, openai_node, perf, posture, quiet, state
from .common import GIB, log, read_json

# network, tunnel, the node's JSON (ValueError; RecursionError when nested deeper than the json module follows, router 0.68.1)
NODE_FAULTS = (ClientError, asyncio.TimeoutError, OSError, ValueError, RecursionError)
GAME_VIA_BEFORE_0_36 = "pfad"   # agents before 0.36.0 report a game found by its path as "pfad" (ADR-0103); remove once all are newer


def push_since(node, started):
    """The agent reported its Ollama state (frame OLLAMA) after `started`: its report is newer than a poll that began then
    and is the authority - the poll's answer is dropped, also a failed one (0.32.2, issue #162)."""
    return node.ollama_push_ts >= started


def missed(node, why, started):
    """A poll that brought no state of the node counts toward offline, unless the agent reported meanwhile."""
    if push_since(node, started):
        return
    node.misses += 1
    if node.misses >= state.CFG.offline_after and node.state != "offline":
        node.go_offline(why)


async def node_answer(node, path, timeout):
    """(HTTP status, JSON body) of a GET to the node; the body is read only from a 2xx answer, else None."""
    async with nodes.nreq(node, "get", path, timeout=timeout) as r:
        return r.status, (await r.json() if 200 <= r.status < 300 else None)


async def poll_node(node):
    t = ClientTimeout(total=4)
    # 0.32.2 (issue #162): right after a router restart the poll loop and the agent's tunnel start together. A poll that
    # went out before the agent's first report and came back after it replaced the reported models with what the poll saw
    # (a held server's standby answers /v1/models with its own models only), until the agent's next report 30 s later.
    started = time.time()
    answers = []
    try:
        # an OpenAI-compatible server has one list for both (openai_node.models_to_ollama)
        for path in (openai_node.MODELS_PATH,) if node.speaks_openai else ("/api/tags", "/api/ps"):
            status, body = await node_answer(node, path, t)
            answers.append((path, status, body))
            if not 200 <= status < 300:
                break
    except NODE_FAULTS as e:  # exception-ok: network boundary to the node and its JSON; a miss counts toward offline
        missed(node, type(e).__name__, started)
        return
    path, status, _ = answers[-1]
    if status == 503:
        # Router 0.68.2 (ADR-0195): the node is at its request limit (agent 0.44.2, ADR-0191) or Ollama's queue is full. It is
        # there but busy: its last state stands and nothing counts toward offline. Before, the refusal's JSON was read as
        # a model list without models, and the node's models were gone until the next poll.
        log.debug("node %s: %s answered 503, the poll keeps the node's last state", node.name, path)
        return
    if not 200 <= status < 300:
        missed(node, f"HTTP {status} on {path}", started)
        return
    if not all(isinstance(body, dict) for _, _, body in answers):
        missed(node, "answer is not a JSON object", started)
        return
    if push_since(node, started):
        log.info("node %s: poll answer dropped, the agent reported its state meanwhile", node.name)
        return
    if node.speaks_openai:
        tag_models, ps_models = openai_node.models_to_ollama(answers[0][2])
    else:
        tags, ps = answers[0][2].get("models"), answers[1][2].get("models")
        # like an agent's report (_named): a list of Ollama's entries; anything else is no list
        tag_models = _named(tags) if isinstance(tags, list) else []
        ps_models = _named(ps) if isinstance(ps, list) else []
    node.misses = 0
    node.polled_ok = time.time()
    if node.ollama_push_active(time.time()):
        # 0.32.4 (issue #162): callers that poll on demand (end of a prewarm, after a cold load, a measurement) still
        # refresh the loaded models, but while the agent's reports are fresh its model list stands. Polled, a node whose
        # OpenAI-compatible server is held answers with its standby's models only: once the poll at the end of
        # the prewarm one second after a router restart removed the held server's model until the agent's next report
        # 30 s later, and a request for it got 503 "no node has this model".
        tag_models = list(node.model_details.values())
    apply_ollama_state(node, tag_models, ps_models, time.time())
    if node.speaks_openai:   # no Ollama, no /api/version
        return
    if time.time() - node.version_ts > 300:   # on push, the version arrives with the heartbeat
        node.version_ts = time.time()
        state.spawn(fetch_version(node))


MIB = 1 << 20
MAX_CONTEXT_TOKENS = 1 << 24   # 16 Mi tokens: more context than any model loads; a larger number is not a measurement


def plausible_ps(ps_entry):
    """The numbers of an /api/ps entry as the router may use them (ADR-0137, ADR-0161): size and size_vram in bytes, each a
    finite number from 0 to 4 TiB like a VRAM amount in a heartbeat, and size_vram not above size by more than the
    rounding slack (a larger size_vram makes Ollama's own models look bigger and gives the node room in its budget);
    context_length a whole number from 1 to MAX_CONTEXT_TOKENS (0 counts as not reported, as before); digest a string
    (it becomes a dictionary key). A value outside is None (unknown, as for an entry without it); `dropped` names the
    fields that were sent but not kept."""
    raw = {k: ps_entry.get(k) for k in ("size", "size_vram", "context_length", "digest")}
    if raw["context_length"] == 0 and type(raw["context_length"]) is not bool:
        raw["context_length"] = None
    out = {"size": _ps_bytes(raw["size"]), "size_vram": _ps_bytes(raw["size_vram"]), "context_length": _ps_context(raw["context_length"]),
           "digest": raw["digest"] if isinstance(raw["digest"], str) else None}
    if out["size"] is not None and out["size_vram"] is not None and out["size_vram"] > out["size"] + VRAM_SLACK_MIB * MIB:
        out["size_vram"] = None
    out["dropped"] = [k for k in raw if raw[k] is not None and out[k] is None]
    return out


def _ps_bytes(value):
    """A byte count from /api/ps within the heartbeat's VRAM range (MAX_VRAM_MIB), else None."""
    return value if type(value) in (int, float) and _mib(value / MIB) is not None else None


def _ps_context(value):
    """A context length from /api/ps (tokens, whole number), else None. A float with an integral value counts: JSON does
    not tell 8192 from 8192.0."""
    if type(value) is float and value.is_integer():
        value = int(value)
    return value if type(value) is int and 0 < value <= MAX_CONTEXT_TOKENS else None


def _ram_bytes(p):
    """size - size_vram of a plausible_ps result: the part in system RAM; None unless both are known."""
    return max(0, p["size"] - p["size_vram"]) if p["size"] is not None and p["size_vram"] is not None else None


def ram_spill_gib(ps_entry):
    """GiB of a loaded model that Ollama placed in system RAM instead of VRAM (/api/ps: size - size_vram). Those layers run
    on the CPU and make every request many times slower (2026-10-22: 3.2 GiB in RAM, 8.8 instead of ~100 tok/s). 0 when
    the entry carries no plausible sizes (plausible_ps)."""
    ram = _ram_bytes(plausible_ps(ps_entry))
    return 0.0 if ram is None else ram / GIB


def ps_memory(p):
    """Where a loaded model's memory is, for the node view (ADR-0161): size_gib, vram_gib and ram_gib (size - size_vram,
    the part in system RAM) in GiB from a plausible_ps result; each None when unknown."""
    ram = _ram_bytes(p)
    return {"size_gib": None if p["size"] is None else round(p["size"] / GIB, 2),
            "vram_gib": None if p["size_vram"] is None else round(p["size_vram"] / GIB, 2),
            "ram_gib": None if ram is None else round(ram / GIB, 2)}


def note_models_changed(node, new, source):
    """Journal line when a node's model list changes, with where the new list came from (agent report or router poll).
    0.32.3 (issue #162): after a router restart a held server's model was missing for one report interval, and neither the
    journal nor /admin/state showed which source had set the list."""
    added, removed = sorted(new - node.models), sorted(node.models - new)
    if added or removed:
        log.info("node %s: models from %s: %d (+%s -%s)", node.name, source, len(new),
                 ",".join(added) or "none", ",".join(removed) or "none")


def apply_ollama_state(node, tag_models, ps_models, now, source="poll"):
    """Adopt Ollama state of a node: installed (/api/tags) and loaded models (/api/ps), transition offline ->
    free, reload capabilities, state machine. Shared for router polling and agent reporting
    (OLLAMA frame, apply_ollama_push; `source` names it in the journal)."""
    new_models = {m["name"] for m in tag_models}
    note_models_changed(node, new_models, source)
    node.models = new_models
    node.model_details = {m["name"]: m for m in tag_models}
    if node.models:
        node.last_known_models = set(node.models)
        # into the registry, otherwise the router doesn't know what a sleeping node can do after a restart - and
        # wakeable_for() findet nichts zu wecken (2026-09-09 beim WOL-Nachweis gefunden: 404 statt Magic Packet)
        if node.reg is not None and node.reg.get("models") != sorted(node.models):
            node.reg["models"] = sorted(node.models)
            state.REG.dirty = True
    # a digest that is not a text counts as unknown: openai_node and nodes test its "openai:" prefix, and loaded_digest
    # uses it as a key (router 0.62.0; an agent's report or /api/tags could carry a number there)
    node.digest_of = {m["name"]: m.get("digest") if isinstance(m.get("digest"), str) else None for m in tag_models}
    # Router 0.36.0 (ADR-0102): a node without a GPU computes in main memory, so what a model occupies there is its whole
    # size, and "in system RAM instead of VRAM" (ram_spill) is how it always runs, not a slowdown to report.
    # Router 0.51.0 (ADR-0161): only plausible values count (plausible_ps, the heartbeat's rules of ADR-0137); a dropped
    # one is unknown, as for an entry without it.
    ps = {m["name"]: plausible_ps(m) for m in ps_models}
    held = "size_vram" if node.gpu_present else "size"
    node.loaded = {name: (p[held] or 0) / GIB for name, p in ps.items()}
    node.ps_memory = {name: ps_memory(p) for name, p in ps.items()}
    note_implausible_ps(node, {name: p["dropped"] for name, p in ps.items() if p["dropped"]}, now)
    spill = ({name: g for name, p in ps.items() if (g := (_ram_bytes(p) or 0) / GIB) >= nodes.RAM_SPILL_MIN_GIB}
             if node.gpu_present else {})
    if spill.keys() != node.ram_spill.keys():
        state.mqtt_dirty()   # HA should see a model moving into or out of system RAM right away
    node.ram_spill = spill
    ollamaupdate.note_spill(node, now)   # per Ollama version: a new spill after a version change holds the rollout (ADR-0159)
    node.loaded_digest = {}
    node.loaded_ctx = {}
    for name, p in ps.items():
        d = p["digest"] or node.digest_of.get(name)
        if d and isinstance(d, str):   # a digest from /api/tags is not checked there
            node.loaded_digest[d] = (p[held] or 0) / GIB
            if p["context_length"]:
                node.loaded_ctx[d] = p["context_length"]
    if node.state == "offline":
        log.info("node %s -> free (online)", node.name)
        # 0.8.8: don't carry over the reason for busy before a failure - /admin/state otherwise showed "free, reason game"
        node.state, node.free_at, node.busy_reason, node.calm_since = "free", now, "", None
        node.breaker_reset()   # Stage 3: old errors of a crashed node no longer count after restart
        node.wake_failure = None   # ADR-0200: online again, however it woke; an old failed wake must not return when it sleeps
        state.mqtt_dirty()
        if state.CFG.prewarm_on_online:
            state.spawn(prewarm(node, state.CFG.prewarm_online_delay, "online", since=node.free_at))
    for m in node.models:
        if m not in state.CAPS and not node.serves_openai(m):   # an OpenAI server has no /api/show: catalog capabilities apply
            state.CAPS[m] = None   # in progress, no double fetch
            state.spawn(fetch_caps(node, m))
    node.note_loaded_changed(now)
    evaluate(node, now)
    busy_unload_check(node, now)


def busy_unload_check(node, now):
    """Safety net: a large model that is loaded despite busy (race with a running Load or keep_alive -1 of a
    request that started before busy) is unloaded retroactively. Time-based (unload_on_busy_interval_s), hence also from
    tick_loop every second - ran after every poll until 0.3.8; with Ollama push, data would only arrive on change."""
    if node.state == "busy" and state.CFG.unload_on_busy and now - node.last_busy_unload >= state.CFG.unload_on_busy_interval_s:
        big = busy_unloadable(node)
        if big and node.quiet(now):
            # 0.21.0 (ADR-0061): a measurement holds the card on purpose; once per interval, so the journal shows it
            node.last_busy_unload = now
            log.info("node %s busy, but %s loaded -> not unloading: quiet (%s)", node.name, ", ".join(big), node.quiet_reason)
            return
        if big:
            node.last_busy_unload = now
            log.info("node %s busy, but %s loaded -> unloading", node.name, ", ".join(big))
            state.spawn(unload_big_models(node))


def busy_unloadable(node):
    """The loaded models the busy safety net would unload on this node (also the fact the quiet end reports)."""
    if node.speaks_openai:   # sizes are 0 there (memory counts as agent child): every loaded model counts
        # 0.66.0 (ADR-0187): a server that loads single models unloads them itself; another one only by the hold
        return openai_node.holdable(node) if node.loads_single_models or node.upstream_releasable else []
    return [m for m, gib in node.loaded.items() if gib >= 0.5 and not any(node.same_blob(m, ok) for ok in state.CFG.busy_ok_models)]


async def fetch_version(node):
    try:
        async with nodes.nreq(node, "get", "/api/version", timeout=ClientTimeout(total=5)) as r:
            d = await r.json()
    except NODE_FAULTS as e:  # exception-ok: network boundary to the node and Ollama's JSON; the next poll asks again
        log.debug("version %s: %s", node.name, e)
        return
    if isinstance(d, dict):
        ollamaupdate.note_version(node, str(d.get("version") or "?"), source="poll")   # setzt node.ollama_version (0.3.0)


async def fetch_caps(node, model):
    try:
        async with nodes.nreq(node, "post", "/api/show", json={"model": model}, timeout=ClientTimeout(total=10)) as r:
            d = await r.json()
    except NODE_FAULTS as e:  # exception-ok: network boundary to the node and Ollama's JSON; unknown caps are asked again
        d = None
        log.debug("caps %s@%s: %s", model, node.name, e)
    caps = d.get("capabilities", []) if isinstance(d, dict) else None
    if isinstance(caps, list):
        state.CAPS[model] = caps
    else:
        state.CAPS.pop(model, None)


def evaluate(node, now):
    """free <-> busy state machine. Called on every poll and every heartbeat."""
    if node.state == "offline":
        return
    # During a measurement (perf.measure_model) it rests: there, unloading and loading happen intentionally, and until the
    # Katalog echte Zahlen hat, erschiene Ollamas ungemeldeter Rest als fremdes VRAM - busy + unload_on_busy
    # would unload the measurement object mid-measurement.
    if any(m.get("node") == node.name for m in state.MEASURING.values()):
        return
    gpu_known = node.gpu_known(now)
    # Utilization alone is not enough: another Ollama client (local worker, agent framework) does not occupy foreign
    # VRAM and must not make the node "busy". Games/encoders always occupy memory.
    util_hot = (gpu_known and node.gpu_util is not None and node.gpu_util >= node.busy_util_threshold() and node.inflight == 0
                and node.foreign_vram_gib() >= state.CFG.util_requires_foreign_gib)
    if util_hot:
        node.hot_since = node.hot_since or now
    else:
        node.hot_since = None
    hot_long = node.hot_since is not None and (now - node.hot_since) >= state.CFG.busy_sustain
    # Foreign VRAM also needs a hold window: on model switch, /api/ps briefly reports nothing,
    # while VRAM is still occupied -> otherwise false alarm "busy" for the duration of the exit hysteresis.
    foreign_now = gpu_known and node.foreign_vram_gib() >= node.busy_foreign_threshold()
    node.foreign_since = (node.foreign_since or now) if foreign_now else None
    foreign = node.foreign_since is not None and (now - node.foreign_since) >= state.CFG.foreign_sustain
    # Hysteresis (0.6.8): staying busy is easier than becoming busy. Until 0.6.7, a busy node had to continuously meet the entry condition
    # (utilization above threshold, without interruption for sustain_s) - a game with 31-44 % load at
    # 40 % threshold flapped between busy and free every 20-60 s (gpu-laptop, 2026-10-04). As long as the game holds foreign VRAM
    # and load is above the exit threshold, the node stays busy; loading screens below that are covered by below_for_s.
    keep = (node.state == "busy" and gpu_known and node.gpu_util is not None and node.gpu_util >= node.busy_exit_util_threshold()
            and node.foreign_vram_gib() >= state.CFG.util_requires_foreign_gib)
    # Game as fact from agent (0.7.0 / Agent 0.17.0): Diablo IV got hardly any VRAM next to qwen3.8@196k and barely loaded the GPU
    # yet it ran (RAM 94 %) - foreign VRAM and load alone don't detect that. Until 0.8.6, therefore, EVERY
    # game made it busy; a small one (735 MiB, 2 %) locked the whole card. Since 0.8.7, only a game that needs the GPU
    # (game_heavy, measured by agent >= 0.19.0, see game_needs_gpu). Shortly after start, only after game_sustain_s
    # (launcher blip), then it keeps the node busy until the game is gone.
    if node.game_since is not None and not node.game_heavy:
        heavy, why = game_needs_gpu(node)
        if heavy:
            node.game_heavy, node.game_heavy_why = True, why
            log.info("node %s: game %s needs the GPU (%s)", node.name, (node.game or {}).get("name"), why)
            state.remember({"event": "game_heavy", "node": node.name, "name": (node.game or {}).get("name"), "why": why})
        else:
            node.game_heavy_why = why
    game = (state.CFG.busy_game and node.game_since is not None and node.game_heavy
            and (node.state == "busy" or now - node.game_since >= state.CFG.game_sustain))
    trigger = hot_long or foreign or keep or game
    if trigger:
        node.calm_since = None
        if game and node.state == "busy" and node.busy_reason != "game":
            node.busy_reason = "game"   # Pull reason: a game is the most precise explanation
            state.mqtt_dirty()
        if node.state == "free":
            node.state = "busy"
            node.prewarm_skipped = ""   # busy -> free prewarms anyway
            node.busy_reason = "game" if game else ("gpu_util" if hot_long else "foreign_vram")
            log.info("node %s -> busy (%s util=%s foreign=%.1fGiB)", node.name, node.busy_reason,
                     node.gpu_util, node.foreign_vram_gib())
            state.remember({"event": "busy", "node": node.name, "reason": node.busy_reason})
            if state.CFG.unload_on_busy and node.quiet(now):
                log.info("node %s busy -> not unloading: quiet (%s)", node.name, node.quiet_reason)
            elif state.CFG.unload_on_busy:
                state.spawn(unload_big_models(node))
    elif node.state == "busy":
        node.calm_since = node.calm_since or now
        # Wait longer after a game (game restart, switch Launcher -> Game), otherwise prewarm interferes
        quiet = max(state.CFG.busy_exit_s, state.CFG.game_exit_s) if node.busy_reason == "game" else state.CFG.busy_exit_s
        if (now - node.calm_since) >= quiet:
            node.state, node.calm_since, node.busy_reason = "free", None, ""
            log.info("node %s -> free (calm)", node.name)
            state.remember({"event": "free", "node": node.name})
            node.free_at = now
            if state.CFG.prewarm_on_free:
                state.spawn(prewarm(node, state.CFG.prewarm_free_delay, "free", since=node.free_at))
    # 0.8.8: retry a prewarm that was blocked by an unassessed game (game_sustain window), as soon as the
    # game is deemed light or finished and the node remains free. Found 2026-10-21: after agent update, came
    # A gaming PC online with a running game, prewarm fell into the window, and the card stayed idle next to the light game.
    # 0.80.1 (ADR-0221): the same for a prewarm skipped under memory pressure. The state stays free when the pressure ends, so
    # nothing else would plan it. It waits free_delay_s: free memory often dips again right after a game, and a prewarm that
    # meets new pressure after the delay is skipped and noted again.
    if node.state == "free" and node.prewarm_skipped and not node.mem_pressure and not game_blocks_prewarm(node, now):
        if node.prewarm_skipped == "memory_pressure":
            why, delay = "memory_ok", state.CFG.prewarm_free_delay
        else:
            why, delay = "game_light" if node.game_since is not None else "game_ended", 0
        node.prewarm_skipped = ""
        log.info("node %s: prewarm caught up (%s)", node.name, why)
        state.spawn(prewarm(node, delay, why, since=node.free_at))


def game_blocks_prewarm(node, now):
    """Does the running game block prewarming? Yes, if it needs the GPU or is still in the game_sustain window (not
    yet assessed); a light game (0.8.7) does not - otherwise the card would stay idle next to it."""
    return node.game_since is not None and (node.game_heavy or now - node.game_since < state.CFG.game_sustain)


def game_needs_gpu(node):
    """(needs GPU?, reason) for the running game. Graphics memory = own + shared: a game that gets no VRAM next to a large
    model falls back to shared memory and still counts as heavy. Without reported
    need (Agent < 0.19.0, measurement failed), every game is considered heavy - behavior until 0.8.6."""
    g = node.game or {}
    ded, shared, pct = g.get("gpu_dedicated_mib"), g.get("gpu_shared_mib"), g.get("gpu_pct")
    if not isinstance(ded, (int, float)) or not isinstance(shared, (int, float)):
        return True, "GPU use not reported"
    gib = (ded + shared) / 1024
    if gib >= state.CFG.game_min_gpu_gib:
        return True, f"graphics memory {gib:.1f} GiB (dedicated {ded:.0f} MiB, shared {shared:.0f} MiB)"
    if isinstance(pct, (int, float)) and pct >= state.CFG.game_min_gpu_pct:
        return True, f"GPU engine {pct:.0f} %"
    if node.mem_pressure:
        return True, "memory pressure"
    return False, f"light: {gib:.1f} GiB, GPU engine " + (f"{pct:.0f} %" if isinstance(pct, (int, float)) else "no rate yet")


async def unload_big_models(node):
    if node.loads_single_models:
        # 0.66.0 (ADR-0187): llama-server in router mode unloads single models (/models/unload?wait=1): every loaded model
        # except busy_ok ones and those with a request in flight goes; the busy_ok ones keep serving. No hold.
        await llama_server.unload_busy(node, openai_node.holdable(node))
        return
    if node.speaks_openai:
        # An OpenAI-compatible server cannot unload a model; the agent stops the whole server instead (openai_node.order).
        # Not while a request runs on it: the next check (unload_on_busy_interval_s) tries again.
        if openai_node.holdable(node) and not any(cnt > 0 for cnt in node.inflight_models.values()):
            await openai_node.order(node, "hold", "busy")
        return
    for m, gib in list(node.loaded.items()):
        if any(node.same_blob(m, ok) for ok in state.CFG.busy_ok_models):
            continue
        if gib < 0.5:
            continue   # is in RAM (num_gpu 0), occupies no VRAM -> may stay during gaming
        if any(cnt > 0 and node.same_blob(m, im) for im, cnt in node.inflight_models.items()):
            continue
        try:
            async with nodes.nreq(node, "post", "/api/generate", json={"model": m, "keep_alive": 0},
                                    timeout=ClientTimeout(total=30)) as r:
                await r.read()
            log.info("unloaded %s on %s (busy)", m, node.name)
        except NODE_FAULTS as e:  # exception-ok: network boundary to the node; the busy check unloads again on the next poll
            log.warning("unload %s on %s failed: %s", m, node.name, e)


async def prewarm(node, delay, reason, since=None):
    """Preload rank-1 models of roles (in config order) on the node, as long as they fit in the budget together.
    Without this, 'warm first' would permanently stay on the small busy_ok model after a game phase.
    `since` = the transition to free for which this prewarm was planned. If a new transition occurred since (busy
    or offline in between), that one plans its own; this one is dropped. Previously, an old prewarm fired shortly after the next free."""
    if delay:
        await asyncio.sleep(delay)
    if since is not None and (node.free_at != since or node.state != "free"):
        log.info("prewarm on %s dropped (%s): state changed since it was planned", node.name, reason)
        return
    if time.time() < node.draining_until or ollamaupdate.update_running(node):
        # 2026-10-01: during an Ollama update, prewarm loaded qwen3.8 (131k), which the release ended 30 s later
        log.info("prewarm on %s dropped (%s): update running", node.name, reason)
        return
    if node.quiet(time.time()):
        # 0.21.0 (ADR-0061): a measurement runs; the quiet end prewarms once if the node is free then
        log.info("prewarm on %s skipped (%s): quiet (%s)", node.name, reason, node.quiet_reason)
        return
    # Let the heartbeat judge first. A freshly (re)started router initially holds every reachable node
    # as free; it thus once loaded qwen3.6 into VRAM occupied by a game (overflow into Shared Memory,
    # game stuttered). Wait until GPU data is available and no foreign VRAM is present; without agent, continue after the hold window.
    deadline = time.time() + 4   # Agent reports every 3 s; without agent, continue after 4 s as before
    while time.time() < deadline:
        if node.state != "free":
            return
        now = time.time()
        if node.gpu_known(now) and node.foreign_since is None:
            break
        await asyncio.sleep(1)
    if node.state != "free" or node.foreign_since is not None:
        log.info("prewarm on %s skipped (%s): foreign VRAM %.1f GiB", node.name, reason, node.foreign_vram_gib())
        return
    # A game requiring the GPU or still under evaluation (game_sustain window) blocks prewarming; a light one
    # (0.8.7) does not - otherwise the card would sit idle next to a small game. If it needs the GPU later, it becomes heavy,
    # the node turns busy, and the large model is evicted. Blocked by a game: evaluate() retrieves it later (prewarm_skipped, 0.8.8).
    game_blocks = game_blocks_prewarm(node, time.time())
    if game_blocks:
        node.prewarm_skipped = "game"
    elif node.mem_pressure and reason != "residency":
        # The residency rule asks again by itself every residency_check_s and spares a displacer that is in use again
        node.prewarm_skipped = "memory_pressure"
    if node.mem_pressure or game_blocks:
        # Agent >= 0.17.0: RAM is tight or a game is reported (e.g., still in game_sustain window) - no loading, as that
        # would further fill memory; only after the game ends and memory pressure subsides (no load-evict ping-pong)
        log.info("prewarm on %s skipped (%s): %s", node.name, reason, "memory pressure" if node.mem_pressure else "game running")
        return
    single = node.loads_single_models   # 0.66.0 (ADR-0187): llama-server in router mode, loaded with /models/load
    if single and not openai_node.server_allowed(node, time.time()):
        log.info("prewarm on %s skipped (%s): outside the upstream window", node.name, reason)
        return   # 0.16.0: outside the window the server's models are not brought back
    if node.openai_upstream and not single and openai_node.server_allowed(node, time.time()):
        # The server loads its own model when it starts; "prewarming" it = starting it again if it was stopped for the GPU.
        # Also while the standby Ollama stands in: the release stops the standby; nothing is to be loaded into it.
        if node.upstream_blocked:   # 0.17.0: the agent would refuse it; it clears the block once there is room
            log.info("prewarm on %s: server stays held (agent: %s)", node.name, node.upstream_blocked.get("reason"))
        elif node.upstream_state == openai_node.HELD or (
                node.upstream_order == "hold" and not any(node.serves_openai(m) for m in node.loaded)):
            await openai_node.order(node, "release", f"prewarm {reason}")
        return
    if node.openai_upstream and not single and node.upstream_serving != openai_node.SERVING_OLLAMA:
        return   # 0.16.0: outside the window the server stays held; prewarm waits until the standby serves
    # From here an Ollama node - including the standby Ollama outside the window (its server's models are skipped below) -
    # or a server that loads single models: the same plan, its models loaded with /models/load (sizes 0: needs count)
    now = time.time()
    # Budget = card minus reserve minus what is truly foreign (desktop baseline + foreign VRAM); Ollama's own
    # models are evictable and don't count. Previously this was the full card - on gpu-laptop (16 GiB) gemma4 was loaded next to
    # a running game. Without a GPU (0.36.0, ADR-0102): available main memory plus what Ollama holds, as for a request.
    # One helper for both (Node.prewarm_budget_gib, ADR-0108).
    budget = node.prewarm_budget_gib(now)
    planned, used = [], 0.0
    if single:
        # Unlike Ollama, the server does not evict on load (only with --models-memory-margin): what it keeps loaded besides
        # the rank-1 models takes room too, at its catalog need (its reported size is 0)
        rank1 = [r["tiers"][0]["model"] for r in state.CFG.roles.values()]
        for m in node.loaded:
            if not any(node.same_blob(m, r) for r in rank1):
                used += state.CFG.need_gib(m, 0, node)
    for role in state.CFG.roles.values():
        t = role["tiers"][0]
        m = t["model"]
        if m not in node.models or (node.serves_openai(m) and not single) or any(node.same_blob(m, p[0]) for p in planned):
            continue
        need = state.CFG.need_gib(m, t["num_ctx"], node)
        if node.is_loaded(m):
            # a server's loaded model reports size 0 (its memory counts as the agent's child): its need counts instead
            used += need if single else node.loaded_size(m)
            planned.append((m, t["num_ctx"], True))
            continue
        if used + need > budget:
            continue
        used += need
        planned.append((m, t["num_ctx"], False))
    for m, ctx, warm in planned:
        if warm or node.state != "free":
            continue
        if single:
            await prewarm_single_model(node, m, ctx, reason)
            continue
        try:
            node.announce_load(m, ctx)
            body = {"model": m, "keep_alive": state.CFG.keep_alive.get("free", -1), "options": {"num_ctx": ctx}}
            async with nodes.nreq(node, "post", "/api/generate", json=body, timeout=ClientTimeout(total=300)) as r:
                await r.read()
            log.info("prewarm %s@%d on %s (%s)", m, ctx, node.name, reason)
            state.remember({"event": "prewarm", "node": node.name, "model": m, "ctx": ctx, "reason": reason})
        except NODE_FAULTS as e:  # exception-ok: network boundary to the node; a failed prewarm leaves the model for the first request
            log.warning("prewarm %s on %s failed: %s", m, node.name, e)
        finally:
            node.finish_load(m)
    await poll_node(node)
    if node.state == "busy" and state.CFG.unload_on_busy and not node.quiet(time.time()):
        # became busy during loading (race with unload_on_busy): evict immediately; not if quiet began meanwhile
        log.info("prewarm on %s: node went busy while loading, unloading again", node.name)
        await unload_big_models(node)


PREWARM_LOAD_WAIT_S = 300   # as long as an Ollama prewarm may take (/api/generate timeout above)


async def prewarm_single_model(node, model, ctx, reason):
    """Prewarm one model on a server that loads single models (router 0.66.0, ADR-0187): /models/load, then wait until the
    agent reports it loaded before the next one, as Ollama's /api/generate does - the plan's models then never load side by
    side. The load claim (announce_load) keeps a load from looking like foreign memory, as for Ollama. The context is the
    server's own (ADR-0167), so the journal entry names none. A model the server put to sleep stays asleep (wake=False):
    the server freed it on purpose and reloads it for the next request."""
    node.announce_load(model, ctx)
    try:
        ok = await llama_server.load_and_wait(node, model, PREWARM_LOAD_WAIT_S, wake=False)
    finally:   # also when the task is cancelled
        node.finish_load(model)
    if not ok:
        log.info("prewarm %s on %s: not loaded (llama-server: asleep, refused or not in time)", model, node.name)
        return
    log.info("prewarm %s on %s (%s, llama-server)", model, node.name, reason)
    state.remember({"event": "prewarm", "node": node.name, "model": model, "reason": reason, "api": llama_server.API})


def _named(models):
    """Entries from an agent report that look like Ollama's own (dict with name); everything else is dropped."""
    return [m for m in models if isinstance(m, dict) and isinstance(m.get("name"), str)]


POWER_STATES = {"suspending": "asleep", "resumed": "awake"}


def note_power(node, power, now, via):
    """Record a power change as a fact (journal event `power`), only when it changes."""
    if node.power == power:
        return
    node.power, node.power_since = power, now
    log.info("node %s: %s (%s)", node.name, power, via)
    state.remember({"event": "power", "node": node.name, "state": power, "via": via})


def apply_power(node, msg, now):
    """Sleep or wake-up notice from the agent (Agent >= 0.24.0, frame POWER). Before, the router only saw a ping
    timeout about a minute after the machine went to sleep, and short standby wake-ups looked like a flapping tunnel
    (a desktop node, 2026-10-23). A suspend takes the node out of routing at once; a wake-up waits for the next heartbeat."""
    if not isinstance(msg, dict) or msg.get("state") not in POWER_STATES:
        log.warning("node %s: power notice from the agent without a known state - dropped", node.name)
        return
    power = POWER_STATES[msg["state"]]
    note_power(node, power, now, str(msg.get("via") or "agent")[:40])
    if power == "asleep":
        node.go_offline("asleep (agent reported suspend)")


def apply_ollama_push(node, msg, now):
    """Ollama state from the agent (Agent >= 0.14.0, frame OLLAMA): immediately on change and at most every 30 s.
    While the report is fresh, the router does not poll this node. `up: false` is the agent's explicit report that its Ollama is not responding - the router no longer needs to infer this from failed requests."""
    if not isinstance(msg, dict) or not isinstance(msg.get("up"), bool):
        node.ollama_push_ts = 0.0   # Useless report: poll again until the next valid one, do not keep the last one
        log.warning("node %s: Ollama state from the agent without 'up' - dropped, the router polls", node.name)
        return
    # Agent 0.14.0 sent a never-set empty list as null (Go: nil-Slice) - equivalent to []. From 0.14.1 always [].
    tags = [] if msg.get("tags") is None else msg.get("tags")
    ps = [] if msg.get("ps") is None else msg.get("ps")
    if msg["up"] and not (isinstance(tags, list) and isinstance(ps, list)):
        node.ollama_push_ts = 0.0
        log.warning("node %s: Ollama state from the agent without valid tags/ps - dropped, the router polls", node.name)
        return
    node.ollama_push_ts = now
    if not msg["up"]:
        node.ollama_push_error = str(msg.get("error") or "?")[:200]
        node.model_load_api = ""
        if node.state != "offline":
            node.go_offline(f"Ollama not answering according to the agent: {node.ollama_push_error}")
        return
    node.ollama_push_error = None
    # OpenAI-compatible upstream (agent >= 0.22.0): "held" = stopped to free the GPU, "starting" = loading again
    us = msg.get("upstream_state")
    node.upstream_state = us if us in (openai_node.HELD, openai_node.STARTING) else ""
    # Standby Ollama in place of the held server (agent >= 0.23.0): until the release the node is an Ollama node
    serving = openai_node.SERVING_OLLAMA if msg.get("serving") == openai_node.SERVING_OLLAMA else ""
    if serving != node.upstream_serving:
        log.info("node %s: %s", node.name, "standby Ollama serves while the server is held" if serving
                 else "standby Ollama no longer serves")
        state.remember({"event": "upstream_standby", "node": node.name, "serving": serving or None})
        state.mqtt_dirty()
        node.standby_prewarmed = False
    node.upstream_serving = serving
    # Agent >= 0.26.0: it keeps the held server from starting and says why (RAM in use + the server's need over its limit)
    blocked = msg.get("upstream_blocked") if isinstance(msg.get("upstream_blocked"), dict) else None
    if bool(blocked) != bool(node.upstream_blocked):
        if blocked:
            log.warning("node %s: agent keeps the server held - %s: needs %s GiB, %s of %s GiB RAM available (limit %s %%)",
                        node.name, blocked.get("reason"), blocked.get("need_gib"), blocked.get("ram_available_gib"),
                        blocked.get("ram_total_gib"), blocked.get("limit_percent"))
        else:
            log.info("node %s: the server may start again (no longer blocked)", node.name)
        state.remember({"event": "upstream_blocked", "node": node.name, "blocked": blocked})
        state.mqtt_dirty()
    node.upstream_blocked = blocked
    # Agent >= 0.44.0 (ADR-0187): the answering server loads and unloads single models with this API (llama-server in router
    # mode). Only a value the router knows counts; anything else is no such server.
    mla = nodes.model_load_llama_server if msg.get("model_load_api") == nodes.model_load_llama_server else ""
    if mla != node.model_load_api:
        log.info("node %s: %s", node.name, f"the server loads and unloads single models ({mla})" if mla
                 else "the server no longer loads single models on request")
        state.remember({"event": "model_load_api", "node": node.name, "api": mla or None})
        state.mqtt_dirty()
    node.model_load_api = mla
    apply_ollama_state(node, _named(tags), _named(ps), now, source=f"agent report (rev {msg.get('rev')})")


async def poll_loop():
    while True:
        now = time.time()
        # Do not query nodes whose agent reports Ollama state fresh; continue polling older agents and static nodes
        await asyncio.gather(*(poll_node(n) for n in state.NODES.values() if not n.ollama_push_active(now)), return_exceptions=True)
        await asyncio.sleep(state.CFG.poll_s)


def residency_check(node, now):
    """Prewarm rank-1 again if a foreign model evicted it and it has been unused for `residency_idle_s`.

    Why: "warm first" picks the first tier with a WARM node. If a specific request (e.g., glm)
    evicts the rank-1 model on the main node, the fallback tier on the other node is warm and wins permanently -
    there is no state change to trigger prewarm. Once every language and
    standard request ran on gpu-laptop/gemma4:12b (69 vs 214 tok/s) until someone manually restored qwen.
    Foreign model = loaded, but not a rank-1 model of any role. Rank-1 models among themselves (coder evicts
    qwen) are not a case for this rule: it would just load back and forth. No ping-pong with the evictor: as long as
    it is used via the router, it stays. Nothing loaded = matter for prewarm on_free/on_online."""
    cfg = state.CFG
    if node.state != "free":
        node.free_since = 0.0
        return
    node.free_since = node.free_since or now
    if not cfg.residency_idle_s or node.inflight or node.loading or not node.gpu_known(now) or not node.loaded:
        return
    # Same wait time as prewarm on_free: a briefly paused game should not lose VRAM immediately
    if now - node.free_since < cfg.prewarm_free_delay or now - node.last_residency < cfg.residency_check_s:
        return
    node.last_residency = now
    rank1 = []
    for r in cfg.roles.values():
        t = r["tiers"][0]
        if t["model"] in node.models and not any(node.same_blob(t["model"], m) for m, _ in rank1):
            if node.serves_openai(t["model"]) and not openai_node.server_allowed(node, now):
                continue   # 0.16.0: outside the window the server's model is no rank-1 model to bring back
            rank1.append((t["model"], t["num_ctx"]))
    if not rank1:
        return
    displacers = [m for m in node.loaded if not any(node.same_blob(m, r) for r, _ in rank1)]
    missing = [(m, ctx) for m, ctx in rank1 if not node.is_loaded(m)]
    if not displacers or not missing:
        return
    if any(now - t < cfg.residency_idle_s for used, t in node.last_used.items() if any(node.same_blob(used, d) for d in displacers)):
        return
    # Only if a missing rank-1 model would actually fit next to the loaded rank-1 models; otherwise
    # prewarm would load nothing anyway and we would report the same thing every minute.
    # Coarse pre-check on the empty node (nodes.empty_room_gib: card or main memory), without baseline and foreign VRAM:
    # prewarm checks those
    room = nodes.empty_room_gib(node, "free") - sum(node.loaded_size(m) for m, _ in rank1 if node.is_loaded(m))
    if not any(cfg.need_gib(m, ctx, node) <= room for m, ctx in missing):
        return
    if node.quiet(now):
        # 0.21.0 (ADR-0061): the "displacer" is the measured model; once per residency_check_s
        log.info("node %s quiet (%s): rank 1 %s missing next to %s -> no residency prewarm", node.name, node.quiet_reason,
                 ", ".join(m for m, _ in missing), ", ".join(displacers))
        return
    log.info("node %s: rank 1 %s displaced by %s, unused for >%ds -> prewarm", node.name,
             ", ".join(m for m, _ in missing), ", ".join(displacers), int(cfg.residency_idle_s))
    state.spawn(prewarm(node, 0, "residency"))


WINDOW_ORDER_GAP_S = 30   # one window order per node at most this often (the agent ignores repeats anyway)
# 0.29.1: how long a hold counts as under way while the agent still reports the server answering. The agent reports the
# hold before it stops the server (seconds); its stop waits at most 30 s. After that the report decides: the agent may have
# restarted and started the server unheld to learn it (without upstream.json), or the order was lost with the connection.
HOLD_REPORT_GRACE_S = 60


def upstream_window_check(node, now):
    """Router 0.16.0 (modes.upstream_window): an OpenAI-compatible server such as Strata takes most of the card, so it runs
    only in the window (nights) or on request. Outside the window a server idle for idle_hold_s is held and the standby
    Ollama serves; inside it a held server is released once the node is free and the standby has been idle as long, so a
    deliberate standby request at night does not ping-pong. A request for the server's model starts it at any time."""
    w = state.CFG.upstream_window
    if not w["enabled"] or not node.can_switch_to_standby or node.state == "offline" or node.inflight:
        return
    if now - node.window_order_at < WINDOW_ORDER_GAP_S:
        return
    inside = openai_node.server_allowed(node, now)
    idle_s = w["idle_hold_s"]
    if inside:
        standby_used = [t for m, t in node.last_used.items() if not node.serves_openai(m)]
        # 0.16.3: "held" is the agent's report, not the router's memory of its last order - that is empty after a router
        # restart, and the window then never released the server (2026-10-24, deploy at 00:22 before a 01:00 window)
        held = node.upstream_state == openai_node.HELD or node.upstream_serving == openai_node.SERVING_OLLAMA
        if (node.state == "free" and held and not node.upstream_blocked
                and not (standby_used and now - max(standby_used) < idle_s)):
            node.window_order_at = now
            state.spawn(openai_node.order(node, "release", "night window"))
        return
    if node.upstream_serving == openai_node.SERVING_OLLAMA:
        # 0.16.1: the hold leaves the standby empty, and neither trigger fills it: prewarm runs on online/free, residency
        # only when something is loaded. The first request of the day then loaded its model cold. Prewarm once per hold.
        if node.state == "free" and not node.loaded and not node.loading and not node.standby_prewarmed:
            node.standby_prewarmed = True
            state.spawn(prewarm(node, 0, "standby", since=node.free_at))
        return
    # 0.29.1: a hold counts as under way only for HOLD_REPORT_GRACE_S after it was sent. Before, the router's memory of its
    # last order "hold" kept it from ever holding again: an agent that restarted without upstream.json started the server
    # unheld to learn it, reported it answering, and it kept running idle for hours (2026-11-13, 74 % RAM). As in 0.16.3
    # above, the agent's report decides, not the router's memory of its order.
    hold_under_way = node.upstream_order == "hold" and now - node.upstream_order_at < HOLD_REPORT_GRACE_S
    if not node.speaks_openai or hold_under_way or node.upstream_state:
        return   # the standby already serves, a hold is under way, or the server is still starting
    server_used = [t for m, t in node.last_used.items() if node.serves_openai(m)]
    if server_used and now - max(server_used) < idle_s:
        return
    node.window_order_at = now
    state.spawn(openai_node.order(node, "hold", "outside the night window"))


async def tick_loop():
    """Re-evaluates between polls so Sustain/Exit windows expire even without new data; saves perf.json delayed."""
    while True:
        now = time.time()
        grants.expire(now)   # ADR-0173: temporary client grants end at until
        for n in state.NODES.values():
            quiet.expire(n, now)
            evaluate(n, now)
            residency_check(n, now)
            busy_unload_check(n, now)
            upstream_window_check(n, now)
        if state.PERF_DIRTY[0] and now - state.PERF_DIRTY[0] >= 10:
            state.PERF_DIRTY[0] = 0.0
            await asyncio.to_thread(perf.perf_save)   # File writes not in the event loop
        if state.USAGE_DIRTY[0] and now - state.USAGE_DIRTY[0] >= 10:
            state.USAGE_DIRTY[0] = 0.0
            from . import metrics
            await asyncio.to_thread(metrics.usage_save)
        if state.METRICS_DIRTY[0] and now - state.METRICS_DIRTY[0] >= 60:   # metrics.METRICS_SAVE_S; counters survive deploys
            state.METRICS_DIRTY[0] = 0.0
            from . import metrics
            await asyncio.to_thread(metrics.metrics_save)
        if state.REG is not None:
            state.REG.maybe_save(now)
        deletion_journal.retry(now)   # ADR-0200: deletions waiting for a writable journal, every RETRY_S
        await asyncio.sleep(1)


async def handle_heartbeat(request):
    """Heartbeat injection with token: sets GPU facts for a known node, as the agent does via the tunnel.
    No agent path anymore (agent HTTP heartbeat removed since 0.9.1), but a lever for tests and diagnostics;
    disabled without router.heartbeat_token. Only heartbeat_token opens it, never a node's own proxy token (ADR-0196), and it
    is compared in constant time."""
    if not state.CFG.heartbeat_token:
        return web.json_response({"error": "heartbeat injection is off (router.heartbeat_token not set)"}, status=410)
    if not auth.token_matches(request.headers.get("X-Router-Token", ""), state.CFG.heartbeat_token):
        return web.json_response({"error": "bad token"}, status=401)
    name = request.match_info["node"]
    node = state.NODES.get(name)
    if node is None:
        return web.json_response({"error": f"unknown node {name}"}, status=404)
    b = await read_json(request)
    if not isinstance(b, dict):
        return web.json_response({"error": "invalid json"}, status=400)
    apply_heartbeat(node, b, time.time())
    return web.json_response(hb_ack(node))


def note_game_memory(node, b, now):
    """Agent >= 0.17.0 reports a running game and RAM as a fact (the project's rule: report state instead of guessing
    from side effects). Trigger 2026-10-04: Diablo IV + qwen3.8@196k -> RAM 94 %, free commit 1.8 GB, ~900 Hard
    Faults/s; the node stayed free because Diablo got little VRAM (no foreign VRAM) and the router didn't know RAM.
    If a block is missing, the agent doesn't report it (older, Linux without game detection): then old behavior remains."""
    g = b.get("game")
    # Agent >= 0.36.0 reports enabled: false when game detection is switched off (game.enabled, ADR-0103): like a platform
    # without detection, nothing is known about games there.
    if isinstance(g, dict) and g.get("supported", True) and g.get("enabled", True) is not False:
        was = bool((node.game or {}).get("running"))
        node.game = {k: g.get(k) for k in ("running", "name", "via", "since", "procs", "gpu_dedicated_mib", "gpu_shared_mib", "gpu_pct")
                     if g.get(k) is not None}
        if node.game.get("via") == GAME_VIA_BEFORE_0_36:   # agents before 0.36.0 send the German "pfad" (ADR-0103)
            node.game["via"] = "path"
        running = bool(g.get("running"))
        if running and node.game_since is None:
            node.game_since = now
        elif not running:
            node.game_since = None
            node.game_heavy, node.game_heavy_why = False, ""
        if running != was:
            log.info("node %s: game %s%s", node.name, "running" if running else "ended", f" ({g.get('name')})" if running else "")
            state.remember({"event": "game", "node": node.name, "running": running, "name": g.get("name") if running else None})
            state.mqtt_dirty()
    elif g is None or (isinstance(g, dict) and g.get("enabled", True) is False):
        node.game, node.game_since = None, None
        node.game_heavy, node.game_heavy_why = False, ""
    m = b.get("memory")
    if not isinstance(m, dict):
        node.memory, node.mem_low_count, node.mem_pressure = None, 0, False
        return
    node.memory = {k: m.get(k) for k in ("ram_available_gib", "commit_free_gib", "ram_total_gib", "commit_limit_gib") if m.get(k) is not None}
    limit = state.CFG.memory_pressure["min_free_gib"]
    low = any(isinstance(m.get(k), (int, float)) and m[k] < limit for k in ("ram_available_gib", "commit_free_gib"))
    node.mem_low_count = node.mem_low_count + 1 if low else 0
    pressure = node.mem_low_count >= state.CFG.memory_pressure["polls"]
    if pressure != node.mem_pressure:
        node.mem_pressure = pressure
        log.info("node %s: memory pressure %s (RAM free %s GiB, commit free %s GiB, limit %s GiB)", node.name,
                 "begins" if pressure else "over", m.get("ram_available_gib"), m.get("commit_free_gib"), limit)
        state.remember({"event": "memory_pressure", "node": node.name, "on": pressure, "ram_available_gib": m.get("ram_available_gib"),
                        "commit_free_gib": m.get("commit_free_gib")})
        state.mqtt_dirty()


ROUTE_REASONS = ("", "unreachable", "unhealthy", "starting", "selftest_failed")


def route_health(raw):
    """Heartbeat field `routes` -> {name: {"up": bool, "reason": str}}. Only real booleans count as up; an unknown
    reason becomes "unhealthy" (agent is newer than router), an entry without mapping is dropped."""
    if not isinstance(raw, dict):
        return {}
    out = {}
    for name, r in raw.items():
        if not isinstance(name, str) or not isinstance(r, dict):
            continue
        up = r.get("up") is True
        reason = r.get("reason") if r.get("reason") in ROUTE_REASONS else "unhealthy"
        out[name] = {"up": up, "reason": "" if up else (reason or "unhealthy")}
        service = route_service(r.get("service"))
        if service is not None:
            out[name]["service"] = service
    return out


SERVICE_KIND_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
SERVICE_COMPAT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:+-]{0,63}$")


def route_service(raw):
    """A route's declared service (agent 0.43.0, ADR-0184) -> {"kind", "compat"}, or None when absent or outside the schema
    (then the route is no service; services.node_block names it service_undeclared)."""
    if not isinstance(raw, dict):
        return None
    kind, compat = raw.get("kind"), raw.get("compat")
    if not isinstance(kind, str) or not isinstance(compat, str) or not SERVICE_KIND_RE.match(kind) \
            or not SERVICE_COMPAT_RE.match(compat):
        return None
    return {"kind": kind, "compat": compat}


def hb_ack(node):
    """Response to a heartbeat (HTTP and tunnel): router's verdict plus whether it respects this node's GPU guard."""
    return {"state": node.state, "busy_reason": node.busy_reason,
            "gpu_guard_ack": bool(state.CFG.gpu_guard["enabled"] and node.guard_policy)}


MAX_VRAM_MIB = 1 << 22                # 4 TiB: more VRAM than any card has; a larger number is not a measurement
VRAM_SLACK_MIB = 256                  # free VRAM may exceed the total by rounding and driver bookkeeping, not by more
IMPLAUSIBLE_LOG_EVERY_S = 600         # one log line per node about dropped values in this time


def _mib(value):
    """A VRAM amount from an agent: a finite, non-negative number within MAX_VRAM_MIB, else None (not a measurement)."""
    if type(value) not in (int, float) or value != value or not 0 <= value <= MAX_VRAM_MIB:
        return None
    return value


def plausible_gpu_facts(b):
    """The GPU numbers of a heartbeat as the router may use them (ADR-0137): each within the heartbeat schema's range
    (gpu_util_pct 0-100, VRAM amounts >= 0 and below MAX_VRAM_MIB), and free VRAM and the Ollama process not above the
    total: those two give a node room, so a larger number would attract requests it cannot take. Used VRAM above the total
    only makes the node look busier (the end-to-end suite uses it to simulate foreign load) and is kept. A value outside is
    dropped (None = unknown, as for a node without GPU). Returns (facts, dropped field names)."""
    dropped = []
    util = b.get("gpu_util_pct")
    if util is not None and (type(util) not in (int, float) or util != util or not 0 <= util <= 100):
        dropped.append("gpu_util_pct")
        util = None
    facts = {"gpu_util_pct": util}
    for key in ("vram_total_mib", "vram_used_mib", "vram_free_mib", "ollama_proc_mib"):
        raw = b.get(key)
        facts[key] = _mib(raw)
        if raw is not None and facts[key] is None:
            dropped.append(key)
    total = facts["vram_total_mib"]
    if total is not None:
        for key in ("vram_free_mib", "ollama_proc_mib"):
            if facts[key] is not None and facts[key] > total + VRAM_SLACK_MIB:
                facts[key] = None
                dropped.append(key)
    children = b.get("children_vram_mib")
    if isinstance(children, dict):
        kept = {k: v for k, v in children.items() if isinstance(k, str) and _mib(v) is not None}
        if len(kept) != len(children):
            dropped.append("children_vram_mib")
        facts["children_vram_mib"] = kept
    else:
        facts["children_vram_mib"] = None
    return facts, dropped


def note_implausible_ps(node, dropped, now):
    """ADR-0161: /api/ps numbers the router did not use (plausible_ps), {model: [field, ...]}, as a fact on the node:
    node.implausible_ps lists "ps.<field>" (the node view adds them to implausible_fields); one log line names the models
    at most every IMPLAUSIBLE_LOG_EVERY_S."""
    node.implausible_ps = sorted({f"ps.{k}" for keys in dropped.values() for k in keys})
    if dropped and now - node.implausible_ps_logged >= IMPLAUSIBLE_LOG_EVERY_S:
        node.implausible_ps_logged = now
        log.warning("node %s: /api/ps values out of range ignored: %s", node.name,
                    "; ".join(f"{m} {','.join(k)}" for m, k in sorted(dropped.items())))


# ADR-0162: the Ollama settings an agent (>= 0.39.0) reports from the environment it starts its Ollama child with. A
# fixed list, never the whole environment; the heartbeat schema lists the same names (additionalProperties false).
OLLAMA_ENV_NAMES = ("OLLAMA_NUM_PARALLEL", "OLLAMA_KV_CACHE_TYPE", "OLLAMA_FLASH_ATTENTION", "OLLAMA_CONTEXT_LENGTH")
OLLAMA_ENV_MAX_LEN = 64             # the agent cuts a longer value to this many characters (heartbeat schema maxLength)


def note_ollama_env(node, b):
    """Agent >= 0.39.0 (ADR-0162): the runtime settings of the node's Ollama child as a fact, {name: value} with names
    from OLLAMA_ENV_NAMES; a name that is not set is absent ({} = none set, Ollama's defaults). Absent block = the agent
    cannot tell (older agent, Ollama not its child or not started yet): node.ollama_env None. A name outside the list or
    a value that is not a short printable string is dropped and named like an implausible GPU number (ADR-0137).
    Returns the dropped field names."""
    env = b.get("ollama_env")
    if env is None:
        node.ollama_env = None
        return []
    if not isinstance(env, dict):
        node.ollama_env = None
        return ["ollama_env"]
    kept = {k: v for k, v in env.items()
            if k in OLLAMA_ENV_NAMES and isinstance(v, str) and len(v) <= OLLAMA_ENV_MAX_LEN and v.isprintable()}
    node.ollama_env = dict(sorted(kept.items()))
    return [] if len(kept) == len(env) else ["ollama_env"]


# ADR-0172: the declared profile of a node's OpenAI-compatible server, as an agent (>= 0.40.0) reports it. The agent
# refuses at load what looks like a secret, a path or an address; the router checks the same rules again (heartbeat schema
# $defs/upstream_profile) and keeps only what follows them.
PROFILE_MAX_VALUE_LEN = 64
PROFILE_MAX_NAME_LEN = 48
PROFILE_MAX_ARGS = 16
PROFILE_VALUE_RE = re.compile(r"[A-Za-z0-9._,:+=*-]*")      # no slash, backslash, space or quote: no path, URL or address
PROFILE_SECRET_RUN_RE = re.compile(r"[A-Za-z0-9]{25,}")    # a run this long looks like a key or a token
PROFILE_NAME_RE = re.compile(r"--?[A-Za-z][A-Za-z0-9._-]*")
PROFILE_DIGEST_RE = re.compile(r"[0-9a-f]{16}")
PROFILE_SECRET_NAME_PARTS = ("token", "secret", "passw", "apikey", "api-key", "api_key", "auth", "credential", "cookie", "bearer")
PROFILE_UNSAFE_NAME_WORDS = frozenset({"key", "keys", "keyfile", "keystore", "pass", "cert", "certs", "certfile", "cafile",
                                       "host", "hostname", "addr", "address", "url", "uri", "endpoint", "path", "file",
                                       "filename", "filepath", "logfile", "dir", "logdir", "folder"})
PROFILE_FIELDS = ("label", "args", "digest")


def profile_value_ok(v):
    """A label or argument value that may be shown (ADR-0172): a short string of setting characters, nothing secret-shaped."""
    return (isinstance(v, str) and len(v) <= PROFILE_MAX_VALUE_LEN and PROFILE_VALUE_RE.fullmatch(v) is not None
            and PROFILE_SECRET_RUN_RE.search(v) is None)


def profile_name_ok(name):
    """A start argument's name the agent may list (ADR-0172): -x or --name, not naming a secret, a path or an address."""
    if not (isinstance(name, str) and len(name) <= PROFILE_MAX_NAME_LEN and PROFILE_NAME_RE.fullmatch(name)):
        return False
    lower = name.lower()
    if any(part in lower for part in PROFILE_SECRET_NAME_PARTS):
        return False
    return not any(w in PROFILE_UNSAFE_NAME_WORDS for w in re.split(r"[-_.]", lower))


def note_upstream_profile(node, b):
    """Agent >= 0.40.0 (ADR-0172): the configuration the node's OpenAI-compatible server was last started with, as far
    as the operator declared it: {"label", "args": {name: value or None}, "digest"}, each part absent when not reported.
    Absent block = the agent reports none (older agent, no tunnel.upstream_profile, server not started yet):
    node.upstream_profile None. A part that breaks the agent's rules (a secret-looking, overlong, non-printable or
    path-like value, a name that is not an option or names a secret, path or address, more than PROFILE_MAX_ARGS
    arguments, a digest that is not 16 hex characters, an unknown field, a wrong type) is dropped and named like an
    implausible GPU number (ADR-0137). Returns the dropped field names."""
    p = b.get("upstream_profile")
    if p is None:
        node.upstream_profile = None
        return []
    if not isinstance(p, dict):
        node.upstream_profile = None
        return ["upstream_profile"]
    kept, dropped = {}, set(p) - set(PROFILE_FIELDS)
    label, args, digest = p.get("label"), p.get("args"), p.get("digest")
    if label is not None:
        if isinstance(label, str) and label and profile_value_ok(label):
            kept["label"] = label
        else:
            dropped.add("label")
    if args is not None:
        good = ({k: v for k, v in args.items() if profile_name_ok(k) and (v is None or profile_value_ok(v))}
                if isinstance(args, dict) and len(args) <= PROFILE_MAX_ARGS else {})
        if good:
            kept["args"] = dict(sorted(good.items()))
        if not isinstance(args, dict) or len(good) != len(args):
            dropped.add("args")
    if digest is not None:
        if isinstance(digest, str) and PROFILE_DIGEST_RE.fullmatch(digest):
            kept["digest"] = digest
        else:
            dropped.add("digest")
    node.upstream_profile = kept
    return ["upstream_profile"] if dropped else []


def note_env_posture(node):
    """ADR-0162, ADR-0209: the posture findings of the node's reported Ollama settings against the configured role tiers
    and of the key exchange its tunnel reports (posture.node_findings), as a fact on the node for its view. A finding
    that is new or changed is logged once, like the posture lines at the start; the configuration can change in between,
    so the check runs with every heartbeat."""
    found = posture.node_findings(state.CFG, {node.name: {"ollama_env": node.ollama_env, "models": node.models,
                                                          "tunnel_key_exchange": node.tunnel_key_exchange}})
    before = {f.line() for f in node.env_findings}
    for f in found:
        if f.line() not in before:
            log.warning("posture %s", f.line())
    if before and not found:
        log.info("posture: node %s: no finding on its Ollama settings or its tunnel any more", node.name)
    node.env_findings = found


MAX_RUNNERS = 256                   # the agent lists at most this many processes of a job (heartbeat schema)


def note_ollama_runners(node, b):
    """Agent >= 0.37.0 (ADR-0148): Ollama's runner processes on the node as a fact, {"count", "private_mib"}. count 0 =
    no runner lives, so an unloaded model's main memory is released. Absent = the agent cannot tell (older agent, Ollama
    not its child or not running, not Windows): node.ollama_runners None. A block outside the schema's range is dropped
    like an implausible GPU number (ADR-0137): unknown, never a guessed 0. Returns the dropped field names."""
    r = b.get("ollama_runners")
    if r is None:
        node.ollama_runners = None
        return []
    count, private = (r.get("count"), r.get("private_mib")) if isinstance(r, dict) else (None, None)
    if type(count) is not int or not 0 <= count <= MAX_RUNNERS or type(private) is not int or _mib(private) is None:
        node.ollama_runners = None
        return ["ollama_runners"]
    node.ollama_runners = {"count": count, "private_mib": private}
    return []


MISMATCH_HEARTBEATS = 3             # consecutive heartbeats before a contradiction counts (ADR-0142)
FREE_VRAM_SLACK_GIB = 1.0           # rounding, driver bookkeeping and the CUDA context next to the loaded models
IDLE_UTIL_PCT = 2                   # "GPU idle": at most this utilisation


def report_contradictions(node, now):
    """What an approved agent's latest report contradicts (ADR-0142): {kind: params}. free_vram: more free VRAM than the
    card can have next to the models the same agent reports loaded (only when they fit the reported card, so a second
    GPU does not count). gpu_idle: GPU utilisation at about zero while the router is receiving generated output from
    this node (its own observation, not the agent's)."""
    found = {}
    total, free = node.vram_total_reported_gib, node.vram_free_gib
    loaded = sum(node.loaded.values()) if node.loaded else 0.0
    if total and free is not None and 0 < loaded <= total and free > total - loaded + FREE_VRAM_SLACK_GIB:
        found["free_vram"] = {"free": round(free, 1), "loaded": round(loaded, 1), "room": round(max(0.0, total - loaded), 1)}
    window = 2 * state.CFG.hb_interval_s + 2
    if node.gpu_present is not False and node.gpu_util is not None and node.gpu_util <= IDLE_UTIL_PCT \
            and node.last_output_at and now - node.last_output_at <= window:
        found["gpu_idle"] = {"util": node.gpu_util}
    return found


def note_report_contradictions(node, now):
    """Count contradictions over consecutive heartbeats; one that persists for MISMATCH_HEARTBEATS becomes a fact on the
    node (problem, view, metric) and one audit line; it clears when the reports agree again. Routing is not changed:
    the operator decides (revoke the node in the UI)."""
    found = report_contradictions(node, now)
    node.report_streak = {k: node.report_streak.get(k, 0) + 1 for k in found}
    for kind, params in found.items():
        if node.report_streak[kind] >= MISMATCH_HEARTBEATS and kind not in node.report_mismatch:
            node.report_mismatch[kind] = {"since": round(now), **params}
            log.warning("node %s: agent report contradicts observation (%s): %s", node.name, kind, params)
            auth.audit("agent_report_mismatch", node=node.name, kind=kind, **params)
        elif kind in node.report_mismatch:
            node.report_mismatch[kind].update(params)
    for kind in [k for k in node.report_mismatch if k not in found]:
        del node.report_mismatch[kind]
        log.info("node %s: agent report agrees again (%s)", node.name, kind)


def apply_heartbeat(node, b, now):
    """Adopt GPU facts from a heartbeat, run state machine, learn baseline."""
    node.hb_ts = now
    if isinstance(b.get("gpu_present"), bool):   # Agent >= 0.36.0 (ADR-0102): the fresher word than the registration facts
        node.gpu_present = b["gpu_present"]
    if node.power == "asleep":   # a heartbeat is the agent running again, even if its resume notice was lost
        note_power(node, "awake", now, "heartbeat")
    sm = b.get("standby_models")   # Agent >= 0.25.0 with tunnel.upstream_fallback: the standby Ollama's model store
    if isinstance(sm, list):
        node.standby_models = {m for m in sm if isinstance(m, str) and m}
    fp = b.get("ollama_tls_sha256")
    if fp and node.tls and node.tls_mode == "auto" and str(fp).lower() != node.tls_fp:
        if node.set_fingerprint(fp):
            log.info("node %s: TLS fingerprint taken from the agent (%s...)", node.name, node.tls_fp[:16])
        else:
            log.warning("node %s: invalid TLS fingerprint: %r", node.name, fp)
    facts, dropped = plausible_gpu_facts(b)   # ADR-0137: only numbers within range and consistent with the total
    dropped += note_ollama_runners(node, b)   # Agent >= 0.37.0 (ADR-0148): Ollama's runner processes and their memory
    dropped += note_ollama_env(node, b)       # Agent >= 0.39.0 (ADR-0162): runtime settings of its Ollama child
    dropped += note_upstream_profile(node, b)  # Agent >= 0.40.0 (ADR-0172): declared profile of its OpenAI-compatible server
    note_env_posture(node)
    node.implausible_fields = dropped
    if dropped and now - node.implausible_logged >= IMPLAUSIBLE_LOG_EVERY_S:
        node.implausible_logged = now
        log.warning("node %s: heartbeat values out of range ignored: %s", node.name, ", ".join(dropped))
    node.gpu_util = facts["gpu_util_pct"]
    total, used, free = facts["vram_total_mib"], facts["vram_used_mib"], facts["vram_free_mib"]
    node.vram_total_reported_gib = total / 1024 if total is not None else None
    node.vram_used_gib = used / 1024 if used is not None else None
    node.vram_free_gib = free / 1024 if free is not None else None
    op = facts["ollama_proc_mib"]
    node.ollama_proc_gib = op / 1024 if op is not None else None
    kv = facts["children_vram_mib"]   # Agent >= 0.13.0: {kind: MiB} without Ollama; if field is missing, no such children
    node.children_vram_gib = sum(kv.values()) / 1024 if kv is not None else 0.0
    note_report_contradictions(node, now)   # ADR-0142: reports against each other and against the router's observation
    note_game_memory(node, b, now)   # Agent >= 0.17.0: game and RAM as fact
    node.routes = route_health(b.get("routes"))   # Tunnel routes next to Ollama (Reranker); older agents report none
    sens = b.get("sensors")   # Agent >= 0.6.0: temperature, power, throttling, GPU-Z values (passed through unchanged)
    node.sensors = sens if isinstance(sens, dict) else None
    if isinstance(b.get("update"), dict):   # Agent >= 0.8.0: Zwischenstand eines Update-Auftrags
        agentupdate.note_report(node, b["update"], now)
    if b.get("ollama_version"):   # Agent >= 0.12.0: Ollama version fresh from node (immediately visible after an Ollama update)
        ollamaupdate.note_version(node, str(b["ollama_version"]), now, source="agent")
    if isinstance(b.get("ollama_update"), dict):   # Agent >= 0.12.0: Zwischenstand eines Ollama-Update-Auftrags
        ollamaupdate.note_report(node, b["ollama_update"], now)
    g = b.get("gpu_guard")     # Agent >= 0.7.0: GPU guard (power limit, high-load tier, warnings) - only flag next to state
    if isinstance(g, dict):
        g = nodes.guard_english(g)   # Agents before 0.20.0 report in German
        prev = node.guard or {}
        node.guard, node.guard_ts = g, now
        if g.get("state") != prev.get("state") or bool(g.get("problem")) != bool(prev.get("problem")):
            reason = g.get("reason") or ", ".join(g.get("warnings") or [])
            log.info("node %s: GPU guard %s%s%s", node.name, g.get("state"), f" ({reason})" if reason else "",
                     f" Limit {g.get('limit_w')} W" if g.get("limit_w") is not None else "")
            state.remember({"event": "gpu_guard", "node": node.name, "state": g.get("state"), "limit_w": g.get("limit_w"),
                            "problem": bool(g.get("problem")), "reason": reason})
            state.mqtt_dirty()
    if node.vram_total_reported_gib and not node.vram_total_gib:
        node.vram_total_gib = node.vram_total_reported_gib
    # Learn baseline only if Ollama holds nothing in VRAM and no request is running: then "busy" is the pure
    # Desktop baseline (plus any game, which does not lower the 24h minimum). With a loaded model,
    # busy-minus-size_vram is unreliable (overflow into Shared Memory corrupts size_vram).
    # Learn only on an idle GPU: otherwise a running game drifts into the baseline as "Desktop" (gpu-desktop had
    # 19 of 23 hourly buckets at 18.2 GiB). The filter intentionally keys off gpu_util and NOT the busy state -
    # which is derived from the baseline; that would be circular: a node with high desktop usage would stay
    # busy forever and never learn that it is its normal state.
    if (node.vram_used_gib is not None and node.ollama_vram_claimed_gib() < 0.5 and node.inflight == 0
            and node.gpu_util is not None and node.gpu_util < node.busy_util_threshold()
            and node.ps_fresh(now)):   # only with fresh /api/ps data (otherwise a loaded model counts as desktop)
        node.learn_baseline(now, node.vram_used_gib - node.children_vram_gib)   # children are already subtracted by foreign_vram_gib
    evaluate(node, now)
