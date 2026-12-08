#!/usr/bin/env python3
"""Self-test (router 0.58.0, ADR-0173): a temporary client grant of concrete models, approved with the measuring quiet.

Trigger: a model test bench is a client of the router and measures candidate models by their concrete names at night.
Each night the operator set a grant by hand, quieted the node and took the grant back the next morning. Now one admin
call grants the named local models until `until` and quiets the named nodes with the same until and reason; the grant
ends by itself and both start and end are audit entries.

Covered: the accepted call; refused `until` (past, too far ahead), an unknown client, a client with inference: false,
concrete names switched off, a grant beyond what is allowed (models: true, empty, a role, a cloud model, extra fields),
unknown or inactive quiet nodes, a caller without admin credentials or CSRF header, a client token; the grant in the
concrete-model check and the listing, combined with the permanent setting; gone after until without and with the tick,
after DELETE, after the client is removed and in a new process after a restart; audit log and journal entries.
Runs without router, network or Ollama (real config from router/config.example.yaml); synthetic names only."""
import asyncio
import base64
import hashlib
import inspect
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

from aiohttp.test_utils import TestClient, TestServer, make_mocked_request

HERE = os.path.dirname(os.path.abspath(__file__))
ROUTER = os.path.join(HERE, "..", "router")
EXAMPLE = os.path.join(ROUTER, "config.example.yaml")
sys.path.insert(0, ROUTER)
from skirnir_router import app, auth, config, grants, nodes, proxy, quiet, scheduler, state   # noqa: E402
from skirnir_router.outcome import failed   # noqa: E402

FAILS = []


def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{info}]" if info else ""))
    if not cond:
        FAILS.append(name)


TMP = tempfile.mkdtemp(prefix="skirnir-grants-")
AUDIT = os.path.join(TMP, "audit.jsonl")
BENCH, OTHER_CLIENT, NO_INFERENCE = "synthetic-bench", "synthetic-assistant", "synthetic-reranker"
BENCH_TOKEN = "synthetic-bench-token-0123456789"
CAND, CAND2, PERM, UNGRANTED = "candidate-synthetic:7b", "candidate-synthetic:14b", "permanent-synthetic:3b", "other-synthetic:1b"
FP, FP2 = "a" * 64, "b" * 64

state.CFG = config.Config(EXAMPLE, use_overrides=False)
state.CFG.state_dir = TMP
state.CFG.expose_concrete = True
state.CFG.client_auth["audit_log"] = AUDIT
state.CFG.client_auth["clients"] = {
    BENCH: {"token_sha256": hashlib.sha256(BENCH_TOKEN.encode()).hexdigest(), "ip": [], "roles": ["standard:latest"],
            "models": [PERM]},
    OTHER_CLIENT: {"token_sha256": "", "ip": ["192.0.2.10"], "roles": ["*"], "models": False},
    NO_INFERENCE: {"token_sha256": "", "ip": ["192.0.2.11"], "roles": ["*"], "inference": False, "rerank": True},
}
CLOUD_MODEL = next(m for m, e in state.CFG.models.items() if e.get("cloud"))
PLANNED = []
state.spawn = lambda coro: (PLANNED.append(getattr(coro, "__name__", "?")), coro.close())


def add_nodes():
    now = time.time()
    out = {}
    for name, fp, st in (("gpu-synthetic", FP, "approved"), ("gpu-pending", FP2, "pending")):
        n = nodes.Node(name, {"vram_total_gib": 24.0, "foreign_vram_baseline_gib": 0.0})
        n.fp, n.state, n.hb_ts, n.free_at = fp, "free", now, now
        n.models = {CAND, CAND2, PERM, UNGRANTED}
        n.model_details = {m: {"name": m, "model": m, "size": 1, "digest": "d" + m, "details": {}} for m in n.models}
        out[fp] = (n, st)
    state.NODES = {n.name: n for n, _ in out.values()}
    state.REG = SimpleNamespace(nodes={fp: {"name": n.name, "state": st} for fp, (n, st) in out.items()},
                                save=lambda: None, dirty=False)
    return out[FP][0]


def audit_lines(event=None):
    if not os.path.exists(AUDIT):
        return []
    rows = [json.loads(line) for line in open(AUDIT, encoding="utf-8") if line.strip()]
    return [r for r in rows if event is None or r["event"] == event]


def journal(event):
    return [e for e in state.DECISIONS if e.get("event") == event]


def record():
    p = os.path.join(TMP, grants.FILE)
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else None


def allowed(client, model):
    return auth.client_grant({"client": client}, {"name": model, "exposed": model}, concrete=True) is None


def reset():
    grants.ACTIVE.clear()
    for n in state.NODES.values():
        n.quiet_until, n.quiet_since, n.quiet_reason = 0.0, 0.0, ""


node = add_nodes()
now = time.time()
GOOD = {"models": [CAND, CAND2], "until": now + 3600, "reason": "night run 7", "quiet": [FP]}

# 1) Request validation: every refusal is a value with its status, nothing changes
for body, why in [({**GOOD, "until": now - 5}, "until in the past"),
                  ({**GOOD, "until": now + grants.MAX_GRANT_S + 60}, "until too far ahead"),
                  ({**GOOD, "until": "tonight"}, "until as text"),
                  ({**GOOD, "until": 10 ** 400}, "until an integer beyond the float range"),
                  ({**GOOD, "reason": "  "}, "empty reason"),
                  ({**GOOD, "models": True}, "models: true"),
                  ({**GOOD, "models": []}, "no model"),
                  ({**GOOD, "models": CAND}, "models as text"),
                  ({**GOOD, "models": ["bad name"]}, "malformed model name"),
                  ({**GOOD, "models": ["standard:latest"]}, "a role"),
                  ({**GOOD, "models": ["standard"]}, "a role without tag"),
                  ({**GOOD, "models": [CAND, CLOUD_MODEL]}, "a cloud catalog model"),
                  ({**GOOD, "models": [f"m{i}:1" for i in range(201)]}, "more than 200 names"),
                  ({**GOOD, "roles": ["code:latest"]}, "extra field roles"),
                  ({**GOOD, "cloud": True}, "extra field cloud"),
                  ({**GOOD, "cloud_budget_month": 50}, "extra field cloud budget"),
                  ({**GOOD, "data_class": "public"}, "extra field data class"),
                  ({**GOOD, "quiet": FP}, "quiet as text"),
                  ({**GOOD, "quiet": [FP] * 17}, "more than 16 quiet nodes"),
                  ([GOOD], "not an object")]:
    p = grants.parse(body, now)
    check(f"parse: {why} -> 400", failed(p) and p.status == 400, str(p))
p = grants.parse({**GOOD, "models": True}, now)
check("parse: models: true is refused with the reason, not as a malformed list", failed(p) and "name the concrete models"
      in p.message, str(p))
p = grants.parse({**GOOD, "quiet": ["0" * 64]}, now)
check("parse: unknown quiet node -> 404", failed(p) and p.status == 404, str(p))
p = grants.parse({**GOOD, "quiet": [FP2]}, now)
check("parse: quiet node not approved -> 409", failed(p) and p.status == 409, str(p))
p = grants.parse({**GOOD, "quiet": [FP, FP]}, now)
check("parse: accepted body, duplicate nodes folded", not failed(p) and p["models"] == [CAND, CAND2]
      and [n.name for n in p["nodes"]] == [node.name] and p["reason"] == "night run 7", str(p))
check("client_spec: unknown client -> 404", getattr(grants.client_spec("synthetic-nobody"), "status", None) == 404)
check("client_spec: inference: false -> 409", getattr(grants.client_spec(NO_INFERENCE), "status", None) == 409)
state.CFG.expose_concrete = False
check("client_spec: concrete names switched off -> 409", getattr(grants.client_spec(BENCH), "status", None) == 409)
state.CFG.expose_concrete = True
check("client_spec: configured client -> its settings", grants.client_spec(BENCH)["models"] == [PERM])
check("the maximum equals the quiet's (one window)", grants.MAX_GRANT_S == quiet.MAX_QUIET_S == 12 * 3600)


# 2) HTTP: refused calls change nothing; the accepted call grants and quiets together
async def http():
    from aiohttp import web
    ctl = web.Application()
    ctl.router.add_post("/admin/clients/{name}/temporary-grant", grants.handle_start)
    ctl.router.add_delete("/admin/clients/{name}/temporary-grant", grants.handle_end)
    c = TestClient(TestServer(ctl, host="127.0.0.1"))
    await c.start_server()
    out = {}

    async def post(name, body, raw=None, headers=None):
        r = await (c.post(f"/admin/clients/{name}/temporary-grant", data=raw, headers={"Content-Type": "application/json"})
                   if raw is not None else c.post(f"/admin/clients/{name}/temporary-grant", json=body, headers=headers))
        return r.status, await r.json()

    t = time.time()
    out["unknown"] = await post("synthetic-nobody", {**GOOD, "until": t + 600})
    out["no_inference"] = await post(NO_INFERENCE, {**GOOD, "until": t + 600})
    out["past"] = await post(BENCH, {**GOOD, "until": t - 1})
    out["too_far"] = await post(BENCH, {**GOOD, "until": t + grants.MAX_GRANT_S + 120})
    out["beyond"] = await post(BENCH, {**GOOD, "until": t + 600, "models": True})
    out["cloud"] = await post(BENCH, {**GOOD, "until": t + 600, "cloud": True})
    out["pending_node"] = await post(BENCH, {**GOOD, "until": t + 600, "quiet": [FP, FP2]})
    out["broken_json"] = await post(BENCH, None, raw="{not json")
    out["after_refusals"] = (dict(grants.ACTIVE), node.quiet(time.time()), audit_lines("temporary_grant"), record())
    out["ok"] = await post(BENCH, {**GOOD, "until": t + 3600, "models": [CAND, CAND2, PERM]}, headers=basic(OPERATOR))
    await c.close()
    return out


OPERATOR = "synthetic-operator"


def basic(user):
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:synthetic-password".encode()).decode()}


# the app has no middleware here: what it checks is tested in selftest_security; the handler names the checked user
state.CFG.control_users = {OPERATOR: "synthetic-stored-hash"}
o = asyncio.run(http())
for key, status in (("unknown", 404), ("no_inference", 409), ("past", 400), ("too_far", 400), ("beyond", 400),
                    ("cloud", 400), ("pending_node", 409), ("broken_json", 400)):
    check(f"POST refused: {key} -> {status} with a message", o[key][0] == status and o[key][1].get("error"), str(o[key]))
active, quiet_on, lines, rec = o["after_refusals"]
check("... and no refusal granted, quieted, audited or recorded anything", active == {} and quiet_on is False
      and lines == [] and rec is None, f"{active} {quiet_on} {lines} {rec}")
st, body = o["ok"]
check("POST accepted -> 200 with the grant", st == 200 and body["temporary_grant"]["models"] == [CAND, CAND2, PERM]
      and body["temporary_grant"]["reason"] == "night run 7" and body["temporary_grant"]["quiet"] == [node.name], str(body))
check("... names the models the client already has permanently", body["already_permanent"] == [PERM], str(body))
check("... and the node is quiet until the same until with the same reason",
      node.quiet(time.time()) and node.quiet_until == grants.ACTIVE[BENCH]["until"] and node.quiet_reason == "night run 7"
      and body["quiet"][node.name]["until"] == node.quiet_until, str(body["quiet"]))
start_lines = audit_lines("temporary_grant")
check("audit log: one start entry with client, models, until, reason, quiet, by",
      len(start_lines) == 1 and start_lines[0]["client"] == BENCH and start_lines[0]["models"] == [CAND, CAND2, PERM]
      and start_lines[0]["until"] == round(grants.ACTIVE[BENCH]["until"]) and start_lines[0]["reason"] == "night run 7"
      and start_lines[0]["quiet"] == [node.name] and start_lines[0]["by"] == OPERATOR
      and start_lines[0]["extended"] is False, str(start_lines))
check("journal: temporary_grant event and the quiet event", len(journal("temporary_grant")) == 1
      and journal("temporary_grant")[0]["client"] == BENCH and journal("quiet")[-1]["node"] == node.name)
check("record in the state folder lists the active grant", (record() or {}).get("grants", {}).get(BENCH, {}).get("models")
      == [CAND, CAND2, PERM], str(record()))
check("no token in the audit log", BENCH_TOKEN not in open(AUDIT, encoding="utf-8").read())
check("... nor the approver's password", "synthetic-password" not in open(AUDIT, encoding="utf-8").read())
for header, who in ((basic(OPERATOR), OPERATOR), (basic("synthetic-stranger"), "admin-api"), ({}, "admin-api"),
                    ({"Authorization": "Basic %%%"}, "admin-api"), ({"Authorization": "Bearer x"}, "admin-api")):
    check(f"approver: {header.get('Authorization', 'no login')[:24]!r} -> {who}",
          grants.approver(make_mocked_request("POST", "/admin/clients/x/temporary-grant", headers=header)) == who)

# 3) The grant in the concrete-model check, the listing and the view; nothing else widens
check("granted candidate is allowed", allowed(BENCH, CAND) and allowed(BENCH, CAND2))
check("a name without tag follows the :latest rule (not the candidate's tag)", not allowed(BENCH, "candidate-synthetic"))
check("permanent model still allowed", allowed(BENCH, PERM))
check("a model outside both is refused with the allowlist reason", not allowed(BENCH, UNGRANTED)
      and "not in its models allowlist" in auth.client_grant({"client": BENCH}, {"name": UNGRANTED, "exposed": UNGRANTED}, True))
check("another client gets nothing from it", not allowed(OTHER_CLIENT, CAND))
check("the role permission is unchanged (roles are not granted temporarily)",
      auth.client_grant({"client": BENCH}, state.CFG.roles["code:latest"], concrete=False) is not None
      and auth.client_grant({"client": BENCH}, state.CFG.roles["standard:latest"], concrete=False) is None)
req = make_mocked_request("GET", "/api/tags")
req["client"] = BENCH
listed = {m["name"] for m in proxy.tags_list(req)}
check("listing shows the candidates and the permanent model, not the other", {CAND, CAND2, PERM} <= listed
      and UNGRANTED not in listed, str(sorted(listed)))
tier_role, tiers = scheduler.resolve_tiers(CAND, {})
check("a granted concrete name resolves to a local tier only (never a cloud tier)",
      tier_role is not None and all(not t.get("cloud") for t in tiers), str(tiers))
v = auth.client_auth_view()["clients"]
check("/admin/state view: temporary_grant with until and remaining_s for the bench, null for others",
      v[BENCH]["temporary_grant"]["until"] == grants.ACTIVE[BENCH]["until"] and v[BENCH]["temporary_grant"]["remaining_s"] > 3000
      and v[OTHER_CLIENT]["temporary_grant"] is None, str(v[BENCH]["temporary_grant"]))

# 4) Combination with the permanent setting, changed while the grant runs
spec = state.CFG.client_auth["clients"][BENCH]
spec["models"] = False
check("permanent models switched off: the candidates stay granted, the former permanent one too (it is in the grant)",
      allowed(BENCH, CAND) and allowed(BENCH, PERM) and not allowed(BENCH, UNGRANTED))
spec["models"] = [UNGRANTED]
check("permanent models changed: the new permanent one applies at once, the grant keeps adding its own",
      allowed(BENCH, UNGRANTED) and allowed(BENCH, CAND))
spec["models"] = [PERM]

# 5) Replacing keeps since and audits extended
since = grants.ACTIVE[BENCH]["since"]
again = grants.parse({**GOOD, "until": time.time() + 7200, "models": [CAND2], "quiet": []}, time.time())
grants.start(BENCH, again, time.time())
check("a second grant replaces models and until, keeps since", grants.ACTIVE[BENCH]["models"] == [CAND2]
      and grants.ACTIVE[BENCH]["since"] == since and not allowed(BENCH, CAND), str(grants.ACTIVE[BENCH]))
check("... and is audited as extended", audit_lines("temporary_grant")[-1]["extended"] is True)

# 6) Expiry: gone at until before any tick; the tick writes the end once
grants.ACTIVE[BENCH]["until"] = time.time() - 1
check("until passed: refused at once, without a tick", not allowed(BENCH, CAND2) and grants.view(BENCH, time.time()) is None)
check("... and the listing drops it", CAND2 not in {m["name"] for m in proxy.tags_list(req)})
grants.expire(time.time())
ends = audit_lines("temporary_grant_end")
check("the tick ends it: audit end with why=expired", BENCH not in grants.ACTIVE and len(ends) == 1
      and ends[0]["why"] == "expired" and ends[0]["models"] == [CAND2], str(ends))
check("... journal end and an empty record", journal("temporary_grant_end")[-1]["why"] == "expired"
      and record()["grants"] == {})
grants.expire(time.time())
check("a second tick writes nothing", len(audit_lines("temporary_grant_end")) == 1)
check("permanent model unaffected by the end", allowed(BENCH, PERM))


# 7) DELETE ends it at once, reports the quiet still running; idempotent; unknown client 404
async def revoke():
    from aiohttp import web
    ctl = web.Application()
    ctl.router.add_delete("/admin/clients/{name}/temporary-grant", grants.handle_end)
    c = TestClient(TestServer(ctl, host="127.0.0.1"))
    await c.start_server()
    out = {}
    for key, name in (("first", BENCH), ("again", BENCH), ("unknown", "synthetic-nobody")):
        r = await c.delete(f"/admin/clients/{name}/temporary-grant")
        out[key] = (r.status, await r.json())
    await c.close()
    return out


reset()
grants.start(BENCH, grants.parse({**GOOD, "until": time.time() + 1800}, time.time()), time.time())
o = asyncio.run(revoke())
st, body = o["first"]
check("DELETE -> 200 was_active, grant gone", st == 200 and body["was_active"] is True and not allowed(BENCH, CAND), str(body))
check("... the quiet keeps its own end and is reported with fingerprint and next step",
      node.quiet(time.time()) and body["quiet_still"][node.name]["fp"] == FP and "DELETE /admin/nodes/" in body["next"], str(body))
check("... audited with why=revoked", audit_lines("temporary_grant_end")[-1]["why"] == "revoked")
check("DELETE again -> 200 was_active false, no further entry", o["again"][0] == 200 and o["again"][1]["was_active"] is False
      and len(audit_lines("temporary_grant_end")) == 2, str(o["again"]))
check("DELETE for an unknown client -> 404", o["unknown"][0] == 404, str(o["unknown"]))

# 8) Client removed while the grant runs -> ends at the next tick
reset()
grants.start(BENCH, grants.parse({**GOOD, "until": time.time() + 1800, "quiet": []}, time.time()), time.time())
removed = state.CFG.client_auth["clients"].pop(BENCH)
grants.expire(time.time())
check("client removed -> grant ends with why=client_removed", BENCH not in grants.ACTIVE
      and audit_lines("temporary_grant_end")[-1]["why"] == "client_removed")
state.CFG.client_auth["clients"][BENCH] = removed

# 9) The record must be writable first; otherwise nothing is granted
reset()
state.CFG.state_dir = os.path.join(TMP, "missing", "folder")
before = len(audit_lines())
got = grants.start(BENCH, grants.parse({**GOOD, "until": time.time() + 600}, time.time()), time.time())
state.CFG.state_dir = TMP
check("state folder not writable -> 503, nothing granted, quieted or audited", failed(got) and got.status == 503
      and BENCH not in grants.ACTIVE and not node.quiet(time.time()) and len(audit_lines()) == before, str(got))

# 10) Restart: a new process ends the recorded grant in the audit log and restores nothing
reset()
grants.start(BENCH, grants.parse({**GOOD, "until": time.time() + 1800, "quiet": []}, time.time()), time.time())
check("before the restart: the record lists the grant", BENCH in record()["grants"])
CHILD = """
import json, sys, time
sys.path.insert(0, sys.argv[1])
from skirnir_router import auth, config, grants, state
state.CFG = config.Config(sys.argv[2], use_overrides=False)
state.CFG.state_dir, state.CFG.expose_concrete = sys.argv[3], True
state.CFG.client_auth["audit_log"] = sys.argv[4]
state.CFG.client_auth["clients"]["synthetic-bench"] = {"models": False, "roles": ["*"]}
ended = grants.end_after_restart()
grant = auth.client_grant({"client": "synthetic-bench"}, {"name": sys.argv[5], "exposed": sys.argv[5]}, concrete=True)
print(json.dumps({"ended": ended, "active": sorted(grants.ACTIVE), "refused": grant is not None,
                  "journal": [e for e in state.DECISIONS if e.get("event") == "temporary_grant_end"]}))
"""
run = subprocess.run([sys.executable, "-c", CHILD, ROUTER, EXAMPLE, TMP, AUDIT, CAND], capture_output=True, text=True,
                     timeout=120)
child = json.loads(run.stdout.strip().splitlines()[-1]) if run.returncode == 0 and run.stdout.strip() else {}
check("new process: the grant is not restored and the candidate is refused", child.get("ended") == 1
      and child.get("active") == [] and child.get("refused") is True, f"{child} {run.stderr[-400:]}")
last = audit_lines("temporary_grant_end")[-1]
check("... the end is in the audit log with why=router_restart, until not yet passed",
      last["why"] == "router_restart" and last["client"] == BENCH and last["until_passed"] is False
      and last["models"] == [CAND, CAND2], str(last))
check("... and in that process's journal", (child.get("journal") or [{}])[-1].get("why") == "router_restart")
check("... and the record is empty afterwards", record()["grants"] == {}, str(record()))
grants.ACTIVE.clear()   # this process stands for the one that was restarted
check("a start without a record writes nothing", grants.end_after_restart() == 0)
check("the router's start calls end_after_restart", "grants.end_after_restart()" in inspect.getsource(app.main))


def _after_listeners():
    """Router 0.62.0: in app.main, the statement right after the loop that starts the listeners ends the grants, so a
    second router on the same state folder stops at the port bind before it writes an end for the running one."""
    import ast
    import textwrap
    body = ast.parse(textwrap.dedent(inspect.getsource(app.main))).body[0].body
    loops = [i for i, s in enumerate(body) if isinstance(s, ast.For) and ast.unparse(s.iter) == "sites"]
    return len(loops) == 1 and loops[0] + 1 < len(body) and ast.unparse(body[loops[0] + 1]) == "grants.end_after_restart()"


check("... right after the listeners started, not before the port bind", _after_listeners())
check("the tick calls grants.expire", "grants.expire(now)" in inspect.getsource(__import__("skirnir_router.poll",
                                                                                            fromlist=["x"]).tick_loop))


# 11) Rejected callers through the real apps (B1/B2): no credentials, no CSRF header, a client token, the API port
async def guarded():
    users = state.CFG.control_users
    state.CFG.control_users = {"tester": auth.hash_password("synthetic-pass", iterations=1000)}
    reset()
    api, ctl = app.build_apps()
    c, a = TestClient(TestServer(ctl, host="127.0.0.1")), TestClient(TestServer(api, host="127.0.0.1"))
    await c.start_server()
    await a.start_server()
    basic = {"Authorization": "Basic " + base64.b64encode(b"tester:synthetic-pass").decode()}
    bearer = {"Authorization": "Bearer " + BENCH_TOKEN}
    body = {**GOOD, "until": time.time() + 900}
    url = f"/admin/clients/{BENCH}/temporary-grant"
    got = {"anon": (await c.post(url, json=body)).status,
           "no_csrf": (await c.post(url, json=body, headers=basic)).status,
           "client_token": (await c.post(url, json=body, headers={**bearer, "X-Skirnir-UI": "1"})).status,
           "api_port": (await a.post(url, json=body, headers={**bearer, "X-Skirnir-UI": "1"})).status}
    got["after"] = (dict(grants.ACTIVE), node.quiet(time.time()))
    got["ok"] = (await c.post(url, json=body, headers={**basic, "X-Skirnir-UI": "1"})).status
    got["delete_anon"] = (await c.delete(url)).status
    got["delete_no_csrf"] = (await c.delete(url, headers=basic)).status
    got["still"] = BENCH in grants.ACTIVE
    got["delete_ok"] = (await c.delete(url, headers={**basic, "X-Skirnir-UI": "1"})).status
    await c.close()
    await a.close()
    state.CFG.control_users = users
    return got


g = asyncio.run(guarded())
check("control port without credentials -> 401", g["anon"] == 401, str(g))
check("control port without X-Skirnir-UI -> 403", g["no_csrf"] == 403, str(g))
check("control port with the client's own token -> 401", g["client_token"] == 401, str(g))
check("API port with the client's token -> no such route", g["api_port"] in (404, 405), str(g))
check("... none of them granted or quieted anything", g["after"] == ({}, False), str(g["after"]))
check("admin with credentials and header -> 200", g["ok"] == 200, str(g))
check("DELETE without credentials -> 401, without header -> 403, grant stays",
      g["delete_anon"] == 401 and g["delete_no_csrf"] == 403 and g["still"] is True, str(g))
check("DELETE as admin -> 200", g["delete_ok"] == 200, str(g))

# 12) Review fixes: a quiet is never shortened, a replaced grant keeps naming its quiet nodes, the end is audited before
#     the record is rewritten, a record with a non-finite until does not stop the start
reset()
t = time.time()
grants.start(BENCH, grants.parse({**GOOD, "until": t + 4 * 3600, "reason": "long run"}, t), t)
long_until = node.quiet_until
grants.start(OTHER_CLIENT, grants.parse({**GOOD, "until": t + 3600, "reason": "short run"}, t), t)
check("another client's shorter grant does not shorten the node's quiet: until and reason stay",
      node.quiet_until == long_until and node.quiet_reason == "long run", f"{node.quiet_until - t:.0f} s {node.quiet_reason}")
grants.end(OTHER_CLIENT, time.time(), "revoked")
grants.start(BENCH, grants.parse({**GOOD, "until": t + 1800, "quiet": []}, t), t)
check("replacing the grant with no quiet nodes and an earlier until: the node's quiet keeps its end",
      node.quiet(time.time()) and node.quiet_until == long_until, f"{node.quiet_until - t:.0f} s")
check("... and the grant still names the node, as does its record",
      grants.ACTIVE[BENCH]["quiet"] == [node.name] and record()["grants"][BENCH]["quiet"] == [node.name],
      str(grants.ACTIVE[BENCH]))
reset()
grants.start(BENCH, grants.parse({**GOOD, "until": time.time() + 900, "quiet": []}, time.time()), time.time())
seen = []
real_record = grants._record
grants._record = lambda g: (seen.append(len(audit_lines("temporary_grant_end"))), real_record(g))[1]
ends_before = len(audit_lines("temporary_grant_end"))
grants.end(BENCH, time.time(), "revoked")
grants._record = real_record
check("the end is in the audit log before the record is rewritten", seen == [ends_before + 1], f"{seen} {ends_before}")
reset()
with open(os.path.join(TMP, grants.FILE), "w", encoding="utf-8") as f:
    f.write('{"version": 1, "grants": {"synthetic-bench": {"models": ["x"], "until": 1e999, "quiet": []}, '
            '"synthetic-assistant": {"models": ["y"], "until": NaN, "quiet": []}}}')
n_ended = grants.end_after_restart()
last_two = audit_lines("temporary_grant_end")[-2:]
check("a record with an infinite or NaN until: both end at start, until unknown, no exception",
      n_ended == 2 and [x["until"] for x in last_two] == [None, None] and record()["grants"] == {}, str(last_two))
with open(os.path.join(TMP, grants.FILE), "w", encoding="utf-8") as f:
    f.write('{"version": 1, "grants": {"synthetic-bench": {"models": ["x"], "until": 1' + "0" * 400 + ', "quiet": []}}}')
n_ended = grants.end_after_restart()
last = audit_lines("temporary_grant_end")[-1]
check("a record with an integer until beyond the float range: it ends at start, until unknown, no OverflowError",
      n_ended == 1 and last["until"] is None and last["until_passed"] is False and record()["grants"] == {}, str(last))

shutil.rmtree(TMP, ignore_errors=True)
print()
print(f"{len(FAILS)} failures" if FAILS else "all passed")
sys.exit(1 if FAILS else 0)
