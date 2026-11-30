#!/usr/bin/env python3
"""Self-test (router 0.47.1): the settings view lists the fields of a client created in the web UI.

A client created in the Clients tab lives in roles.yaml, not in config.yaml. The view the UI draws its client fields
from (roles, concrete models, cloud, data class, limits) took the client names from config.yaml only, so such a client
had no fields: it started with every role and with cloud tiers allowed, and the UI offered no way to narrow that.

- A client from roles.yaml has its settings in the view, with no config.yaml base value.
- A setting stored for it shows as its value and as overridden, and applies to the loaded configuration.
- A client from config.yaml keeps its fields and base values; a client in neither file has none.
- Cloud providers, which the UI cannot create, are listed as before.

Runs without router and network; all names, keys and hashes are synthetic."""
import os
import sys
import tempfile

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "router"))
from skirnir_router import config, state  # noqa: E402
from skirnir_router.outcome import failed  # noqa: E402

EXAMPLE = os.path.join(HERE, "..", "router", "config.example.yaml")
FAILS = []
os.environ["OPENAI_API_KEY"] = "synthetic-openai-test-value"
C = "router.client_auth.clients."
FIELDS = ("ip", "roles", "models", "requests_per_minute", "max_concurrent", "max_body_mib", "max_priority", "cloud",
          "data_class", "cloud_budget_month")


def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{info}]" if info else ""))
    if not cond:
        FAILS.append(name)


def load(tmp, roles):
    with open(EXAMPLE, encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    raw["router"].pop("state_dir", None)   # roles.yaml next to the test's config.yaml
    raw["router"]["client_auth"] = {"mode": "enforce", "clients": {
        "from-config": {"token_sha256": "ab" * 32, "roles": ["standard"], "models": False, "cloud": False}}}
    with open(os.path.join(tmp, "config.yaml"), "w", encoding="utf-8") as f:
        yaml.safe_dump(raw, f, allow_unicode=True)
    with open(os.path.join(tmp, "roles.yaml"), "w", encoding="utf-8") as f:
        yaml.safe_dump(roles, f, allow_unicode=True)
    return config.Config.load(os.path.join(tmp, "config.yaml"))


def view():
    return {i["path"]: i for i in config.settings_view("en")["items"]}


def main(tmp):
    ui_client = {"clients": {"from-ui": {"token_sha256": "cd" * 32, "roles": ["*"], "models": False, "note": "synthetic"}}}
    cfg = load(tmp, ui_client)
    check("configuration with a client from roles.yaml loads", not failed(cfg), getattr(cfg, "message", ""))
    if failed(cfg):
        return
    state.CFG = cfg
    items = view()
    missing = [f for f in FIELDS if C + "from-ui." + f not in items]
    check("a client created in the UI has every client setting in the view", not missing, str(missing))
    roles = items.get(C + "from-ui.roles") or {}
    check("its roles field shows the stored value, no config.yaml base and the choices",
          roles.get("entity") == "from-ui" and roles.get("value") == ["*"] and roles.get("base_set") is False
          and roles.get("base") is None and "standard" in (roles.get("choices") or []), str(roles))
    cloud = items.get(C + "from-ui.cloud") or {}
    check("its cloud field is unset and not overridden", cloud.get("set") is False and cloud.get("overridden") is False,
          f"set={cloud.get('set')} overridden={cloud.get('overridden')}")

    base = items.get(C + "from-config.roles") or {}
    check("a client from config.yaml keeps its field with the base value",
          base.get("value") == ["standard"] and base.get("base") == ["standard"] and base.get("base_set") is True,
          f"value={base.get('value')} base={base.get('base')}")
    check("every client's fields appear once", len([p for p in items if p.endswith(".roles") and p.startswith(C)]) == 2)
    check("a client in neither file has no fields", not [p for p in items if p.startswith(C + "unknown.")])
    providers = sorted({i["entity"] for i in items.values() if i["path"].startswith("router.cloud.providers.")})
    known = sorted((cfg.base().get("router") or {}).get("cloud", {}).get("providers") or {})
    check("cloud providers are listed from config.yaml as before", providers == known and providers, f"{providers} / {known}")

    # what the Clients tab stores when the operator narrows the client: settings paths in roles.yaml
    narrowed = dict(ui_client, settings={C + "from-ui.roles": ["standard"], C + "from-ui.cloud": False})
    cfg = load(tmp, narrowed)
    check("settings for the UI client load", not failed(cfg), getattr(cfg, "message", ""))
    if failed(cfg):
        return
    state.CFG = cfg
    items = view()
    roles, cloud = items.get(C + "from-ui.roles") or {}, items.get(C + "from-ui.cloud") or {}
    check("a stored setting shows as value and as overridden",
          roles.get("value") == ["standard"] and roles.get("overridden") is True
          and cloud.get("value") is False and cloud.get("overridden") is True, f"{roles} {cloud}")
    spec = (cfg.client_auth.get("clients") or {}).get("from-ui") or {}
    check("and applies to the client: one role, no cloud, secret kept",
          spec.get("roles") == ["standard"] and spec.get("cloud") is False and spec.get("token_sha256") == "cd" * 32, str(spec))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        main(tmp)
    print(f"\n{'FAILED: ' + ', '.join(FAILS) if FAILS else 'all checks passed'}")
    sys.exit(1 if FAILS else 0)
