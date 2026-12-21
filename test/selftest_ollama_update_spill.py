#!/usr/bin/env python3
"""Self-test (router 0.49.0, ADR-0159): an Ollama version that pushes a model into system RAM holds the rollout.

An Ollama version change can increase context memory enough to move part of a model into system RAM. Checking
only the version and the canary's online time would not detect that slowdown before rollout. Checked here:
1. the router keeps, per node and Ollama version, what each loaded model had in system RAM; a version change turns
   the record of the version left behind into the baseline (also for a version installed by hand),
2. a model that now has at least `spill_gate_gib` more in RAM than under the previous version is a regression: problem
   `ollama_update_spill` with model and GiB, the canary is not clean, the rollout holds (problem `ollama_rollout_held`),
   the update status and node view carry it; a model that always spilled the same amount does not count. Only the
   canary's regression holds the rollout: another node's (with or without a canary) is reported but holds nothing, so
   one agent cannot delay every node's updates (TM-07),
3. the regression stays while the model is unloaded and clears when it loads again without the extra RAM,
4. no baseline (previous version never observed), gate 0, a busy node (foreign GPU load) or a malformed registry record
   change nothing compared with router 0.47,
5. configuration: default 0.5 GiB, 0 = off, a negative value is refused,
6. router 0.77.0 (ADR-0216): a model not loaded under the previous version is no regression (listed as information
   only, no problem, no hold), and a model removed from the node leaves the record, which clears its regression; a
   node that does not answer, an OpenAI-compatible server's list and a model still loaded remove nothing.
Runs without router, network and Ollama (real config from router/config.example.yaml, synthetic names)."""
import asyncio
import os
import sys
import tempfile
import time
from types import SimpleNamespace

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "router"))
from skirnir_router import config, nodes, ollamaupdate, poll, problems, settings, state   # noqa: E402
from skirnir_router.common import GIB   # noqa: E402
from skirnir_router.outcome import failed   # noqa: E402

FAILS = []


def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{info}]" if info else ""))
    if not cond:
        FAILS.append(name)


EXAMPLE = os.path.join(HERE, "..", "router", "config.example.yaml")
state.CFG = config.Config(EXAMPLE, use_overrides=False)
state.CFG.prewarm_on_online = False
poll.evaluate = lambda node, now: None
state.CFG.unload_on_busy = False   # the busy case below needs the state only, not the unload task
OLD, NEW = "0.40.13", "0.40.21"
BIG, SMALL, OTHER = "synth-big:27b", "synth-small:8b", "synth-other:4b"
for m in (BIG, SMALL, OTHER):
    state.CAPS[m] = ["completion"]
TAGS = [{"name": m, "digest": m[6:9], "size": 10 * GIB} for m in (BIG, SMALL, OTHER)]

# --- 5. Configuration (first: the rest relies on the default)
check("config default: gate at 0.5 GiB", state.CFG.ollama_update["spill_gate_gib"] == 0.5, str(state.CFG.ollama_update))
check("gate is a web UI setting with default 0.5", settings.EDITABLE["modes.ollama_update.spill_gate_gib"]["default"] == 0.5)
check("a configuration without the key gets the default", ollamaupdate.spill_gate_gib({"enabled": True}) == 0.5)
data = yaml.safe_load(open(EXAMPLE, encoding="utf-8"))
with tempfile.TemporaryDirectory() as td:
    for value, valid in ((0, True), (2.5, True), (-1, False), (65, False)):
        data["modes"]["ollama_update"]["spill_gate_gib"] = value
        path = os.path.join(td, f"c{value}.yaml")
        with open(path, "w", encoding="utf-8") as f:
            yaml.safe_dump(data, f)
        result = config.Config.load(path, use_overrides=False)
        check(f"spill_gate_gib {value}: {'accepted' if valid else 'refused'}", failed(result) != valid,
              getattr(result, "message", ""))

ollamaupdate.LATEST.update(version=NEW, files={"windows/amd64": {"name": "ollama-windows-amd64.zip", "url": "https://example.invalid/x",
                                                                 "size": 1, "sha256": "a" * 64}}, error=None)
state.CFG.ollama_update.update(enabled=True, canary="canary-node", canary_clean_h=24.0, window_start="", window_end="")


def entry(name, version):
    return {"name": name, "state": "approved", "policy": {"ollama_auto_update": True},
            "facts": {"os": "windows", "arch": "amd64", "ollama_managed": True, "agent_version": "0.37.1", "ollama_swap_gate": True},
            "ollama_version": version, "ollama_version_since": "2026-11-01T03:00:00"}


SAVES = []


def setup():
    """Canary on the old version, a follower waiting for the update, both connected and free."""
    reg = SimpleNamespace(nodes={"c" * 64: entry("canary-node", OLD), "f" * 64: entry("follower", OLD)},
                          save=lambda: SAVES.append(1), dirty=False)
    state.REG = reg
    state.NODES = {}
    for fp, e in reg.nodes.items():
        n = nodes.Node(e["name"], {"vram_total_gib": 24.0})
        n.fp, n.tunnel = fp, object()
        state.NODES[n.name] = n
        push(n)   # nothing loaded: offline -> free
    ollamaupdate._HOLD.clear()
    return reg.nodes["c" * 64], state.NODES["canary-node"]


REV = [0]


def push(n, *loaded, now=None, **frame):
    """Agent report of a node: `loaded` = (model, size GiB, in VRAM GiB)."""
    REV[0] += 1
    ps = [{"name": m, "digest": m[6:9], "size": int(s * GIB), "size_vram": int(v * GIB), "context_length": 196608}
          for m, s, v in loaded]
    poll.apply_ollama_push(n, {"up": True, "rev": REV[0], "tags": TAGS, "ps": ps, **frame}, now or time.time())


ORDERS = []


async def fake_order(fp, reason="ui", force=False):
    ORDERS.append((state.REG.nodes[fp]["name"], reason))
    return True, "ordered"


ollamaupdate.order_update = fake_order


def rollout(now):
    ORDERS.clear()
    asyncio.run(ollamaupdate.rollout_once(now))
    return [name for name, _ in ORDERS]


def codes(now):
    return [r for r in problems.compute(now, unservable=[], lang="en") if r["code"] == "ollama_update_spill"]


def held_records(now):
    return [r for r in problems.compute(now, unservable=[], lang="en") if r["code"] == "ollama_rollout_held"]


# --- 1. Baseline under the old version, shifted at the version change
e, n = setup()
check("node is free after its first report", n.state == "free", n.state)
push(n, (BIG, 20.0, 20.0), (SMALL, 9.2, 8.0))   # BIG fits, SMALL always has 1.2 GiB in RAM on this node
rec = e.get("ollama_spill") or {}
check("old version: observations per loaded model, in GiB",
      rec.get("version") == OLD and rec["models"][BIG]["last"] == 0.0 and rec["models"][SMALL]["last"] == 1.2, str(rec))
ollamaupdate.note_version(n, NEW, source="agent")
base = e.get("ollama_spill_baseline") or {}
check("version change: the old version's record becomes the baseline, the new record starts empty",
      base.get("version") == OLD and set(base["models"]) == {BIG, SMALL} and e["ollama_spill"] == {"version": NEW, "models": {}},
      str(base) + str(e.get("ollama_spill")))
check("no spill yet under the new version: canary clean once canary_clean_h has passed",
      ollamaupdate.canary_clean(ollamaupdate._cfg(), NEW, time.time() + 25 * 3600))

# --- 2. The regression
SAVES.clear()
state.DECISIONS.clear()
push(n, (BIG, 25.0, 20.0), (SMALL, 9.2, 8.0))   # BIG now 5 GiB in RAM, SMALL as always
reg = ollamaupdate.spill_regression(e)
check("BIG with 5 GiB in RAM after the update is a regression; SMALL with its usual 1.2 GiB is not",
      [(r["model"], r["gib"], r["baseline_gib"], r["version"], r["baseline_version"]) for r in reg]
      == [(BIG, 5.0, 0.0, NEW, OLD)] and "seen_before" not in reg[0], str(reg))
check("the regression is saved and published at once", SAVES and state.MQTT_DIRTY)
check("decision log: one event 'spill' with the model",
      [(d["state"], d["node"]) for d in state.DECISIONS if d.get("event") == "ollama_update"] == [("spill", "canary-node")]
      and BIG in state.DECISIONS[-1]["reason"], str(list(state.DECISIONS)[-2:]))
now = time.time() + 48 * 3600
check("canary not clean, even after twice canary_clean_h", not ollamaupdate.canary_clean(ollamaupdate._cfg(), NEW, now))
check("rollout holds: the follower gets no order", rollout(now) == [], str(ORDERS))
p = codes(now)
check("problem ollama_update_spill: node, model as subject, GiB, versions and holds_rollout as params",
      [(r["node"], r["subject"], r["severity"], r["params"]["gib"], r["params"]["baseline_gib"], r["params"]["holds_rollout"]) for r in p]
      == [("canary-node", BIG, "warning", 5.0, 0.0, True)], str(p))
check("English text", p and p[0]["message"] == f"node canary-node: {BIG} has 5.0 GiB in system RAM since Ollama {NEW}, "
      f"0.0 GiB under {OLD}", p[0]["message"] if p else "")
de = [r["message"] for r in problems.compute(now, unservable=[], lang="de") if r["code"] in ("ollama_update_spill", "ollama_rollout_held")]
check("German texts: the evidence and the hold",
      de == [f"Knoten canary-node: {BIG} liegt seit Ollama {NEW} zu 5.0 GiB im Arbeitsspeicher, unter {OLD} 0.0 GiB",
             f"Ollama-Rollout von {NEW} wartet: mehr im Arbeitsspeicher als unter der vorigen Version auf canary-node ({BIG})"], str(de))
held = held_records(now)
check("problem ollama_rollout_held: one record, version and nodes as params, no node label",
      [(r["node"], r["subject"], r["params"]["version"], r["message"]) for r in held]
      == [(None, None, NEW, f"Ollama rollout of {NEW} holds: more in system RAM than under the previous version on canary-node ({BIG})")],
      str(held))
st = ollamaupdate.status_view(now)
check("update status: gate and hold with node, model and GiB",
      st["spill_gate_gib"] == 0.5 and st["hold"]["version"] == NEW and [r["model"] for r in st["hold"]["nodes"]["canary-node"]] == [BIG],
      str(st.get("hold")))
uv = ollamaupdate.update_view(e)
check("node view: baseline version and regression", uv["spill_baseline_version"] == OLD and uv["spill_regression"][0]["model"] == BIG,
      str({k: uv[k] for k in ("spill_baseline_version", "spill_regression")}))

# --- 3. Latched while unloaded, cleared by a clean load
push(n)
check("model unloaded: the regression stays (no evidence it is gone)", [r["model"] for r in ollamaupdate.spill_regression(e)] == [BIG])
check("... and the rollout still holds", rollout(now) == [])
push(n, (BIG, 20.0, 20.0))   # e.g. OLLAMA_NUM_PARALLEL lowered: fits again
check("BIG loads without the extra RAM: regression cleared, no problem", ollamaupdate.spill_regression(e) == [] and codes(now) == []
      and held_records(now) == [])
check("canary clean again, the follower is ordered", ollamaupdate.canary_clean(ollamaupdate._cfg(), NEW, now) and rollout(now) == ["follower"],
      str(ORDERS))
check("update status without hold", ollamaupdate.status_view(now)["hold"] is None)

# growth of a model that always spilled: below the margin no, from the margin yes
push(n, (SMALL, 9.6, 8.0))
check("SMALL 1.6 GiB (baseline 1.2, gate 0.5): not a regression", ollamaupdate.spill_regression(e) == [])
push(n, (SMALL, 9.8, 8.0))
r = ollamaupdate.spill_regression(e)
check("SMALL 1.8 GiB: regression with baseline 1.2", [(x["model"], x["gib"], x["baseline_gib"]) for x in r] == [(SMALL, 1.8, 1.2)], str(r))
push(n, (SMALL, 9.2, 8.0), (OTHER, 6.6, 6.0))
r = ollamaupdate.spill_regression(e)
check("ADR-0216: a model not loaded under the old version is no regression, however much it spills", r == [], str(r))
w = ollamaupdate.spill_without_baseline(e)
check("... it is listed as information with GiB and versions",
      [(x["model"], x["gib"], x["version"], x["baseline_version"]) for x in w] == [(OTHER, 0.6, NEW, OLD)], str(w))
check("... in the node view, without a problem or a hold",
      [x["model"] for x in ollamaupdate.update_view(e)["spill_without_baseline"]] == [OTHER] and codes(now) == []
      and held_records(now) == [] and ollamaupdate.canary_clean(ollamaupdate._cfg(), NEW, now))
push(n, (SMALL, 9.2, 8.0), (OTHER, 6.2, 6.0))
check("... and not listed below the gate", ollamaupdate.spill_without_baseline(e) == [])

# --- 6. A model removed from the node (ADR-0216)
e, n = setup()
push(n, (BIG, 20.0, 20.0), (SMALL, 9.2, 8.0))
ollamaupdate.note_version(n, NEW, source="agent")
push(n, (BIG, 25.0, 20.0))
check("removal: starts with BIG as the canary's regression, the rollout holds",
      [x["model"] for x in ollamaupdate.spill_regression(e)] == [BIG] and rollout(now) == [])
push(n, (BIG, 25.0, 20.0), tags=[t for t in TAGS if t["name"] != BIG])
check("a model still loaded stays recorded, even when the list of installed models lacks it",
      BIG in e["ollama_spill"]["models"] and [x["model"] for x in ollamaupdate.spill_regression(e)] == [BIG])
push(n, up=False, error="connection refused")
check("Ollama does not answer: nothing is removed", BIG in e["ollama_spill"]["models"] and n.state == "offline", n.state)
push(n)
n.state = "busy"
SAVES.clear()
push(n, tags=[t for t in TAGS if t["name"] != BIG])
check("BIG deleted (not installed, not loaded): it leaves the record, also while the node is busy",
      set(e["ollama_spill"]["models"]) == set() and e["ollama_spill"]["version"] == NEW, str(e["ollama_spill"]))
n.state = "free"
check("... the regression, the problem and the hold clear, and the change is saved at once",
      ollamaupdate.spill_regression(e) == [] and codes(now) == [] and held_records(now) == [] and SAVES)
check("... the canary is clean and the follower is ordered",
      ollamaupdate.canary_clean(ollamaupdate._cfg(), NEW, now) and rollout(now) == ["follower"], str(ORDERS))
check("... the baseline keeps the model: pulled again, it is compared with the old version",
      BIG in e["ollama_spill_baseline"]["models"])
push(n, (BIG, 25.0, 20.0))
check("pulled again and still spilling more: a regression again",
      [x["model"] for x in ollamaupdate.spill_regression(e)] == [BIG])

e, n = setup()
push(n, (SMALL, 9.2, 8.0))
ollamaupdate.note_version(n, NEW, source="agent")
push(n, (BIG, 40.0, 20.0))   # the case that held a rollout: a large model loaded for the first time after the update
check("first load of a large model after the update: information, no problem, no hold",
      ollamaupdate.spill_regression(e) == [] and [x["model"] for x in ollamaupdate.spill_without_baseline(e)] == [BIG]
      and codes(now) == [] and rollout(now) == ["follower"], str(ORDERS))
push(n, tags=[t for t in TAGS if t["name"] != BIG])
check("... deleted: the information goes as well", ollamaupdate.spill_without_baseline(e) == [] and BIG not in e["ollama_spill"]["models"])

e, n = setup()
e.pop("ollama_spill", None)
push(n, tags=[])   # nothing recorded under this version yet, nothing loaded
check("no record under the running version and nothing loaded: no record is created", "ollama_spill" not in e, str(e))

# --- 1b. Whose evidence holds the rollout (TM-07: one agent must not delay everyone's updates)
e, n = setup()
f, fn = state.REG.nodes["f" * 64], state.NODES["follower"]
push(fn, (BIG, 20.0, 20.0))
ollamaupdate.note_version(fn, NEW, source="agent")   # installed by hand, not ordered by the router
push(fn, (BIG, 25.0, 20.0))
p = codes(now)
check("with a canary: a non-canary node's regression is reported, holds_rollout false",
      [(x["node"], x["params"]["holds_rollout"]) for x in p] == [("follower", False)], str(p))
check("... but holds nothing: no hold record, the canary is ordered", held_records(now) == [] and rollout(now) == ["canary-node"],
      str(ORDERS))
state.CFG.ollama_update["canary"] = ""
state.CFG.agent_update["canary"] = ""
check("without a canary: the regression is reported, nothing holds, the rollout proceeds as in router 0.47",
      [x["params"]["holds_rollout"] for x in codes(now)] == [False] and held_records(now) == []
      and ollamaupdate.status_view(now)["hold"] is None and rollout(now) == ["canary-node"], str(ORDERS))
state.CFG.ollama_update["canary"] = "canary-node"

# --- 4. Compatible cases
e, n = setup()
ollamaupdate.note_version(n, NEW, source="agent")   # nothing observed under OLD
push(n, (BIG, 25.0, 20.0))
check("no baseline (old version never observed): no regression, canary clean as in router 0.47",
      ollamaupdate.spill_regression(e) == [] and "ollama_spill_baseline" not in e
      and ollamaupdate.canary_clean(ollamaupdate._cfg(), NEW, now))

e, n = setup()
push(n, (BIG, 20.0, 20.0))
ollamaupdate.note_version(n, NEW, source="agent")
n.state = "busy"   # a game holds VRAM: models spill under any version
push(n, (BIG, 25.0, 20.0))
check("busy node: spill not recorded", e["ollama_spill"]["models"] == {}, str(e["ollama_spill"]))
n.state = "free"
push(n, (BIG, 25.0, 20.0))
check("free again with the same spill: recorded as regression", [x["model"] for x in ollamaupdate.spill_regression(e)] == [BIG])
state.CFG.ollama_update["spill_gate_gib"] = 0
check("gate 0: no regression, no problem, canary clean, rollout proceeds",
      ollamaupdate.spill_regression(e) == [] and codes(now) == [] and ollamaupdate.canary_clean(ollamaupdate._cfg(), NEW, now)
      and rollout(now) == ["follower"], str(ORDERS))
check("gate 0: update status without hold", ollamaupdate.status_view(now)["hold"] is None)
state.CFG.ollama_update["spill_gate_gib"] = 0.5

e, n = setup()
e["ollama_spill"] = {"version": OLD, "models": {BIG: "lots"}}   # registry edited by hand
e["ollama_spill_baseline"] = ["not", "a", "record"]
check("malformed records: no regression, view works", ollamaupdate.spill_regression(e) == []
      and ollamaupdate.update_view(e)["spill_baseline_version"] is None)
push(n, (BIG, 20.0, 20.0))
check("... and the next observation replaces the malformed record", e["ollama_spill"]["models"][BIG]["last"] == 0.0, str(e["ollama_spill"]))

# A standby update reports its version even while the OpenAI upstream serves (ADR-0158).
e, n = setup()
n.openai_upstream = True
e["facts"]["agent_version"] = "0.38.0"
push(n, (BIG, 20.0, 20.0), upstream_state="held", serving="ollama")
ollamaupdate.note_version(n, NEW, source="agent")
push(n, (BIG, 0.0, 0.0))  # OpenAI /v1/models is translated to zero-sized entries, including a shared alias.
check("OpenAI upstream does not create an Ollama spill observation", e["ollama_spill"]["models"] == {})
push(n, (BIG, 25.0, 20.0), upstream_state="held", serving="ollama")
check("the serving standby still holds rollout when it spills", rollout(now) == [])
push(n, (BIG, 0.0, 0.0))
check("switching back to the OpenAI upstream cannot clear standby spill", rollout(now) == [])
push(n, tags=[{"name": "server-model", "digest": "openai:server-model", "size": 0}])
check("... nor can the server's own model list, which lacks the standby's models",
      BIG in e["ollama_spill"]["models"] and rollout(now) == [])
push(n, (BIG, 20.0, 20.0), upstream_state="held", serving="ollama")
check("a clean standby load clears its hold", rollout(now) == ["follower"])

cpu = nodes.Node("cpu-box", {"vram_total_gib": 0.0, "gpu_present": False})
cpu.fp = "c" * 64
cpu.state = "free"
cpu.loaded = {BIG: 20.0}
ollamaupdate.note_spill(cpu)
check("node without GPU: nothing recorded (it always computes in RAM, ADR-0102)", e["ollama_spill"]["models"][BIG]["last"] == 0.0)

print(f"\n{'FAILED: ' + str(len(FAILS)) if FAILS else 'all checks passed'}")
sys.exit(1 if FAILS else 0)
