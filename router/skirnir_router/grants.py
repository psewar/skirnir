"""Temporary client grants with an expiry, approved together with the measuring quiet (router 0.58.0, ADR-0173).

A test bench measures candidate models through the router by their concrete names, for one night. Instead of a grant set
by hand in the client's settings and taken back the next morning, the operator approves one admin call:

    POST /admin/clients/{name}/temporary-grant {"models": [...], "until": <epoch s>, "reason": "...", "quiet": [<fp>, ...]}

Everything is checked before anything changes. Then the named concrete models are added to the client's permanent
`models` until `until` (at most MAX_GRANT_S ahead), and the named nodes are quiet (ADR-0061) with the same until and
reason. The grant holds concrete local models only: a concrete name is always served by a local node, so it never
reaches a cloud tier, and the client's cloud permission, budget, data class and limits stay as configured.

The grant lives in memory. It ends at `until` (every check compares the time; the tick writes the end), on DELETE, when
the client is removed, and with the process. `temporary_grants.json` in the state folder lists the active grants only so
that the next start can write the end of each one into the audit log, also after a crash; it is never read back as a
right.
"""
import os
import time

from aiohttp import web

from . import auth, quiet, state, values
from .common import basic_credentials, load_json_file, log, read_json, save_json_file, state_dir
from .outcome import conflict, failed, invalid, not_found, unavailable

MAX_GRANT_S = quiet.MAX_QUIET_S   # one window: grant and quiet are bounded alike (12 h)
MAX_QUIET_NODES = 16
FIELDS = ("models", "until", "reason", "quiet")
FILE = "temporary_grants.json"
ACTIVE = {}   # client name -> {"models", "until", "since", "reason", "quiet": [node names]}


def path():
    return os.path.join(state_dir(state.CFG), FILE)


def active(name, now):
    """The client's grant while it runs, else None. Compares the time itself, so it does not wait for the tick."""
    g = ACTIVE.get(name)
    return g if g is not None and now < g["until"] else None


def covers(name, model, now):
    """Whether a running temporary grant of this client names this concrete model (pure: listings use it too)."""
    g = active(name, now)
    return g is not None and values.model_granted(model, g["models"])


def view(name, now):
    """The running grant as a fact for /admin/state and the UI; None while the client has none."""
    g = active(name, now)
    if g is None:
        return None
    return {"models": list(g["models"]), "until": g["until"], "since": g["since"], "reason": g["reason"],
            "remaining_s": round(g["until"] - now, 1), "quiet": list(g["quiet"])}


# ---------------------------------------------------------------------------------------------- checks before acting

def client_spec(name):
    """The configured client a grant may be given to, or a Problem."""
    spec = (auth.client_auth_cfg().get("clients") or {}).get(name)
    if spec is None:
        return not_found(f"unknown client {name}")
    if spec.get("inference", True) is False:
        return conflict(f"client {name} has inference: false, so a grant of models would not reach it")
    if not state.CFG.expose_concrete:
        return conflict("router.expose_concrete_models is off: concrete model names are not served, so a grant of them "
                        "would have no effect")
    return spec


def parse_models(value):
    """The concrete local model names of a grant, or a Problem 400: a non-empty list, not true, no role, no cloud model."""
    if value is True:
        return invalid("models: true is not allowed in a temporary grant, name the concrete models")
    if not isinstance(value, list):
        return invalid("models: a list of concrete model names expected")
    names = values.model_grant(value, "models")
    if failed(names):
        return names
    if not names:
        return invalid("models: name at least one concrete model")
    roles = [m for m in names if values.model_granted(m, list(state.CFG.roles))]
    if roles:
        return invalid(f"models: {roles} name roles; a temporary grant names concrete models only")
    cloud = [m for m in names if values.model_granted(m, [k for k, e in state.CFG.models.items() if e.get("cloud")])]
    if cloud:
        return invalid(f"models: {cloud} are cloud models; a temporary grant names local models only")
    return names


def parse_quiet(value):
    """The nodes to quiet with the grant (approved and active), or a Problem; none when the field is missing."""
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_QUIET_NODES or not all(isinstance(fp, str) for fp in value):
        return invalid(f"quiet: a list of at most {MAX_QUIET_NODES} node fingerprints expected")
    nodes = []
    for fp in dict.fromkeys(value):
        node = quiet.target(fp)
        if failed(node):
            return node
        nodes.append(node)
    return nodes


def parse(body, now):
    """{"models", "until", "reason", "nodes"} from the request body, or a Problem."""
    if not isinstance(body, dict):
        return invalid("object expected")
    extra = sorted(set(body) - set(FIELDS))
    if extra:
        return invalid(f"field(s) {extra} cannot be granted temporarily (allowed: {', '.join(FIELDS)})")
    window = quiet.parse_start(body, now)   # until and reason exactly as for the quiet (ADR-0061)
    if failed(window):
        return window
    models = parse_models(body.get("models"))
    if failed(models):
        return models
    nodes = parse_quiet(body.get("quiet"))
    if failed(nodes):
        return nodes
    return {"until": window[0], "reason": window[1], "models": models, "nodes": nodes}


# ---------------------------------------------------------------------------------------------- start and end

def _facts(name, g):
    """What the audit log and the journal record of a grant: no token, prompt or secret."""
    return {"client": name, "models": list(g["models"]), "until": round(g["until"]),
            "until_local": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(g["until"])), "reason": g["reason"],
            "quiet": list(g["quiet"])}


def _record(grants):
    """Write the active grants to the state folder; False if that failed (logged by save_json_file)."""
    return save_json_file(path(), {"version": 1, "grants": grants}, FILE, ensure_ascii=False)


def start(name, parsed, now, by="admin-api"):
    """Set (or replace) the client's grant and quiet its nodes. The record is written first, so every grant that starts
    can be ended in the audit log after a crash; if it cannot be written, nothing changes (Problem 503). A quiet is never
    shortened: a node already quiet for longer (another grant, a measurement) keeps its end and reason. A replaced
    grant's nodes that are still quiet stay in its list, so its end and DELETE still name them. `by` is who approved
    it (approver), for the audit entry."""
    if name in ACTIVE and active(name, now) is None:
        end(name, now, "expired")   # passed, the tick has not seen it yet: its end comes before the new start
    old = active(name, now)
    names = [n.name for n in parsed["nodes"]]
    kept = [q for q in (old["quiet"] if old else []) if q not in names
            and state.NODES.get(q) is not None and state.NODES[q].quiet(now)]
    grant = {"models": parsed["models"], "until": parsed["until"], "since": old["since"] if old else now,
             "reason": parsed["reason"], "quiet": names + kept}
    if not _record({**ACTIVE, name: grant}):
        return unavailable(f"the state folder is not writable ({FILE}); without the record a crash would leave the "
                           "grant's end out of the audit log, so nothing was granted")
    ACTIVE[name] = grant
    facts = _facts(name, grant)
    auth.audit("temporary_grant", **facts, extended=old is not None, by=by)
    state.remember({"event": "temporary_grant", **facts, "extended": old is not None})
    log.info("client %s: temporary grant %s until %s (%s)%s", name, ", ".join(grant["models"]), facts["until_local"],
             grant["reason"], f", quiet: {', '.join(grant['quiet'])}" if grant["quiet"] else "")
    for node in parsed["nodes"]:
        if node.quiet(now) and node.quiet_until > grant["until"]:
            log.info("node %s: quiet until %s kept (longer than the grant of %s)", node.name,
                     time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(node.quiet_until)), name)
            continue
        quiet.start(node, grant["until"], grant["reason"], now)
    return grant


def end(name, now, why):
    """End the client's grant: audit log, journal, record. Returns the ended grant, or None if there was none."""
    grant = ACTIVE.pop(name, None)
    if grant is None:
        return None
    facts = _facts(name, grant)
    auth.audit("temporary_grant_end", **facts, why=why)   # first: a crash before the record leaves an end, not a gap
    state.remember({"event": "temporary_grant_end", **facts, "why": why})
    _record(dict(ACTIVE))   # if this fails, the next start writes one more end for it (router_restart), never a right
    log.info("client %s: temporary grant ends (%s): %s", name, why, ", ".join(grant["models"]))
    return grant


def expire(now):
    """Every tick: a grant whose until passed, or whose client was removed, ends."""
    clients = auth.client_auth_cfg().get("clients") or {}
    for name, grant in list(ACTIVE.items()):
        if name not in clients:
            end(name, now, "client_removed")
        elif now >= grant["until"]:
            end(name, now, "expired")


def _text_list(value):
    return [str(v)[:200] for v in value[:values.MAX_MODEL_GRANT]] if isinstance(value, list) else []


def end_after_restart():
    """At start: every grant the last process left in its record ends now, in the audit log and the journal (why:
    router_restart). Nothing is restored. Returns how many ended."""
    data = load_json_file(path(), FILE)
    if data is None:
        return 0
    grants = data.get("grants") if isinstance(data, dict) else None
    now, ended = time.time(), 0
    for name, g in (grants.items() if isinstance(grants, dict) else ()):
        if not isinstance(g, dict):
            continue
        until = g.get("until")
        known = values.finite(until)   # the record is a file: an integer beyond the float range is unknown, no OverflowError
        facts = {"client": str(name)[:64], "models": _text_list(g.get("models")), "until": round(until) if known else None,
                 "reason": str(g.get("reason") or "")[:quiet.REASON_MAX], "quiet": _text_list(g.get("quiet"))}
        auth.audit("temporary_grant_end", **facts, why="router_restart", until_passed=known and until <= now)
        state.remember({"event": "temporary_grant_end", **facts, "why": "router_restart", "until_passed": known and until <= now})
        ended += 1
    _record({})
    if ended:
        log.info("temporary grants: %d ended by the restart (not restored, ADR-0173)", ended)
    return ended


# ---------------------------------------------------------------------------------------------- HTTP

def approver(request):
    """Who approved the grant, for its audit entry (ADR-0173: start and end "with who"): the control user whose Basic
    Auth the middleware checked for this request; `admin-api` without one (unauthenticated loopback in development)
    or for a name that is no configured control user. Router 0.62.0; before, always `admin-api`."""
    header = request.headers.get("Authorization", "")
    user, _ = (basic_credentials(header[6:]) if header.startswith("Basic ") else None) or (None, None)
    return user if user is not None and user in (getattr(state.CFG, "control_users", None) or {}) else "admin-api"


async def handle_start(request):
    """POST /admin/clients/{name}/temporary-grant: the grant and the quiet of the named nodes, all or nothing."""
    name = request.match_info["name"]
    body = await read_json(request) if request.can_read_body else None
    # the body first: no await between the client's check and the grant, so a configuration change cannot slip between
    spec = client_spec(name)
    if failed(spec):
        return quiet.problem_response(spec)
    now = time.time()
    parsed = parse(body, now)
    if failed(parsed):
        return quiet.problem_response(parsed)
    grant = start(name, parsed, now, approver(request))
    if failed(grant):
        return quiet.problem_response(grant)
    return web.json_response({
        "ok": True, "client": name, "temporary_grant": view(name, now),
        "already_permanent": [m for m in grant["models"] if values.model_granted(m, spec.get("models", False))],
        "quiet": {n.name: n.quiet_view(now) for n in parsed["nodes"]}})


async def handle_end(request):
    """DELETE /admin/clients/{name}/temporary-grant: end the grant now. Never refused for a configured client; the quiet
    of its nodes keeps its own end (until, or DELETE /admin/nodes/{fp}/quiet) and is reported as facts."""
    name = request.match_info["name"]
    if name not in ACTIVE and name not in (auth.client_auth_cfg().get("clients") or {}):
        return quiet.problem_response(not_found(f"unknown client {name}"))
    now = time.time()
    was_active = active(name, now) is not None
    grant = end(name, now, "revoked" if was_active else "expired")
    still = {}
    for node_name in (grant or {}).get("quiet", []):
        node = state.NODES.get(node_name)
        if node is not None and node.quiet(now):
            still[node_name] = {"fp": node.fp, **node.quiet_view(now)}
    out = {"ok": True, "client": name, "was_active": was_active, "quiet_still": still}
    if still:
        out["next"] = "the quiet ends at its until; to end it now: DELETE /admin/nodes/{fp}/quiet"
    return web.json_response(out)
