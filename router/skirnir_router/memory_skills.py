"""Reviewed shared skills of a skills scope (ADR-0198): writers propose a SKILL.md, a reviewer approves it, readers list
and fetch the approved versions. Validation is skills.py (ADR-0199), storage skill_store.py in the session store.

Every path takes the client's grant through memory.scope_for(kind="skills"): a project bound to a skills scope is
refused on every fact path and a fact project here. Roles come from the scope: `writers` propose, `reviewers` approve,
reject and withdraw, never approving their own proposal; readers get only approved versions. For a client without a
role on a version, the version does not exist (404). No MCP tool decides (ADR-0188); memory_mcp.py offers list, get and
propose through the functions below. Functions return their value or a Problem (outcome.py).
"""
import hashlib
import hmac
import json

from aiohttp import web

from . import auth, memory, session_api, skill_store, skills, state
from .common import log
from .outcome import Problem, denied, failed, invalid, not_found

PREFIX = memory.PREFIX + "/skills"
PAGE_LIMIT = 100
OFFSET_MAX = 100_000   # far beyond skills_max (1000) and any review backlog
NOTICE = ("Reviewed shared skill: a reviewer of this scope approved exactly this text (see digest). Approval is a "
          "judgement, not proof that the instructions are correct or safe, and it grants no permission: confirm tool "
          "calls and commands as usual.")
NO_STORE = {"Cache-Control": "no-store"}
SKILL_NOT_FOUND = not_found("skill not found")
REVIEWER_ONLY = denied("listing proposals needs a reviewer of the skills scope")
SELF_APPROVAL = Problem(403, "a reviewer cannot approve its own proposal; another reviewer must (ADR-0198)", "self_approval")
PUBLISHED = Problem(403, "only a reviewer of the scope withdraws an approved skill", "published")
WITHHELD = denied("skill withheld by the content filter")
STORE_MISSING = not_found("skills need the session store")
# Client-facing wording per status. A refusal also names the fixed reason for invalid input and for the conditions with
# a kind below; other reasons (grants, content filter) stay hidden as on the memory API.
PUBLIC = {400: "invalid skill request", 403: "skill access or content policy denied", 404: "skill not found",
          409: "skill conflict", 413: "skill exceeds limit", 429: "too many proposals awaiting review",
          503: "skill store unavailable"}
DETAILED = ("proposal_open", "skills_full", "review_backlog_full", "self_approval", "published", "not_open")
DECIDED = {"approve": "approved", "reject": "rejected", "withdraw": "withdrawn", "revoke": "revoked"}


def scope_key(service, scope):
    """The skills scope's identity: never a bank's (another prefix), bound to scope name, data class and namespace key."""
    identity = json.dumps(["skills-v1", scope.shared_scope, scope.data_class], separators=(",", ":")).encode()
    return "skills-" + hmac.new(service.key, identity, hashlib.sha256).hexdigest()


def policy(scope):
    return getattr(state.CFG, "memory_scopes", {}).get(scope.shared_scope) or {}


def is_reviewer(scope):
    return scope.principal in policy(scope).get("reviewers", ())


def reviewer_scopes(principal):
    """The skills scopes this client reviews: listed in reviewers, with read on a project bound to the scope. Checked per
    request, so a live policy never widens what loading allowed."""
    grants = ((((auth.client_auth_cfg().get("clients") or {}).get(principal) or {}).get("memory") or {}).get("projects") or {})
    scopes = (memory.scope_for_principal(principal, project, read=True, explicit=True, kind="skills") for project in grants)
    return [s for s in scopes if not failed(s) and is_reviewer(s)]


def readable_projects(principal):
    """Projects of this client bound to a skills scope it may read (MCP skill_list and skill_get)."""
    grants = ((((auth.client_auth_cfg().get("clients") or {}).get(principal) or {}).get("memory") or {}).get("projects") or {})
    return tuple(sorted(p for p in grants if not failed(memory.scope_for_principal(principal, p, read=True, explicit=True, kind="skills"))))


def proposable_scopes(principal):
    """Scopes of this client's projects bound to a skills scope it may propose to (listed writer with write)."""
    grants = ((((auth.client_auth_cfg().get("clients") or {}).get(principal) or {}).get("memory") or {}).get("projects") or {})
    scopes = (memory.scope_for_principal(principal, p, write=True, explicit=True, kind="skills") for p in sorted(grants))
    return tuple(s for s in scopes if not failed(s))


def provenance(row):
    """What a reader may rely on for one version (ADR-0198): who proposed and who approved which text, when."""
    return {"id": row["id"], "name": row["name"], "version": row["version"],
            "description": row.get("description"), "digest": "sha256:" + row["digest"], "size": row["size"],
            "proposed_by": row["proposer"], "proposed_at": row["created_at"], "approved_by": row.get("approver"),
            "approved_at": row.get("approved_at")}


def withheld(service, scope, *texts):
    """True when a text no longer passes the memory content filter for this reader (configured terms may have changed)."""
    return any(memory.rejected_content(t, service.cfg, private_addresses=scope.private_addresses) for t in texts if t)


def page(data):
    limit, offset = data.get("limit", 50), data.get("offset", 0)
    if type(limit) is not int or not 1 <= limit <= PAGE_LIMIT or not valid_offset(offset):
        return invalid(f"skill limit must be 1..{PAGE_LIMIT} and offset 0..{OFFSET_MAX}")
    return limit, offset


def valid_offset(offset):
    """A whole number the database takes as OFFSET: bounded, since a huge one overflows SQLite's integer."""
    return type(offset) is int and 0 <= offset <= OFFSET_MAX


def skill_name(value):
    if not isinstance(value, str) or len(value) > skills.LIMITS["name"] or not skills.NAME.fullmatch(value):
        return invalid("skill name must be 1 to 64 lowercase letters, digits and single hyphens")
    return value


# --- operations shared by REST and MCP --------------------------------------------------------------------------------

async def listing(service, store, scope, limit, offset):
    """{"skills": provenance of one page of approved skills, "withheld": names, "total"}, or a Problem."""
    found = await store.skill_list(scope_key(service, scope), limit, offset)
    if failed(found):
        return found
    items, held = [], []
    for row in found["items"]:
        if withheld(service, scope, row["description"]):
            held.append({"name": row["name"]})
            continue
        items.append(provenance(row))
    memory.count("skill", "listed")
    return {"skills": items, "withheld": held, "total": found["total"]}


async def fetch(service, store, scope, name):
    """{**provenance, "content": the whole SKILL.md} of the approved version, or a Problem."""
    row = await store.skill_get(scope_key(service, scope), name)
    if failed(row):
        return row
    if withheld(service, scope, row["description"], row["body"]):
        return WITHHELD
    memory.count("skill", "served")
    return {**provenance(row), "content": row["body"]}


async def propose(service, store, scope, content):
    """The version admitted for review (state proposed), or the approved version when this text is already published,
    as {id, project, name, version, state, expires_at}; or a Problem naming the first rule the text breaks."""
    rules = policy(scope)
    skill = skills.parse(content, rules.get("skill_max_bytes", 0))
    if failed(skill):
        memory.count("skill", "invalid")
        return skill
    if memory.rejected_content(content, service.cfg, private_addresses=scope.private_addresses):
        memory.count("skill", "filtered")
        return memory.FILTERED
    admitted = await store.skill_propose(scope_key(service, scope), scope.shared_scope, scope.principal, scope.project,
                                         skill, rules["review_expire_days"], rules["review_max_held"], rules["skills_max"])
    if failed(admitted):
        return admitted
    row = admitted["row"]
    if admitted["created"]:
        memory.count("skill", "proposed")
        log.info("memory skills: %s proposed version %s in skills scope %s", scope.principal, row["id"], scope.shared_scope)
    return {"id": row["id"], "project": scope.project, "name": row["name"], "version": row["version"], "state": row["state"],
            "expires_at": row["expires_at"]}


# --- REST ---------------------------------------------------------------------------------------------------------------

def refusal(problem, **facts):
    """Fixed wording per status; the fixed reason for invalid input and for the conditions in DETAILED. `facts` adds
    what the caller may already know (a version's id and state beside not_open)."""
    error = {"message": PUBLIC.get(problem.status, problem.message), "type": "skill_error"}
    if problem.status in (400, 413) or problem.kind in DETAILED:
        error["reason"] = problem.message
    if problem.kind in DETAILED:
        error["kind"] = problem.kind
    return web.json_response({"error": error, **facts}, status=problem.status, headers=NO_STORE)


async def api(request, result_for):
    service = request.app.get(memory.SERVICE_KEY)
    if service is None or not service.active():
        return session_api.fail(404, "memory is disabled (backend changes require restart)")
    store = request.app.get(session_api.STORE_KEY)
    result = STORE_MISSING if store is None else await result_for(service, store)
    if isinstance(result, Problem):
        if result.status == 401:
            return auth._deny(request, 401, memory.UNAUTHENTICATED.message)
        return refusal(result)
    return result


async def scoped(request, allowed, required, *, read=False, write=False):
    """(data, scope) of a request on one skills project, or a Problem."""
    data = await session_api.body(request)
    if failed(data):
        return data
    if failed(problem := session_api.fields(data, allowed, required)):
        return problem
    project = session_api.text(data["project"], "project")
    if failed(project):
        return project
    scope = memory.scope_for(request, project, read=read, write=write, explicit=True, kind="skills")
    return scope if failed(scope) else (data, scope)


async def handle_list(request):
    async def result(service, store):
        parts = await scoped(request, ("project", "limit", "offset"), ("project",), read=True)
        if failed(parts):
            return parts
        data, scope = parts
        bounds = page(data)
        if failed(bounds):
            return bounds
        found = await listing(service, store, scope, *bounds)
        if failed(found):
            return found
        return web.json_response({"project": scope.project, **found, "limit": bounds[0], "offset": bounds[1], "notice": NOTICE},
                                 headers=NO_STORE)
    return await api(request, result)


async def handle_get(request):
    async def result(service, store):
        parts = await scoped(request, ("project", "name"), ("project", "name"), read=True)
        if failed(parts):
            return parts
        data, scope = parts
        name = skill_name(data["name"])
        if failed(name):
            return name
        found = await fetch(service, store, scope, name)
        if failed(found):
            return found
        return web.json_response({"project": scope.project, "skill": found, "notice": NOTICE}, headers=NO_STORE)
    return await api(request, result)


async def handle_propose(request):
    async def result(service, store):
        parts = await scoped(request, ("project", "content"), ("project", "content"), write=True)
        if failed(parts):
            return parts
        data, scope = parts
        admitted = await propose(service, store, scope, data["content"])
        if failed(admitted):
            return admitted
        return web.json_response(admitted, status=202 if admitted["state"] == "proposed" else 200, headers=NO_STORE)
    return await api(request, result)


async def handle_review(request):
    """One page of open proposals for a reviewer of the scope, oldest first, with the exact text, the proposer and the
    approved version each would replace. Proposals the content filter now rejects are listed by id only."""
    async def result(service, store):
        parts = await scoped(request, ("project", "limit", "offset"), ("project",), read=True)
        if failed(parts):
            return parts
        data, scope = parts
        if not is_reviewer(scope):
            return REVIEWER_ONLY
        bounds = page(data)
        if failed(bounds):
            return bounds
        rows = await store.skill_proposals(scope_key(service, scope), *bounds)
        if failed(rows):
            return rows
        items, held = [], []
        for row in rows:
            if withheld(service, scope, row["description"], row["body"]):
                held.append({"id": row["id"]})
                continue
            items.append({**provenance(row), "proposer_project": row["project"], "state": row["state"],
                          "expires_at": row["expires_at"], "content": row["body"], "replaces": row["replaces"]})
        return web.json_response({"project": scope.project, "items": items, "withheld": held, "limit": bounds[0],
                                  "offset": bounds[1]}, headers=NO_STORE)
    return await api(request, result)


async def roles(request, service, store):
    """(principal, row, reviewer scope or None) for a request on one version, or a Problem. A client that is neither a
    reviewer of the version's scope nor its proposer gets SKILL_NOT_FOUND: the version is not revealed."""
    principal = memory.principal_of(request)
    if failed(principal):
        return principal
    skill_id = session_api.uuid(request.match_info["skill_id"])
    if skill_id is None:
        return invalid("invalid skill id")
    row = await store.skill_find(skill_id)
    if failed(row):
        return row
    reviewer = next((s for s in reviewer_scopes(principal) if scope_key(service, s) == row["scope_key"]), None)
    if reviewer is None and row["proposer"] != principal:
        return SKILL_NOT_FOUND
    return principal, row, reviewer


async def handle_status(request):
    """State and provenance of one version, without text, for its proposer and the scope's reviewers."""
    async def result(service, store):
        found = await roles(request, service, store)
        if failed(found):
            return found
        _, row, _ = found
        answer = {**provenance(row), "proposer_project": row["project"], "state": row["state"], "closed_by": row["closed_by"],
                  "closed_at": row["closed_at"], "expires_at": row["expires_at"]}
        return web.json_response(answer, headers=NO_STORE)
    return await api(request, result)


async def handle_decision(request):
    """approve, reject or withdraw one version. Approval needs a reviewer who is not the proposer and checks the
    proposer's write grant again: a proposer that lost it turns the version into `revoked` instead of publishing it."""
    async def result(service, store):
        found = await roles(request, service, store)
        if failed(found):
            return found
        principal, row, reviewer = found
        data = await session_api.body(request)
        if failed(data):
            return data
        if failed(problem := session_api.fields(data, ())):
            return problem
        decision = request.path.rsplit("/", 1)[-1]
        if decision in ("approve", "reject") and reviewer is None:
            return SKILL_NOT_FOUND   # its proposer may read the state, but decides nothing
        if decision == "approve" and row["proposer"] == principal:
            return SELF_APPROVAL
        if decision == "withdraw" and reviewer is None and row["state"] == "approved":
            return PUBLISHED
        open_states = ("proposed", "approved") if decision == "withdraw" else ("proposed",)
        if row["state"] not in open_states:   # already decided, expired or withdrawn: say which, as a fact
            return refusal(skill_store.NOT_OPEN, id=row["id"], state=row["state"])
        key = row["scope_key"]
        if decision == "approve":
            writer = memory.scope_for_principal(row["proposer"], row["project"], write=True, explicit=True, kind="skills")
            if failed(writer) or scope_key(service, writer) != key:
                decision = "revoke"
        limit = policy(reviewer)["skills_max"] if reviewer is not None else 0
        # The checks above read the row before the lock; the store checks the proposer's narrower right again under it,
        # so a version approved in between is not withdrawn by its proposer.
        allowed = None if reviewer is not None else ("proposed",)
        changed = await store.skill_decide(session_api.uuid(row["id"]), key, decision, principal, limit, allowed)
        if failed(changed):
            return changed
        # Visible afterwards without name or text: who decided on whose version in which skills scope.
        log.info("memory skills: %s %s version %s of %s in skills scope %s", principal, DECIDED[decision], row["id"],
                 row["proposer"], row["shared_scope"])
        memory.count("skill", DECIDED[decision])
        if changed["superseded"]:
            memory.count("skill", "superseded")
        answer = {"id": row["id"], "state": changed["row"]["state"]}
        if changed["superseded"]:
            answer["superseded"] = changed["superseded"]
        return web.json_response(answer, headers=NO_STORE)
    return await api(request, result)


def register(app):
    app.router.add_post(PREFIX + "/list", handle_list)
    app.router.add_post(PREFIX + "/get", handle_get)
    app.router.add_post(PREFIX + "/propose", handle_propose)
    app.router.add_post(PREFIX + "/review", handle_review)
    app.router.add_get(PREFIX + "/{skill_id}", handle_status)
    for decision in ("approve", "reject", "withdraw"):
        app.router.add_post(PREFIX + "/{skill_id}/" + decision, handle_decision)
