"""config.yaml + roles.yaml (UI-Overrides) einlesen, validieren, live neu laden."""

import difflib
import hashlib
import os
import re
import ssl
import time
import yaml
from yarl import URL

from . import state
from .session_config import SessionConfig, parse_session_config
from .shared_config import SCOPE_FIELDS, parse_scopes
from .context_config import ContextConfig, parse_context_config
from .memory_config import CLIENT_MEMORY_FIELDS, PROJECT_FIELDS, HindsightConfig, parse_hindsight, parse_client_memory
from .rerank_config import RerankConfig, parse_rerank_config
from .services_config import SERVICE_SCHEMA, parse_services
from .waker_config import FIELDS as WAKER_FIELDS, check_choice as check_waker_choice, parse_wakers
from .values import LOOPBACK_HOSTS, egress_url, in_networks, ip_network, model_grant, number
from .hosting import FIELDS as HOSTING_FIELDS, check_proxy_config, parse_hosting
from .privacy import FIELDS as PRIVACY_FIELDS, parse_privacy_config
from . import cost_keys, quality_probes, reasoning, tls_policy
from . import settings as settings_mod
from .common import AUDIT_LOG_KEEP_DEFAULT, DATA_CLASSES_DEFAULT, GIB, PRIORITIES, REASONING_OFF, THINK_MODES, TRUST_LEVELS, log, open_private, tls_fingerprint
from .outcome import Problem, failed, invalid
from .problems import LANGUAGES as PROBLEM_LANGUAGES

RELEASE_SOURCES = settings_mod.RELEASE_SOURCES


def _d(path):
    """Runtime default of a key from settings.EDITABLE - a single source for parsers, UI, and base value display."""
    return settings_mod.EDITABLE[path]["default"]


def _number(section, key, where, *, integer=False):
    """The number under `key` of a configuration section, or its default from settings.EDITABLE (`where.key`) when the
    key is absent. A Problem 400 naming the key when the value is no finite number of that kind: text that is no number,
    a boolean, null, infinity, NaN, an integer beyond the float range, a fraction for a whole-number key. Checked before
    any conversion (router 0.63.0); the web UI's ranges in EDITABLE do not apply to the configuration file (ADR-0177)."""
    path = f"{where}.{key}"
    return number(section[key] if key in section else _d(path), path, integer=integer)


def _numbers(section, where, keys):
    """{key: number} for `keys` (key -> whole number?) of one section, each by _number; the first Problem otherwise."""
    out = {}
    for key, integer in keys.items():
        if failed(value := _number(section, key, where, integer=integer)):
            return value
        out[key] = value
    return out


# Performance (2026-09-11): yaml.safe_load is the pure Python parser (config.yaml 15.6 ms on Router-CT), the libyaml loader
# takes 1.5 ms. Plus an mtime-based cache: /admin/config read config.yaml and roles.yaml twice per call (~86 ms),
# and the UI polls every few seconds. Write paths (write_overrides) invalidate via changed mtime.
_YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
_YAML_CACHE = {}   # pfad -> (mtime_ns, size, geparster Baum)


def load_yaml(path, default=None):
    """Return parsed YAML file - from cache as long as mtime/size unchanged. Returns a
    deep copy? No: callers must NOT modify the tree (merged() works on its own copy)."""
    try:
        st = os.stat(path)
    except FileNotFoundError:  # exception-ok: file system; exists() then stat() would race with a writer replacing the file
        return default
    key = (st.st_mtime_ns, st.st_size)
    hit = _YAML_CACHE.get(path)
    if hit and hit[0] == key:
        return hit[1]
    with open(path, encoding="utf-8") as f:
        data = yaml.load(f, Loader=_YAML_LOADER)
    if data is None:
        data = default
    _YAML_CACHE[path] = (key, data)
    return data

# Stage 6: Config schema. dict = allowed subkeys, None = leaf (any value, type check in parse),
# "*" = any names. Unknown keys are an error (typos like `limitz` were previously silently ignored).
_TIER = {"model": None, "num_ctx": None, "busy_ok": None}
# Text a role appends to the system message of its chat request when exactly that model serves it (ADR-0094).
SYSTEM_APPEND_MAX_CHARS = 8000
QUALITY_WINDOW_MARGIN_MIN = 10   # ADR-0176: the night window holds the canary's baseline (2 passes) plus this margin
# The warm benchmark's prompt (router.benchmark.prompt, perf.bench_model). The default is the prompt every earlier
# measurement used, so they stay comparable; generation speed depends on the language of prompt and answer (tokenizers
# split languages into differently many tokens), so compare tok/s only between runs with the same prompt.
BENCH_PROMPT_DEFAULT = ("Erkläre in etwa 200 Wörtern, was ein Netzwerk-Router macht, welche Aufgaben er im Heimnetz übernimmt "
                        "und worin er sich von einem Switch unterscheidet. Antworte auf Deutsch in ganzen Sätzen.")
BENCH_PROMPT_MAX_CHARS = 4000
# decision_engine.observe_light when the key is absent: the classes for which a free lower tier might do (observation mode,
# fallback_observation.py). Kept from router 0.6.7 so behaviour is unchanged; only names among decision_engine.options apply.
OBSERVE_LIGHT_DEFAULT = ("standard", "assist")
# modes.context_fit (ADR-0160): the largest answer reserve in tokens a configuration may name (settings.EDITABLE shares it)
CONTEXT_FIT_MAX_RESERVE = settings_mod.CONTEXT_FIT_MAX_RESERVE
_CANARY = {"model": None, "num_ctx": None, "percent": None, "busy_ok": None}
# Sampling defaults a role gives its local tiers for what the client leaves out (ADR-0093): Ollama option names,
# (type, lowest, highest). A cloud tier never gets them (gpt-5 models refuse a temperature other than their default).
ROLE_OPTIONS = {"temperature": (float, 0.0, 2.0), "top_p": (float, 0.0, 1.0), "top_k": (int, 1, 1000),
                "min_p": (float, 0.0, 1.0), "presence_penalty": (float, -2.0, 2.0),
                "frequency_penalty": (float, -2.0, 2.0), "repeat_penalty": (float, 0.0, 2.0)}
# from fields accepted by parse_client_memory - single source, otherwise schema rejects valid keys
_MEMORY_SCHEMA = {**dict.fromkeys(CLIENT_MEMORY_FIELDS), "projects": {"*": dict.fromkeys(PROJECT_FIELDS)}}
SCHEMA = {
    "router": {
        "listen": None, "control_listen": None, "public_url": None, "state_dir": None, "control_tls": {"cert": None, "key": None, "key_exchange": None},
        "ollama_poll_s": None, "heartbeat_interval_s": None, "heartbeat_stale_s": None, "offline_after_misses": None,
        "agent_missing_problem_s": None, "ram_spill_problem_gib": None, "problem_language": None, "expose_concrete_models": None,
        "request_timeout_s": None, "agent_enrollment_networks": None, "admin_networks": None,
        "hosting": dict.fromkeys(HOSTING_FIELDS),   # since 0.45.0 (ADR-0153): standalone or behind a reverse proxy
        "toolcall_rescue": None,
        # since 0.37.0: the warm benchmark's prompt (perf.py); tok/s depends on its language, so measurements are comparable
        # only with the same prompt
        "benchmark": {"prompt": None},
        "memory_scopes": {"*": dict.fromkeys(SCOPE_FIELDS)},
        "hindsight": {k: None for k in HindsightConfig.__dataclass_fields__},
        "context_manager": {k: None for k in ContextConfig.__dataclass_fields__},
        "session_store": {k: None for k in SessionConfig.__dataclass_fields__},
        "rerank": {k: None for k in RerankConfig.__dataclass_fields__},
        "services": SERVICE_SCHEMA,   # since 0.70.0 (ADR-0184/0185): speech services through the router
        "limits": {"max_images": None, "max_tools": None, "max_messages": None}, "session_affinity_ttl_s": None,
        "idempotency_ttl_s": None, "control_auth": {"users": None, "allow_unauthenticated_loopback": None}, "heartbeat_token": None, "api_tls": None,
        "client_auth": {"mode": None, "audit_log": None, "audit_log_max_mib": None, "audit_log_keep": None, "locked": None,
                        "clients": {"*": {"token_sha256": None, "ip": None, "roles": None, "models": None, "requests_per_minute": None, "max_priority": None,
                                          "max_concurrent": None, "max_body_mib": None,
                                          "cloud": None, "cloud_budget_month": None, "data_class": None, "privacy_check": None, "rerank": None, "inference": None, "session_projects": None, "session_handoff_from": None, "memory": _MEMORY_SCHEMA, "note": None, "token_rotated": None, "created": None}}},
        "cloud": {"enabled": None, "data_classes": None, "default_data_class": None, "max_cloud_data_class": None, "credential_scan": None,
                  # since 0.42.0: locale, redactors, generic_json (tool names are free), unrecognised_tool_results
                  "egress_allow": None, "privacy_check": {**dict.fromkeys(PRIVACY_FIELDS), "generic_json": {"tools": None, "keys": None}},
                  "currency": None,   # since 0.37.0 (ADR-0105): unit of prices and budgets, display only
                  # ADR-0105: budget_month; budget_month_chf is its old name (alias, cost_keys.py)
                  "providers": {"*": {"kind": None, "base_url": None, "api_key_env": None, "secrets_file": None, "enabled": None,
                                      "budget_month": None, "budget_month_chf": None,
                                      "warn_at_percent": None, "region": None, "timeout_s": None, "max_inflight": None, "max_data_class": None,
                                      "trust": None}}},
        "openai": {"enabled": None, "default_think": None},
        "anthropic": {"enabled": None, "keepalive_s": None, "think": None},
        "responses": {"enabled": None},   # since 0.68.0 (ADR-0189): OpenAI Responses API, off by default
        "wol": {"wait_up_s": None, "retry_interval_s": None, "cooldown_s": None, "broadcast_addresses": None},
        # since 0.41.0 (ADR-0117): named wakers besides Wake-on-LAN, chosen per node with nodes.<name>.waker
        "wakers": {"*": dict.fromkeys(WAKER_FIELDS)},
    },
    "mqtt": {"host": None, "port": None, "tls": None, "username": None, "password": None, "password_env": None, "password_file": None,
             "base_topic": None, "discovery_prefix": None, "interval_s": None},
    "modes": {
        "busy_enter": {"gpu_util_pct": None, "sustain_s": None, "util_requires_foreign_gib": None, "or_foreign_vram_gib": None, "foreign_sustain_s": None,
                       "game": None, "game_sustain_s": None, "game_min_gpu_gib": None, "game_min_gpu_pct": None},
        "busy_exit": {"below_for_s": None, "gpu_util_pct": None, "game_quiet_s": None},
        "memory_pressure": {"min_free_gib": None, "polls": None}, "vram_reserve_gib": {"free": None, "busy": None}, "keep_alive": {"free": None, "busy": None},
        "unload_on_busy": None, "unload_on_busy_interval_s": None, "vram_settle_s": None, "fit_overhead_gib": None, "warm_first": None,
        "prewarm": {"on_free": None, "free_delay_s": None, "on_online": None, "online_delay_s": None, "residency_idle_s": None, "residency_check_s": None},
        "score": None, "breaker": {"failures": None, "window_s": None, "open_s": None},
        "admission": {"max_inflight_default": None, "aging_s": None, "max_wait_s": None, "max_queue": None,
                      "max_wait_interactive_s": None, "max_wait_batch_s": None},
        "gpu_guard": {"enabled": None, "throttled_max_inflight": None, "score_penalty": None, "require_fresh_status": None},
        "agent_update": {"enabled": None, "canary": None, "canary_clean_h": None, "public_key": None},
        "ollama_update": {"enabled": None, "canary": None, "canary_clean_h": None, "window_start": None, "window_end": None,
                          "timezone": None, "check_interval_h": None, "release_url": None, "release_source": None,
                          "spill_gate_gib": None, "quality_probes": None, "quality_min_lost": None,
                          "quality_pass_budget_min": None},
        "upstream_window": {"enabled": None, "window_start": None, "window_end": None, "timezone": None, "idle_hold_s": None},
        # since 0.50.0 (ADR-0160): skip tiers whose context cannot hold the prompt plus the answer's reserve; per role context_fit
        "context_fit": {"enabled": None, "output_reserve_tokens": None, "max_output_reserve_tokens": None},
        # since 0.55.0 (ADR-0169): a failed answer (empty, only thinking, lost tool call) is retried once on a later tier;
        # per role answer_retry
        "answer_retry": None,
        # since 0.60.0 (ADR-0175): without routing.session_id a keyed hash of the conversation's start keeps it on its warm
        # node; per role prefix_affinity
        "prefix_affinity": None,
    },
    "models": {"*": {"weights_gib": None, "kv_gib_per_1k": None, "capabilities": None, "source": None, "note": None, "measured_at": None,
                     "measured_on": None, "vram_gib_8k": None, "vram_gib_32k": None, "partial_offload": None,
                     # since 0.3.5: real = weights/kv from nvidia-smi delta (not /api/ps), both values per context
                     "real": None, "vram_real_gib": None, "vram_ps_gib": None,
                     "cloud": None, "provider_model": None, "context_tokens": None, "reasoning": None,
                     # ADR-0105: price_per_m; price_chf_per_m is its old name (alias, cost_keys.py)
                     "price_per_m": None, "price_chf_per_m": None,
                     # since 0.33.0 (ADR-0098): the reasoning_effort value that turns a cloud model's reasoning off
                     "reasoning_off": None,
                     # since 0.53.0 (ADR-0166): reasoning levels the model takes, or for the OpenAI API a level as a
                     # token budget in a named request field
                     "think_levels": None, "think_budget": {"field": None, "tokens": None},
                     # since 0.54.0 (ADR-0168): the request field and value that turn thinking off on an
                     # OpenAI-compatible node, instead of reasoning_effort "none"
                     "think_off": {"field": None, "value": None},
                     # since 0.6.5: max concurrent requests per node (qwen3.8: 1, Ollama cannot parallelize qwen35)
                     "max_parallel": None}},
    "nodes": {"*": {"ollama": None, "vram_total_gib": None, "wol": None, "weight": None, "mac": None, "foreign_vram_baseline_gib": None,
                    "gpu": None, "ollama_tls_fingerprint": None, "ollama_tls_cert": None, "max_inflight": None,
                    "waker": None,
                    # router 0.69.0 (ADR-0196): environment variable with this node's own token for its ollama_proxy
                    "proxy_token_env": None}},
    "roles": {"*": {"exposed_as": None, "tiers": [_TIER], "latency_first": None, "priority": None, "canary": _CANARY, "shadow": _CANARY,
                    "options": dict.fromkeys(ROLE_OPTIONS), "system_append": None, "context_fit": None,
                    "answer_retry": None, "prefix_affinity": None}},
    # Decision Engine (2026-09-16): Auto-role, whose role selects a chain of engines (decision/__init__.py)
    "decision_engine": {"enabled": None, "role": None, "options": None, "default": None, "chain": None, "context_chars": None,
                        "policy": {"min_top_probability": None, "min_margin": None, "max_entropy_ratio": None},
                        "jevlike": {"endpoint": None, "model": None, "timeout_s": None},
                        "local_llm": {"model": None, "timeout_s": None, "descriptions": None},
                        "tfidf": {"model_path": None},
                        "embed": {"endpoint": None, "model": None, "timeout_s": None},
                        "rules": None, "calibration_path": None,
                        "capture": {"enabled": None, "path": None, "clients": None, "anonymize": None, "max_context_chars": None},
                        # 0.6.7: Observation mode - wait for request, classify and log if a deeper free
                        # tier would have sufficed (fallback_observation.py); observe_light = classes where this applies
                        "observe_blocked": None, "observe_light": None,
                        # ... and observe_all: classify EVERY request in background, one line per request in observe_path
                        # (default anfragen.jsonl next to config.yaml) - class, duration, tokens, no content
                        "observe_all": None, "observe_path": None},
}
DECISION_ENGINES = ("rules", "jevlike", "local_llm", "tfidf", "embed")


def validate_schema(c, schema=SCHEMA, path=""):
    """Name unknown keys (with suggestion), sections must be mappings. Returns error list."""
    errs = []
    if not isinstance(c, dict):
        return [f"{path or '<root>'}: must be a mapping"]
    for k, v in c.items():
        sub = schema.get(k, schema.get("*", "MISSING"))
        here = f"{path}.{k}" if path else str(k)
        if sub == "MISSING":
            hint = difflib.get_close_matches(str(k), [s for s in schema if s != "*"], n=1, cutoff=0.6)
            errs.append(f"unknown key {here}" + (f" - did you mean '{hint[0]}'?" if hint else "") +
                        f" (allowed: {', '.join(sorted(s for s in schema if s != '*'))})")
            continue
        if isinstance(sub, dict) and v is not None:
            errs += validate_schema(v, sub, here)
        elif isinstance(sub, list) and v is not None:
            if not isinstance(v, list):
                errs.append(f"{here}: must be a list")
            else:
                for i, item in enumerate(v):
                    errs += validate_schema(item, sub[0], f"{here}[{i}]")
    return errs


# Sizing fields of a catalog entry belong together: one measurement (UI, perf) provides them as a unit, and mixing new weights with
# an old measurement (real, vram_real_gib) would imply the old measurement for new values.
SIZING_FIELDS = ("weights_gib", "kv_gib_per_1k", "real", "vram_real_gib", "vram_ps_gib", "vram_gib_8k", "vram_gib_32k",
                 "measured_at", "measured_on", "partial_offload")


def merge_models(base, overlay):
    """Catalog from config.yaml + roles.yaml, field-by-field per model (0.6.9). Until 0.6.8 a roles.yaml entry replaced the config.yaml one
    entirely - max_parallel from config.yaml did not apply to qwen3.8 because roles.yaml held a model measurement
    (2026-10-02). If the overlay entry has sizing fields, they replace the base ones as a unit (SIZING_FIELDS);
    all other fields (max_parallel, capabilities, note, ...) remain from base if overlay does not set them."""
    out = dict(base)
    for m, e in overlay.items():
        b = base.get(m)
        if not isinstance(b, dict) or not isinstance(e, dict):
            out[m] = e
            continue
        if any(f in e for f in SIZING_FIELDS):
            b = {k: v for k, v in b.items() if k not in SIZING_FIELDS}
        out[m] = {**b, **e}
    return out


class Config:
    """config.yaml (commented, via deploy) + roles.yaml (written by UI, overrides roles/models/expose)."""

    def __init__(self, path, use_overrides=True):
        """For callers without Problem path (tests, tools). Config.load() is the explicit form and returns an
        invalid configuration as Problem."""
        self._locate(path, use_overrides)
        problem = self.reload()
        if failed(problem):
            raise ValueError(problem.message)  # exception-ok: a constructor has no return channel; Config.load returns it

    @classmethod
    def load(cls, path, use_overrides=True):
        """Config or Problem 400 (invalid config) - start, --check and reload decide on this."""
        cfg = cls.__new__(cls)
        cfg._locate(path, use_overrides)
        problem = cfg.reload()
        return problem if failed(problem) else cfg

    def _locate(self, path, use_overrides):
        self.path = path
        # ADR-0086: the router writes roles.yaml (and its other files) into router.state_dir, read here from
        # config.yaml itself because roles.yaml is merged into it; parse() checks the value
        raw = load_yaml(path, {}) or {}
        r = raw.get("router") if isinstance(raw, dict) else None
        sd = r.get("state_dir") if isinstance(r, dict) else None
        self.state_dir = sd if isinstance(sd, str) and sd else os.path.dirname(os.path.abspath(path))
        self.overrides_path = os.path.join(self.state_dir, "roles.yaml")
        self.use_overrides = use_overrides

    def merged(self, overrides=None):
        import copy
        c = copy.deepcopy(load_yaml(self.path))   # own copy: merged() writes into it
        if overrides is None and self.use_overrides and os.path.exists(self.overrides_path):
            overrides = load_yaml(self.overrides_path, {}) or {}
        overrides = copy.deepcopy(overrides)   # the caller's tree stays as given (write_overrides writes it afterwards)
        # ADR-0105: each layer under the neutral cost keys before merging, so an old name in one layer and the neutral key
        # in the other do not conflict; the later layer wins as for every key
        for tree, where in ((c, "config.yaml"), (overrides, "roles.yaml")):
            if failed(problem := cost_keys.normalize_tree(tree, where)):
                return problem
        for k, v in (overrides or {}).items():
            if k == "roles":
                # UI writes only tiers/latency_first. Everything else on a role (priority, canary, shadow) remains from
                # config.yaml - otherwise `assist` would lose priority once roles.yaml existed (2026-09-10).
                base = c.get("roles") or {}
                c["roles"] = {name: {**(base.get(name) or {}), **(r or {})} for name, r in (v or {}).items()}
            elif k == "models":
                c["models"] = merge_models(c.get("models") or {}, v or {})
            elif k == "expose_concrete_models":
                c["router"]["expose_concrete_models"] = bool(v)
        # Clients from UI (new clients, rotated secrets): per client via config.yaml entry, fields individually
        if (overrides or {}).get("clients"):
            ca = c.setdefault("router", {}).setdefault("client_auth", None) or {}
            c["router"]["client_auth"] = ca
            cl = ca.get("clients") or {}
            ca["clients"] = cl
            for name, spec in (overrides["clients"] or {}).items():
                cl[str(name)] = {**(cl.get(name) or {}), **(spec or {})}
        # Stage 7 (UI settings): settings {path: value} last - roles from roles.yaml are known then (client roles)
        if (overrides or {}).get("settings"):
            block = cost_keys.normalize_settings(overrides["settings"], "roles.yaml settings")
            if failed(block):
                return block
            applied = settings_mod.apply(c, block)
            if failed(applied):
                return applied
        return c

    def base(self):
        """config.yaml pure (without roles.yaml) - for base value display in UI. Read-only, do not modify (cache)."""
        return load_yaml(self.path)

    def reload(self, overrides=None):
        """Reload; None = adopted, Problem = invalid and NOTHING changed. First a probe, then this object:
        until 0.8.9 parse() aborted mid-override, and "config reload failed, keeping old" kept a half-new
        configuration."""
        import copy
        c = self.merged(overrides)
        if failed(c):
            return c
        probe = Config.__new__(Config)
        probe._locate(self.path, self.use_overrides)
        problem = probe.parse(copy.deepcopy(c))
        if failed(problem):
            return problem
        return self.parse(c)

    def parse(self, c):
        """Check and adopt tree c. None = ok, Problem = invalid (then object may be partially populated -
        hence reload() checks on a probe first)."""
        if failed(problem := cost_keys.normalize_tree(c)):   # merged() did this per layer; direct callers may pass old names
            return problem
        errs = validate_schema(c)
        if errs:
            return invalid("configuration: " + "; ".join(errs))
        for sect in ("router", "modes", "roles"):
            if not isinstance(c.get(sect), dict):
                return invalid(f"configuration: section {sect} missing")
        self.raw = c
        r = c["router"]
        for step in (lambda: self._parse_router(r), lambda: self._parse_client_auth(r.get("client_auth") or {}),
                     lambda: check_proxy_config(self)):
            if failed(problem := step()):
                return problem
        for attr, value in (("session_store", parse_session_config(r.get("session_store"))),
                            ("context_manager", parse_context_config(r.get("context_manager")))):
            if failed(value):
                return value
            setattr(self, attr, value)
        if self.context_manager.enabled and not self.session_store.enabled:
            return invalid("context_manager requires session_store.enabled")
        if failed(problem := self._parse_cloud(r.get("cloud") or {})):
            return problem
        for attr, value in (("hindsight", parse_hindsight(r.get("hindsight"))),
                            ("rerank", parse_rerank_config(r.get("rerank"))),   # POST /rerank (rerank.py), default off
                            ("services", parse_services(r.get("services"))),   # Wyoming speech services (speech.py), default none
                            ("memory_scopes", parse_scopes(r.get("memory_scopes"), self.cloud["data_classes"]))):
            if failed(value):
                return value
            setattr(self, attr, value)
        if self.hindsight.outbox_enabled and not (self.hindsight.enabled and self.session_store.enabled):
            return invalid("persistent memory outbox requires enabled hindsight and session_store")
        for alias, shared in self.memory_scopes.items():
            unknown = [w for w in shared["writers"] if w not in self.client_auth["clients"]]
            if unknown:
                return invalid(f"memory_scopes.{alias}.writers names an unknown client: {unknown[0]}")
            if shared.get("kind") == "skills" and not (self.hindsight.enabled and self.session_store.enabled):
                # ADR-0198: skills live in the session store and use the memory service's identity and namespace key
                return invalid(f"memory_scopes.{alias}: kind skills needs router.hindsight.enabled and router.session_store.enabled")
        for principal, client in self.client_auth["clients"].items():
            sources = client.get("session_handoff_from", [])
            if not isinstance(sources, list) or any(not isinstance(v, str) or v not in self.client_auth["clients"] for v in sources):
                return invalid("session_handoff_from must list configured principals")
            granted = parse_client_memory(client.get("memory"), self.cloud["data_classes"])
            if failed(granted):
                return granted
            client["memory"] = granted
            for grant in client["memory"]["projects"].values():
                if grant["scope"]:
                    shared = self.memory_scopes.get(grant["scope"])
                    if not shared or shared["data_class"] != grant["data_class"]:
                        return invalid("shared scope classification must match the project grant")
                    if grant["allow_private_addresses"] and shared["allow_cloud"]:
                        # another client of the shared bank could take its addresses into cloud inference
                        return invalid("allow_private_addresses requires a shared scope with allow_cloud false")
                    if grant["write"] and principal not in shared["writers"]:
                        # ADR-0060: writing into a shared scope needs both sides, the client's grant and the scope's list
                        return invalid(f"client {principal} may write memory scope {grant['scope']} only if "
                                       f"memory_scopes.{grant['scope']}.writers lists it")
        if failed(problem := self._check_skill_grants()):
            return problem
        if failed(problem := self._check_review()):
            return problem
        self.mqtt = c.get("mqtt") or None   # Home Assistant per MQTT-Discovery (optional): host, port, username, password_env, base_topic, interval_s
        for key, integer in (("port", True), ("interval_s", False)):   # ha.py converts them when MQTT starts
            if isinstance(self.mqtt, dict) and key in self.mqtt:
                if failed(value := number(self.mqtt[key], f"mqtt.{key}", integer=integer)):
                    return value
                if isinstance(self.mqtt[key], str):   # int("1883.0") would fail there
                    self.mqtt = {**self.mqtt, key: value}
        if failed(problem := self._parse_wol(r.get("wol") or {})):
            return problem
        self.wakers = parse_wakers(r.get("wakers"))
        if failed(self.wakers):
            return self.wakers
        for step in (lambda: self._parse_modes(c["modes"]), lambda: self._parse_models(c.get("models") or {})):
            if failed(problem := step()):
                return problem
        bad_fp = [n for n, spec in c["nodes"].items() if spec.get("ollama_tls_fingerprint") and not tls_fingerprint(spec["ollama_tls_fingerprint"])]
        if bad_fp:
            return invalid(f"nodes.{bad_fp[0]}.ollama_tls_fingerprint: SHA-256 expected (64 hex digits, colons allowed)")
        proxy_token_envs = {}
        for name, spec in c["nodes"].items():
            if failed(problem := check_waker_choice((spec or {}).get("waker"), self.wakers, f"nodes.{name}.waker")):
                return problem
            if failed(problem := check_proxy_token_env(name, spec or {}, proxy_token_envs)):
                return problem
        self.nodes = c["nodes"]
        if failed(problem := self._parse_roles(c["roles"])):
            return problem
        self.busy_ok_models = {t["model"] for r in self.roles.values() for t in r["tiers"] if t["busy_ok"]}
        decision = self._parse_decision(c.get("decision_engine") or {})
        if failed(decision):
            return decision
        self.decision = decision
        return None

    def _parse_router(self, r):
        self.listen = r.get("listen", "0.0.0.0:11434")
        self.control_listen = r.get("control_listen", "127.0.0.1:11435")
        # ADR-0153: behind a reverse proxy both apps share one loopback listener; self-calls (UI Try it, the decision
        # engine's local LLM) read self.listen and so reach that listener
        self.hosting = parse_hosting(r.get("hosting"))
        if failed(self.hosting):
            return self.hosting
        if self.hosting.proxied:
            self.listen = self.control_listen = self.hosting.listen
        nums = _numbers(r, "router", {"ollama_poll_s": False, "offline_after_misses": True, "heartbeat_interval_s": False,
                                      "heartbeat_stale_s": False, "agent_missing_problem_s": False, "ram_spill_problem_gib": False,
                                      "request_timeout_s": False, "session_affinity_ttl_s": False, "idempotency_ttl_s": False})
        if failed(nums):
            return nums
        self.poll_s = nums["ollama_poll_s"]
        self.offline_after = nums["offline_after_misses"]
        self.hb_interval_s = nums["heartbeat_interval_s"]   # Agent tick (provisioned)
        self.hb_stale_s = nums["heartbeat_stale_s"]
        if self.hb_stale_s < 2 * self.hb_interval_s:   # otherwise a node between two reports is considered "GPU unknown"
            self.hb_stale_s = 2 * self.hb_interval_s + 1
        self.agent_missing_s = nums["agent_missing_problem_s"]   # Agent was there and silent -> HA problem
        self.ram_spill_problem_gib = nums["ram_spill_problem_gib"]   # model in system RAM -> HA problem
        # Router 0.35.0 (ADR-0101): language of the problem texts for HA and /admin/problems; de = the texts before 0.35
        self.problem_language = r.get("problem_language", _d("router.problem_language"))
        if self.problem_language not in PROBLEM_LANGUAGES:
            return invalid(f"router.problem_language must be one of {PROBLEM_LANGUAGES}, not {self.problem_language!r}")
        self.expose_concrete = bool(r.get("expose_concrete_models", False))
        # ADR-0136 (TM-07): networks a NEW agent identity may enroll from; empty or absent = any address, as before
        nets = r.get("agent_enrollment_networks") or []
        if not isinstance(nets, list):
            return invalid("router.agent_enrollment_networks must be a list of IP networks (CIDR)")
        self.agent_enrollment_networks = []
        for i, raw in enumerate(nets):
            if failed(net := ip_network(raw, f"router.agent_enrollment_networks[{i}]")):
                return net
            self.agent_enrollment_networks.append(net)
        self.request_timeout_s = nums["request_timeout_s"]
        self.heartbeat_token = r.get("heartbeat_token") or ""
        self.api_tls = bool(r.get("api_tls", False))   # 11434 also TLS (cert from control_tls)
        # Rescue tool calls stranded in text (see toolcall_rescue). Default on:
        # tier applies only if Ollama parsed nothing itself, otherwise leaves everything untouched.
        self.toolcall_rescue = bool(r.get("toolcall_rescue", _d("router.toolcall_rescue")))
        bench = r.get("benchmark") or {}
        prompt = BENCH_PROMPT_DEFAULT if bench.get("prompt") is None else bench["prompt"]
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > BENCH_PROMPT_MAX_CHARS:
            return invalid(f"router.benchmark.prompt must be a nonempty text of at most {BENCH_PROMPT_MAX_CHARS} characters")
        self.bench_prompt = prompt
        # OpenAI-compatible interface /v1 (Node-RED-MCP, other OpenAI clients). Router translates to
        # /api/chat itself, because Ollama's own /v1 does not know num_ctx/keep_alive (model would reload with default context).
        oa = r.get("openai") or {}
        self.openai_enabled = bool(oa.get("enabled", True))
        # think, if client says nothing: false = response without invisible thinking (like HA AI-Tasks);
        # true = model default; null = do not set field (Ollama decides)
        self.openai_default_think = oa.get("default_think", _d("router.openai.default_think"))
        # Anthropic Messages API /v1/messages (Claude Code). Ping interval while the node is still computing the prompt:
        # Ollama sends headers only with the first token; with 196k context, this can take up to ~2 min.
        an = r.get("anthropic") or {}
        self.anthropic_enabled = bool(an.get("enabled", True))
        self.anthropic_keepalive_s = _number(an, "keepalive_s", "router.anthropic")
        if failed(self.anthropic_keepalive_s):
            return self.anthropic_keepalive_s
        # Thinking: auto = as requested by the client (thinking block), on/off = fixed. Claude Code requires adaptive thinking for every turn;
        # qwen3.8 only knows on/off and always thinks when enabled.
        self.anthropic_think = str(an.get("think", _d("router.anthropic.think")))
        if self.anthropic_think not in THINK_MODES:
            return invalid(f"router.anthropic.think must be one of {THINK_MODES}, not {self.anthropic_think!r}")
        # OpenAI Responses API /v1/responses (ADR-0189): stateless, off by default. Like router.anthropic.enabled a start
        # value (the route is registered at start) and not in settings.EDITABLE: a web UI session opens no API surface.
        rs = r.get("responses")
        if rs is not None and not isinstance(rs, dict):
            return invalid("router.responses must be a mapping")
        enabled = (rs or {}).get("enabled", False)
        if type(enabled) is not bool:
            return invalid("router.responses.enabled must be true or false")
        self.responses_enabled = enabled
        # Basic Auth for UI + /admin/*: {user: "pbkdf2:<iter>:<salt_hex>:<hash_hex>"}. Without users the control port
        # answers 503 (ADR-0053); unauthenticated loopback access only with the explicit development switch below.
        ctl_auth = r.get("control_auth") or {}
        self.control_users = dict(ctl_auth.get("users") or {})
        if type(ctl_auth.get("allow_unauthenticated_loopback", False)) is not bool:
            return invalid("router.control_auth.allow_unauthenticated_loopback must be true or false")
        self.control_open_loopback = ctl_auth.get("allow_unauthenticated_loopback", False)
        # ADR-0143 (TM-03): networks the web UI, /admin/* and /metrics answer; empty or absent = any address, as before.
        # The agents' paths (/v1/...) keep their own checks. Not in settings.EDITABLE: a stolen admin login must not widen it.
        nets = r.get("admin_networks") or []
        if not isinstance(nets, list):
            return invalid("router.admin_networks must be a list of IP networks (CIDR)")
        self.admin_networks = []
        for i, raw in enumerate(nets):
            if failed(net := ip_network(raw, f"router.admin_networks[{i}]")):
                return net
            self.admin_networks.append(net)
        listen_host = str(self.control_listen).rpartition(":")[0].strip("[]")
        # behind a proxy the networks apply to the forwarded client address, so a loopback listener needs no loopback entry
        if self.admin_networks and not self.hosting.proxied and listen_host in (*LOOPBACK_HOSTS, "localhost") \
                and not any(in_networks(host, self.admin_networks) for host in LOOPBACK_HOSTS):
            return invalid("router.admin_networks lists no loopback address, but control_listen is on loopback: every "
                           "admin request would be refused (add 127.0.0.1/32, where a local reverse proxy connects from)")
        # TLS for the Control port: {cert: <fullchain.pem>, key: <key.pem>}; missing block -> plaintext (tests only)
        tls = r.get("control_tls") or {}
        self.control_tls = (tls.get("cert"), tls.get("key")) if tls.get("cert") and tls.get("key") else None
        # ADR-0208: key exchange of the router's listeners; hybrid_preferred = the TLS library's default (hybrid
        # post-quantum first where OpenSSL has ML-KEM, classical fallback), as before. Whether this runtime can require it
        # is checked at start (tls_policy.refusal), where the router's own Python decides.
        kx = tls.get("key_exchange", tls_policy.DEFAULT_MODE)
        if kx not in tls_policy.MODES:
            return invalid(f"router.control_tls.key_exchange must be one of {', '.join(tls_policy.MODES)}, not {kx!r}")
        if kx == "hybrid_required" and self.hosting.proxied:
            return invalid("router.control_tls.key_exchange hybrid_required: behind a reverse proxy TLS ends at the proxy "
                           "(ADR-0153), so the router cannot require it; require the hybrid group X25519MLKEM768 at the proxy")
        if kx == "hybrid_required" and not self.control_tls:
            return invalid("router.control_tls.key_exchange hybrid_required needs control_tls.cert and control_tls.key: "
                           "without them the router's listeners speak plain HTTP")
        self.control_tls_key_exchange = kx
        self.public_url = r.get("public_url", "")
        sd = r.get("state_dir")
        if sd is not None and not (isinstance(sd, str) and (sd.startswith("/") or os.path.isabs(sd))):
            return invalid("router.state_dir must be an absolute path")   # os.path.isabs: D:\... on a Windows host
        # Stage 1: Request size limits (413 before backend) and session affinity expiry
        lim = r.get("limits") or {}
        self.limits = _numbers(lim, "router.limits", {"max_images": True, "max_tools": True, "max_messages": True})
        if failed(self.limits):
            return self.limits
        self.session_ttl_s = nums["session_affinity_ttl_s"]
        self.idempotency_ttl_s = nums["idempotency_ttl_s"]   # Stage 6: Retries with Idempotency-Key

    def _parse_client_auth(self, ca):
        # Client authentication on API port 11434 (Stage 2, design/roadmap.md). mode: observe = serve all,
        # count unknowns and log to audit; enforce = 401 without valid identity. clients: {name: {token_sha256,
        # ip: [..], roles: [..]|["*"], models: bool, requests_per_minute}}. No clients block = port open as before.
        mode = ca.get("mode", _d("router.client_auth.mode"))
        if mode not in ("observe", "enforce"):
            return invalid(f"client_auth.mode must be observe or enforce, not {mode!r}")
        clients = {}
        for name, spec in (ca.get("clients") or {}).items():
            spec = dict(spec or {})
            th = (spec.get("token_sha256") or "").strip().lower()
            if th and (len(th) != 64 or any(ch not in "0123456789abcdef" for ch in th)):
                return invalid(f"client_auth.clients.{name}.token_sha256 must be 64 hex characters")
            projects = spec.get("session_projects", [])
            if not isinstance(projects, list) or any(not isinstance(p, str) or not p.strip() or len(p) > 128
                                                     or any(ord(ch) < 32 for ch in p) for p in projects):
                return invalid("client_auth session_projects must be a list of nonempty project names (max 128 characters)")
            spec["session_projects"] = projects
            spec["token_sha256"] = th
            spec["ip"] = [str(x) for x in (spec.get("ip") or [])]
            spec["roles"] = [str(x) for x in (spec.get("roles") or ["*"])]
            # ADR-0052: concrete model names only with an explicit grant. A missing key used to mean true (ADR-0046);
            # warn so an operator sees which clients lost concrete names with this release.
            if "models" in spec:   # ADR-0140: true, false or an allowlist of concrete model names
                grant = model_grant(spec["models"], f"client_auth.clients.{name}.models")
                if failed(grant):
                    return grant
                spec["models"] = grant
            if "models" not in spec and spec.get("inference", True) is not False:
                log.warning("client_auth.clients.%s: no 'models' setting - concrete model names are denied (ADR-0052); "
                            "set models: true to keep them", name)
            spec["models"] = spec.get("models", False)
            # Permission for POST /rerank (rerank.py), default no. Detection also via ip: Hindsight TEI client sends no header.
            if type(spec.get("rerank", False)) is not bool:
                return invalid(f"client_auth.clients.{name}.rerank must be true or false")
            spec["rerank"] = spec.get("rerank", False)
            # inference: false = only POST /rerank and GET /info (auth.inference_refusal); default true as before
            if type(spec.get("inference", True)) is not bool:
                return invalid(f"client_auth.clients.{name}.inference must be true or false")
            spec["inference"] = spec.get("inference", True)
            if spec["rerank"] and spec["inference"] and "*" in spec["roles"]:
                log.warning("client_auth.clients.%s: rerank: true without inference: false and without a roles limit - the client "
                            "may also call every role", name)
            if spec.get("requests_per_minute") is not None:   # null = no limit
                rpm = number(spec["requests_per_minute"], f"client_auth.clients.{name}.requests_per_minute", integer=True)
                if failed(rpm):
                    return rpm
                spec["requests_per_minute"] = rpm
            # ADR-0063 (TM-08): per-client bounds; absent = auth.DEFAULT_MAX_CONCURRENT / DEFAULT_MAX_BODY_MIB
            for key, low, high in (("max_concurrent", 1, 256), ("max_body_mib", 1, 64)):
                if spec.get(key) is not None and (type(spec[key]) is not int or not low <= spec[key] <= high):
                    return invalid(f"client_auth.clients.{name}.{key} must be an integer between {low} and {high}")
            # ADR-0135 (TM-08): the client's monthly spend on cloud tiers, in the catalogue currency; 0/absent = no limit
            budget = spec.get("cloud_budget_month")
            if budget is not None and (type(budget) not in (int, float) or not 0 <= budget <= 100_000):
                return invalid(f"client_auth.clients.{name}.cloud_budget_month must be a number between 0 and 100000")
            if spec.get("max_priority") is not None and spec["max_priority"] not in PRIORITIES:   # Stage 3: Class truncation
                return invalid(f"client_auth.clients.{name}.max_priority must be one of {PRIORITIES}")
            clients[str(name)] = spec
        # locked (Audit 2026-09-16): true = mode changeable ONLY via config.yaml + Deploy; UI setting and
        # POST /admin/client_auth are rejected (403/400 + audit entry). A compromised UI account cannot then
        # switch Client Auth to observe via a click.
        # ADR-0132 (TM-15): size rotation of the audit log; 0 or absent = no rotation, as before.
        for key, low, high in (("audit_log_max_mib", 0, 4096), ("audit_log_keep", 1, 100)):
            if ca.get(key) is not None and (type(ca[key]) is not int or not low <= ca[key] <= high):
                return invalid(f"client_auth.{key} must be an integer between {low} and {high}")
        self.client_auth = {"mode": mode, "clients": clients, "locked": bool(ca.get("locked", False)),
                            "audit_log": ca.get("audit_log", "/var/log/skirnir-router/audit.jsonl"),
                            "audit_log_max_mib": ca.get("audit_log_max_mib") or 0,
                            "audit_log_keep": ca.get("audit_log_keep") or AUDIT_LOG_KEEP_DEFAULT}

    def _parse_cloud(self, cl):
        # Stage 5: Cloud providers as tiers in roles (cloud.py). No per-client opt-in: the role allows it, the client can
        # opt out via routing.execution: local or clients.<c>.cloud: false.
        classes = [str(x) for x in (cl.get("data_classes") or DATA_CLASSES_DEFAULT)]
        for key in ("default_data_class", "max_cloud_data_class"):
            if cl.get(key, _d(f"router.cloud.{key}")) not in classes:
                return invalid(f"router.cloud.{key} must be one of the data classes {classes}")
        scan = cl.get("credential_scan", _d("router.cloud.credential_scan"))
        if scan not in ("block", "off"):
            return invalid("router.cloud.credential_scan must be block or off")
        currency = cl.get("currency", _d("router.cloud.currency"))   # ADR-0105: display only, the router never converts
        if not isinstance(currency, str) or not cost_keys.CURRENCY_PATTERN.match(currency):
            return invalid("router.cloud.currency must be a three-letter currency code in capitals, such as CHF, EUR or USD")
        allow = {"api.openai.com", "api.anthropic.com", "generativelanguage.googleapis.com"} | {str(h) for h in (cl.get("egress_allow") or [])}
        providers = {}
        for pname, spec in (cl.get("providers") or {}).items():
            spec = dict(spec or {})
            if spec.get("kind") not in ("openai", "anthropic"):
                return invalid(f"router.cloud.providers.{pname}.kind must be openai or anthropic")
            raw_url = spec.get("base_url")
            if not isinstance(raw_url, str) or any(c in raw_url for c in ("?", "#", "\\")) or any(c.isspace() or ord(c) < 32 for c in raw_url):
                return invalid(f"router.cloud.providers.{pname}.base_url: expected a provider URL without query or fragment")
            try:
                url = URL(raw_url)
                host = url.raw_host
                port = url.port
            except ValueError:  # exception-ok: malformed URL authority or port at the configuration boundary
                return invalid(f"router.cloud.providers.{pname}.base_url: invalid URL")
            if url.raw_user is not None or url.raw_password is not None or not host or host not in allow or not port:
                return invalid(f"router.cloud.providers.{pname}.base_url: expected an allowlisted host without credentials")
            if url.scheme != "https" and not (url.scheme == "http" and host in ("127.0.0.1", "::1")):
                return invalid(f"router.cloud.providers.{pname}.base_url: HTTPS required outside literal loopback")
            if not spec.get("api_key_env"):
                return invalid(f"router.cloud.providers.{pname}.api_key_env missing")
            if spec.get("max_data_class") is not None and spec["max_data_class"] not in classes:
                return invalid(f"router.cloud.providers.{pname}.max_data_class must be one of the data classes {classes}")
            # ADR-0099: only the configuration file sets trust (not in settings.EDITABLE, ADR-0016). An institutional
            # provider may receive data above max_cloud_data_class, but the highest class never leaves the house.
            spec["trust"] = spec.get("trust", "cloud")
            if spec["trust"] not in TRUST_LEVELS:
                return invalid(f"router.cloud.providers.{pname}.trust must be one of {list(TRUST_LEVELS)}")
            if spec["trust"] == "institutional" and spec.get("max_data_class") == classes[-1]:
                return invalid(f"router.cloud.providers.{pname}.max_data_class: the highest data class ({classes[-1]}) "
                               "never leaves the house, not even to an institutional provider")
            spec["enabled"] = bool(spec.get("enabled", True))
            # cloud.py converts these when a request is served; absent = its default there, null = not set (budget 0,
            # timeout router.request_timeout_s, as settings.EDITABLE treats null). A number stays as written, numeric
            # text becomes its number (int("8.0") would fail there).
            for key, integer in (("budget_month", False), ("warn_at_percent", False), ("timeout_s", False), ("max_inflight", True)):
                if spec.get(key, 0) is None and key in ("budget_month", "timeout_s"):
                    del spec[key]
                elif key in spec:
                    value = number(spec[key], f"router.cloud.providers.{pname}.{key}", integer=integer)
                    if failed(value):
                        return value
                    if isinstance(spec[key], str):
                        spec[key] = value
            providers[str(pname)] = spec
        privacy = parse_privacy_config(cl.get("privacy_check"))
        if failed(privacy):
            return privacy
        self.cloud = {"enabled": bool(cl.get("enabled", _d("router.cloud.enabled"))), "data_classes": classes,
                      "default_data_class": cl.get("default_data_class", _d("router.cloud.default_data_class")),
                      "max_cloud_data_class": cl.get("max_cloud_data_class", _d("router.cloud.max_cloud_data_class")),
                      "credential_scan": scan, "egress_allow": sorted(allow), "providers": providers, "privacy_check": privacy,
                      "currency": currency}
        for cname, cspec in self.client_auth["clients"].items():
            if cspec.get("data_class") is not None and cspec["data_class"] not in classes:
                return invalid(f"client_auth.clients.{cname}.data_class must be one of the data classes {classes}")
            if cspec.get("privacy_check") is not None and type(cspec["privacy_check"]) is not bool:
                return invalid(f"client_auth.clients.{cname}.privacy_check must be boolean")
            if cspec.get("privacy_check") is True and not privacy.enabled:
                return invalid(f"client_auth.clients.{cname}.privacy_check needs router.cloud.privacy_check.enabled: true")

    def _check_skill_grants(self):
        """ADR-0198: a project bound to a skills scope lists, fetches and proposes skills, nothing else. The options of
        fact recall and deletion would do nothing there, so loading refuses them instead of ignoring them."""
        def skills(grant):
            return grant["scope"] and self.memory_scopes.get(grant["scope"], {}).get("kind") == "skills"
        for principal, client in self.client_auth["clients"].items():
            policy = client["memory"]
            for project, grant in policy["projects"].items():
                bound = skills(grant)
                if bound and (grant["delete"] or grant["recall_into_tools"] or grant["allow_cloud"] or grant["recall_with"]):
                    return invalid(f"client {principal} project {project} is bound to skills scope {grant['scope']}: "
                                   "delete, recall_into_tools, allow_cloud and recall_with are refused there")
                if not bound and any(skills(policy["projects"][other]) for other in grant["recall_with"]):
                    return invalid(f"client {principal} project {project}: recall_with cannot name a project bound to a skills scope")
                if bound and policy["default_project"] == project:
                    return invalid(f"client {principal}: default_project cannot be a project bound to a skills scope")
        return None

    def _check_review(self):
        """ADR-0145: a reviewed shared scope holds writes in the durable outbox, and every reviewer can read the scope.
        A skills scope (ADR-0198) keeps its proposals in its own table, so it needs no outbox."""
        clients = self.client_auth["clients"]
        for alias, shared in self.memory_scopes.items():
            if not shared["review"]:
                continue
            if shared.get("kind") != "skills" and not self.hindsight.outbox_enabled:
                # a held write must survive a restart; the in-memory queue would deliver it or lose it
                return invalid(f"memory_scopes.{alias}.review needs router.hindsight.outbox_enabled")
            for reviewer in shared["reviewers"]:
                if reviewer not in clients:
                    return invalid(f"memory_scopes.{alias}.reviewers names an unknown client: {reviewer}")
                grants = ((clients[reviewer].get("memory") or {}).get("projects") or {}).values()
                if not any(g["scope"] == alias and g["read"] for g in grants):
                    return invalid(f"reviewer {reviewer} of memory scope {alias} needs a project grant with read on it")
        return None

    def _parse_wol(self, w):
        nums = _numbers(w, "router.wol", {"wait_up_s": False, "retry_interval_s": False, "cooldown_s": False})
        if failed(nums):
            return nums
        self.wol_wait_s, self.wol_retry_s, self.wol_cooldown_s = nums["wait_up_s"], nums["retry_interval_s"], nums["cooldown_s"]
        self.wol_broadcasts = list(w.get("broadcast_addresses", ["255.255.255.255"]))
        return None

    def _parse_quality_gate(self, ou):
        """ADR-0176: the Ollama update quality gate's keys into self.ollama_update (`quality`: the loaded probe set or
        None = off), or a Problem. A relative probe path is relative to the configuration file."""
        where = "modes.ollama_update"
        min_lost = ou.get("quality_min_lost", _d(f"{where}.quality_min_lost"))
        if isinstance(min_lost, bool) or not isinstance(min_lost, int) or not 1 <= min_lost <= 100:
            return invalid(f"{where}.quality_min_lost: a whole number from 1 to 100 expected")
        budget = ou.get("quality_pass_budget_min", _d(f"{where}.quality_pass_budget_min"))
        if isinstance(budget, bool) or not isinstance(budget, (int, float)) or not 1 <= budget <= 240:
            return invalid(f"{where}.quality_pass_budget_min: minutes from 1 to 240 expected")
        path = ou.get("quality_probes") or ""
        if not isinstance(path, str):
            return invalid(f"{where}.quality_probes: a file path or empty (off) expected")
        self.ollama_update.update(quality_min_lost=min_lost, quality_pass_budget_min=float(budget), quality=None)
        if not path:
            return None
        if not (self.ollama_update["canary"] or self.agent_update["canary"]):
            return invalid(f"{where}.quality_probes needs a canary ({where}.canary or modes.agent_update.canary): "
                           "the probes run on it")
        full = path if os.path.isabs(path) else os.path.join(os.path.dirname(os.path.abspath(self.path)), path)
        probes = quality_probes.load(full)
        if failed(probes):
            return probes
        self.ollama_update["quality"] = probes
        return None

    def _quality_window_fits(self):
        """ADR-0176: the canary's A/A baseline (two passes) must fit into the night window, else the canary would never
        be updated and nothing would say why. None when it fits (or there is no gate or no window), else a Problem."""
        ou = self.ollama_update
        start, end = ou["window_start"], ou["window_end"]
        if ou.get("quality") is None or not start or not end:
            return None
        a, b = int(start[:2]) * 60 + int(start[3:5]), int(end[:2]) * 60 + int(end[3:5])
        span = (b - a) % 1440 or 1440
        need = 2 * ou["quality_pass_budget_min"] + QUALITY_WINDOW_MARGIN_MIN
        if span < need:
            return invalid(f"modes.ollama_update.quality_pass_budget_min: the window {start}-{end} has {span} min, the "
                           f"canary's baseline needs twice the pass budget plus {QUALITY_WINDOW_MARGIN_MIN} min "
                           f"({need:g} min); lower the budget or widen the window")
        return None

    def _parse_modes(self, m):
        be = m.get("busy_enter") or {}
        enter = _numbers(be, "modes.busy_enter", dict.fromkeys(("gpu_util_pct", "sustain_s", "or_foreign_vram_gib", "foreign_sustain_s",
                                                                "util_requires_foreign_gib", "game_sustain_s", "game_min_gpu_gib",
                                                                "game_min_gpu_pct"), False))
        if failed(enter):
            return enter
        leave = _numbers(m.get("busy_exit") or {}, "modes.busy_exit", dict.fromkeys(("below_for_s", "gpu_util_pct", "game_quiet_s"), False))
        if failed(leave):
            return leave
        self.busy_util = enter["gpu_util_pct"]
        self.busy_sustain = enter["sustain_s"]
        self.busy_foreign_gib = enter["or_foreign_vram_gib"]
        self.foreign_sustain = enter["foreign_sustain_s"]
        self.util_requires_foreign_gib = enter["util_requires_foreign_gib"]
        self.busy_exit_s = leave["below_for_s"]
        # Hysteresis (0.6.8): once busy, the node stays busy as long as utilization is above this threshold AND foreign
        # VRAM is occupied (util_requires_foreign_gib) - otherwise a game with 31-44% load would flap around the entry threshold
        self.busy_exit_util = leave["gpu_util_pct"]
        # Agent >= 0.17.0 reports game and main memory (Router 0.7.0): a game makes it busy (after game_sustain_s), then
        # waits for free game_quiet_s; memory pressure (RAM or Commit free below min_free_gib, polls Heartbeats in a row) blocks
        # cold loading and prewarming, but evicts nothing
        self.busy_game = bool(be.get("game", _d("modes.busy_enter.game")))
        self.game_sustain = enter["game_sustain_s"]
        # 0.8.7 / Agent 0.19.0: if the agent reports the game's GPU demand, it only becomes busy if the game itself requires that much
        # graphics memory (own + shared) or engine utilization - or under memory pressure. Without reporting, as before.
        self.game_min_gpu_gib = enter["game_min_gpu_gib"]
        self.game_min_gpu_pct = enter["game_min_gpu_pct"]
        self.game_exit_s = leave["game_quiet_s"]
        self.memory_pressure = _numbers(m.get("memory_pressure") or {}, "modes.memory_pressure", {"min_free_gib": False, "polls": True})
        if failed(self.memory_pressure):
            return self.memory_pressure
        reserve = m.get("vram_reserve_gib") or {"free": _d("modes.vram_reserve_gib.free"), "busy": _d("modes.vram_reserve_gib.busy")}
        self.reserve = _numbers(reserve, "modes.vram_reserve_gib", dict.fromkeys(reserve, False))
        if failed(self.reserve):
            return self.reserve
        nums = _numbers(m, "modes", dict.fromkeys(("unload_on_busy_interval_s", "vram_settle_s", "fit_overhead_gib"), False))
        if failed(nums):
            return nums
        self.keep_alive = m.get("keep_alive") or {"free": _d("modes.keep_alive.free"), "busy": _d("modes.keep_alive.busy")}
        self.unload_on_busy = bool(m.get("unload_on_busy", _d("modes.unload_on_busy")))
        self.unload_on_busy_interval_s = nums["unload_on_busy_interval_s"]   # Minimum interval of the safety net
        self.vram_settle_s = nums["vram_settle_s"]   # Lag until nvidia-smi has tracked an unload
        self.overhead_gib = nums["fit_overhead_gib"]
        # warm first: an already loaded model from the tier list beats a cold start of a higher tier
        self.warm_first = bool(m.get("warm_first", _d("modes.warm_first")))
        # Context fit (0.50.0, ADR-0160): before the selection, skip tiers whose context cannot hold the prompt plus a reserve
        # for the answer, and refuse a request none can hold instead of letting Ollama truncate it. Off by default.
        if failed(problem := self._parse_context_fit(m.get("context_fit"))):
            return problem
        # Answer retry (0.55.0, ADR-0169): a not streamed answer that is empty, only thinking or a lost tool call is retried
        # once on a later tier with another model. Off by default; per role answer_retry.
        self.answer_retry = m.get("answer_retry", _d("modes.answer_retry"))
        if not isinstance(self.answer_retry, bool):
            return invalid("modes.answer_retry: true or false expected")
        # Prefix affinity (0.60.0, ADR-0175): a request without routing.session_id stays on the node whose prompt cache holds
        # its conversation's start (keyed hash, scoped by client). Off by default; per role prefix_affinity.
        self.prefix_affinity = m.get("prefix_affinity", _d("modes.prefix_affinity"))
        if not isinstance(self.prefix_affinity, bool):
            return invalid("modes.prefix_affinity: true or false expected")
        # Prewarming of rank-1 models so the list doesn't stay stuck on the small model after busy
        pw = m.get("prewarm") or {}
        self.prewarm_on_free = bool(pw.get("on_free", _d("modes.prewarm.on_free")))
        self.prewarm_on_online = bool(pw.get("on_online", _d("modes.prewarm.on_online")))
        prewarm = _numbers(pw, "modes.prewarm", dict.fromkeys(("free_delay_s", "online_delay_s", "residency_idle_s", "residency_check_s"), False))
        if failed(prewarm):
            return prewarm
        self.prewarm_free_delay = prewarm["free_delay_s"]
        self.prewarm_online_delay = prewarm["online_delay_s"]
        # Residency: if a specifically requested foreign model evicted the rank-1 model and hasn't been used for residency_idle_s,
        # rank-1 is prewarmed again. Without this, "warm first" would permanently prefer the fallback tier on
        # ANOTHER node (2026-09-10: glm evicted qwen, everything ran on gpu-laptop/gemma4:12b). 0 = off.
        self.residency_idle_s = prewarm["residency_idle_s"]
        self.residency_check_s = prewarm["residency_check_s"]
        # Stage 3 Scheduler: weighted score (scheduler.score), Circuit Breaker per node, Admission Control
        weights = m.get("score") or {}
        if not isinstance(weights, dict):
            return invalid("modes.score: a mapping weight -> number expected")
        if unknown := [k for k in weights if k not in settings_mod.SCORE_KEYS]:
            return invalid(f"modes.score.{unknown[0]}: unknown weight (known: {', '.join(settings_mod.SCORE_KEYS)})")
        self.score = _numbers(weights, "modes.score", dict.fromkeys(settings_mod.SCORE_KEYS, False))
        if failed(self.score):
            return self.score
        self.breaker = _numbers(m.get("breaker") or {}, "modes.breaker", {"failures": True, "window_s": False, "open_s": False})
        if failed(self.breaker):
            return self.breaker
        # Wait budget per class (admission.max_wait_s): max_wait_s applies to normal
        self.admission = _numbers(m.get("admission") or {}, "modes.admission",
                                  {"max_inflight_default": True, "aging_s": False, "max_wait_s": False, "max_queue": True,
                                   "max_wait_interactive_s": False, "max_wait_batch_s": False})
        if failed(self.admission):
            return self.admission
        # GPU guard (design/gpu-guard.md): the agent sets the power limit, the router reacts to its status -
        # Stage 2 (throttled) caps parallelism, high load costs score, problems (unavailable, rejected,
        # voltage, temperature) go to HA. require_fresh_status: cap even without fresh status (costs
        # parallelism on every agent failure, hence default off).
        gg = m.get("gpu_guard") or {}
        guard = _numbers(gg, "modes.gpu_guard", {"throttled_max_inflight": True, "score_penalty": False})
        if failed(guard):
            return guard
        self.gpu_guard = {"enabled": bool(gg.get("enabled", _d("modes.gpu_guard.enabled"))), **guard,
                          "require_fresh_status": bool(gg.get("require_fresh_status", _d("modes.gpu_guard.require_fresh_status")))}
        # Agent update via router (agentupdate.py): Rollout loop on/off, canary node, wait time, optional
        # Public operator key for self-checking the manifest before sending.
        au = m.get("agent_update") or {}
        if failed(agent_clean := _number(au, "canary_clean_h", "modes.agent_update")):
            return agent_clean
        self.agent_update = {"enabled": bool(au.get("enabled", _d("modes.agent_update.enabled"))), "canary": au.get("canary") or "",
                             "canary_clean_h": agent_clean, "public_key": au.get("public_key") or ""}
        # Ollama update via router (ollamaupdate.py, 0.3.0): version check on GitHub, rollout in night window,
        # Canary (empty = same as agent update).
        ou = m.get("ollama_update") or {}
        # spill_gate_gib (ADR-0159): GiB more in system RAM than under the previous version -> rollout holds; 0 = off
        ollama_nums = _numbers(ou, "modes.ollama_update", dict.fromkeys(("canary_clean_h", "check_interval_h", "spill_gate_gib"), False))
        if failed(ollama_nums):
            return ollama_nums
        self.ollama_update = {"enabled": bool(ou.get("enabled", _d("modes.ollama_update.enabled"))), "canary": ou.get("canary") or "",
                              "canary_clean_h": ollama_nums["canary_clean_h"],
                              "window_start": str(ou.get("window_start", _d("modes.ollama_update.window_start")) or ""),
                              "window_end": str(ou.get("window_end", _d("modes.ollama_update.window_end")) or ""),
                              "timezone": str(ou.get("timezone", _d("modes.ollama_update.timezone")) or ""),
                              "check_interval_h": ollama_nums["check_interval_h"],
                              "release_url": str(ou.get("release_url", _d("modes.ollama_update.release_url")) or ""),
                              "release_source": ou.get("release_source", _d("modes.ollama_update.release_source")),
                              "spill_gate_gib": ollama_nums["spill_gate_gib"]}
        if not 0 <= self.ollama_update["spill_gate_gib"] <= 64:
            return invalid("modes.ollama_update.spill_gate_gib must be between 0 (off) and 64")
        if failed(quality := self._parse_quality_gate(ou)):
            return quality
        # ADR-0117: github = the GitHub API's release description (default, as before); document = a neutral release
        # document at release_url, fetched under the transport rules of ADR-0124 (final HTTPS URL, no redirect)
        if self.ollama_update["release_source"] not in RELEASE_SOURCES:
            return invalid(f"modes.ollama_update.release_source must be one of {list(RELEASE_SOURCES)}")
        if self.ollama_update["release_source"] == "document":
            if failed(url := egress_url(self.ollama_update["release_url"], "modes.ollama_update.release_url")):
                return url
        if self.ollama_update["timezone"]:
            import zoneinfo
            # Only check where a timezone database exists: the local schema check in deploy.py runs on Windows Python
            # without tzdata and would otherwise reject every zone (2026-09-27)
            if zoneinfo.available_timezones() and self.ollama_update["timezone"] not in zoneinfo.available_timezones():
                return invalid(f"modes.ollama_update.timezone: unknown time zone {self.ollama_update['timezone']!r}")
        for k in ("window_start", "window_end"):
            v = self.ollama_update[k]
            if v and not re.match(r"^\d{2}:\d{2}$", v):
                return invalid(f"modes.ollama_update.{k}: HH:MM expected, not {v!r}")
        if failed(fits := self._quality_window_fits()):
            return fits
        # Router 0.16.0: OpenAI-compatible servers (Strata) only in a window or on request (poll.upstream_window_check)
        uw = m.get("upstream_window") or {}
        if failed(idle_hold := _number(uw, "idle_hold_s", "modes.upstream_window")):
            return idle_hold
        self.upstream_window = {"enabled": bool(uw.get("enabled", _d("modes.upstream_window.enabled"))),
                                "window_start": str(uw.get("window_start", _d("modes.upstream_window.window_start")) or ""),
                                "window_end": str(uw.get("window_end", _d("modes.upstream_window.window_end")) or ""),
                                "timezone": str(uw.get("timezone", _d("modes.upstream_window.timezone")) or ""),
                                "idle_hold_s": idle_hold}
        if self.upstream_window["timezone"]:
            import zoneinfo
            if zoneinfo.available_timezones() and self.upstream_window["timezone"] not in zoneinfo.available_timezones():
                return invalid(f"modes.upstream_window.timezone: unknown time zone {self.upstream_window['timezone']!r}")
        for k in ("window_start", "window_end"):
            v = self.upstream_window[k]
            if not re.match(r"^\d{2}:\d{2}$", v):
                return invalid(f"modes.upstream_window.{k}: HH:MM expected, not {v!r}")

    def _parse_models(self, models):
        self.models = models
        for mname, spec in self.models.items():
            caps = (spec or {}).get("capabilities")
            if caps is not None and (not isinstance(caps, dict) or not all(isinstance(v, bool) for v in caps.values())):
                return invalid(f"models.{mname}.capabilities must be a mapping capability -> true/false")
            if (spec or {}).get("cloud"):
                if spec["cloud"] not in self.cloud["providers"]:
                    return invalid(f"models.{mname}.cloud: provider {spec['cloud']} is not configured under router.cloud.providers")
            elif (spec or {}).get("weights_gib") is None:
                return invalid(f"models.{mname}: weights_gib missing (local model) or cloud: <provider> (cloud model)")
            else:   # real_gib and need_gib compute with these for every request that may load the model
                for key in ("weights_gib", "kv_gib_per_1k"):
                    if key in spec and failed(problem := number(spec[key], f"models.{mname}.{key}")):
                        return problem
            if (spec or {}).get("max_parallel"):   # absent, 0 or null = no limit per model (max_parallel())
                if failed(limit := number(spec["max_parallel"], f"models.{mname}.max_parallel", integer=True)):
                    return limit
                spec["max_parallel"] = limit
            # cloud.request_cost books the spend after the provider answered: a price it cannot read there would leave the
            # request uncounted against the budgets (TM-08). null = no price, as before.
            prices = (spec or {}).get("price_per_m")
            if prices is not None:
                if not isinstance(prices, dict):
                    return invalid(f"models.{mname}.price_per_m: a mapping input/output -> price per million tokens expected")
                for key in ("input", "output"):
                    if key in prices and failed(problem := number(prices[key], f"models.{mname}.price_per_m.{key}")):
                        return problem
            off = (spec or {}).get("reasoning_off")
            if off is not None:
                if off not in REASONING_OFF:
                    return invalid(f"models.{mname}.reasoning_off: one of {', '.join(REASONING_OFF)}, not {off!r}")
                if not spec.get("cloud") or spec.get("reasoning") is not True:
                    return invalid(f"models.{mname}.reasoning_off needs cloud: <provider> and reasoning: true - it names the "
                                   "reasoning_effort value that turns a cloud model's reasoning off (ADR-0098)")
            kind = self.cloud["providers"][spec["cloud"]].get("kind") if (spec or {}).get("cloud") else None
            if failed(problem := reasoning.check_entry(mname, spec or {}, kind)):
                return problem

    def _parse_context_fit(self, raw):
        """modes.context_fit (ADR-0160) as {enabled, output_reserve_tokens, max_output_reserve_tokens}, or a Problem."""
        if raw is None:
            raw = {}
        if not isinstance(raw, dict):
            return invalid("modes.context_fit: must be a mapping")
        enabled = raw.get("enabled", _d("modes.context_fit.enabled"))
        if not isinstance(enabled, bool):
            return invalid("modes.context_fit.enabled: true or false expected")
        fit = {"enabled": enabled}
        for key in ("output_reserve_tokens", "max_output_reserve_tokens"):
            v = number(raw.get(key, _d(f"modes.context_fit.{key}")), f"modes.context_fit.{key}", integer=True)
            if failed(v):
                return v
            if not 0 <= v <= CONTEXT_FIT_MAX_RESERVE:
                return invalid(f"modes.context_fit.{key} must be between 0 and {CONTEXT_FIT_MAX_RESERVE}")
            fit[key] = v
        self.context_fit = fit
        return None

    def _parse_roles(self, roles):
        self.roles = {}
        for rname, r in roles.items():
            if not isinstance(r, dict):
                return invalid(f"roles.{rname}: must be a mapping with tiers")
            if not isinstance(r.get("tiers"), list):
                return invalid(f"roles.{rname}.tiers: missing - a role lists its tiers ({{model, num_ctx}} each)")
            exposed = r.get("exposed_as", f"{rname}:latest")
            tiers = []
            for i, t in enumerate(r["tiers"]):
                tier = _role_tier(f"roles.{rname}.tiers[{i}]", t, self.models)
                if failed(tier):
                    return tier
                if (self.models[t["model"]] or {}).get("cloud"):
                    tier["cloud"] = self.models[t["model"]]["cloud"]   # Stage 5: Cloud tier
                tiers.append(tier)
            lf = r.get("latency_first")   # None = globale Einstellung warm_first
            prio = r.get("priority", "normal")   # Stage 3: Standard class of the role (routing.priority overrides)
            if prio not in PRIORITIES:
                return invalid(f"role {rname}: priority must be one of {PRIORITIES}")
            options = role_options(rname, r.get("options"))
            if failed(options):
                return options
            append = role_system_append(rname, r.get("system_append"), self.models)
            if failed(append):
                return append
            fit = r.get("context_fit")   # None = global modes.context_fit.enabled (ADR-0160)
            if fit is not None and not isinstance(fit, bool):
                return invalid(f"roles.{rname}.context_fit: true, false or empty (global modes.context_fit.enabled) expected")
            retry = r.get("answer_retry")   # None = global modes.answer_retry (ADR-0169)
            if retry is not None and not isinstance(retry, bool):
                return invalid(f"roles.{rname}.answer_retry: true, false or empty (global modes.answer_retry) expected")
            prefix = r.get("prefix_affinity")   # None = global modes.prefix_affinity (ADR-0175)
            if prefix is not None and not isinstance(prefix, bool):
                return invalid(f"roles.{rname}.prefix_affinity: true, false or empty (global modes.prefix_affinity) expected")
            role = {"name": rname, "exposed": exposed, "tiers": tiers,
                    "latency_first": self.warm_first if lf is None else bool(lf),
                    "latency_first_override": lf, "priority": prio, "options": options, "system_append": append,
                    "context_fit": self.context_fit["enabled"] if fit is None else fit, "context_fit_override": fit,
                    "answer_retry": self.answer_retry if retry is None else retry, "answer_retry_override": retry,
                    "prefix_affinity": self.prefix_affinity if prefix is None else prefix, "prefix_affinity_override": prefix}
            for kind in ("canary", "shadow"):   # Stage 6: Measure candidate model with real traffic
                spec = r.get(kind)
                if spec:
                    where = f"roles.{rname}.{kind}"
                    # num_ctx may be left out here: the candidate then gets the context of the role's first tier
                    inherited = tiers[0]["num_ctx"] if tiers else None
                    candidate = _role_tier(where, {"num_ctx": inherited, **spec}, self.models)
                    if failed(candidate):
                        return candidate
                    pct = number(spec.get("percent", 0), f"{where}.percent")
                    if failed(pct):
                        return pct
                    if not 0 <= pct <= 100:
                        return invalid(f"role {rname}: {kind}.percent must be between 0 and 100")
                    role[kind] = {**candidate, "percent": pct}
            self.roles[exposed] = role

    def _parse_decision(self, de):
        """Check decision_engine: options are roles (short name), the auto role must not be a real role, the chain
        only knows known engines and jevlike needs an endpoint."""
        out = dict(de)
        if not de.get("enabled"):
            out["enabled"] = False
            return out
        role_names = {r["name"] for r in self.roles.values()}
        role = str(de.get("role") or "auto")
        if role in role_names or f"{role}:latest" in self.roles:
            return invalid(f"decision_engine.role {role!r} is already a role")
        options = [str(o) for o in (de.get("options") or [])]
        unknown = [o for o in options if o not in role_names]
        if len(options) < 2 or unknown:
            return invalid(f"decision_engine.options: at least two roles, unknown: {unknown}")
        default = str(de.get("default") or options[0])
        if default not in options:
            return invalid(f"decision_engine.default {default!r} is not in options")
        chain = [str(e) for e in (de.get("chain") or ["rules"])]
        bad = [e for e in chain if e not in DECISION_ENGINES]
        if bad:
            return invalid(f"decision_engine.chain: unknown engine {bad} (allowed: {DECISION_ENGINES})")
        if "jevlike" in chain and not (de.get("jevlike") or {}).get("endpoint"):
            return invalid("decision_engine.jevlike.endpoint missing, but jevlike is in the chain")
        if "local_llm" in chain and not (de.get("local_llm") or {}).get("model"):
            return invalid("decision_engine.local_llm.model missing, but local_llm is in the chain")
        given = de.get("observe_light")
        if given is not None and not isinstance(given, list):
            return invalid("decision_engine.observe_light must be a list of options")
        if given is None:   # absent: the default, limited to the engine's options (other names could never match a class)
            light = [o for o in OBSERVE_LIGHT_DEFAULT if o in options]
        else:               # a list, also an empty one, is taken as given
            light = [str(o) for o in given]
            if [o for o in light if o not in options]:
                return invalid(f"decision_engine.observe_light: only options of the engine ({options}), not {light}")
        if "embed" in chain and not (de.get("embed") or {}).get("endpoint"):
            return invalid("decision_engine.embed.endpoint missing, but embed is in the chain")
        if "tfidf" in chain and not (de.get("tfidf") or {}).get("model_path"):
            return invalid("decision_engine.tfidf.model_path missing, but tfidf is in the chain")
        for k, lo, hi in (("min_top_probability", 0, 1), ("min_margin", 0, 1), ("max_entropy_ratio", 0, 1)):
            v = (de.get("policy") or {}).get(k)
            if v is None:
                continue
            if failed(v := number(v, f"decision_engine.policy.{k}")):
                return v
            if not lo <= v <= hi:
                return invalid(f"decision_engine.policy.{k} must be between {lo} and {hi}")
        out.update({"enabled": True, "role": role, "options": options, "default": default, "chain": chain, "observe_light": light})
        return out

    def catalog_twin(self, model):
        """Catalog entry for a name: direct or via same digest (alias like `mein-assistent`)."""
        if model in self.models:
            return self.models[model]
        for n in state.NODES.values():
            d = n.digest_of.get(model)
            if d is None:
                continue
            for cm in self.models:
                if n.digest_of.get(cm) == d:
                    return self.models[cm]
        return None

    def real_gib(self, model, ctx):
        """Real usage (without fit bonus) of a loaded model at `ctx`, if the catalog measured it
        (`real: true`, since 0.3.5), else None. /api/ps reports only part: qwen3.6:35b-a3b at 196k 21.0 GiB,
        nvidia-smi shows 26.4 GiB more than with empty Ollama (measured 2026-09-30). Without this number the
        router underestimated loaded models - the rest fell into desktop baseline or was treated as foreign VRAM."""
        m = self.catalog_twin(model)
        if m is None or m.get("cloud") or not m.get("real") or not ctx:
            return None
        return float(m["weights_gib"]) + float(m.get("kv_gib_per_1k", 0)) * ctx / 1000.0

    def max_parallel(self, model):
        """Catalog `max_parallel` (also via digest twin of an alias) or None = no limit per model."""
        m = self.catalog_twin(model)
        v = m.get("max_parallel") if m is not None else None
        return int(v) if v else None

    def need_gib(self, model, ctx, node=None):
        m = self.catalog_twin(model)
        if m is not None and m.get("cloud"):
            return 0.0
        if m is not None:
            # Measured via nvidia-smi (real, since 0.3.5): this is the total requirement. The fit bonus only compensated for
            # small /api/ps numbers; safety is provided by the reserve in the budget (modes.vram_reserve_gib).
            extra = 0.0 if m.get("real") else self.overhead_gib
            return float(m["weights_gib"]) + float(m.get("kv_gib_per_1k", 0)) * ctx / 1000.0 + extra
        if node is not None and node.is_loaded(model):
            return node.loaded_size(model) + 0.5          # Already resident, fits by definition
        # Unknown and cold: file size from /api/tags as weights, KV unknown -> 20% surcharge
        size = max((n.model_details.get(model, {}).get("size", 0) for n in state.NODES.values()), default=0) / GIB
        return size * 1.2 + self.overhead_gib


def unreadable_files(cfg):
    """Configured files this process cannot read, as [(setting, path)]. The systemd unit drops all capabilities (ADR-0044),
    so root reads only what its owner and mode allow; checked before loading instead of catching the PermissionError."""
    files = [("control_tls.cert", cfg.control_tls[0]), ("control_tls.key", cfg.control_tls[1])] if cfg.control_tls else []
    return [(setting, path) for setting, path in files if not os.access(path, os.R_OK)]


# ADR-0196: the variable that holds a node's own proxy token. render-env.sh renders secrets.env only with names in capitals
# that end in _KEY or _TOKEN (ADR-0080), so EXTRA_SECRET_KEYS can carry this one. It ends in _PROXY_TOKEN, so no other
# secret of the router (SKIRNIR_HINDSIGHT_TOKEN, a waker's token) can be named by mistake and sent to a node.
PROXY_TOKEN_ENV = re.compile(r"[A-Z][A-Z0-9_]{0,51}_PROXY_TOKEN")


def check_proxy_token_env(name, spec, seen):
    """ADR-0196: nodes.<name>.proxy_token_env names the environment variable with the token the router sends to this node's
    ollama_proxy (X-Router-Token) instead of the router-wide heartbeat_token. Only a node reached over that proxy (an
    https:// ollama URL) has one; on any other node the key would protect nothing, so it is refused rather than ignored.
    `seen` maps the variables of the nodes checked so far to their node: two nodes on one variable would share a token
    again, so the second is refused."""
    env = spec.get("proxy_token_env")
    if env is None:
        return None
    where = f"nodes.{name}.proxy_token_env"
    if not isinstance(env, str) or not PROXY_TOKEN_ENV.fullmatch(env):
        return invalid(f"{where}: name of an environment variable in capitals ending in _PROXY_TOKEN expected, "
                       "e.g. SKIRNIR_NODE_A_PROXY_TOKEN")
    if not str(spec.get("ollama") or "").startswith("https://"):
        return invalid(f"{where}: only for a node reached over the agent's ollama_proxy (ollama: https://...); "
                       "a node behind the tunnel needs no token")
    if env in seen:
        return invalid(f"{where}: {env} is already the token of node {seen[env]}; each node needs its own variable")
    seen[env] = name
    return None


def cert_fingerprint(pem_path):
    """SHA-256 (hex) over the DER certificate of a PEM file."""
    with open(pem_path, encoding="utf-8") as f:
        der = ssl.PEM_cert_to_DER_cert(f.read())
    return hashlib.sha256(der).hexdigest()


def write_overrides(new):
    """Validate roles.yaml (probe config) and write atomically, then reload live. None = written and active; a
    Problem 400 = invalid (nothing written), 500 = file not writable (nothing changed)."""
    probe = Config.__new__(Config)
    probe._locate(state.CFG.path, True)
    merged = probe.merged(new)
    if failed(merged):
        return merged
    if failed(problem := probe.parse(merged)):
        return problem
    tmp = state.CFG.overrides_path + ".tmp"
    try:
        with open_private(tmp, "w") as f:
            f.write("# Written by the router UI (%s). Overrides roles/models/expose_concrete_models from config.yaml;\n"
                    "# settings = single settings (path -> value, allowlist in settings.py), delete_models = catalog entries removed in the UI.\n"
                    % time.strftime("%Y-%m-%d %H:%M:%S"))
            yaml.safe_dump(new, f, allow_unicode=True, sort_keys=False)
        os.replace(tmp, state.CFG.overrides_path)
    except OSError as e:  # exception-ok: file system (disk full, permissions) - only the write itself can tell
        return Problem(500, f"roles.yaml not written: {type(e).__name__}")
    if failed(problem := state.CFG.reload()):   # The probe was valid - here only in case config.yaml changed in between
        return problem
    from . import cloud, decision
    cloud.setup()
    decision.ensure()
    return None


def read_overrides():
    """roles.yaml parsed (cache by mtime). Callers modifying the tree must copy."""
    import copy
    return copy.deepcopy(load_yaml(state.CFG.overrides_path, {}) or {})


def settings_view(lang="de"):
    """Settings for the UI. Base values and the override flags are read under the neutral cost keys (ADR-0105), so a
    config.yaml or roles.yaml that still uses an old name shows its value at the renamed setting."""
    import copy
    ov = read_overrides()
    base = copy.deepcopy(state.CFG.base())
    # display only: a conflicting pair (config.yaml edited since the last load) stays unrenamed here, the reload reports it
    cost_keys.normalize_tree(base)
    block = cost_keys.normalize_settings(ov.get("settings") or {})
    return settings_mod.view(state.CFG, base, {} if failed(block) else block, lang=lang)


def _role_tier(where, t, catalog):
    """One tier of a role (also a canary or shadow candidate) as {model, num_ctx, busy_ok}, or a Problem naming `where`.
    Every tier names its context size, a cloud tier too: requests with min_context are matched against it (ADR-0156)."""
    if not isinstance(t, dict):
        return invalid(f"{where}: must be a mapping {{model, num_ctx}}")
    model = t.get("model")
    if not isinstance(model, str) or not model:
        return invalid(f"{where}: model missing - a tier names a model from the catalog")
    if model not in catalog:
        return invalid(f"{where}: model {model} missing from the model catalog")
    if t.get("num_ctx") is None:
        return invalid(f"{where}: num_ctx missing - every tier names its context size, a cloud tier too (ADR-0156)")
    ctx = number(t["num_ctx"], f"{where}.num_ctx", integer=True)
    if failed(ctx):
        return ctx
    return {"model": model, "num_ctx": ctx, "busy_ok": bool(t.get("busy_ok", False))}


def role_options(role, raw):
    """A role's `options` (sampling defaults, ADR-0093) as a checked dict, or a Problem naming the bad key. None/{} = none."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        return invalid(f"role {role}: options must be a mapping option -> value")
    out = {}
    for key, value in raw.items():
        rule = ROLE_OPTIONS.get(key)
        if rule is None:
            return invalid(f"role {role}: options.{key} is not a sampling option ({', '.join(ROLE_OPTIONS)})")
        kind, low, high = rule
        whole = isinstance(value, int) and not isinstance(value, bool)
        if not (whole or (kind is float and isinstance(value, float))):
            return invalid(f"role {role}: options.{key} must be {'an integer' if kind is int else 'a number'}")
        if not low <= value <= high:
            return invalid(f"role {role}: options.{key} must be between {low} and {high}")
        out[key] = kind(value)
    return out


def role_system_append(role, raw, catalog):
    """A role's `system_append` (ADR-0094): {model: text} as a checked dict, or a Problem naming the bad entry.
    Every model must be in the catalogue; blank text drops the entry. None/{} = none."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        return invalid(f"role {role}: system_append must be a mapping model -> text")
    out = {}
    for model, text in raw.items():
        if model not in catalog:
            return invalid(f"role {role}: system_append.{model} names a model missing from the model catalog")
        if not isinstance(text, str):
            return invalid(f"role {role}: system_append.{model} must be text")
        text = text.strip()
        if len(text) > SYSTEM_APPEND_MAX_CHARS:
            return invalid(f"role {role}: system_append.{model} is longer than {SYSTEM_APPEND_MAX_CHARS} characters")
        if text:
            out[model] = text
    return out


def roles_as_config():
    return {r["name"]: {"exposed_as": r["exposed"], "latency_first": r["latency_first_override"],
                        "latency_first_effective": r["latency_first"], "priority": r["priority"],
                        "canary": r.get("canary"), "shadow": r.get("shadow"), "options": dict(r.get("options") or {}),
                        "system_append": dict(r.get("system_append") or {}),
                        "context_fit": r.get("context_fit_override"), "context_fit_effective": bool(r.get("context_fit")),
                        "answer_retry": r.get("answer_retry_override"),
                        "answer_retry_effective": bool(r.get("answer_retry")),
                        "prefix_affinity": r.get("prefix_affinity_override"),
                        "prefix_affinity_effective": bool(r.get("prefix_affinity")),
                        "tiers": [dict(t) for t in r["tiers"]]} for r in state.CFG.roles.values()}
