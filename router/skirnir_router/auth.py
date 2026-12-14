"""Password hashes and Basic Auth for the control plane; client authentication for the API port (stage 2)."""

import asyncio
import hashlib
import hmac
import json
import os
import re
import time
from collections import deque

from aiohttp import web

from . import hosting, problems, state, values
from .common import (AUDIT_LOG_KEEP_DEFAULT, BODY_PREREAD, BODY_READ, BODY_TOO_LARGE, anthropic_error, basic_credentials, log, ollama_error,
                     open_private, openai_error, read_body_bounded, with_body_limit)
from .outcome import Problem


# ----------------------------------------------------------------------------- Client-Authentifizierung (11434)
# Who may call the router is defined in config.yaml under router.client_auth. Three identification methods, in this
# Reihenfolge: "Authorization: Bearer <token>" (HA-Ollama-Integration, OpenAI-Clients), "Authorization: Basic
# <client>:<token>" (clients that only support Basic), source IP (clients that cannot send any header -
# node-red-contrib-ollama sends its API key only to ollama.com). Tokens are random and long, so
# sha256 instead of PBKDF2: the check runs on every request; a slow hash would be self-sabotage here.
# A wrong token does NOT fall back to IP - it is an error, not anonymity.
EXEMPT_PATHS = {"/", "/api/version"}   # Health checks remain accessible without identity (smoke test, monitoring)
_UNAUTH_AUDIT_EVERY_S = 300            # at most one audit line per source IP and event kind in this time (a poller floods the log)
# TM-08 / ADR-0057: refused unauthenticated requests must not grow memory or the audit log without bound.
MAX_UNAUTH_SOURCES = 1024              # tracked unauthenticated sources, least recently seen evicted first
UNAUTH_AUDIT_PER_MIN = 120             # audit lines for unauthenticated requests per minute, over all sources
CLIENT_AUDIT_EVERY_S = 60              # ADR-0134: at most one refusal line per identified client and event kind in this time
_UNAUTH_AUDIT_TIMES = deque()          # times of those lines in the last minute
_UNAUTH_SUPPRESSED = [0]               # lines withheld by the global budget since the last written one
# ADR-0200: {"path", "reason"} while the audit log cannot be written (the last attempt failed), None after a written line.
AUDIT_FAILURE = [None]


def client_auth_cfg():
    return getattr(state.CFG, "client_auth", None) or {"mode": "observe", "clients": {}, "audit_log": None}


def client_auth_mode():
    return state.CLIENT_AUTH_MODE or client_auth_cfg().get("mode", "observe")


def rotate_audit_log(path, max_bytes, keep):
    """Size rotation of the audit log (ADR-0132, TM-15): once the file reached max_bytes it becomes path.1, older
    generations move up to path.<keep>, and the oldest beyond that is removed. max_bytes 0 = no rotation (the default)."""
    if not max_bytes or not os.path.exists(path) or os.path.getsize(path) < max_bytes:
        return
    if os.path.exists(f"{path}.{keep}"):
        os.remove(f"{path}.{keep}")
    for generation in range(keep - 1, 0, -1):
        if os.path.exists(f"{path}.{generation}"):
            os.replace(f"{path}.{generation}", f"{path}.{generation + 1}")
    os.replace(path, f"{path}.1")


def audit(event, **fields):
    """Security-relevant event as a JSON line to the audit log (config: client_auth.audit_log) and the journal.
    No prompts, no tokens - only who, what, why. If writing fails, the router continues."""
    rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "event": event, **fields}
    line = json.dumps(rec, ensure_ascii=False)
    cfg = client_auth_cfg()
    path = cfg.get("audit_log")
    if path:
        try:
            d = os.path.dirname(path)
            if d:
                os.makedirs(d, exist_ok=True)
            rotate_audit_log(path, (cfg.get("audit_log_max_mib") or 0) * MIB,
                             cfg.get("audit_log_keep") or AUDIT_LOG_KEEP_DEFAULT)
            with open_private(path, "a") as f:
                f.write(line + "\n")
        except OSError as e:  # exception-ok: file system boundary; the event still goes to the journal below
            if AUDIT_FAILURE[0] is None:
                log.warning("audit log %s not writable (%s) - events only in the journal", path, e)
            AUDIT_FAILURE[0] = {"path": path, "reason": e.strerror or type(e).__name__}
        else:
            if AUDIT_FAILURE[0] is not None:
                log.warning("audit log %s writable again; the events in between are only in the journal", path)
            AUDIT_FAILURE[0] = None
    log.info("AUDIT %s", line)


def audit_problems():
    """Problem records (problems.py, ADR-0200): the configured audit log could not be written at the last attempt. Clears
    with the next line that is written, or when the configuration names another file or none (TM-15)."""
    f = AUDIT_FAILURE[0]
    if f is None or client_auth_cfg().get("audit_log") != f["path"]:
        return []
    return [problems.make("audit_log_not_writable", path=f["path"], reason=f["reason"])]


def _audit_client(name, event, **fields):
    """A refusal of an identified client to the audit log: at most one line per client and event kind per
    CLIENT_AUDIT_EVERY_S (ADR-0134, extends ADR-0057 to identified clients). Withheld lines are counted and reported with
    the next written one (suppressed); the client's counters and metrics still count every refusal."""
    st, now = _stats_for(name), time.time()
    last, withheld = st["last_audit"], st["audit_suppressed"]
    if now - last.get(event, 0.0) < CLIENT_AUDIT_EVERY_S:
        withheld[event] = withheld.get(event, 0) + 1
        return
    last[event] = now
    audit(event, client=name, **fields, suppressed=withheld.pop(event, 0))


def _unauth_source(ip):
    """Statistics entry of an unauthenticated source, kept most-recently-seen last; beyond MAX_UNAUTH_SOURCES the least
    recently seen source is dropped (an address spray cannot grow memory). Evictions are counted."""
    unauth = state.CLIENT_STATS["unauth"]
    u = unauth.pop(ip, None) or {"total": 0, "bad_token": 0, "last_seen": 0.0, "user_agent": "", "last_path": "",
                                 "last_audit": {}, "suppressed": 0}
    unauth[ip] = u
    while len(unauth) > MAX_UNAUTH_SOURCES:
        unauth.pop(next(iter(unauth)))
        state.CLIENT_STATS["unauth_evicted"] = state.CLIENT_STATS.get("unauth_evicted", 0) + 1
    return u


def _audit_unauth(u, event, ip, path, reason, now):
    """One audit line per source and event kind per _UNAUTH_AUDIT_EVERY_S, and at most UNAUTH_AUDIT_PER_MIN lines a
    minute over all sources. Withheld lines are counted and reported with the next written one (suppressed = this
    source since its last line, suppressed_all = global budget), so the log shows that more happened without growing."""
    last = u["last_audit"]
    if now - last.get(event, 0.0) < _UNAUTH_AUDIT_EVERY_S:
        u["suppressed"] += 1
        return
    while _UNAUTH_AUDIT_TIMES and _UNAUTH_AUDIT_TIMES[0] <= now - 60:
        _UNAUTH_AUDIT_TIMES.popleft()
    if len(_UNAUTH_AUDIT_TIMES) >= UNAUTH_AUDIT_PER_MIN:
        u["suppressed"] += 1
        _UNAUTH_SUPPRESSED[0] += 1
        return
    _UNAUTH_AUDIT_TIMES.append(now)
    last[event] = now
    audit(event, ip=ip, path=path, reason=reason, user_agent=u["user_agent"], suppressed=u["suppressed"],
          suppressed_all=_UNAUTH_SUPPRESSED[0])
    u["suppressed"], _UNAUTH_SUPPRESSED[0] = 0, 0


def resolve_client(request):
    """(client name, method) or (None, reason). Method: bearer | basic | ip; reason: bad_token | None (nothing sent)."""
    clients = client_auth_cfg().get("clients") or {}
    header = request.headers.get("Authorization", "")
    token, user, key_via = None, None, "bearer"
    if header.startswith("Bearer "):
        token = header[7:].strip()
    elif header.startswith("Basic "):
        user, token = basic_credentials(header[6:]) or (None, None)
    elif request.headers.get("x-api-key"):
        # Anthropic-Clients: Claude Code schickt ANTHROPIC_AUTH_TOKEN als Bearer, ANTHROPIC_API_KEY als x-api-key
        token, key_via = request.headers["x-api-key"].strip(), "x-api-key"
    if token:
        # Router-own identity for UI self-call: only with the startup random AND only from localhost; behind a proxy
        # the self-call goes to the listener directly, so a request the proxy forwarded never gets it (ADR-0153)
        if state.INTERNAL_TOKEN and not user and (request.remote or "") in ("127.0.0.1", "::1") \
                and not hosting.forwarded(request) and hmac.compare_digest(token, state.INTERNAL_TOKEN):
            return state.INTERNAL_CLIENT, "internal"
        h = hashlib.sha256(token.encode("utf-8")).hexdigest()
        for name, c in clients.items():
            if user and name != user:
                continue
            if c.get("token_sha256") and hmac.compare_digest(h, c["token_sha256"]):
                return name, ("basic" if user else key_via)
        return None, "bad_token"
    ip = hosting.client_address(request)   # behind a trusted proxy: the forwarded client address (ADR-0153)
    for name, c in clients.items():
        if ip and ip in c.get("ip", []):
            return name, "ip"
    return None, None


def error_format(path):
    """Error format by path: Anthropic (/v1/messages...), OpenAI (rest of /v1), else Ollama."""
    if path.startswith("/v1/messages"):
        return anthropic_error
    return openai_error if path.startswith("/v1/") else ollama_error


def _deny(request, status, msg, why=None):
    resp = error_format(hosting.app_path(request))(status, msg, why)
    if status == 401:
        resp.headers["WWW-Authenticate"] = 'Bearer realm="skirnir-router"'
    return resp


def _stats_for(name):
    return state.CLIENT_STATS["clients"].setdefault(name, {"total": 0, "last_seen": 0.0, "via": None, "recent": deque(),
                                                           "rate_limited": 0, "forbidden": 0, "last_audit": {},
                                                           "audit_suppressed": {},
                                                           "inflight": 0, "peak_inflight": 0, "concurrency_limited": 0,
                                                           "too_large": 0})


# ADR-0063 (TM-08): bounds for an authenticated client, each overridable per client in client_auth.clients.<name>.
DEFAULT_MAX_CONCURRENT = 4     # requests of one client in progress at the same time (all API routes)
DEFAULT_MAX_BODY_MIB = 16      # declared request body size; the app's client_max_size (64 MiB) stays the hard ceiling
MIB = 1024 * 1024


def client_limits(spec):
    """(max_concurrent, max_body_bytes) of a configured client."""
    return (spec.get("max_concurrent") or DEFAULT_MAX_CONCURRENT), (spec.get("max_body_mib") or DEFAULT_MAX_BODY_MIB) * MIB


@web.middleware
async def client_auth_middleware(request, handler):
    """API port: identify client, check rate limit, reject unknowns in enforce mode."""
    if hosting.app_path(request) in EXEMPT_PATHS or hosting.in_control(request):
        # behind a proxy the control app is mounted under the API app; it has its own login (basic_auth_middleware)
        return await handler(request)
    cfg = client_auth_cfg()
    if not cfg.get("clients") and client_auth_mode() != "enforce":
        # Only explicit observation mode remains permissive for migration/diagnostics.
        return await handler(request)
    now = time.time()
    name, via = resolve_client(request)
    if name is None:
        ip = hosting.client_address(request) or "?"
        u = _unauth_source(ip)
        u["total"] += 1
        u["last_seen"], u["last_path"], u["user_agent"] = now, request.path, request.headers.get("User-Agent", "")[:80]
        if via == "bad_token":
            u["bad_token"] += 1
        enforce = client_auth_mode() == "enforce"
        _audit_unauth(u, "auth_denied" if enforce else "auth_missing", ip, request.path, via or "no_credentials", now)
        if enforce:
            return _deny(request, 401, "authentication required")
        return await handler(request)
    st = _stats_for(name)
    st["total"] += 1
    st["last_seen"], st["via"] = now, via
    rpm = (cfg["clients"].get(name) or {}).get("requests_per_minute")   # skirnir-ui is not in the configuration
    if rpm:
        rec = st["recent"]
        rec.append(now)
        while rec and rec[0] < now - 60:
            rec.popleft()
        if len(rec) > rpm:
            st["rate_limited"] += 1
            _audit_client(name, "rate_limited", path=request.path, limit=rpm)
            return _deny(request, 429, f"rate limit: {rpm} requests per minute for client {name}")
    refused = inference_refusal(cfg["clients"].get(name) or {}, request)
    if refused is not None:
        st["forbidden"] += 1
        _audit_client(name, "forbidden", path=request.path, reason=refused.kind)
        return _deny(request, refused.status, refused.message, why={"code": refused.kind, "blockers": []})
    request["client"] = name
    spec = cfg["clients"].get(name)
    if spec is None:   # the router's own UI identity is not a configured client and has no client limits
        return await handler(request)
    limit, max_body = client_limits(spec)
    if request.content_length is not None and request.content_length > max_body:
        st["too_large"] += 1
        _audit_client(name, "body_too_large", path=request.path, limit_mib=max_body // MIB)
        return _deny(request, 413, f"request body above {max_body // MIB} MiB for client {name}")
    if st["inflight"] >= limit:
        st["concurrency_limited"] += 1
        _audit_client(name, "concurrency_limited", path=request.path, limit=limit)
        resp = _deny(request, 429, f"concurrency limit: {limit} requests at a time for client {name}")
        resp.headers["Retry-After"] = "1"
        return resp
    st["inflight"] += 1
    st["peak_inflight"] = max(st["peak_inflight"], st["inflight"])
    try:
        if request.content_length is None and request.body_exists:
            # ADR-0129: a chunked body declares no size, so read it here, within the client's limit and inside its
            # concurrency slot (a client cannot hold more than max_concurrent bodies in memory). The handler gets the
            # request with the body already read, and the fact that it was (BODY_PREREAD).
            request = with_body_limit(request, max_body)
            outcome = await read_body_bounded(request)
            if outcome == BODY_TOO_LARGE:
                st["too_large"] += 1
                _audit_client(name, "body_too_large", path=request.path, limit_mib=max_body // MIB, chunked=True)
                return _deny(request, 413, f"request body above {max_body // MIB} MiB for client {name}")
            request[BODY_PREREAD] = outcome == BODY_READ
        return await handler(request)
    finally:   # also when the client disconnects mid-stream (cancellation): the slot is always given back
        st["inflight"] -= 1


# A client with `inference: false` (e.g. a memory service that only reranks and is identified by its source IP) may access
# only these endpoints on the API port. Everything else is locked: inference, memory gateway, session API. Allowlist instead of
# blocklist, so a later added endpoint stays closed for it until listed here. `roles` keeps its meaning
# (empty or missing = all roles); without this field such a client would have every role.
NON_INFERENCE_ALLOWED = {("POST", "/rerank"), ("GET", "/info")}


def inference_refusal(spec, request):
    """None = allowed, else the problem (403, kind inference_disabled)."""
    if spec.get("inference", True) or (request.method, hosting.app_path(request)) in NON_INFERENCE_ALLOWED:
        return None
    return Problem(403, "client may only use POST /rerank and GET /info (inference: false)", "inference_disabled")


def client_grant(request, role, concrete):
    """None when the request's client may use this role (concrete=False) or this concrete model (concrete=True: role is
    the concrete model's role, its name the model), else the reason. No side effects: model listings filter with it
    (ADR-0131). Unauthenticated requests (observe) have no restrictions."""
    name = request.get("client")
    if not name:
        return None
    c = (client_auth_cfg().get("clients") or {}).get(name) or {}
    if concrete:
        # ADR-0140 (supersedes ADR-0052): concrete names need an explicit grant, all (true) or listed ones; the router's
        # own UI client keeps them all. ADR-0173: plus the names of a running temporary grant (measuring window).
        from . import grants   # late: grants imports this module
        grant = True if name == state.INTERNAL_CLIENT else c.get("models", False)
        model = role["name"] if role else None
        if values.model_granted(model, grant) or grants.covers(name, model, time.time()):
            return None
        if isinstance(grant, list):
            return f"client {name}: concrete model {role['name'] if role else ''} not in its models allowlist"
        return f"client {name}: concrete model names not allowed (roles only)"
    roles = c.get("roles") or ["*"]
    if "*" in roles or role["name"] in roles or role["exposed"] in roles:
        return None
    return f"client {name}: role {role['name']} not allowed"


def client_allows(request, role, concrete):
    """None = allowed, else the reason for 403; a refusal is counted and audited. See client_grant."""
    reason = client_grant(request, role, concrete)
    if reason is not None:
        name = request.get("client")
        _stats_for(name)["forbidden"] += 1
        _audit_client(name, "forbidden", model=role["exposed"], path=request.path)
    return reason


def client_auth_view():
    """For /admin/state and /admin/client_auth: mode, all configured clients (even unseen), unknowns."""
    cfg, now = client_auth_cfg(), time.time()
    out = {"mode": client_auth_mode(), "configured_mode": cfg.get("mode", "observe"), "audit_log": cfg.get("audit_log"),
           "clients": {}, "unauthenticated": {}}
    from . import cloud, grants   # late: both import modules that import this one
    listed = dict(cfg.get("clients") or {})
    listed.setdefault(state.INTERNAL_CLIENT, {"roles": ["*"], "models": True, "internal": True})
    for name, c in listed.items():
        s = state.CLIENT_STATS["clients"].get(name)
        out["clients"][name] = {
            "identifies_by": ["internal"] if c.get("internal") else [w for w, ok in (("token", bool(c.get("token_sha256"))), ("ip", bool(c.get("ip")))) if ok],
            "roles": c.get("roles"), "models": c.get("models"), "rerank": bool(c.get("rerank")), "inference": c.get("inference", True), "requests_per_minute": c.get("requests_per_minute"),
            "total": s["total"] if s else 0, "via": s["via"] if s else None,
            "last_seen_s": round(now - s["last_seen"], 1) if s and s["last_seen"] else None,
            "last_minute": sum(1 for t in s["recent"] if t > now - 60) if s else 0,
            "rate_limited": s["rate_limited"] if s else 0, "forbidden": s["forbidden"] if s else 0,
            "cloud_budget_month": c.get("cloud_budget_month") or 0, "cloud_spend_month": cloud.client_spend_month(name),
            "temporary_grant": grants.view(name, now),   # ADR-0173: models, until, since, reason, remaining_s, quiet
        }
    for ip, u in state.CLIENT_STATS["unauth"].items():
        out["unauthenticated"][ip] = {"total": u["total"], "bad_token": u["bad_token"], "last_seen_s": round(now - u["last_seen"], 1),
                                      "last_path": u["last_path"], "user_agent": u["user_agent"],
                                      "audit_suppressed": u.get("suppressed", 0)}
    out["unauthenticated_evicted"] = state.CLIENT_STATS.get("unauth_evicted", 0)
    out["unauthenticated_limit"] = MAX_UNAUTH_SOURCES
    return out


def hash_password(password, iterations=200_000, salt=None):
    salt = salt or os.urandom(16)
    h = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    return f"pbkdf2:{iterations}:{salt.hex()}:{h.hex()}"


PASSWORD_HASH = re.compile(r"pbkdf2:([1-9][0-9]{0,8}):((?:[0-9a-fA-F]{2})+):((?:[0-9a-fA-F]{2})+)")


def _token_digest(token):
    return hashlib.sha256(str(token).encode("utf-8", errors="backslashreplace")).digest()


def token_matches(got, want):
    """A presented token against a configured one in constant time (ADR-0196). Both are hashed first, so a token of another
    length, or with a character UTF-8 cannot encode, takes the same path. An empty configured token matches nothing."""
    return bool(want) and hmac.compare_digest(_token_digest(got), _token_digest(want))


def verify_password(password, stored):
    """Password against 'pbkdf2:<rounds>:<salt-hex>:<hash-hex>' (hash_password); False also for an unreadable entry."""
    m = PASSWORD_HASH.fullmatch(str(stored or ""))
    if not m:
        return False
    iters, salt_hex, hash_hex = m.groups()
    h = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8", errors="replace"), bytes.fromhex(salt_hex), int(iters))
    return hmac.compare_digest(h.hex(), hash_hex)


# Verified cache for Basic Auth (2026-09-11): PBKDF2 with 200,000 rounds costs ~200 ms CPU per call - in the event loop. The UI
# polls four endpoints every 3 s per tab, the operator's Firefox held 8 connections: the router idled at 40-50 % CPU and
# every request (also /api/chat via the tunnel) waited behind the hashes ("Router/Net 2.6 s" in the load test). A once
# verified pair (header + stored hash) is valid for BASIC_CACHE_S. Review 2026-09-25: hashing ran in the event loop and
# failures were uncached - the control port is reachable via public_url, a few wrong requests per second would have
# slowed down every inference. Now: PBKDF2 in a thread, one failure (header + hash) is rejected for BASIC_FAIL_S,
# and after BASIC_FAIL_MAX failures from a source address in BASIC_FAIL_S the router responds 429 without hashing.
BASIC_CACHE_S = 600
BASIC_FAIL_S = 60
BASIC_FAIL_MAX = 5
_BASIC_OK = {}     # sha256(header|stored) -> Ablaufzeit
_BASIC_FAIL = {}   # sha256(header|stored) -> Ablaufzeit
_BASIC_SRC = {}    # Source address -> deque(timestamps of failures)


def _prune(cache, now, limit=256):
    if len(cache) > limit:
        for k in [k for k, v in cache.items() if v <= now]:
            cache.pop(k, None)
        if len(cache) > limit:
            cache.clear()


def _basic_cached(key):
    """True/False from cache, None = must be hashed."""
    now = time.time()
    if _BASIC_OK.get(key, 0) > now:
        return True
    if _BASIC_FAIL.get(key, 0) > now:
        return False
    _prune(_BASIC_OK, now)
    _prune(_BASIC_FAIL, now)
    return None


def _basic_note(key, ok):
    (_BASIC_OK if ok else _BASIC_FAIL)[key] = time.time() + (BASIC_CACHE_S if ok else BASIC_FAIL_S)


def _basic_fail_src(remote, note):
    """Failures per source address; True = throttled (429 without hashing)."""
    now = time.time()
    q = _BASIC_SRC.setdefault(remote, deque())
    while q and q[0] <= now - BASIC_FAIL_S:
        q.popleft()
    if note:
        q.append(now)
    if len(_BASIC_SRC) > 1000:
        for k in [k for k, v in _BASIC_SRC.items() if not v or v[-1] <= now - BASIC_FAIL_S]:
            _BASIC_SRC.pop(k, None)
    return len(q) >= BASIC_FAIL_MAX


@web.middleware
async def basic_auth_middleware(request, handler):
    """UI, /admin/* and /metrics require Basic Auth and, with router.admin_networks, an address from those networks
    (ADR-0143). The agents' paths (/v1/...) keep their own checks: tunnel identity, enrollment networks, heartbeat token.
    aiohttp matches routes on the literal path (no dot-segment folding), so no /v1/ path reaches an admin handler."""
    path = hosting.control_path(request)   # behind a proxy without the control prefix (ADR-0153)
    if path.startswith("/v1/"):
        return await handler(request)
    address = hosting.client_address(request)
    networks = getattr(state.CFG, "admin_networks", None) or []
    if networks and not values.in_networks(address, networks):
        # before any login check: an address outside gets no password attempt and uses no failure slot
        return web.json_response({"error": "admin access is not allowed from this address (router.admin_networks)"},
                                 status=403)
    if not state.CFG.control_users:
        # ADR-0053: a local reverse proxy also arrives from loopback, so loopback alone is no identity. Unauthenticated
        # development access needs control_auth.allow_unauthenticated_loopback and a literal loopback listener.
        listen = getattr(state.CFG, "control_listen", "")
        host = listen.rpartition(":")[0].strip("[]")
        if (getattr(state.CFG, "control_open_loopback", False) is True and host in ("127.0.0.1", "::1")
                and (request.remote or "") in ("127.0.0.1", "::1")):
            return await handler(request)
        return web.json_response({"error": "control authentication is not configured"}, status=503)
    auth = request.headers.get("Authorization", "")
    remote = address or "?"   # failures counted per client, also behind a proxy
    ok = False
    if auth.startswith("Basic "):
        user, pw = basic_credentials(auth[6:]) or (None, None)
        stored = state.CFG.control_users.get(user) if user is not None else None
        if stored:
            key = hashlib.sha256((auth + "|" + stored).encode("utf-8")).hexdigest()
            ok = _basic_cached(key)
            if ok is None:
                if _basic_fail_src(remote, note=False):
                    return web.json_response({"error": "too many failed logins, try again in a minute"}, status=429,
                                             headers={"Retry-After": str(BASIC_FAIL_S)})
                ok = await asyncio.to_thread(verify_password, pw, stored)   # PBKDF2 (~200 ms) not in the event loop
                _basic_note(key, ok)
        if not ok:
            _basic_fail_src(remote, note=True)
    if not ok:
        return web.json_response({"error": "authentication required"}, status=401,
                                 headers={"WWW-Authenticate": 'Basic realm="skirnir-router", charset="UTF-8"'})
    # Cross-origin HTML forms cannot set this non-simple request header.
    if path.startswith("/admin/") and request.method not in ("GET", "HEAD", "OPTIONS"):
        if request.headers.get("X-Skirnir-UI") != "1" or request.headers.get("Sec-Fetch-Site") == "cross-site":
            return web.json_response({"error": "CSRF protection: X-Skirnir-UI required"}, status=403)
    return await handler(request)
