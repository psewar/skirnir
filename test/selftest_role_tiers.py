#!/usr/bin/env python3
"""Self-test (ADR-0156): the tiers of a role, and its canary and shadow candidates, are checked when the configuration
loads. A missing or malformed tier is a configuration error (Problem 400 naming roles.<r>.tiers[<i>]), never a Python
traceback from `router.py --check` or the start. Every tier names its num_ctx, a cloud tier too; a canary or shadow
candidate without num_ctx takes the role's first tier's. Runs without router, network or Ollama."""
import copy
import os
import shutil
import sys
import tempfile

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "router"))
from skirnir_router import proxy  # noqa: E402,F401  (load order as in the router)
from skirnir_router import config  # noqa: E402
from skirnir_router.outcome import failed  # noqa: E402

EXAMPLE = os.path.join(HERE, "..", "router", "config.example.yaml")
CLOUD_MODEL = "openai:gpt-5-mini"   # a cloud entry of the example catalog
FAILS = []


def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{info}]" if info else ""))
    if not cond:
        FAILS.append(name)


def load(change):
    """Config.load of the example configuration after `change(raw)`; the result (Config or Problem)."""
    raw = copy.deepcopy(BASE)
    change(raw)
    with open(PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(raw, f, allow_unicode=True)
    return config.Config.load(PATH, use_overrides=False)


def set_tier(index, tier):
    return lambda raw: raw["roles"]["code"]["tiers"].__setitem__(index, tier)


def set_key(key, value):
    return lambda raw: raw["roles"]["code"].__setitem__(key, value)


tmp = tempfile.mkdtemp(prefix="selftest_role_tiers_")
try:
    PATH = os.path.join(tmp, "config.yaml")
    BASE = config.load_yaml(EXAMPLE)
    check("the example catalog has the cloud model this test uses", (BASE["models"].get(CLOUD_MODEL) or {}).get("cloud"))

    # --- rejected: each case is a Problem 400 whose message names the place and the cause -------------------------------
    for change, where, cause, why in (
            (set_tier(0, {"model": "qwen3-coder:30b"}), "roles.code.tiers[0]", "num_ctx missing", "local tier without num_ctx"),
            (lambda raw: raw["roles"]["code"]["tiers"].append({"model": CLOUD_MODEL}), "roles.code.tiers[3]", "num_ctx missing",
             "cloud tier without num_ctx"),
            (set_tier(1, {"model": "qwen3-coder:30b", "num_ctx": None}), "roles.code.tiers[1]", "num_ctx missing", "num_ctx null"),
            (set_tier(0, {"model": "qwen3-coder:30b", "num_ctx": "lots"}), "roles.code.tiers[0].num_ctx", "number expected",
             "num_ctx is no number"),
            (set_tier(0, {"model": "qwen3-coder:30b", "num_ctx": 8192.5}), "roles.code.tiers[0].num_ctx", "whole number expected",
             "num_ctx is no whole number"),
            (set_tier(0, {"model": "qwen3-coder:30b", "num_ctx": True}), "roles.code.tiers[0].num_ctx", "number expected",
             "num_ctx is a boolean"),
            (set_tier(2, {"num_ctx": 8192}), "roles.code.tiers[2]", "model missing", "tier without model"),
            (set_tier(0, {"model": ["qwen3-coder:30b"], "num_ctx": 8192}), "roles.code.tiers[0]", "model missing",
             "model is a list"),
            (set_tier(0, {"model": "not-in-catalog:1b", "num_ctx": 8192}), "roles.code.tiers[0]", "missing from the model catalog",
             "model outside the catalog"),
            (lambda raw: raw["roles"]["code"].pop("tiers"), "roles.code.tiers", "missing", "role without tiers"),
            (lambda raw: raw["roles"].__setitem__("code", None), "roles.code", "must be a mapping", "role is null"),
            (set_key("canary", {"model": "granite4.2:8b", "num_ctx": "x", "percent": 5}), "roles.code.canary.num_ctx",
             "number expected", "canary num_ctx is no number"),
            (set_key("canary", {"model": "granite4.2:8b", "percent": "five"}), "roles.code.canary.percent", "number expected",
             "canary percent is no number"),
            (set_key("shadow", {"percent": 5}), "roles.code.shadow", "model missing", "shadow without model"),
            (lambda raw: raw["roles"]["code"].update(tiers=[], canary={"model": "granite4.2:8b", "percent": 5}),
             "roles.code.canary", "num_ctx missing", "canary without num_ctx in a role without tiers")):
        result = load(change)
        message = getattr(result, "message", "")
        check(f"refused: {why}", failed(result) and result.status == 400 and message.startswith(where + ":")
              and cause in message, message or "loaded")

    # --- accepted: unchanged behaviour for valid tiers -------------------------------------------------------------------
    cfg = load(lambda raw: None)
    check("the example configuration loads", not failed(cfg), getattr(cfg, "message", ""))

    cfg = load(lambda raw: raw["roles"]["code"]["tiers"].append({"model": CLOUD_MODEL, "num_ctx": 128000}))
    tier = None if failed(cfg) else cfg.roles["code:latest"]["tiers"][-1]
    check("a cloud tier with num_ctx loads and is marked cloud",
          tier == {"model": CLOUD_MODEL, "num_ctx": 128000, "busy_ok": False, "cloud": "openai"}, getattr(cfg, "message", tier))

    cfg = load(set_tier(0, {"model": "qwen3-coder:30b", "num_ctx": "65536", "busy_ok": True}))
    tier = None if failed(cfg) else cfg.roles["code:latest"]["tiers"][0]
    check("num_ctx as numeric text is taken as an integer", tier == {"model": "qwen3-coder:30b", "num_ctx": 65536, "busy_ok": True},
          getattr(cfg, "message", tier))

    cfg = load(set_key("canary", {"model": "granite4.2:8b", "percent": 10}))
    canary = None if failed(cfg) else cfg.roles["code:latest"]["canary"]
    check("a canary without num_ctx takes the first tier's",
          canary == {"model": "granite4.2:8b", "num_ctx": 65536, "busy_ok": False, "percent": 10.0}, getattr(cfg, "message", canary))

    cfg = load(set_key("shadow", {"model": "granite4.2:8b", "num_ctx": 16384, "percent": 5, "busy_ok": True}))
    shadow = None if failed(cfg) else cfg.roles["code:latest"]["shadow"]
    check("a shadow with its own num_ctx keeps it",
          shadow == {"model": "granite4.2:8b", "num_ctx": 16384, "busy_ok": True, "percent": 5.0}, getattr(cfg, "message", shadow))
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print(f"\n{'OK' if not FAILS else 'FAILED'}: {len(FAILS)} failure(s)")
sys.exit(1 if FAILS else 0)
