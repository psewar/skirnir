#!/usr/bin/env python3
"""Self-test (Router 0.71.0, ADR-0200): storage and wake failures are problems, not only a journal line.

Checked here, each through the real code path and problems.compute():
1. node register: a damaged nodes.json (bad JSON, no mapping 'nodes') is kept as nodes.json.corrupt-<UTC time> before the
   router runs with an empty register, an earlier copy is never replaced, the next save does not destroy it, and the
   problem node_register_damaged names the copy; if the move fails, save() refuses to overwrite the damaged file
   (node_register_damaged_not_moved); a failed save is node_register_not_writable until the next save that works,
2. audit log: not writable -> audit_log_not_writable; the next written line clears it, so does a configuration without
   the file (TM-15),
3. deletion journal: not writable -> the deletions wait in memory (deletion_journal_not_writable with their number) and
   are written by the next deletion or the periodic retry, which clears it; beyond MAX_PENDING the lost ones are
   deletion_journal_incomplete until restart (TM-12),
4. cloud secrets_file: unreadable (rights, not UTF-8) -> cloud_secrets_file_unreadable for an enabled provider until a
   reload reads the key; a missing file and a disabled provider are no problem,
5. wake: the signal not sent or the node not up in time -> node_wake_failed; a wake that works, or the node coming online
   by itself, clears it.
Runs without router, network and Ollama (real config from router/config.example.yaml)."""
import asyncio
import glob
import os
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "router"))
from skirnir_router import auth, cloud, common, config, deletion_journal, nodes, poll, problems, registry, state, wakers   # noqa: E402
from skirnir_router.outcome import failed   # noqa: E402

FAILS = []


def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{info}]" if info else ""))
    if not cond:
        FAILS.append(name)


def active(code=None):
    """Active problem records, of one code if given (English texts)."""
    return [r for r in problems.compute(lang="en") if code is None or r["code"] == code]


EXAMPLE = os.path.join(HERE, "..", "router", "config.example.yaml")
state.CFG = config.Config(EXAMPLE, use_overrides=False)
TMP = tempfile.mkdtemp()
state.CFG.state_dir = TMP                                                   # deletions.jsonl lives here
state.CFG.client_auth = {**state.CFG.client_auth, "audit_log": None}
state.CLOUD = {}
state.NODES = {}
DAMAGED = b'{"nodes": {"aaaa": {"name": "node-a", "state": "approved"'   # torn mid-write

# --- 1. Node register
reg_dir = os.path.join(TMP, "register")
os.makedirs(reg_dir)
path = os.path.join(reg_dir, "nodes.json")
with open(path, "wb") as f:
    f.write(DAMAGED)
reg = registry.NodeRegistry(path).load()
state.REG = reg
copies = glob.glob(path + ".corrupt-*")
check("damaged nodes.json: kept as one nodes.json.corrupt-<time> copy with the damaged bytes",
      len(copies) == 1 and open(copies[0], "rb").read() == DAMAGED, str(copies))
reg.nodes["bbbb"] = {"name": "node-b", "state": "pending"}
saved = reg.save()
check("... the next save writes a new nodes.json and leaves the copy alone",
      saved is None and '"node-b"' in open(path, encoding="utf-8").read() and open(copies[0], "rb").read() == DAMAGED)
check("... the router started with an empty register", list(reg.nodes) == ["bbbb"], str(list(reg.nodes)))
recs = active("node_register_damaged")
check("... problem node_register_damaged, critical, names the copy and the reason",
      len(recs) == 1 and recs[0]["severity"] == "critical" and recs[0]["params"]["copy"] == copies[0]
      and recs[0]["params"]["reason"] == "unreadable: JSONDecodeError" and copies[0] in recs[0]["message"], str(recs))
check("... it stays after the save (until restart)", len(active("node_register_damaged")) == 1)
check("... German text names the copy", copies[0] in problems.message(recs[0], "de") and "Knoten neu freigeben" in problems.message(recs[0], "de"))

with open(path, "w", encoding="utf-8") as f:
    f.write('{"nodes": []}')
fixed_time = time.gmtime()
with mock.patch.object(registry.time, "gmtime", return_value=fixed_time):
    first = registry.NodeRegistry(path).load()
    with open(path, "w", encoding="utf-8") as f:
        f.write('["not a register"]')
    second = registry.NodeRegistry(path).load()
check("no mapping 'nodes' is damaged too", first.damaged["reason"] == "no mapping 'nodes'" and first.damaged["copy"], str(first.damaged))
base = path + ".corrupt-" + time.strftime("%Y%m%dT%H%M%SZ", fixed_time)
check("a second copy in the same second gets its own name, no earlier copy is replaced",
      first.damaged["copy"].startswith(base) and second.damaged["copy"].startswith(base + "-")
      and len({copies[0], first.damaged["copy"], second.damaged["copy"]}) == 3 and open(copies[0], "rb").read() == DAMAGED
      and open(first.damaged["copy"], encoding="utf-8").read() == '{"nodes": []}'
      and open(second.damaged["copy"], encoding="utf-8").read() == '["not a register"]', str((first.damaged, second.damaged)))
check("an empty {} is no damage", registry.NodeRegistry(os.path.join(reg_dir, "absent.json")).load().damaged is None)

with open(path, "wb") as f:
    f.write(DAMAGED)
with mock.patch.object(registry.os, "rename", side_effect=PermissionError(13, "Permission denied")):
    stuck = registry.NodeRegistry(path).load()
state.REG = stuck
check("move fails: no copy, the register runs empty", stuck.damaged["copy"] is None and stuck.nodes == {}, str(stuck.damaged))
stuck.nodes["cccc"] = {"name": "node-c", "state": "pending"}
refused = stuck.save()
check("... save() refuses and leaves the damaged file as it is",
      failed(refused) and refused.status == 503 and open(path, "rb").read() == DAMAGED and stuck.dirty, str(refused))
stuck.maybe_save(time.time() + 3600)
check("... maybe_save does not write it either", open(path, "rb").read() == DAMAGED)
recs = active("node_register_damaged_not_moved")
check("... problem node_register_damaged_not_moved, critical, with path and the move error",
      len(recs) == 1 and recs[0]["severity"] == "critical" and recs[0]["params"]["path"] == path
      and recs[0]["params"]["error"] == "Permission denied" and not active("node_register_damaged"), str(recs))

blocked = os.path.join(reg_dir, "blocked.json")
os.makedirs(blocked)                       # a folder where the file should be: os.replace cannot put the file there
writer = registry.NodeRegistry(blocked)
state.REG = writer
check("save fails -> a Problem, the register stays dirty", failed(writer.save()) and writer.dirty)
recs = active("node_register_not_writable")
check("... problem node_register_not_writable, warning, with path", len(recs) == 1 and recs[0]["severity"] == "warning"
      and recs[0]["params"]["path"] == blocked and recs[0]["params"]["reason"], str(recs))
os.rmdir(blocked)
check("... the next save that works clears it", writer.save() is None and not active("node_register_not_writable") and not writer.dirty)
state.REG = SimpleNamespace(nodes={})
check("a stand-in register without a file has no file problems", registry.storage_problems() == [])
state.REG = writer

# --- 2. Audit log (TM-15)
audit_path = os.path.join(TMP, "audit.jsonl")
os.makedirs(audit_path)                    # a folder where the file should be: not writable
state.CFG.client_auth = {**state.CFG.client_auth, "audit_log": audit_path, "audit_log_max_mib": 0}
auth.audit("synthetic_event", client="synthetic-client")
recs = active("audit_log_not_writable")
check("audit log not writable -> problem audit_log_not_writable, warning, with path", len(recs) == 1
      and recs[0]["severity"] == "warning" and recs[0]["params"]["path"] == audit_path and audit_path in recs[0]["message"], str(recs))
os.rmdir(audit_path)
auth.audit("synthetic_event", client="synthetic-client")
check("... the next written line clears it", not active("audit_log_not_writable")
      and "synthetic_event" in open(audit_path, encoding="utf-8").read())
os.remove(audit_path)
os.makedirs(audit_path)
auth.audit("synthetic_event", client="synthetic-client")
state.CFG.client_auth = {**state.CFG.client_auth, "audit_log": None}
check("... and a configuration without the file", auth.AUDIT_FAILURE[0] is not None and not active("audit_log_not_writable"))
os.rmdir(audit_path)
auth.AUDIT_FAILURE[0] = None

# --- 3. Deletion journal (TM-12)
journal = deletion_journal.path()
check("journal in the state folder", journal == os.path.join(TMP, "deletions.jsonl"), str(journal))
ids = ["00000000-0000-4000-8000-00000000000" + str(i) for i in range(5)]
os.makedirs(journal)                       # not writable
deletion_journal.record("session", "synthetic-owner", ids[0])
deletion_journal.record("operation", "synthetic-owner", ids[1])
recs = active("deletion_journal_not_writable")
check("journal not writable -> the deletions wait, problem deletion_journal_not_writable with their number",
      len(deletion_journal.PENDING) == 2 and len(recs) == 1 and recs[0]["severity"] == "warning"
      and recs[0]["params"]["pending"] == 2 and recs[0]["params"]["path"] == journal, str(recs))
os.rmdir(journal)
start = deletion_journal.STATUS["last_try"]
deletion_journal.retry(start + deletion_journal.RETRY_S - 1)
check("... no retry before RETRY_S", len(deletion_journal.PENDING) == 2 and not os.path.exists(journal))
deletion_journal.retry(start + deletion_journal.RETRY_S)
sessions, operations, skipped = deletion_journal.parse(open(journal, encoding="utf-8").read().splitlines())
check("... the periodic retry writes them once the file is writable and the problem clears",
      not deletion_journal.PENDING and not active("deletion_journal_not_writable")
      and [str(i) for _, i in sessions] == [ids[0]] and [str(i) for _, i in operations] == [ids[1]] and skipped == 0)
os.remove(journal)
os.makedirs(journal)
deletion_journal.record("session", "synthetic-owner", ids[2])
os.rmdir(journal)
deletion_journal.record("session", "synthetic-owner", ids[3])
sessions, _, _ = deletion_journal.parse(open(journal, encoding="utf-8").read().splitlines())
check("... the next deletion writes the waiting one with it", [str(i) for _, i in sessions] == [ids[2], ids[3]]
      and not active("deletion_journal_not_writable"))
os.remove(journal)
with mock.patch.object(deletion_journal, "MAX_PENDING", 2):
    os.makedirs(journal)
    for i in range(3):
        deletion_journal.record("session", "synthetic-owner", ids[i])
    recs = {r["code"]: r for r in active() if r["code"].startswith("deletion_journal")}
    check("beyond MAX_PENDING: lost deletions counted, problem deletion_journal_incomplete",
          len(deletion_journal.PENDING) == 2 and recs.get("deletion_journal_incomplete", {}).get("params", {}).get("dropped") == 1
          and "deletion_journal_not_writable" in recs, str(recs))
    os.rmdir(journal)
    deletion_journal.record("session", "synthetic-owner", ids[4])
    sessions, _, _ = deletion_journal.parse(open(journal, encoding="utf-8").read().splitlines())
    codes = [r["code"] for r in active() if r["code"].startswith("deletion_journal")]
check("... a full buffer is written before anything else is dropped; incomplete stays until restart",
      [str(i) for _, i in sessions] == [ids[0], ids[1], ids[4]] and codes == ["deletion_journal_incomplete"], str((sessions, codes)))
deletion_journal.STATUS["dropped"] = 0
os.remove(journal)

# --- 4. Cloud secrets_file
KEY_ENV = "SKIRNIR_TEST_STORAGE_KEY"
os.environ.pop(KEY_ENV, None)
secrets = os.path.join(TMP, "secrets.env")
spec = {"kind": "openai", "base_url": "https://provider.invalid/v1", "api_key_env": KEY_ENV, "secrets_file": secrets}


def setup_cloud(**enabled):
    providers = {"synth-cloud": {**spec}, "synth-off": {**spec, "enabled": False}}
    providers["synth-cloud"].update(enabled)
    state.CFG.cloud = {**state.CFG.cloud, "providers": providers}
    cloud.setup()
    return active("cloud_secrets_file_unreadable")


check("secrets_file missing: no problem (a provider nobody set up), no key",
      setup_cloud() == [] and state.CLOUD["synth-cloud"].api_key is None and state.CLOUD["synth-cloud"].secrets_problem.kind == "missing")
os.makedirs(secrets)                       # exists, cannot be read as a file
recs = setup_cloud()
check("secrets_file unreadable -> problem cloud_secrets_file_unreadable, critical, for the enabled provider only",
      [(r["subject"], r["severity"], r["params"]["path"]) for r in recs] == [("synth-cloud", "critical", secrets)], str(recs))
check("... a disabled provider is no problem", setup_cloud(enabled=False) == [])
check("... the shared helper keeps its contract for other callers (None)", common.read_env_value(secrets, KEY_ENV) is None)
os.rmdir(secrets)
with open(secrets, "wb") as f:
    f.write(b"\xff\xfe" + KEY_ENV.encode() + b"=x\n")
recs = setup_cloud()
check("secrets_file not UTF-8 -> the same problem, reason named, no exception",
      [r["params"]["reason"] for r in recs] == ["not UTF-8 text"], str(recs))
with open(secrets, "w", encoding="utf-8") as f:
    f.write(f'{KEY_ENV}="synthetic-key"\n')
check("... a reload that reads the key clears it", setup_cloud() == [] and state.CLOUD["synth-cloud"].api_key == "synthetic-key"
      and state.CLOUD["synth-cloud"].key_source == secrets)
state.CLOUD = {}


# --- 5. Wake
class FakeClock:
    def __init__(self):
        self.now = 2_000_000.0

    def time(self):
        return self.now

    async def sleep(self, seconds):
        self.now += seconds
        await asyncio.sleep(0)


class Recorder:
    name, kind, repeat = "synthetic-waker", "http_webhook", False

    def ready(self, n):
        return True

    async def wake(self, n):
        return wakers.Sent(self.name, "fixture")


async def wake_cases():
    clock = FakeClock()
    saved = (wakers.time, wakers.asyncio, wakers.poll.poll_node, wakers.waker_for, state.remember)
    wakers.time = SimpleNamespace(time=clock.time)
    wakers.asyncio = SimpleNamespace(sleep=clock.sleep)
    state.remember = lambda event: None
    out = {}
    n = nodes.Node("wake-node", {"wol": True, "mac": "aa:bb:cc:dd:ee:02", "waker": "missing"})
    n.state = "offline"
    state.NODES = {n.name: n}

    async def stays_offline(target):
        return None

    async def comes_up(target):
        target.state = "free"
    wakers.poll.poll_node = stays_offline
    out["unsent"] = (await wakers.wake(n), active("node_wake_failed"))
    clock.now += 1000
    wakers.waker_for = lambda target: Recorder()
    out["timeout"] = (await wakers.wake(n), active("node_wake_failed"))
    n.state = "free"
    out["online_anyway"] = active("node_wake_failed")
    n.state = "offline"
    state.CFG.prewarm_on_online = False
    poll.apply_ollama_state(n, [], [], clock.now)   # the node reports in by itself: offline -> free
    out["came_up"] = (n.state, n.wake_failure)
    n.state = "offline"                             # ... and sleeps again: the old failure must not come back
    out["asleep_again"] = active("node_wake_failed")
    out["cooldown"] = (await wakers.wake(n), active("node_wake_failed"))   # within cooldown_s: no attempt, no failure
    clock.now += 1000
    wakers.poll.poll_node = comes_up
    out["woken"] = (await wakers.wake(n), active("node_wake_failed"), n.wake_failure)
    wakers.time, wakers.asyncio, wakers.poll.poll_node, wakers.waker_for, state.remember = saved
    return out


w = asyncio.run(wake_cases())
ok, recs = w["unsent"]
check("wake signal not sent -> problem node_wake_failed, warning, with waker and kind", not ok and len(recs) == 1
      and recs[0]["node"] == "wake-node" and recs[0]["severity"] == "warning"
      and (recs[0]["params"]["waker"], recs[0]["params"]["kind"]) == ("missing", "wake_unknown_waker"), str(recs))
ok, recs = w["timeout"]
check("node not up in time -> node_wake_failed with kind wake_timeout", not ok and len(recs) == 1
      and (recs[0]["params"]["waker"], recs[0]["params"]["kind"]) == ("synthetic-waker", "wake_timeout")
      and "wake via synthetic-waker failed" in recs[0]["message"], str(recs))
check("... not shown while the node is online", w["online_anyway"] == [], str(w["online_anyway"]))
check("... the node reporting in by itself clears it, so it does not return when the node sleeps again",
      w["came_up"] == ("free", None) and w["asleep_again"] == [], str((w["came_up"], w["asleep_again"])))
check("... an attempt refused by the cooldown is no failure", w["cooldown"] == (False, []), str(w["cooldown"]))
ok, recs, left = w["woken"]
check("... a wake that works clears it", ok and recs == [] and left is None, str((ok, recs, left)))
state.NODES = {}

check("every new code has a German and an English text", all(set(problems.CATALOGUE[c][1]) == set(problems.LANGUAGES) for c in (
    "node_register_damaged", "node_register_damaged_not_moved", "node_register_not_writable", "audit_log_not_writable",
    "deletion_journal_not_writable", "deletion_journal_incomplete", "cloud_secrets_file_unreadable", "node_wake_failed")))

print()
print(f"{len(FAILS)} failures" if FAILS else "all passed")
sys.exit(1 if FAILS else 0)
