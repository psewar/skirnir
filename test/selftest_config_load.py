#!/usr/bin/env python3
"""Self-test (Router 0.8.9): Config errors are values (Problem), and a failed reload changes nothing.

Up to 0.8.9, Config.parse() raised a ValueError mid-apply. SIGHUP caught it and reported "keeping old" - but the
config was already half-overwritten. Now: Config.load() returns Config or Problem, reload() checks first on a
probe, settings.coerce/apply return Problems. Runs without Router and network, using copies of config.example.yaml."""
import copy
import os
import shutil
import subprocess
import sys
import tempfile

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "router"))
from skirnir_router import config, settings   # noqa: E402
from skirnir_router.outcome import failed   # noqa: E402

FAILS = []
EXAMPLE = os.path.join(HERE, "..", "router", "config.example.yaml")


def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{info}]" if info else ""))
    if not cond:
        FAILS.append(name)


tmp = tempfile.mkdtemp(prefix="skirnir-config-")
try:
    path = os.path.join(tmp, "config.yaml")
    shutil.copy(EXAMPLE, path)
    base = yaml.safe_load(open(EXAMPLE, encoding="utf-8"))

    cfg = config.Config.load(path, use_overrides=False)
    check("valid configuration: Config.load returns a Config", isinstance(cfg, config.Config) and cfg.roles, type(cfg).__name__)

    bad = copy.deepcopy(base)
    bad["router"].setdefault("anthropic", {})["think"] = "vielleicht"
    yaml.safe_dump(bad, open(path, "w", encoding="utf-8"), allow_unicode=True)
    problem = config.Config.load(path, use_overrides=False)
    check("invalid (anthropic.think): Config.load returns Problem 400 with plaintext", failed(problem) and problem.status == 400
          and "anthropic.think" in problem.message, getattr(problem, "message", problem))

    bad2 = copy.deepcopy(base)
    bad2["roles"][next(iter(bad2["roles"]))]["tiers"][0]["model"] = "gibt-es-nicht:1b"
    yaml.safe_dump(bad2, open(path, "w", encoding="utf-8"), allow_unicode=True)
    problem = config.Config.load(path, use_overrides=False)
    check("invalid (role tier without catalog entry): Problem", failed(problem) and "missing from the model catalog" in problem.message,
          getattr(problem, "message", problem))

    # ADR-0053: the development switch for unauthenticated loopback control is off by default and strictly boolean
    shutil.copy(EXAMPLE, path)
    cfg = config.Config.load(path, use_overrides=False)
    check("control_auth.allow_unauthenticated_loopback defaults to false", cfg.control_open_loopback is False)
    bad3 = copy.deepcopy(base)
    bad3["router"].setdefault("control_auth", {})["allow_unauthenticated_loopback"] = "yes"
    yaml.safe_dump(bad3, open(path, "w", encoding="utf-8"), allow_unicode=True)
    problem = config.Config.load(path, use_overrides=False)
    check("invalid (allow_unauthenticated_loopback not boolean): Problem", failed(problem)
          and "allow_unauthenticated_loopback" in problem.message, getattr(problem, "message", problem))

    # Reload: valid load, then a file with an error LATE in the flow (decision_engine, after roles and models)
    shutil.copy(EXAMPLE, path)
    cfg = config.Config.load(path, use_overrides=False)
    before_roles, before_lists, before_raw = dict(cfg.roles), cfg.listen, cfg.raw
    late = copy.deepcopy(base)
    late["router"]["listen"] = "127.0.0.1:19999"   # would be applied early in parse()
    late["decision_engine"] = {"enabled": True, "role": "auto", "options": ["gibt-es-nicht"], "chain": ["rules"]}
    yaml.safe_dump(late, open(path, "w", encoding="utf-8"), allow_unicode=True)
    problem = cfg.reload()
    check("Reload with late error: Problem", failed(problem) and "decision_engine" in problem.message, getattr(problem, "message", problem))
    check("... and NOTHING adopted (before: lists already new, rest old)", cfg.listen == before_lists and cfg.raw is before_raw
          and cfg.roles == before_roles, f"listen {cfg.listen}")
    shutil.copy(EXAMPLE, path)
    check("valid reload afterwards: None", cfg.reload() is None)

    # Constructor: for tests/tools without the Problem path, it still raises on invalid files
    yaml.safe_dump(bad, open(path, "w", encoding="utf-8"), allow_unicode=True)
    raised = False
    try:
        config.Config(path, use_overrides=False)
    except ValueError as e:  # exception-ok: test of the documented constructor contract
        raised = "anthropic.think" in str(e)
    check("... ValueError with the same message", raised)

    # Router 0.62.2: every number of the configuration file is checked before it is converted. Before, float()/int() raised
    # ValueError, TypeError or OverflowError out of Config.load (a traceback from --check), and the catalog's and the cloud
    # providers' numbers only in the first request that read them. Every number key the web UI may change (settings.EDITABLE,
    # the same keys the parsers read) is tried with each class of bad value, so a key added later with a bare float() fails here.
    shutil.copy(EXAMPLE, path)
    client = next(iter(base["router"]["client_auth"]["clients"]))
    provider = next(iter(base["router"]["cloud"]["providers"]))
    model = next(m for m, spec in base["models"].items() if not (spec or {}).get("cloud"))
    huge = 10 ** 400   # YAML carries integers of any length; float() of it raises OverflowError
    bad_values = {"text": "abc", "boolean": True, "null": None, "infinity": float("inf"), "NaN": float("nan"),
                  "integer past the float range": huge, "fraction for a whole number": 2.5}
    # null keeps its meaning where it had one: not set (nullable in EDITABLE: a provider's timeout_s), no budget, no limit,
    # the engine's default; a model's missing weights_gib has its own message
    null_ok = ("router.client_auth.clients.*.", "decision_engine.policy.", "router.cloud.providers.*.budget_month",
               "models.*.max_parallel", "models.*.weights_gib")

    def parsed(tree):
        """Config.parse of a tree, as Config.reload does after reading the file (no YAML round trip per case)."""
        probe = config.Config.__new__(config.Config)
        probe._locate(path, False)
        return probe.parse(tree)

    def with_value(parts, value):
        """A copy of the example tree with `value` at the path `parts` (a model name may contain dots)."""
        tree = copy.deepcopy(base)
        cur = tree
        for p in parts[:-1]:
            if not isinstance(cur.get(p), dict):
                cur[p] = {}
            cur = cur[p]
        cur[parts[-1]] = value
        return tree

    # whole number = int in EDITABLE, except warn_at_percent: cloud.py reads it as a float, and a fraction loaded before
    keys = [tpl for tpl, spec in settings.EDITABLE.items() if spec["type"] in ("int", "float")]
    # read outside the UI's reach: the catalogue (need_gib, admission, cloud.request_cost) and MQTT (ha.py)
    keys += ["models.*.weights_gib", "models.*.kv_gib_per_1k", "models.*.max_parallel", "models.*.price_per_m.input",
             "models.*.price_per_m.output", "mqtt.port", "mqtt.interval_s"]
    whole = {tpl for tpl in keys if (settings.EDITABLE.get(tpl, {}).get("type") == "int" and not tpl.endswith("warn_at_percent"))
             or tpl in ("models.*.max_parallel", "mqtt.port")}
    misses = []
    for tpl in keys:
        names = {"clients": client, "providers": provider, "models": model}
        parts = tpl.split(".")
        parts = [names[parts[i - 1]] if p == "*" else p for i, p in enumerate(parts)]
        named = ".".join(parts).removeprefix("router.")   # client messages name client_auth.clients.<name>.<key>
        for kind, value in bad_values.items():
            if (kind == "fraction for a whole number" and tpl not in whole) \
                    or (value is None and (settings.EDITABLE.get(tpl, {}).get("nullable") or tpl.startswith(null_ok))):
                continue
            problem = parsed(with_value(parts, value))
            if not (failed(problem) and problem.status == 400 and named in problem.message):
                misses.append(f"{named}={kind}: {getattr(problem, 'message', problem)}")
    check(f"every number key ({len(keys)}) refuses text, booleans, null, infinity, NaN, integers past the float range and "
          "fractions for whole-number keys with a Problem 400 naming the key", not misses, "; ".join(misses[:5]))

    good = with_value(["router", "request_timeout_s"], "30")   # numeric text loaded before (float("30")) and still does
    good["router"]["limits"] = {"max_images": 4.0, "max_tools": "8", "max_messages": 100}
    good["router"]["cloud"]["providers"][provider]["max_inflight"] = "8.0"   # int("8.0") raised in the request before
    good["router"]["cloud"]["providers"][provider]["timeout_s"] = None       # null = not set: router.request_timeout_s
    probe = config.Config.__new__(config.Config)
    probe._locate(path, False)
    check("valid numbers keep loading: numeric text, a whole float for a count, null as not set", probe.parse(good) is None
          and probe.request_timeout_s == 30.0 and probe.limits == {"max_images": 4, "max_tools": 8, "max_messages": 100}
          and all(type(v) is int for v in probe.limits.values()) and probe.cloud["providers"][provider]["max_inflight"] == 8
          and "timeout_s" not in probe.cloud["providers"][provider], getattr(probe, "limits", None))
    cfg = config.Config.load(path, use_overrides=False)
    check("config.example.yaml: numbers keep their types (float for seconds, int for counts)",
          type(cfg.request_timeout_s) is float and type(cfg.offline_after) is int and type(cfg.breaker["failures"]) is int
          and type(cfg.admission["max_queue"]) is int and type(cfg.memory_pressure["polls"]) is int
          and type(cfg.wol_cooldown_s) is float and type(cfg.score["warm"]) is float)
    check("modes.score that is no mapping: Problem", failed(p := parsed(with_value(["modes", "score"], [1, 2])))
          and "modes.score" in p.message, getattr(p, "message", p))
    check("a model's price_per_m that is no mapping: Problem", failed(p := parsed(with_value(["models", model, "price_per_m"], 3)))
          and "price_per_m" in p.message, getattr(p, "message", p))
    mq = copy.deepcopy(base["mqtt"]) | {"port": "1883.0"}   # int("1883.0") raised in ha.py when MQTT started
    probe = config.Config.__new__(config.Config)
    probe._locate(path, False)
    check("mqtt.port as numeric text loads as its number", probe.parse(with_value(["mqtt"], mq)) is None and probe.mqtt["port"] == 1883
          and type(probe.mqtt["port"]) is int, getattr(probe, "mqtt", None))

    # The file path as the operator sees it: --check prints the message instead of a traceback
    for dotted, value, expect in (("router.request_timeout_s", "abc", "router.request_timeout_s: number expected"),
                                  ("router.wol.cooldown_s", huge, "router.wol.cooldown_s: finite number expected")):
        yaml.safe_dump(with_value(dotted.split("."), value), open(path, "w", encoding="utf-8"), allow_unicode=True)
        rc = subprocess.run([sys.executable, os.path.join(HERE, "..", "router", "router.py"), "--check", path, "--pure"],
                            capture_output=True, text=True, timeout=120)
        check(f"router.py --check with {dotted} = {str(value)[:12]}: refused with the message, no traceback",
              rc.returncode != 0 and expect in rc.stdout + rc.stderr and "Traceback" not in rc.stderr, (rc.stdout + rc.stderr)[-300:])

    # settings: coerce/apply return Problems
    locked = {"router": {"client_auth": {"mode": "enforce", "locked": True}}}
    p = settings.coerce("router.client_auth.mode", "observe", locked)
    check("settings.coerce: locked mode -> Problem 400", failed(p) and p.status == 400 and "locked" in p.message)
    check("settings.coerce: valid -> value", settings.coerce("router.client_auth.mode", "observe", {"router": {"client_auth": {}}}) == "observe")
    p = settings.coerce("router.request_timeout_s", "schnell", {"router": {}})
    check("settings.coerce: not a number -> Problem", failed(p) and "number" in p.message)
    p = settings.apply({"router": {}}, {"router.request_timeout_s": 30, "router.ollama_poll_s": "nie"})
    check("settings.apply: first invalid value -> its Problem", failed(p) and "ollama_poll_s" in p.message)
    check("settings.apply: no mapping -> Problem", failed(settings.apply({}, ["x"])))
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print(f"\n{'ALLE OK' if not FAILS else str(len(FAILS)) + ' FEHLER: ' + ', '.join(FAILS)}")
sys.exit(1 if FAILS else 0)
