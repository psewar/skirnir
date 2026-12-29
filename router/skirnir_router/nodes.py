"""A GPU node: state, VRAM accounting, baseline, and `nreq` as the sole path to its Ollama."""

import asyncio
import copy
import os
import time
from collections import Counter

from aiohttp import ClientError, Fingerprint

from . import config, state
from .common import log, tls_fingerprint

PUSH_STALE_S = 45   # Agent >= 0.14.0 reports Ollama status on every change and at least every 30 s
# Slowness watch (router 0.9.2): minimum sizes for a request's rate to reach HA. Below that the rate is mostly noise
# (a 2-token reply measured 7 tok/s on a model that generates 100; a cached prompt has only a few new tokens).
PERF_MIN_GEN_TOKENS = 20
PERF_MIN_PROMPT_TOKENS = 200   # processed (not cached) tokens; unknown when Ollama does not report the cache (ADR-0100)
RAM_SPILL_MIN_GIB = 0.05   # below this, size - size_vram is rounding, not layers in system RAM

# GPU guard: Agents before 0.20.0 report states, reasons, and field names in German (design/english-names.md). guard_english
# translates on receipt so the router only sees English names; remove once all nodes are >= 0.20.0.
# not_applicable (agent >= 0.36.0, ADR-0102): the node has no GPU, so there is nothing to guard - no problem.
GUARD_STATES = ("off", "unavailable", "normal", "high_load", "throttled", "recovery", "not_applicable")
GUARD_STATE_BEFORE_0_20 = {"aus": "off", "unverfuegbar": "unavailable", "hochlast": "high_load", "gedrosselt": "throttled",
                           "erholung": "recovery"}
GUARD_FIELD_BEFORE_0_20 = {"quelle": "source", "grund": "reason", "warnungen": "warnings", "hochlast_s": "high_load_s", "zeit": "at"}
GUARD_REASON_BEFORE_0_20 = {"abgewaehlt": "deselected"}


def guard_english(g):
    """GPU guard status of an agent with English field names and values (agents before 0.20.0 send German)."""
    out = {GUARD_FIELD_BEFORE_0_20.get(k, k): v for k, v in g.items()}
    out["state"] = GUARD_STATE_BEFORE_0_20.get(out.get("state"), out.get("state"))
    out["reason"] = GUARD_REASON_BEFORE_0_20.get(out.get("reason"), out.get("reason"))
    return out


class NodeNotReady(ClientError):
    """TLS node whose fingerprint is not yet known (no heartbeat so far)."""


def nreq(node, method, path, **kw):
    """HTTP request to a node: via the agent's tunnel if active; otherwise directly to the ollama-URL
    (TLS nodes: pinned certificate + router token). Nodes without URL and tunnel are considered unreachable."""
    if node.tunnel is not None:
        return node.tunnel.request(method, path, **kw)
    if not node.url:
        # exception-ok: nreq stands in for SESSION.request; callers handle an unreachable node as a ClientError at their network boundary
        raise NodeNotReady(f"{node.name}: no tunnel connected")
    if node.tls:
        if node.ssl is None:
            # exception-ok: nreq stands in for SESSION.request; callers handle an unreachable node as a ClientError at their network boundary
            raise NodeNotReady(f"{node.name}: TLS fingerprint unknown, waiting for a heartbeat")
        token = node.proxy_token()
        if token is None:
            # exception-ok: nreq stands in for SESSION.request; callers handle an unreachable node as a ClientError at their network boundary
            raise NodeNotReady(f"{node.name}: proxy token {node.proxy_token_env} is not set")
        kw["ssl"] = node.ssl
        h = dict(kw.get("headers") or {})
        if token:   # the agent's TLS front-end (ollama_proxy) compares it with its router.token
            h["X-Router-Token"] = token
        kw["headers"] = h
    return state.SESSION.request(method, node.url + path, **kw)


def empty_room_gib(node, reserve_for):
    """What a model set may take on the empty node: its capacity (the card, or main memory on a node without a GPU,
    ADR-0102) minus the reserve for state `reserve_for` (Node.reserve_gib). The base of every budget that does not start
    from measured free memory: budget_gib without a fresh report, the residency room (poll.residency_check) and the
    empty-node fit in scheduler.assess and scheduler.role_possible_when_free (ADR-0108). A function rather than a method, so
    scheduler test doubles need only capacity_gib and reserve_gib."""
    return node.capacity_gib() - node.reserve_gib(reserve_for)


# Whose failure a failed attempt is (router 0.79.0, ADR-0219): the node's (connection, timeout, tunnel, a server-wide
# status, a stream that stops) or the model's (the node's server answered the request with an error status of its own).
NODE, MODEL = "node", "model"
# 502, 503 and 504 speak for the whole server: a gateway that could not reach it or a server that is unavailable as a
# whole (RFC 9110, 15.6.3-15.6.5). Every other error status the server answers with is about the request it got.
SERVER_WIDE_STATUSES = frozenset({502, 503, 504})


def failure_scope(status):
    """Whose failure an HTTP error status before the first byte is (ADR-0219): the node answered, so it and the way to
    it work, and the status belongs to the model the request named - except the server-wide ones."""
    return NODE if status in SERVER_WIDE_STATUSES else MODEL


class Breaker:
    """Circuit breaker per target (stage 3): closed -> open after `failures` errors in window -> after open_s half_open with exactly
    one probe. Shared for Node and CloudTarget (both carry name, inflight, breaker, breaker_fails, breaker_until) and, since
    router 0.79.0, ModelBreaker for one model on one node (ADR-0219). breaker_label and breaker_entry name what it guards
    in the log and the journal."""

    def breaker_label(self):
        return self.name

    def breaker_entry(self, state_):
        return {"event": "breaker", "node": self.name, "state": state_}

    def breaker_would_allow(self, now):
        """Pure view without state change (HA view, /metrics): is a request allowed now?"""
        if self.breaker == "closed":
            return True
        if self.breaker == "open" and now < self.breaker_until:
            return False
        return self.inflight == 0

    def breaker_probe(self, now):
        """The breaker's only time-driven transition: once open_s is over, open -> half_open (one probe), with log and
        journal entry. The selection itself is pure (scheduler.assess reads breaker_would_allow, which already lets an
        expired open breaker through); the caller runs scheduler.probe_breakers before a selection, so the target is
        ranked with its probe penalty as before (ADR-0108)."""
        if self.breaker == "open" and now >= self.breaker_until:
            self.breaker = "half_open"
            log.info("%s: breaker half_open - one probe", self.breaker_label())
            state.remember(self.breaker_entry("half_open"))

    def breaker_fail(self, now, why, at=None):
        """Count one failure at `now`, or the failures at the times `at` (Node.failed counts the failures of several
        models after the fact, ADR-0219). Only failures within window_s of `now` count."""
        cfg = state.CFG.breaker
        times = [now] if at is None else list(at)
        self.breaker_fails = sorted(t for t in self.breaker_fails + times if now - t <= cfg["window_s"])
        if self.breaker == "half_open" or len(self.breaker_fails) >= cfg["failures"]:
            self.breaker, self.breaker_until, self.breaker_fails = "open", now + cfg["open_s"], []
            log.warning("%s: breaker OPEN for %.0fs (%s)", self.breaker_label(), cfg["open_s"], why)
            state.remember(dict(self.breaker_entry("open"), reason=why))

    def breaker_ok(self):
        if self.breaker != "closed":
            self.breaker = "closed"
            log.info("%s: breaker closed (probe succeeded)", self.breaker_label())
            state.remember(self.breaker_entry("closed"))
        self.breaker_fails = []

    def breaker_reset(self):
        self.breaker, self.breaker_fails, self.breaker_until = "closed", [], 0.0

    def failed(self, model, now, why, scope):
        """An attempt failed before the first byte (proxy._Relay._fail). Returns whose failure it was counted as, NODE or
        MODEL, so the request leaves out the same (ADR-0219). A target with one breaker (a cloud provider: its models
        share the account, the endpoint and the budget) counts every failure as its own; Node overrides this."""
        self.breaker_fail(now, why)
        return NODE

    def answered(self, model):
        """An attempt ended well: the breaker closes."""
        self.breaker_ok()


class ModelBreaker(Breaker):
    """Circuit breaker of one model on one node (router 0.79.0, ADR-0219), with the node's thresholds (modes.breaker).
    It counts the failures that belong to the model (failure_scope MODEL); while it is open, the selection leaves this
    model on this node out and the node's other models keep serving. Its probe in half_open is one request of the model."""

    def __init__(self, node, model):
        self.node, self.model, self.name = node, model, node.name
        self.breaker, self.breaker_fails, self.breaker_until = "closed", [], 0.0
        self.reason = ""   # the last failure's reason as the router names it (e.g. "HTTP 500"), never upstream text

    def breaker_fail(self, now, why, at=None):
        self.reason = why
        super().breaker_fail(now, why, at)

    @property
    def inflight(self):
        return self.node.inflight_models[self.model]

    def breaker_label(self):
        return f"{self.name} {self.model}"

    def breaker_entry(self, state_):
        return {"event": "model_breaker", "node": self.name, "model": self.model, "state": state_}


openai_node_serving_ollama = "ollama"   # OLLAMA frame serving (agent tunnel.upstream_fallback); openai_node.SERVING_OLLAMA
# OLLAMA frame model_load_api (agent >= 0.44.0, tunnel.upstream_api llama-server, ADR-0187): the server loads and unloads
# single models with POST /models/load and /models/unload; llama_server.API
model_load_llama_server = "llama-server"


class Node(Breaker):
    is_cloud = False   # CloudTarget (cloud.py) returns True; Proxy/Ops distinguish by this, no getattr needed

    def failed(self, model, now, why, scope):
        """An attempt of `model` failed before the first byte (ADR-0219). NODE: the node's breaker counts it, as every
        failure did before router 0.79.0. MODEL: the model's breaker counts it, the node's other models keep serving.
        Failures of two or more models within window_s with no answer of the node ending well between them speak against
        the node, not one model: then the node's breaker counts each of them, once, and the failure is the node's.
        Returns whose failure it was counted as (NODE or MODEL)."""
        if scope == NODE:
            self.breaker_fail(now, why)
            return NODE
        mb = self.model_breakers.get(model)
        if mb is None:
            mb = self.model_breakers[model] = ModelBreaker(self, model)
        mb.breaker_fail(now, why)
        window = state.CFG.breaker["window_s"]
        self.model_fails = [f for f in self.model_fails if now - f[0] <= window] + [[now, model, False]]
        models = {f[1] for f in self.model_fails}
        if len(models) < 2:
            return MODEL
        due = [f for f in self.model_fails if not f[2]]
        for f in due:
            f[2] = True
        self.breaker_fail(now, f"{why}; {len(models)} models failing", at=[f[0] for f in due])
        return NODE

    def answered(self, model):
        """An attempt of `model` ended well: the node's breaker and the model's close, and the node has answered, so
        earlier failures of other models no longer add up against it (ADR-0219)."""
        self.breaker_ok()
        mb = self.model_breakers.get(model)
        if mb is not None:
            mb.breaker_ok()
        self.model_fails = []

    def breaker_reset(self):
        """A node coming online again starts without old failures, the node's and its models' (Stage 3; ADR-0219)."""
        super().breaker_reset()
        self.model_breakers, self.model_fails = {}, []

    def model_breaker(self, model):
        """The breaker of `model` on this node (ModelBreaker), or None while the model has not failed here."""
        return self.model_breakers.get(model)

    def model_breaker_allows(self, model, now):
        """Pure view: may a request of `model` go to this node as far as the model's breaker goes (ADR-0219)?"""
        mb = self.model_breakers.get(model)
        return mb is None or mb.breaker_would_allow(now)

    def model_breakers_view(self, now):
        """{model: {state, open_s}} of the models whose breaker is not closed (open_s: seconds until the probe)."""
        return {m: {"state": mb.breaker, "open_s": round(max(0.0, mb.breaker_until - now), 1) if mb.breaker == "open" else None}
                for m, mb in sorted(self.model_breakers.items()) if mb.breaker != "closed"}

    def set_fingerprint(self, hexfp):
        """Adopt TLS fingerprint. False if not a SHA-256 fingerprint (caller reports it)."""
        fp = tls_fingerprint(hexfp)
        if fp is None:
            return False
        self.tls_fp = fp
        self.ssl = Fingerprint(bytes.fromhex(fp))
        return True

    def __init__(self, name, spec):
        self.name = name
        self.url = (spec.get("ollama") or "").rstrip("/")   # empty = node reachable only via tunnel (agent connects)
        self.tunnel = None
        # TLS node (agent front-end before Ollama): certificate pinned via SHA-256 fingerprint, no CA.
        # "auto": agent reports its certificate fingerprint in heartbeat (secured by token + LE-TLS).
        self.tls = self.url.startswith("https://")
        # Router 0.69.0 (ADR-0196): environment variable with this node's own X-Router-Token; empty = heartbeat_token
        self.proxy_token_env = spec.get("proxy_token_env") or ""
        self.ssl = None
        self.tls_fp = ""
        self.tls_mode = "auto"
        fp = spec.get("ollama_tls_fingerprint")
        if spec.get("ollama_tls_cert"):
            fp = config.cert_fingerprint(spec["ollama_tls_cert"])
        if fp:
            self.tls_mode = "fixed"
            if not self.set_fingerprint(fp):   # config.yaml validates format on load
                log.error("node %s: invalid TLS fingerprint: %r - node stays unreachable", name, fp)
        self.vram_total_gib = float(spec.get("vram_total_gib", 0))
        # Router 0.36.0 (ADR-0102): the agent reports gpu_present false when it runs without a GPU (gpu.probe). Such a node
        # computes in main memory: models are sized by the RAM the agent reports, and there is no GPU busy detection.
        # Missing = a GPU, as every agent before 0.36.0 had one.
        self.gpu_present = spec.get("gpu_present") is not False
        self.mac = spec.get("mac")
        self.wol = bool(spec.get("wol", False))   # may be woken on demand at all (name kept from the WOL-only days)
        self.waker = spec.get("waker") or "wol"   # how: built-in wol or a name from router.wakers (ADR-0117)
        self.weight = int(spec.get("weight", 1))
        self.foreign_baseline_gib = float(spec.get("foreign_vram_baseline_gib", 0))
        self.fp = None      # Fingerprint of the agent key (registered nodes)
        self.polled_ok = 0.0   # last successful poll (/api/ps known) - prerequisite for baseline learning
        self.ollama_push_ts = 0.0     # last Ollama status report by agent (frame OLLAMA); fresh = no poll
        self.ollama_push_error = None  # Reason agent reports for "Ollama not responding"
        self.reg = None     # Eintrag im Knotenregister (nodes.json)
        self.gpu = spec.get("gpu", "")
        # The agent fronts an OpenAI-compatible server instead of Ollama (agent fact upstream_api, openai_node.py)
        self.openai_upstream = spec.get("upstream_api") == "openai"
        # ... and can stop/start it on order to free the GPU (agent fact upstream_release, agent >= 0.22.0)
        self.upstream_releasable = spec.get("upstream_releasable") is True
        # ... and runs a standby Ollama while it is held (agent fact upstream_fallback, agent >= 0.23.0)
        self.upstream_fallback = spec.get("upstream_fallback") is True
        # Agent >= 0.45.0 (ADR-0209): the key exchange group its tunnel negotiated (X25519MLKEM768, X25519, ...); None =
        # the agent cannot tell. A group without ML-KEM is the posture finding tunnel_key_exchange_classical.
        self.tunnel_key_exchange = spec.get("tunnel_key_exchange")
        self.upstream_serving = ""    # agent report: "ollama" = the standby Ollama serves in place of the held server
        self.upstream_blocked = None  # agent report (>= 0.26.0): why it keeps the held server from starting, e.g. RAM
        self.upstream_state = ""      # agent report: "held" (stopped for the GPU), "starting", "" = answering
        # agent report (>= 0.44.0, ADR-0187): the answering server loads and unloads single models with this API
        # ("llama-server"); "" = it does not, or not now (held, starting, standby, single-model mode)
        self.model_load_api = ""
        self.upstream_order = ""      # last order sent: "hold" / "release" (openai_node.order)
        self.upstream_order_at = 0.0  # 0.29.1: when it was sent; after HOLD_REPORT_GRACE_S only the agent's report counts
        self.window_order_at = 0.0    # 0.16.0: last order of poll.upstream_window_check (at most one per WINDOW_ORDER_GAP_S)
        self.standby_prewarmed = False   # 0.16.1: the standby was prewarmed once since it began serving (window hold)
        # Router 0.15.0 / agent >= 0.25.0: the standby Ollama's models from its model store (heartbeat standby_models),
        # also while it is stopped - a request for one of them may hold the server (standby_switch)
        self.standby_models = set()
        # Ollama-Sicht
        self.models = set()
        self.last_known_models = set()
        self.model_details = {}          # name -> dict from /api/tags
        self.digest_of = {}              # name -> digest (alias and original share digest)
        self.loaded = {}                 # loaded name -> size_vram GiB (as reported by Ollama)
        self.loaded_digest = {}          # digest -> size_vram GiB
        self.loaded_ctx = {}             # digest -> context_length, with which the model is loaded
        self.ram_spill = {}              # loaded name -> GiB Ollama placed in system RAM (size - size_vram): runs partly on the CPU
        # Router 0.51.0 (ADR-0161): loaded name -> {"size_gib", "vram_gib", "ram_gib"} from /api/ps, each None when unknown
        self.ps_memory = {}
        self.implausible_ps = []         # /api/ps fields the router dropped as out of range ("ps.size_vram", ADR-0161)
        self.implausible_ps_logged = 0.0
        # Agent >= 0.39.0 (ADR-0162): {name: value} of the allowlisted Ollama settings its Ollama child starts with; None =
        # the agent cannot tell. env_findings: posture.node_findings for this node (logged when they change)
        self.ollama_env = None
        self.env_findings = []
        # Agent >= 0.40.0 (ADR-0172): the declared profile of the node's OpenAI-compatible server's last start, {"label",
        # "args", "digest"} as far as reported and valid; None = the agent reports none (X-Skirnir-Upstream-Profile)
        self.upstream_profile = None
        self.last_gen = None             # last warm request with enough output tokens: {"model", "tps", "ts"} (HA sensor)
        self.last_prompt = None          # last warm request with a long enough prompt: {"model", "tps", "ts"} (HA sensor)
        self.misses = 0
        self.state = "offline"
        # Agent-Sicht
        self.hb_ts = 0.0
        self.gpu_util = None
        self.implausible_fields = []   # heartbeat values the router dropped as out of range (ADR-0137)
        self.implausible_logged = 0.0  # last log line about them
        self.last_output_at = 0.0      # when the router last received generated output from this node (ADR-0142)
        self.report_streak = {}        # mismatch kind -> consecutive heartbeats showing it
        self.report_mismatch = {}      # mismatch kind -> {since, params}: reports that contradict each other or the router
        self.sensors = None   # Extra sensors from heartbeat (Agent >= 0.6.0), dict or None
        self.guard = None     # GPU-Schutz laut Agent (>= 0.7.0): state, limit_w, target_w, problem, reason, warnings (guard_english)
        self.draining_until = 0.0   # Agent update running: no new requests to this node until done
        # 0.21.0, quiet for a measurement (ADR-0061, quiet.py): until quiet_until the router neither unloads nor prewarms
        # on this node; busy detection stays on. 0.0 = not quiet. In memory only, a router restart ends it.
        self.quiet_until = 0.0
        self.quiet_since = 0.0
        self.quiet_reason = ""
        self.guard_ts = 0.0
        self.vram_free_gib = None
        self.vram_used_gib = None
        self.vram_total_reported_gib = None
        self.ollama_proc_gib = None
        self.children_vram_gib = 0.0   # Agent >= 0.13.0: Grafikspeicher seiner Kinder außer Ollama (STT per CUDA), gemeldet
        # Agent >= 0.37.0 (ADR-0148): {"count", "private_mib"} of Ollama's runner processes; None = the agent cannot tell
        self.ollama_runners = None
        # Agent >= 0.17.0: Game and RAM as fact (poll.apply_heartbeat). game None = agent does not report it
        # (too old / Linux without detection) - then only foreign VRAM and GPU load apply as before.
        self.game = None              # {"running", "name", "via", ...} from agent
        self.game_since = None        # since when router has seen the game continuously (busy only after game_sustain_s)
        # 0.8.7: does the running game need GPU? Once yes, stays yes until game ends (no flicker in menu/loading screen).
        # Without GPU requirement in report (Agent < 0.19.0, measurement failed), every game is heavy - as until 0.8.6.
        self.game_heavy = False
        self.game_heavy_why = ""      # Reason as fact for /admin/state and journal
        # Why the last prewarm was skipped, "" = none is owed: "game" (0.8.8) or "memory_pressure" (0.80.1, ADR-0221).
        # poll.evaluate makes up for it once the reason is gone and the node is still free.
        self.prewarm_skipped = ""
        # 0.14.0: sleep as a fact from the agent (frame POWER, Agent >= 0.24.0). None = never reported (older agent,
        # Linux, console mode); "asleep" from the suspend notice until the next resume notice or heartbeat.
        self.power = None             # "asleep" | "awake" | None
        self.power_since = None       # epoch seconds of the last change
        self.memory = None            # {"ram_available_gib", "commit_free_gib", ...} from agent
        self.routes = {}              # Agent tunnel routes besides Ollama: {"rerank": {"up": bool, "reason": str}}; empty = not reported
        self.mem_low_count = 0        # so many consecutive heartbeats below threshold
        self.mem_pressure = False     # Memory pressure: no cold loads, no prewarm (loaded ones keep responding)
        self.vram_last_gib = 0.0      # Ollama usage at last poll, to detect shrinkage
        self.vram_hold_gib = 0.0      # solange nvidia-smi nachzieht, gilt dieser Wert als Ollama-Belegung
        self.vram_hold_until = 0.0
        self.loading = {}             # Model -> (expected usage GiB, deadline): load triggered by router
        # Zustandsautomat
        self.hot_since = None
        self.foreign_since = None
        self.last_busy_unload = 0.0
        self.calm_since = None
        self.busy_reason = ""
        # Laufende Arbeit
        self.inflight = 0
        self.inflight_models = Counter()
        self.last_used = {}           # Model -> timestamp of last request via router (residency rule)
        self.last_residency = 0.0
        self.free_since = 0.0         # how long continuously free (driven by poll.residency_check)
        self.free_at = 0.0            # Timestamp of last switch to free; delayed prewarm applies only to "its" switch
        self.swap_pending = None      # Ollama version whose swap the router is currently releasing (ollamaupdate.release_swap)
        # Stage 3: Circuit Breaker (closed -> open after `failures` backend errors in window -> half_open after open_s:
        # one probe, success = closed, error = open again) and admission (max_inflight from policy, else default)
        self.breaker = "closed"
        self.breaker_fails = []
        self.breaker_until = 0.0
        # ADR-0219: a breaker per model that failed here (ModelBreaker), and the model failures since the node's last
        # answer that ended well, as [time, model, counted for the node] - failures of two models count for the node
        self.model_breakers = {}
        self.model_fails = []
        self.max_inflight = int(spec["max_inflight"]) if spec.get("max_inflight") else None
        # Busy thresholds per node (policy in register, 2026-09-11): a 16-GiB card where Ollama holds 8 GiB leaves
        # a game never 6 GiB of "foreign" VRAM - gpu-laptop stayed free while gaming (util 35-40 %, foreign 3.9 GiB) and gemma4 stayed
        # loaded. None = global values from modes.busy_enter.
        self.busy_util_pct = float(spec["busy_gpu_util_pct"]) if spec.get("busy_gpu_util_pct") is not None else None
        self.busy_foreign_pol = float(spec["busy_foreign_gib"]) if spec.get("busy_foreign_gib") is not None else None
        self.guard_policy = bool(spec.get("gpu_guard", True))   # Policy per node: Router respects the GPU guard status (cap, score, HA)
        self.foreign_frozen = 0.0     # fremdes VRAM beim Start eines Ladevorgangs (siehe announce_load / foreign_vram_gib)
        self.ollama_version = None    # Stage 6: Supply Chain (from /api/version, every 5 min)
        self.version_ts = 0.0
        # WOL
        self.last_wake = 0.0
        self.wake_lock = asyncio.Lock()
        self.wake_failure = None   # ADR-0200: {"waker", "kind", "reason"} of the last wake attempt that failed, None after one that worked

    def gpu_known(self, now):
        return self.hb_ts and (now - self.hb_ts) <= state.CFG.hb_stale_s

    def runners_known(self, now):
        """Ollama's runner processes from a fresh heartbeat (ADR-0148), else None: a stale count 0 must not read as
        "released" for a node whose agent stopped reporting."""
        return self.ollama_runners if self.ollama_runners is not None and self.gpu_known(now) else None

    def ollama_vram_gib(self):
        """What Ollama currently occupies: for each loaded model the measured actual occupancy at its loaded context
        (catalog `real`, since 0.3.5), else `/api/ps`. For the VRAM budget: count what actually frees up on eviction
        - with the too-small /api/ps number the router rejected a context switch of the same model
        that actually fit."""
        return self._loaded_real_gib()

    def _real_gib(self, name, ps_gib):
        """Measured occupancy of the loaded model `name`: the catalog's `real` figure at its loaded context, never less than
        what /api/ps reports (`ps_gib`); /api/ps alone for a model the catalog has not measured."""
        d = self.digest_of.get(name)
        real = state.CFG.real_gib(name, self.loaded_ctx.get(d) if d is not None else None)
        return max(ps_gib, real) if real is not None else ps_gib

    def _loaded_real_gib(self, only=None):
        """Measured occupancy summed over the loaded models, or over those for which `only(name)` holds. A plain loop on
        purpose: sum() of floats rounds differently since Python 3.12, and budgets are compared at their edges."""
        total = 0.0
        for name, ps_gib in self.loaded.items():
            if only is None or only(name):
                total += self._real_gib(name, ps_gib)
        return total

    def ollama_vram_claimed_gib(self):
        """What Ollama claims, including tail. `/api/ps` (poll) and total occupied from nvidia-smi
        (heartbeat) lag each other, in both directions: on unload /api/ps drops to zero immediately, while
        nvidia-smi still shows memory; on load nvidia-smi sees the model before it appears in /api/ps.
        Both would appear as foreign VRAM. While the tail runs, the higher value applies; once nvidia-smi
        has caught up, `foreign_vram_gib()` clamps it to 0 anyway."""
        now = time.time()
        claim = self.load_claim_gib(now)
        if now < self.vram_hold_until:
            claim = max(claim, self.vram_hold_gib)
        return max(self._loaded_real_gib(), claim)

    def hold_vram(self, now, gib):
        """Set tail: for `vram_settle_s` at least `gib` counts as Ollama occupancy."""
        if gib > 0:
            self.vram_hold_gib = max(gib, self.vram_hold_gib if now < self.vram_hold_until else 0.0)
            self.vram_hold_until = now + state.CFG.vram_settle_s

    def announce_load(self, model, ctx):
        """Router is triggering a load: expected occupancy counts as claimed immediately.
        Without this, the loading model counts as foreign VRAM - and a cold start taking longer than
        `foreign_sustain_s` would make the node busy mid-load; the safety net then unloads exactly
        the model just loaded. The claim holds UNTIL the model is in /api/ps (not just `vram_settle_s`,
        since that slow cold start is the dangerous case); `finish_load` ends it with a short tail,
        the deadline catches a lost completion.

        Expected occupancy after load, i.e. `need_gib` WITHOUT the fit margin (since 0.3.5 for measured
        models the actual nvidia-smi occupancy, else what `/api/ps` reports) - and
        NOT current occupancy plus new: Ollama evicts on load, the sum would be nearly double
        reality and would disable busy detection for the duration of the claim. If Ollama
        holds another model, `max(...)` with the `/api/ps` sum covers it."""
        if not self.loading:
            self.foreign_frozen = self.foreign_vram_gib()   # Freeze state BEFORE the claim
        real = state.CFG.real_gib(model, ctx)   # measured: without margin, else need_gib minus fit margin
        claim = real if real is not None else max(0.0, state.CFG.need_gib(model, ctx, self) - state.CFG.overhead_gib)
        self.loading[model] = (claim, time.time() + 300)

    def finish_load(self, model):
        """Load finished (also on error): convert claim to a short tail, covering the gap
        until the next /api/ps poll."""
        claim = self.loading.pop(model, None)
        if claim:
            self.hold_vram(time.time(), claim[0])

    def load_claim_gib(self, now):
        return max((gib for gib, deadline in self.loading.values() if now < deadline), default=0.0)

    def note_loaded_changed(self, now):
        """Call after each poll: if Ollama occupancy shrinks, start the tail (with actual occupancy,
        else the tail would end at the /api/ps number and the rest would briefly appear as foreign VRAM)."""
        cur = self._loaded_real_gib()
        if cur < self.vram_last_gib - 0.05:
            self.hold_vram(now, self.vram_last_gib)
        self.vram_last_gib = cur
        for m in [m for m in self.loading if self.is_loaded(m)]:
            self.finish_load(m)   # /api/ps confirms it: convert claim to a short tail

    def is_loaded(self, model):
        """Loaded = same digest, regardless of name (an alias and its base model)."""
        d = self.digest_of.get(model)
        return (d is not None and d in self.loaded_digest) or model in self.loaded

    def loaded_size(self, model):
        d = self.digest_of.get(model)
        if d is not None and d in self.loaded_digest:
            return self.loaded_digest[d]
        return self.loaded.get(model, 0.0)

    def loaded_context(self, model):
        d = self.digest_of.get(model)
        return self.loaded_ctx.get(d) if d is not None else None

    def same_blob(self, a, b):
        da, db = self.digest_of.get(a), self.digest_of.get(b)
        return a == b or (da is not None and da == db)

    def offload_gib(self, model):
        """GiB of the loaded `model` (or a loaded alias with its digest) that Ollama holds in system RAM instead of VRAM,
        from the router's latest /api/ps view (ADR-0161): the X-Skirnir-Offload header of an answer. None when the view
        does not have it loaded, does not know both sizes, or the node has no GPU (there the whole model is in main memory
        by design, ADR-0102)."""
        if not self.gpu_present:
            return None
        for name, mem in self.ps_memory.items():
            if self.same_blob(model, name):
                return mem["ram_gib"]
        return None

    def foreign_vram_gib(self):
        """VRAM not occupied by Ollama, the agent's own children, or known desktop baseline."""
        if self.vram_used_gib is None:
            return 0.0
        if self.ollama_proc_gib is not None:
            ollama = self.ollama_proc_gib
        else:
            ollama = self.ollama_vram_claimed_gib()
        # The agent's children (2026-09-30: Whisper via CUDA, 2.6 GiB) report as fact; without this they would count as game and
        # push the node over the foreign threshold - with desktop + one game 3.6 GiB foreign, with Whisper 6.2 GiB.
        raw = max(0.0, self.vram_used_gib - ollama - self.children_vram_gib - self.baseline_gib())
        # During a router-triggered load, the claim (announce_load) covers the whole model, even
        # while it is not yet in VRAM - a game thus disappeared from the calculation for 300 s (gpu-laptop 2026-09-11:
        # foreign 0.0 despite 2.4 GiB game, node stayed free). Hence at least the pre-load value applies.
        if self.load_claim_gib(time.time()) > 0:
            return max(raw, self.foreign_frozen)
        return raw

    def baseline_gib(self):
        """Desktop baseline without Ollama: policy value (Config/UI) and learned value (rolling 24-h minimum of
        occupied minus Ollama); if both exist, the minimum applies - a game on first start cannot spoil the learning."""
        b = self.foreign_baseline_gib
        if self.reg is not None:
            pol = self.reg.get("policy") or {}
            if pol.get("foreign_vram_baseline_gib") is not None:
                b = float(pol["foreign_vram_baseline_gib"])
            learned = (self.reg.get("learned") or {}).get("baseline_gib")
            if learned is not None:
                b = min(b, learned) if b else learned
        return b

    def learn_baseline(self, now, sample):
        """Learn desktop baseline: per hour count/sum/min of (VRAM used - Ollama) in
        `nodes.json`, then the **median of hourly means** over 24 h.

        At first it was the global minimum. That drifts to the quietest moment of the day - on
        gpu-desktop 2.89 GiB with a sleeping monitor, while the active desktop needs 6.1 GiB. The difference was
        treated as foreign VRAM and made the node busy for no reason (twice in four minutes, GPU utilization 0). A
        minimum does not describe normal operation, but its extreme.

        Two layers against contamination: data is only collected when the GPU is idle (filter at the caller), and the
        median over hours catches individual corrupted hours. Outliers on the high side (a game)
        can only shift the median if they constitute the majority of hours - and then the policy value in `baseline_gib()`
        caps it anyway."""
        if self.reg is None or sample is None:
            return
        learned = self.reg.setdefault("learned", {})
        buckets = learned.setdefault("buckets", {})
        hour = int(now // 3600)
        # Discard buckets in the old format (single number = hourly minimum) instead of converting: they were created WITHOUT
        # the idle filter, so they contain gaming hours. On gpu-desktop that would be 19 of 23 hours at
        # 18.2 GiB - the median from that would be worse than everything we are replacing.
        for k, _v in [(k, v) for k, v in buckets.items() if not isinstance(v, dict)]:
            del buckets[k]
        b = buckets.get(str(hour)) or {"n": 0, "sum": 0.0, "min": 1e9}
        buckets[str(hour)] = {"n": b["n"] + 1, "sum": round(b["sum"] + sample, 3), "min": round(min(b["min"], sample), 3)}
        for k in [k for k in buckets if int(k) < hour - 24]:
            del buckets[k]
        means = sorted(v["sum"] / v["n"] for v in buckets.values() if v["n"])
        mid = len(means) // 2
        learned["baseline_gib"] = round(means[mid] if len(means) % 2 else (means[mid - 1] + means[mid]) / 2, 2)
        learned["samples"] = learned.get("samples", 0) + 1
        state.REG.dirty = True

    def proxy_token(self):
        """X-Router-Token for the agent's ollama_proxy (ADR-0196): this node's own token from the environment variable
        proxy_token_env, else the router-wide heartbeat_token (every TLS node got that one before router 0.69.0; "" = send
        none). None when the node names a variable that is not set: the node is then not reached over its proxy, and never
        with the shared token instead."""
        if self.proxy_token_env:
            return os.environ.get(self.proxy_token_env) or None
        return state.CFG.heartbeat_token

    def proxy_token_state(self):
        """Which token this node's proxy gets, as a fact for /admin/state (ADR-0196): "own", "missing" (its variable is not
        set), "shared" (heartbeat_token) or "none"; None for a node not reached over an ollama_proxy."""
        if not self.tls:
            return None
        if self.proxy_token_env:
            return "own" if os.environ.get(self.proxy_token_env) else "missing"
        return "shared" if state.CFG.heartbeat_token else "none"

    def apply_spec(self, spec):
        """Adopt facts/policy of a registered node (registration or policy change in the UI)."""
        if spec.get("vram_total_gib"):
            self.vram_total_gib = float(spec["vram_total_gib"])
        self.gpu_present = spec.get("gpu_present") is not False
        if spec.get("mac"):
            self.mac = spec["mac"]
        self.wol = bool(spec.get("wol", self.wol))
        self.waker = spec.get("waker", self.waker) or "wol"
        self.weight = int(spec.get("weight", self.weight))
        if spec.get("gpu"):
            self.gpu = spec["gpu"]
        self.openai_upstream = spec.get("upstream_api") == "openai"   # agent may switch between Ollama and an OpenAI server
        self.upstream_releasable = spec.get("upstream_releasable") is True
        self.upstream_fallback = spec.get("upstream_fallback") is True
        self.tunnel_key_exchange = spec.get("tunnel_key_exchange")   # agent >= 0.45.0 (ADR-0209), None = unknown
        if spec.get("foreign_vram_baseline_gib") is not None:
            self.foreign_baseline_gib = float(spec["foreign_vram_baseline_gib"])
        self.max_inflight = int(spec["max_inflight"]) if spec.get("max_inflight") else None
        self.busy_util_pct = float(spec["busy_gpu_util_pct"]) if spec.get("busy_gpu_util_pct") is not None else None
        self.busy_foreign_pol = float(spec["busy_foreign_gib"]) if spec.get("busy_foreign_gib") is not None else None
        self.guard_policy = bool(spec.get("gpu_guard", True))   # Policy per node: Router respects the GPU guard status (cap, score, HA)

    def busy_util_threshold(self):
        return self.busy_util_pct if self.busy_util_pct is not None else state.CFG.busy_util

    def busy_exit_util_threshold(self):
        """Hysteresis: below this utilization a busy node may become free again - never higher than its admission threshold."""
        return min(state.CFG.busy_exit_util, self.busy_util_threshold())

    def busy_foreign_threshold(self):
        return self.busy_foreign_pol if self.busy_foreign_pol is not None else state.CFG.busy_foreign_gib

    # --- Stage 3: Circuit Breaker / Admission ---
    def effective_max_inflight(self):
        base = self.max_inflight or state.CFG.admission["max_inflight_default"]
        g = state.CFG.gpu_guard
        if not g["enabled"] or not self.guard_policy:
            return base
        gs = self.guard_state()
        if gs == "throttled" or (gs is None and g["require_fresh_status"]):
            return min(base, g["throttled_max_inflight"])
        return base

    def guard_state(self, now=None):
        """GPU guard status according to the agent; None = no or stale status (older than 30 s)."""
        if not self.guard or not self.guard_ts or (now or time.time()) - self.guard_ts > 30:
            return None
        return self.guard.get("state")

    def guard_view(self, now=None):
        """For /admin/state, HA and UI: status plus policy and freshness."""
        g = self.guard or {}
        return {"state": self.guard_state(now), "reported": g.get("state"), "limit_w": g.get("limit_w"), "target_w": g.get("target_w"),
                "default_limit_w": g.get("default_limit_w"), "problem": bool(g.get("problem")), "reason": g.get("reason"),
                "warnings": g.get("warnings") or [], "source": g.get("source"), "high_load_s": g.get("high_load_s"),
                "policy": self.guard_policy, "router_enabled": state.CFG.gpu_guard["enabled"]}

    def ollama_push_active(self, now):
        """Does the agent report the Ollama status itself and is the last report fresh? Then the router does not poll."""
        return bool(self.ollama_push_ts) and now - self.ollama_push_ts < PUSH_STALE_S

    def ps_fresh(self, now):
        """Is it known which models are loaded? Push: changes arrive immediately, fresh as long as the agent reports.
        Poll: only until shortly after the next tick."""
        return self.ollama_push_active(now) or now - self.polled_ok < 2 * state.CFG.poll_s + 1

    def go_offline(self, why):
        """Remove node from routing: reset state, loaded models, load requests and VRAM tail.
        One place for poll errors, tunnel drops and locks (previously four copies with slightly different scope)."""
        if self.state != "offline":
            log.warning("node %s -> offline (%s)", self.name, why)
        self.state, self.hot_since, self.calm_since = "offline", None, None
        self.prewarm_skipped = ""   # online plans its own prewarming
        self.loaded, self.loaded_digest, self.loaded_ctx, self.loading, self.ram_spill = {}, {}, {}, {}, {}
        self.ps_memory = {}
        self.model_load_api = ""   # the next agent report says it again (ADR-0187)
        self.vram_last_gib, self.vram_hold_gib, self.vram_hold_until = 0.0, 0.0, 0.0   # offline: tail is irrelevant
        state.mqtt_dirty()

    def note_perf(self, model, s, now):
        """Rates of a warm request for the HA sensors (slowness watch). Each rate needs its own minimum size: a reply of a
        few tokens or a prompt mostly served from the cache gives a noisy rate. The prompt rate needs Ollama's count of the
        processed tokens (prompt_new): with the whole prompt as count, a cache hit read as 100x the real prefill rate
        (ADR-0100). Only a changed value counts as news."""
        changed = False
        if s.get("tokens", 0) >= PERF_MIN_GEN_TOKENS:
            self.last_gen, changed = {"model": model, "tps": s["gen_tps"], "ts": now}, True
        if s.get("prompt_tps") is not None and s.get("prompt_new") is not None and s["prompt_new"] >= PERF_MIN_PROMPT_TOKENS:
            self.last_prompt, changed = {"model": model, "tps": s["prompt_tps"], "ts": now}, True
        if changed:
            state.mqtt_dirty()

    def reserve_gib(self, st=None):
        """Memory kept free when sizing a model (modes.vram_reserve_gib per state). On a node without a GPU (ADR-0102) at
        least modes.memory_pressure.min_free_gib as well: a load there must not push the node into memory pressure."""
        reserve = state.CFG.reserve.get(st or self.state, 1.0)
        if self.gpu_present:
            return reserve
        return max(reserve, state.CFG.memory_pressure["min_free_gib"])

    def capacity_gib(self):
        """Memory a model may occupy on the empty node: the card, or on a node without a GPU (ADR-0102) its main memory as
        the agent reports it (memory.ram_total_gib). 0 = unknown."""
        if self.gpu_present:
            return self.vram_total_gib
        total = (self.memory or {}).get("ram_total_gib")
        return float(total) if isinstance(total, (int, float)) and not isinstance(total, bool) else 0.0

    def budget_gib(self, now, model):
        """What Ollama may occupy on this node: free VRAM + everything Ollama itself holds (will be
        evicted or reused via Runner-Sharing as needed) - reserve. Foreign VRAM (desktop, game) does not count.
        Without a GPU (ADR-0102) the same in main memory: available RAM (agent fact memory.ram_available_gib) + what
        Ollama holds (its loaded models' full size, apply_ollama_state) - reserve. Without a fresh report: the empty node."""
        reserve = self.reserve_gib()
        if not self.gpu_present:
            free = (self.memory or {}).get("ram_available_gib")
            if self.gpu_known(now) and isinstance(free, (int, float)) and not isinstance(free, bool):
                return free + self.ollama_vram_gib() - reserve
        elif self.gpu_known(now) and self.vram_free_gib is not None:
            return self.vram_free_gib + self.ollama_vram_gib() - reserve
        return empty_room_gib(self, self.state)

    def answering_vram_gib(self):
        """VRAM of the loaded models that are answering a request right now (measured occupancy like ollama_vram_gib).
        budget_gib counts them as evictable; a load beside them that needs their memory makes Ollama evict them as soon
        as their request ends (0.32.1, ADR-0097)."""
        return self._loaded_real_gib(lambda name: any(c > 0 and self.same_blob(m, name) for m, c in self.inflight_models.items()))

    @property
    def speaks_openai(self):
        """The tunnel reaches an OpenAI-compatible server now - not while the standby Ollama stands in for it (then the
        node is an Ollama node until the router releases the server, openai_node.py)."""
        return self.openai_upstream and self.upstream_serving != openai_node_serving_ollama

    @property
    def loads_single_models(self):
        """The node's server loads and unloads single models on the router's request (router 0.66.0, ADR-0187): its agent
        reports model_load_api llama-server (a llama-server in router mode, answering: not held or starting, which the
        agent reports without the fact anyway) and the tunnel is there to forward /models/load and /models/unload. Then
        the router unloads models one by one when the node turns busy instead of holding the server, and preloads with
        /models/load (llama_server.py). From the agent's fact, never from a name."""
        return (self.speaks_openai and self.model_load_api == model_load_llama_server and not self.upstream_state
                and self.tunnel is not None)

    def serves_openai(self, model):
        """Requests for this model go out in OpenAI form: the node's upstream is an OpenAI-compatible server and the model
        is that server's. While the standby Ollama stands in, the server's models stay listed (digest "openai:<id>", so a
        request can release it) and every other model is the standby's."""
        if not self.speaks_openai:
            return self.openai_upstream and (self.digest_of.get(model) or "").startswith("openai:")
        return True

    @property
    def can_switch_to_standby(self):
        """The router may hold this node's OpenAI-compatible server so that its standby Ollama serves (router 0.15.0):
        the agent can stop the server (upstream_release) and runs a standby (upstream_fallback)."""
        return self.openai_upstream and self.upstream_releasable and self.upstream_fallback and self.tunnel is not None

    def standby_switch(self, model):
        """The node does not serve the model now, but its stopped standby Ollama has it (heartbeat standby_models):
        a request for it holds the server first (openai_node.ensure_standby). While the standby already serves, the model
        is in `models` and no switch is needed."""
        return (self.can_switch_to_standby and self.upstream_serving != openai_node_serving_ollama
                and model not in self.models and model in self.standby_models)

    def server_inflight(self):
        """0.16.4: requests running on the OpenAI-compatible server itself - not those waiting to switch to the standby
        (their models are standby_switch models), which would otherwise wait for each other."""
        return sum(c for m, c in self.inflight_models.items() if c > 0 and not self.standby_switch(m))

    def releases_server_for(self, model):
        """0.16.2: a request for the held server's model while the standby Ollama stands in. The release stops the
        standby with everything it has loaded before the server starts, and the server sizes itself to the card, so
        the scheduler checks no VRAM budget for it (0.16.3), only that the node is not busy or short of memory."""
        return self.upstream_serving == openai_node_serving_ollama and self.serves_openai(model)

    def jobs_running(self):
        """The models a measurement or benchmark is running for on this node, sorted; empty when none runs. The release
        of a held server (scheduler.assess) and the manual unload (unload.refusal) wait for them."""
        return sorted(m for jobs in (state.MEASURING, state.BENCHING) for m, e in jobs.items() if e.get("node") == self.name)

    def offers(self, model):
        """The node can serve the model now or after switching to its standby Ollama."""
        return model in self.models or self.standby_switch(model)

    def card_budget_gib(self, reserve_for):
        """What Ollama may occupy on the card with nothing of its own counted: the card minus the VRAM reserve for state
        `reserve_for`, the desktop baseline and foreign memory. One formula for the standby switch (standby_budget_gib) and
        the prewarm plan of a node with a GPU (prewarm_budget_gib)."""
        return self.vram_total_gib - state.CFG.reserve.get(reserve_for, 1.0) - self.baseline_gib() - self.foreign_vram_gib()

    def prewarm_budget_gib(self, now):
        """Memory the prewarm plan may fill (poll.prewarm): on a node with a GPU the card without baseline and foreign VRAM,
        reserve of a free node (Ollama's own models are evictable); without a GPU (ADR-0102) available main memory plus what
        Ollama holds, as for a request (budget_gib)."""
        return self.card_budget_gib("free") if self.gpu_present else self.budget_gib(now, None)

    def standby_budget_gib(self):
        """VRAM one side gets once the other has stopped (standby after a hold, server after a release): the card minus
        reserve, desktop baseline and foreign memory."""
        return self.card_budget_gib(self.state)

    def quiet(self, now):
        """Is the node quiet for a measurement (ADR-0061)? Then the router unloads and prewarms nothing here."""
        return now < self.quiet_until

    def quiet_view(self, now):
        """Quiet as a fact for /admin/state and the UI; None while the node is not quiet."""
        if not self.quiet(now):
            return None
        return {"until": self.quiet_until, "since": self.quiet_since, "reason": self.quiet_reason,
                "remaining_s": round(self.quiet_until - now, 1)}

    def snapshot(self, now):
        return {
            "state": self.state, "busy_reason": self.busy_reason,
            "quiet": self.quiet_view(now),   # 0.21.0 (ADR-0061)
            "power": self.power, "power_since": self.power_since,
            # 0.15.0: models reachable by switching to the standby Ollama (UI marks them; empty = no switch possible)
            "standby_models": sorted(self.standby_models - set(self.models)) if self.can_switch_to_standby else [],
            "models": sorted(self.models), "loaded": {k: round(v, 2) for k, v in self.loaded.items()},
            "ram_spill_gib": {k: round(v, 2) for k, v in self.ram_spill.items()},   # loaded models partly in system RAM
            # 0.51.0 (ADR-0161): per loaded model size_gib, vram_gib and ram_gib (size - size_vram), None when unknown
            "loaded_memory": {k: dict(v) for k, v in sorted(self.ps_memory.items())},
            # 0.51.0 (ADR-0162): the allowlisted settings of the node's Ollama child (None = the agent cannot tell) and
            # the posture findings on them
            "ollama_env": dict(self.ollama_env) if self.ollama_env is not None else None,
            "posture": [{"code": f.code, "severity": f.severity, "risk": f.risk, "text": f.text, "next_step": f.next_step}
                        for f in self.env_findings],
            # 0.75.0 (ADR-0209): the key exchange the agent reports for its tunnel, None when it cannot tell
            "tunnel_key_exchange": self.tunnel_key_exchange,
            # 0.57.0 (ADR-0172): the declared configuration of the node's OpenAI-compatible server (None = not reported)
            "upstream_profile": copy.deepcopy(self.upstream_profile),
            # 0.66.0 (ADR-0187): model_load_api "llama-server" = the server loads and unloads single models (UI: llama-server)
            "upstream": ({"api": "openai", "releasable": self.upstream_releasable, "state": self.upstream_state or "answering",
                          "last_order": self.upstream_order, "fallback": self.upstream_fallback,
                          "serving": self.upstream_serving or None, "blocked": self.upstream_blocked,
                          "model_load_api": self.model_load_api or None}
                         if self.openai_upstream else None),
            "last_gen": self.last_gen, "last_prompt": self.last_prompt,
            "inflight": self.inflight, "gpu_known": bool(self.gpu_known(now)),
            "gpu_present": self.gpu_present,   # 0.36.0 (ADR-0102): False = the node computes in main memory
            "gpu_util": self.gpu_util, "implausible_fields": list(self.implausible_fields) + list(self.implausible_ps), "report_mismatch": {k: dict(v) for k, v in self.report_mismatch.items()}, "vram_free_gib": self.vram_free_gib,
            "vram_used_gib": self.vram_used_gib, "vram_total_gib": self.vram_total_gib, "foreign_vram_gib": round(self.foreign_vram_gib(), 2), "children_vram_gib": round(self.children_vram_gib, 2),
            "heartbeat_age_s": round(now - self.hb_ts, 1) if self.hb_ts else None,
            "wol": self.wol, "waker": self.waker, "tunnel": self.tunnel is not None, "tls": self.tls, "proxy_token": self.proxy_token_state(), "fingerprint": self.fp[:16] if self.fp else None, "baseline_gib": round(self.baseline_gib(), 2), "weight": self.weight, "tls_fingerprint": self.tls_fp[:16] if self.tls_fp else None, "last_wake_age_s": round(now - self.last_wake, 1) if self.last_wake else None,
            "gpu": self.gpu, "sensors": self.sensors, "gpu_guard": self.guard_view(now), "loaded_names_by_digest": sorted(m for m in self.models if self.is_loaded(m)),
            "breaker": self.breaker, "model_breakers": self.model_breakers_view(now),   # 0.79.0 (ADR-0219)
            "max_inflight": self.effective_max_inflight(), "draining": now < self.draining_until, "ollama_source": "push" if self.ollama_push_active(now) else "poll",
            "game": self.game, "memory": self.memory, "memory_pressure": self.mem_pressure,   # Agent >= 0.17.0
            "ollama_runners": self.runners_known(now),   # Agent >= 0.37.0 (ADR-0148): count 0 = runner memory released
            "game_heavy": self.game_heavy, "game_heavy_why": self.game_heavy_why,             # 0.8.7
            "routes": self.routes,
        }
