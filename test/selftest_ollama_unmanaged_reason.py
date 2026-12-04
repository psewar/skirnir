#!/usr/bin/env python3
"""Self-test (router 0.48.0 / agent 0.38.0, ADR-0158): why the router sends no Ollama updates to a node.

From agent 0.38.0 on the agent reports the reason itself (fact `ollama_unmanaged_reason`): the router shows that code in
the node list (`ollama_update.unmanaged_reason`), in the HA snapshot and in the refusal of an order, and no longer guesses
"tray" from `ollama_managed: false`. The guess stays only for older agents (legacy). A node whose Ollama is the standby
child of an OpenAI-compatible server reports `ollama_managed: true` and gets updates, with its version from the heartbeat.
Runs without router process, network and agent."""
import asyncio
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "router"))
from skirnir_router import config, ha, nodes, ollamaupdate, registry, state   # noqa: E402

FAILS = []


def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{info}]" if info else ""))
    if not cond:
        FAILS.append(name)


def entry(**facts):
    return {"name": "node-a", "state": "approved", "facts": {"os": "windows", "arch": "amd64", "agent_version": "0.38.0", **facts}}


# --- the reason: reported, legacy, unknown
check("managed: no reason", ollamaupdate.unmanaged_reason(entry(ollama_managed=True)) is None)
check("managed wins over a stray reason", ollamaupdate.unmanaged_reason(entry(ollama_managed=True, ollama_unmanaged_reason="no_ollama")) is None)
for code in ollamaupdate.REPORTED_REASONS:
    check(f"reported reason {code} is shown as reported",
          ollamaupdate.unmanaged_reason(entry(ollama_managed=False, ollama_unmanaged_reason=code)) == code)
check("a code this router does not know: unknown (not passed through)",
      ollamaupdate.unmanaged_reason(entry(ollama_managed=False, ollama_unmanaged_reason="<b>new</b>")) == "unknown")
check("a non-string reason counts as none: legacy inference",
      ollamaupdate.unmanaged_reason(entry(ollama_managed=False, ollama_unmanaged_reason=7)) == "tray")
check("legacy: ollama_managed false without a reason (agent before 0.38.0) is guessed as tray",
      ollamaupdate.unmanaged_reason(entry(ollama_managed=False)) == "tray")
check("legacy: no fact at all (agent before 0.12.1) is agent", ollamaupdate.unmanaged_reason(entry()) == "agent")
check("every reason has a refusal text",
      all(r in ollamaupdate.REFUSALS for r in (*ollamaupdate.REPORTED_REASONS, "unknown", "tray")))

# --- node list, HA and order refusal
state.CFG = config.Config(os.path.join(HERE, "..", "router", "config.example.yaml"), use_overrides=False)
SENT = []


async def send_ctl(tunnel, msg):
    SENT.append(msg)


class Reg:
    def __init__(self, entries):
        self.nodes = entries

    def save(self):
        pass


registry.send_ctl = send_ctl
ollamaupdate.LATEST.update(version="0.40.0", files={"windows/amd64": {"name": "ollama-windows-amd64.zip", "url": "https://example.org/x",
                                                                     "size": 1, "sha256": "a" * 64}})


def scenario(facts, version=None):
    """(update_view, HA node view, order with force) for one node with these facts."""
    SENT.clear()
    e = entry(**facts)
    if version:
        e["ollama_version"] = version
    state.REG = Reg({"fp1": e})
    n = nodes.Node("node-a", {"vram_total_gib": 24.0})
    n.fp, n.tunnel, n.state, n.ollama_version = "fp1", object(), "free", version
    state.NODES = {"node-a": n}
    view = ollamaupdate.update_view(e)
    ha_view = ha.ha_snapshot(time.time())["nodes"]["node-a"]
    ok, msg = asyncio.run(ollamaupdate.order_update("fp1", "ui", force=True))
    return view, ha_view, ok, msg, list(SENT)


for code, text in (("not_a_child", "not a child"), ("no_ollama", "no Ollama serves this node"),
                   ("update_disabled", "switched off"), ("unsupported_platform", "platform")):
    view, ha_view, ok, msg, sent = scenario({"ollama_managed": False, "ollama_unmanaged_reason": code}, "0.30.0")
    check(f"{code}: node list and HA show the reported reason, not tray",
          view["managed"] is False and view["unmanaged_reason"] == code and ha_view["ollama_unmanaged_reason"] == code, str(view))
    check(f"{code}: an order is refused with the agent's reason, also with force, nothing sent",
          not ok and text in msg and sent == [], msg)
check("not managed: not counted as pending in HA", ollamaupdate.pending_nodes() == {})

view, ha_view, ok, msg, sent = scenario({"ollama_managed": False}, "0.30.0")
check("legacy agent: tray guessed, order refused with the old text", view["unmanaged_reason"] == "tray" and not ok and "tray app" in msg, msg)

# A node with an OpenAI-compatible server and a standby Ollama child (agent 0.38.0): managed, its version from the
# heartbeat (the router does not poll /api/version on such a node), so the rollout offers it the update.
view, ha_view, ok, msg, sent = scenario({"ollama_managed": True, "ollama_swap_gate": True, "upstream_api": "openai",
                                         "upstream_release": True, "upstream_fallback": True}, "0.30.0")
check("server node with a standby Ollama: managed, update pending, HA has no reason",
      view["managed"] is True and view["unmanaged_reason"] is None and view["pending"] and ha_view["ollama_unmanaged_reason"] is None, str(view))
check("server node with a standby Ollama: the order goes out",
      ok and sent and sent[0]["t"] == "ollama-update" and sent[0]["version"] == "0.40.0", msg)

ollamaupdate.LATEST.clear()
ollamaupdate.LATEST.update({"version": None, "checked": 0.0, "checked_ts": None, "files": {}, "error": None, "source": None})
print(f"\n{'FAILED: ' + str(len(FAILS)) if FAILS else 'all passed'}")
sys.exit(1 if FAILS else 0)
