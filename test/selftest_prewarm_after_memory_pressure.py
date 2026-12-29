#!/usr/bin/env python3
"""Self-test (Router 0.80.1, ADR-0221): a prewarm skipped under memory pressure is made up for once the pressure is over.

A game ends, the node turns free, and the planned prewarm falls into a short phase of memory pressure. Before, it was
skipped for good: nothing changed state afterwards, and the residency rule only acts next to another loaded model. The
node stayed free and empty, and the next request paid for the cold load.
Runs without router, network or Ollama (real config from router/config.example.yaml); state.spawn is recorded."""
import asyncio
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "router"))
from skirnir_router import config, nodes, poll, state   # noqa: E402

FAILS = []


def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{info}]" if info else ""))
    if not cond:
        FAILS.append(name)


state.CFG = config.Config(os.path.join(HERE, "..", "router", "config.example.yaml"), use_overrides=False)
PLANNED = []


def record(coro):
    """state.spawn stub: records the planned prewarms (reason, delay, since) and closes the coroutine."""
    if coro.__name__ == "prewarm":
        args = coro.cr_frame.f_locals
        PLANNED.append((args["reason"], args["delay"], args["since"]))
    coro.close()


state.spawn = record
DELAY = state.CFG.prewarm_free_delay
LIMIT = state.CFG.memory_pressure["min_free_gib"]
POLLS = state.CFG.memory_pressure["polls"]
LIGHT = {"running": True, "name": "Small Game.exe", "via": "path", "procs": 1, "gpu_dedicated_mib": 735, "gpu_shared_mib": 32, "gpu_pct": 1.8}


def add_node(pressure=True):
    now = time.time()
    n = nodes.Node("gpu-desktop", {"vram_total_gib": 31.8, "foreign_vram_baseline_gib": 2.0})
    n.state, n.hb_ts, n.free_at = "free", now, now
    n.gpu_util, n.vram_total_gib, n.vram_used_gib, n.vram_free_gib = 2, 31.8, 3.0, 28.8
    n.mem_pressure = pressure
    PLANNED.clear()
    return n


def skip(n, reason="free"):
    asyncio.run(poll.prewarm(n, 0, reason, since=n.free_at if reason != "residency" else None))


def evaluate(n):
    PLANNED.clear()
    poll.evaluate(n, time.time())
    return list(PLANNED)


# 1) The case itself: skipped under pressure, held back while it lasts, made up for once afterwards
n = add_node()
skip(n)
check("under pressure: nothing is made up for", evaluate(n) == [], str(PLANNED))
n.mem_pressure = False
plans = evaluate(n)
check("pressure over: the prewarm is planned again, with the delay of a freed node",
      plans == [("memory_ok", DELAY, n.free_at)] and DELAY > 0, str(plans))
check("... only once", evaluate(n) == [], str(PLANNED))

# 2) Pressure returns during the delay: the planned prewarm is skipped again and noted again
n.mem_pressure = True
skip(n, "memory_ok")
n.mem_pressure = False
plans = evaluate(n)
check("pressure returned during the delay: made up for after the next end", [p[0] for p in plans] == ["memory_ok"], str(plans))

# 3) Nothing was skipped: the end of pressure alone plans nothing
n = add_node(pressure=False)
check("no skipped prewarm: the end of pressure plans nothing", evaluate(n) == [], str(PLANNED))

# 4) The residency rule asks again by itself every minute and spares a model in use: not noted
n = add_node()
skip(n, "residency")
n.mem_pressure = False
check("a skipped residency prewarm is not noted", evaluate(n) == [], str(PLANNED))

# 5) Busy or offline in between: the next free/online plans its own prewarm, the note is gone
n = add_node()
skip(n)
n.game, n.game_since = dict(LIGHT, gpu_shared_mib=2100), time.time() - state.CFG.game_sustain - 1
check("node turns busy: note dropped, nothing planned", evaluate(n) == [] and n.state == "busy" and not n.prewarm_skipped,
      f"{n.state} {PLANNED}")
n = add_node()
skip(n)
n.go_offline("test")
check("node goes offline: note dropped", not n.prewarm_skipped)

# 6) The game window still blocks after the pressure: held back until the game is judged light, then as a game catch-up
n = add_node()
n.game, n.game_since = dict(LIGHT), time.time() - 1
skip(n)
n.mem_pressure = False
check("game still being judged: held back", evaluate(n) == [], str(PLANNED))
n.game_since = time.time() - state.CFG.game_sustain - 1
plans = evaluate(n)
check("game judged light: made up for at once", [(p[0], p[1]) for p in plans] == [("game_light", 0)], str(plans))

# 7) The same through the agent's report, from the figures to the plan
n = add_node(pressure=False)


def heartbeat(free_gib):
    poll.apply_heartbeat(n, {"node": n.name, "gpu": {}, "memory": {"ram_available_gib": free_gib, "commit_free_gib": 60, "ram_total_gib": 64}},
                         time.time())


for _ in range(POLLS):
    heartbeat(LIMIT - 1)
check("reported low memory puts the node under pressure", n.mem_pressure is True)
skip(n)
PLANNED.clear()
heartbeat(LIMIT + 5)
poll.evaluate(n, time.time())   # the tick after it plans nothing more
check("reported free memory ends it and plans the prewarm once", [p[0] for p in PLANNED] == ["memory_ok"], str(PLANNED))

print(f"\n{'ALL OK' if not FAILS else str(len(FAILS)) + ' FAILED: ' + ', '.join(FAILS)}")
sys.exit(1 if FAILS else 0)
