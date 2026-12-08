"""Quality gate for Ollama updates (router 0.61.0, ADR-0176 on this branch).

The spill gate (ADR-0159) notices a model that needs more system RAM under a new Ollama version; this gate notices one that
answers worse. With `modes.ollama_update.quality_probes` set, the router runs the operator's probe set
(quality_probes.py) on the canary:

  1. Baseline, before the canary gets a new version: the whole set twice under the running version (A/A), within the
     night window and the time budget. A probe whose two runs disagree (ok in one, not ok in the other) is noisy: it is
     left out of the comparison and counted as `baseline_noise`. The canary is not updated before its baseline exists.
  2. After the update, once the canary is free again and has run the new version for SETTLE_S: the set once under it.
  3. Paired count per model over the probes valid in both baseline runs: `lost` (ok before, not ok after) and `gained`. A
     probe that was ok in both baseline runs and comes back cut (`truncated`) or empty at the token limit (`budget`) is
     lost too: with the same probe on the same node only the version changed. The canary is not clean and the rollout of
     that version holds when, for some model, lost - gained >= `quality_min_lost` and lost >= `quality_min_lost` (a sign
     test: 4:0 has p of about 0.06, 5:0 about 0.03), with the threshold as it is set now. Problem
     `ollama_update_quality` names node, model, the counts and the failure kinds of the lost probes.
  4. A pass that does not fit the budget or the rest of the window does not start; one that runs past the budget makes the
     result `unclear`, which is not clean (problem `ollama_update_quality_unclear`) and is retried after RETRY_S or as soon
     as the budget setting changes. So is a model none of whose probes could be compared (all invalid or noisy): the gate
     must not pass what it did not see. A baseline past its budget is unclear the same way and keeps the canary on its
     version. Without a baseline (the gate was switched on after the update) the result is `no_baseline` and holds nothing.
  5. A pass during which the canary stops being free (a game, offline, its agent gone) is interrupted: its answers say
     nothing about the version, nothing is recorded, and the next round starts it again. No pass starts while an Ollama
     update runs on the canary. After the passes the canary's rank-1 models are prewarmed again, as after a benchmark.
  6. A version the gate held or found unclear is no reference: while the canary runs it, no baseline is taken under it,
     and the next release is compared with the baseline of the last version before it. Without such a baseline (the
     probes changed) the canary stays on its version (problem `ollama_update_quality_unclear`, reason `no_reference`)
     until the operator overrides the running version.

Only `POST /admin/ollama-update/quality/override` with a reason lets a held or unclear version go on; the override is a
journal entry. Results are facts in `/admin/state` (`ollama_update.quality`) and the registry; prompts and answers are
never logged or kept, only probe names and outcome codes.
"""

import re
import time

from aiohttp import web

from . import perf, poll, problems as problems_mod, quality_probes as qp, state, values
from .common import log, read_json
from .outcome import conflict, failed, invalid

RETRY_S = 12 * 3600        # an unclear result is tried again after this long (or at once with another budget)
PROBE_TIMEOUT_S = 600      # one probe's answer at most
SETTLE_S = 300             # the canary runs the new version this long before its probes (models listed again)
KEEP_LOST_NAMES = 20       # lost probe names kept per model
REASON_MAX = 300
DONE, UNCLEAR, NO_BASELINE = "done", "unclear", "no_baseline"
PASS_DONE, PASS_BUDGET, PASS_INTERRUPTED = "done", "budget", "interrupted"   # how a pass ended
STAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")   # ollama_version_since, written by the router


def settings(cfg):
    """(probe set or None, min_lost, pass budget in seconds) from modes.ollama_update."""
    return cfg.get("quality"), int(cfg.get("quality_min_lost", 4)), float(cfg.get("quality_pass_budget_min", 15)) * 60


def enabled(cfg):
    return settings(cfg)[0] is not None


def _ts(now):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now))


def window_left_s(cfg, now, local):
    """Seconds left in the update window (`local`: struct_time of now in the window's zone), None without a window."""
    start, end = cfg.get("window_start"), cfg.get("window_end")
    if not start or not end:
        return None
    a, b = int(start[:2]) * 60 + int(start[3:5]), int(end[:2]) * 60 + int(end[3:5])
    cur = local.tm_hour * 60 + local.tm_min
    left = (b - cur) % 1440 if a != b else 1440
    return left * 60 - local.tm_sec


def settled(e, now):
    """The canary has run its current Ollama version for SETTLE_S (unknown since when: not settled)."""
    since = str(e.get("ollama_version_since") or "")
    return bool(STAMP.fullmatch(since)) and now - time.mktime(time.strptime(since, "%Y-%m-%dT%H:%M:%S")) >= SETTLE_S


def _free(node):
    """Online through its agent, free (no game), Ollama (not an OpenAI-compatible server)."""
    return node.tunnel is not None and node.state == "free" and not node.speaks_openai


def _usable(node):
    """The canary can take probes now: free and nothing running."""
    return node is not None and _free(node) and node.inflight == 0


async def run_pass(node, probes, deadline):
    """(PASS_DONE, {probe name: outcome}) for one run of the set; (PASS_BUDGET, None) when the deadline passed before the
    end; (PASS_INTERRUPTED, None) when the node stopped being free meanwhile, so its answers say nothing about the version.
    The pass counts as a running request (inflight), like a benchmark: no update or measurement starts on the node
    meanwhile; requests are still routed to it (the probes judge answers, not speed)."""
    out = {}
    node.inflight += 1
    try:
        for p in probes:
            if not _free(node):
                return PASS_INTERRUPTED, None
            left = deadline - time.time()
            if left <= 0:
                return PASS_BUDGET, None
            if p["model"] not in node.models:
                out[p["name"]] = qp.MISSING
                continue
            body = qp.request_body(p)
            body["keep_alive"] = state.CFG.keep_alive.get("free", -1)   # loaded as a request on the free node would be
            answer = await perf._ollama(node, "post", "/api/chat", body, timeout=min(PROBE_TIMEOUT_S, left))
            out[p["name"]] = qp.ERROR if failed(answer) else qp.judge(p, answer)
        if not _free(node):
            return PASS_INTERRUPTED, None   # it went busy or offline during the last answer
        if time.time() > deadline:
            return PASS_BUDGET, None        # the last answer ended at its timeout = the budget's end
        return PASS_DONE, out
    finally:
        node.inflight -= 1


def holds(m, min_lost):
    """A model's counts hold the rollout (the sign test with the threshold as it is set now)."""
    return m["lost"] >= min_lost and m["lost"] - m["gained"] >= min_lost


def compare(probes, runs_before, after, min_lost):
    """Paired comparison per model: {model: {compared, lost, gained, invalid, noisy, kinds, lost_probes, hold}}.
    A probe invalid in a baseline run, or missing after, is not judged. One that was ok in both baseline runs and comes
    back invalid after (cut prompt, empty at the token limit) is lost: on the same node with the same probe only the
    version changed. Not ok before and invalid after says nothing and is not judged."""
    a, b = runs_before
    models = {}
    for p in probes:
        m = models.setdefault(p["model"], {"compared": 0, "lost": 0, "gained": 0, "invalid": 0, "noisy": 0, "kinds": {},
                                           "lost_probes": []})
        x, y, z = a.get(p["name"]), b.get(p["name"]), after.get(p["name"])
        if any(v is None or v in qp.INVALID for v in (x, y)) or z is None or z == qp.MISSING:
            m["invalid"] += 1
            continue
        if (x == qp.OK) != (y == qp.OK):
            m["noisy"] += 1
            continue
        if z in qp.INVALID and x != qp.OK:
            m["invalid"] += 1
            continue
        m["compared"] += 1
        if x == qp.OK and z != qp.OK:
            m["lost"] += 1
            m["kinds"][z] = m["kinds"].get(z, 0) + 1
            if len(m["lost_probes"]) < KEEP_LOST_NAMES:
                m["lost_probes"].append(p["name"])
        elif x != qp.OK and z == qp.OK:
            m["gained"] += 1
    for m in models.values():
        m["hold"] = holds(m, min_lost)
    return models


def canary_entry(cfg_canary):
    """(registry entry, node) of the canary, or (None, None)."""
    if not cfg_canary or state.REG is None:
        return None, None
    e = next((x for x in state.REG.nodes.values() if x.get("name") == cfg_canary), None)
    return e, state.NODES.get(cfg_canary)


def _times_ok(r):
    """The record's time and budget, where present, are numbers (the registry is a file the operator can edit: a text
    such as "yesterday" would raise in _retry_due every round; router 0.62.0)."""
    return all(r.get(k) is None or values.finite(r[k]) for k in ("t", "budget_s"))


def _baseline(e):
    """The canary's baseline record, or {} when there is none or it is not a record as the gate writes it (then the
    baseline runs again)."""
    b = e.get("ollama_quality_baseline")
    return b if isinstance(b, dict) and _times_ok(b) else {}


def _has_runs(b):
    return b.get("state") == DONE and isinstance(b.get("runs"), list) and len(b["runs"]) == 2 and all(
        isinstance(r, dict) for r in b["runs"])


def baseline_ready(e, cfg, version):
    """The canary may be updated from `version` (its running version): it has a baseline of the current probe set under
    that version or, when the gate did not let `version` go on, under the version before it (a held version is no
    reference, so a regression that stays in the next release is still seen)."""
    probes = settings(cfg)[0]
    if probes is None:
        return True
    b = _baseline(e)
    if b.get("digest") != probes["digest"] or not _has_runs(b):
        return False
    return b.get("version") == version or not passed(e, cfg, version)


def _retry_due(rec, now, budget):
    """An unclear record is tried again after RETRY_S, or at once when the operator changed the pass budget."""
    return now - (rec.get("t") or 0) >= RETRY_S or rec.get("budget_s") != budget


def _count(v):
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def _record_ok(r):
    """A result record as the gate writes it (the registry is a file the operator can edit): anything else counts as no
    result, so the pass runs again and writes a valid one."""
    if (not isinstance(r, dict) or r.get("state") not in (DONE, UNCLEAR, NO_BASELINE) or not isinstance(r.get("models"), dict)
            or not _times_ok(r)):
        return False
    return all(isinstance(m, dict) and all(_count(m.get(k)) for k in ("lost", "gained", "compared"))
               and isinstance(m.get("kinds"), dict) and all(isinstance(k, str) and _count(n) for k, n in m["kinds"].items())
               for m in r["models"].values())


def result_for(e, version):
    r = e.get("ollama_quality")
    return r if _record_ok(r) and r.get("version") == version else None


def overridden(e, version):
    o = e.get("ollama_quality_override")
    return isinstance(o, dict) and o.get("version") == version


def _held(r, cfg):
    """Models of a done result whose counts hold under the current threshold."""
    min_lost = settings(cfg)[1]
    return sorted(name for name, m in r["models"].items() if holds(m, min_lost)) if r["state"] == DONE else []


def _verdict(r, cfg):
    """(state, reason) of a result under the current threshold. A done result whose holds all fall away under a raised
    quality_min_lost is unclear when a model could not be compared (none of its probes on both sides): _run_after writes
    that case as unclear, and a raised threshold must not make it clean afterwards (router 0.62.0)."""
    if r["state"] == DONE and not _held(r, cfg) and any(m["compared"] == 0 for m in r["models"].values()):
        return UNCLEAR, "nothing_compared"
    return r["state"], r.get("reason")


def clean(e, cfg, version):
    """The gate lets `version` on the canary count as clean: off, overridden, or a result that is done without a hold, or
    has no baseline to compare with."""
    if not enabled(cfg) or overridden(e, version):
        return True
    r = result_for(e, version)
    return r is not None and _verdict(r, cfg)[0] in (NO_BASELINE, DONE) and not _held(r, cfg)


def _earlier_baseline(e, cfg, version):
    """The canary has a done baseline of the current probe set under a version other than `version` (the one before it)."""
    probes = settings(cfg)[0]
    b = _baseline(e)
    return probes is not None and b.get("digest") == probes["digest"] and _has_runs(b) and b.get("version") != version


def passed(e, cfg, version):
    """`version` may be the reference for the next one: the gate let it go on, or never judged it and has no earlier
    baseline it could have judged it against (switched on after the update, or a new probe set). A version that was not
    judged while such a baseline is at hand (the next release came before its pass) is no reference: the next one is
    compared with that baseline, so a regression the unjudged version carries is still seen (router 0.62.0)."""
    if result_for(e, version) is not None:
        return clean(e, cfg, version)
    return not enabled(cfg) or overridden(e, version) or not _earlier_baseline(e, cfg, version)


def hold(e, cfg, version):
    """Models whose lost probes hold the rollout of `version` (empty when clean or overridden)."""
    if not enabled(cfg) or overridden(e, version):
        return []
    r = result_for(e, version)
    return [] if r is None else _held(r, cfg)


def _save(e, key, value, event):
    e[key] = value
    state.REG.save()
    state.MQTT_DIRTY.append(True)
    state.remember(event)


async def _run_baseline(e, node, probes, budget, cur, now):
    """Two passes under the running version `cur` (one round of the rollout loop)."""
    log.info("ollama-update quality: baseline of %d probes on %s under Ollama %s", len(probes["probes"]), e["name"], cur)
    runs = []
    for _ in range(2):
        status, r = await run_pass(node, probes["probes"], now + 2 * budget)
        if status == PASS_INTERRUPTED:
            log.info("ollama-update quality: baseline on %s interrupted (no longer free); again in a later round", e["name"])
            return
        if status == PASS_BUDGET:
            end = time.time()
            log.warning("ollama-update quality: baseline on %s ran past its budget of %.0f min", e["name"], budget / 60)
            _save(e, "ollama_quality_baseline", {"version": cur, "digest": probes["digest"], "state": UNCLEAR,
                                                 "reason": "budget", "budget_s": budget, "at": _ts(end), "t": end},
                  {"event": "ollama_quality", "node": e["name"], "version": cur, "phase": "baseline", "state": UNCLEAR,
                   "reason": "budget"})
            return
        runs.append(r)
    noisy = sum(1 for p in probes["probes"] if (runs[0].get(p["name"]) == qp.OK) != (runs[1].get(p["name"]) == qp.OK))
    _save(e, "ollama_quality_baseline", {"version": cur, "digest": probes["digest"], "state": DONE, "at": _ts(time.time()),
                                         "runs": runs},
          {"event": "ollama_quality", "node": e["name"], "version": cur, "phase": "baseline", "state": DONE, "noisy": noisy})


async def _run_after(e, node, probes, budget, min_lost, base, cur, now):
    """One pass under the new version `cur`, compared with the baseline (one round of the rollout loop)."""
    log.info("ollama-update quality: %d probes on %s under Ollama %s", len(probes["probes"]), e["name"], cur)
    status, after = await run_pass(node, probes["probes"], now + budget)
    end = time.time()
    if status == PASS_INTERRUPTED:
        log.info("ollama-update quality: pass on %s interrupted (no longer free); again in a later round", e["name"])
        return
    rec = {"version": cur, "baseline_version": base["version"], "state": DONE, "budget_s": budget, "at": _ts(end), "t": end,
           "models": {}}
    if status == PASS_BUDGET:
        rec.update(state=UNCLEAR, reason="budget")
    else:
        rec["models"] = compare(probes["probes"], base["runs"], after, min_lost)
        blind = sorted(m for m, s in rec["models"].items() if s["compared"] == 0)
        if blind and not any(s["hold"] for s in rec["models"].values()):   # a hold says more than what could not be seen
            rec.update(state=UNCLEAR, reason="nothing_compared", blind=blind)
    held = sorted(m for m, s in rec["models"].items() if s["hold"])
    _save(e, "ollama_quality", rec, {"event": "ollama_quality", "node": e["name"], "version": cur, "phase": "after",
                                     "state": rec["state"], "reason": rec.get("reason"), "hold": held,
                                     "lost": sum(s["lost"] for s in rec["models"].values()),
                                     "gained": sum(s["gained"] for s in rec["models"].values())})
    if held:
        log.warning("ollama-update quality: Ollama %s on %s answers worse than %s for %s", cur, e["name"], base["version"],
                    ", ".join(held))


def _restore(node, why):
    """After the passes: probes may have evicted the node's rank-1 models; prewarm them again, as after a benchmark."""
    if state.CFG.prewarm_on_free:
        state.spawn(poll.prewarm(node, 0, f"quality {why}"))


async def step(cfg, canary, version, current, local, now=None, updating=None):
    """One round of the gate for the canary (ollamaupdate.rollout_once): run the baseline before the canary is updated,
    the comparison after. True when a pass ran (the round ends there). `current(e)` is the entry's running version;
    `updating(node)` says whether an Ollama update runs on the node (no pass then: it would hold up the swap)."""
    probes, min_lost, budget = settings(cfg)
    e, node = canary_entry(canary)
    if probes is None or e is None or e.get("state") != "approved" or not _usable(node):
        return False
    if updating is not None and updating(node):
        return False
    now = now or time.time()
    cur = current(e)
    left = window_left_s(cfg, now, local)
    auto = bool((e.get("policy") or {}).get("ollama_auto_update"))
    if auto and cur and version and cur != version and not baseline_ready(e, cfg, cur):
        if not passed(e, cfg, cur):
            return False   # a held or unclear version is no reference: the canary stays until an override (problem)
        b = _baseline(e)
        if (b.get("version") == cur and b.get("digest") == probes["digest"] and b.get("state") == UNCLEAR
                and not _retry_due(b, now, budget)):
            return False   # the last baseline ran past its budget: again after RETRY_S or with another budget
        if left is not None and left < 2 * budget:
            return False   # the A/A baseline would not fit into the rest of the window: next night
        await _run_baseline(e, node, probes, budget, cur, now)
        _restore(node, "baseline")
        return True
    if not cur or cur != version:
        return False
    r = result_for(e, cur)
    if r is not None and (_verdict(r, cfg)[0] != UNCLEAR or not _retry_due(r, now, budget)):
        return False
    base = _baseline(e)
    if base.get("version") in (None, cur) or not _has_runs(base):
        if r is None:   # the gate was switched on after the update, or the baseline never finished: no evidence
            _save(e, "ollama_quality", {"version": cur, "state": NO_BASELINE, "at": _ts(now), "t": now, "models": {}},
                  {"event": "ollama_quality", "node": e["name"], "version": cur, "phase": "after", "state": NO_BASELINE})
        return False
    if base.get("digest") != probes["digest"]:
        _save(e, "ollama_quality", {"version": cur, "baseline_version": base["version"], "state": UNCLEAR,
                                    "reason": "probes_changed", "budget_s": budget, "at": _ts(now), "t": now, "models": {}},
              {"event": "ollama_quality", "node": e["name"], "version": cur, "phase": "after", "state": UNCLEAR,
               "reason": "probes_changed"})
        return False
    if not settled(e, now) or (left is not None and left < budget):
        return False
    await _run_after(e, node, probes, budget, min_lost, base, cur, now)
    _restore(node, "after")
    return True


def view(e):
    """The node's quality facts for /admin/state (no prompts or answers)."""
    base = _baseline(e)
    out = {"baseline_version": base.get("version"), "baseline_state": base.get("state"), "baseline_at": base.get("at"),
           "result": e.get("ollama_quality"), "override": e.get("ollama_quality_override")}
    if _has_runs(base):
        a, b = base["runs"]
        out["baseline_noise"] = sum(1 for k in set(a) | set(b) if (a.get(k) == qp.OK) != (b.get(k) == qp.OK))
    return out


def problems(cfg, canary, version, current):
    """ollama_update_quality per held model and ollama_update_quality_unclear on the canary, for `version` (the release
    being rolled out). A baseline past its budget is unclear too while the canary still runs the version it was made
    under."""
    probes = settings(cfg)[0]
    e, _node = canary_entry(canary)
    if probes is None or e is None or not version or overridden(e, version):
        return []
    r = result_for(e, version)
    if r is None:
        b, cur = _baseline(e), current(e)
        if (b.get("state") == UNCLEAR and b.get("digest") == probes["digest"] and b.get("version") == cur
                and b.get("version") != version):
            return [problems_mod.make("ollama_update_quality_unclear", node=e["name"], subject=version, version=version,
                                      reason="baseline_" + str(b.get("reason", "?")))]
        if cur and cur != version and not passed(e, cfg, cur) and not baseline_ready(e, cfg, cur):
            return [problems_mod.make("ollama_update_quality_unclear", node=e["name"], subject=version, version=version,
                                      reason="no_reference")]
        return []
    st, why = _verdict(r, cfg)
    if st == UNCLEAR:
        return [problems_mod.make("ollama_update_quality_unclear", node=e["name"], subject=version, version=version,
                                  reason=why or "?")]
    out = []
    held = _held(r, cfg)
    for model, m in sorted(r["models"].items()):
        if model in held:
            kinds = ", ".join(f"{k} {n}" for k, n in sorted(m["kinds"].items()))
            out.append(problems_mod.make("ollama_update_quality", node=e["name"], subject=model, model=model, version=version,
                                         baseline_version=r.get("baseline_version"), lost=m["lost"], gained=m["gained"],
                                         compared=m["compared"], kinds=kinds))
    return out


def parse_override(body, version_known):
    """(version, reason) of an override request, or a Problem."""
    if not isinstance(body, dict):
        return invalid("invalid json")
    version, reason = body.get("version"), body.get("reason")
    if not isinstance(version, str) or not version_known(version):
        return invalid("version: the version the canary runs or is held on expected")
    if (not isinstance(reason, str) or not reason.strip() or len(reason) > REASON_MAX
            or not all(ch.isprintable() for ch in reason)):
        return invalid(f"reason: a printable text of 1 to {REASON_MAX} characters expected")
    return version, reason.strip()


async def handle_override(request, cfg, canary, current):
    """POST /admin/ollama-update/quality/override {version, reason}: let a held or unclear version go on (ADR-0176)."""
    e, _node = canary_entry(canary)
    if not enabled(cfg) or e is None:
        return web.json_response({"error": "the quality gate is off or there is no canary"}, status=409)
    parsed = parse_override(await read_json(request), lambda v: v == current(e))
    if failed(parsed):
        return web.json_response({"error": parsed.message}, status=parsed.status)
    version, reason = parsed
    r = result_for(e, version)
    if r is None or not (r["state"] == UNCLEAR or hold(e, cfg, version)):
        p = conflict(f"Ollama {version} on {e['name']} is not held or unclear; nothing to override")
        return web.json_response({"error": p.message}, status=p.status)
    now = time.time()
    _save(e, "ollama_quality_override", {"version": version, "reason": reason, "at": _ts(now)},
          {"event": "ollama_quality_override", "node": e["name"], "version": version, "reason": reason})
    log.warning("ollama-update quality: override for Ollama %s on %s: %s", version, e["name"], reason)
    return web.json_response({"ok": True, "node": e["name"], "version": version})
