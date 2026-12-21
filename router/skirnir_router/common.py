"""Constants, logger, and pure stateless helpers. Imported by name."""

import base64
import inspect
import json
import logging
import os
import re

from aiohttp import web

from .outcome import Problem

VERSION = "0.79.0"
GIB = 2 ** 30
AUDIT_LOG_KEEP_DEFAULT = 5   # rotated audit log generations kept when client_auth.audit_log_max_mib is set (ADR-0132)
log = logging.getLogger("router")

PROXY_METHODS = ("POST",)
PRIORITIES = ("interactive", "normal", "batch")              # Stage 3: Priority classes; order defines rank (admission)
DATA_CLASSES_DEFAULT = ["public", "internal", "personal", "secret"]   # Stage 5: Data classes, if router.cloud.data_classes is missing
# ADR-0098: reasoning_effort values that turn a cloud model's reasoning off for `think: false` (catalog key reasoning_off);
# the first is the default (OpenAI's gpt-5 models), `none` is for servers that ignore `minimal` (a vLLM-served model).
REASONING_OFF = ("minimal", "none")
TRUST_LEVELS = ("cloud", "institutional")   # ADR-0099: router.cloud.providers.<p>.trust, default cloud


def read_env_entry(path, key, strip_quotes=False):
    """KEY=VALUE raw from a file (no systemd-EnvironmentFile parsing: special chars like \\ or " are preserved), with the
    reason when there is none: the value, None if the file has no line KEY=, or an outcome.Problem with kind `missing`
    (no such file) or `unreadable` (rights, encoding; message = the reason, safe to show). strip_quotes removes
    surrounding quotes (Cloud keys). ADR-0200: a cloud provider reports an unreadable secrets_file as a problem."""
    if not os.path.exists(path):
        return Problem(503, "file missing", "missing")
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except (OSError, ValueError) as e:  # exception-ok: file system (rights, file vanished after the check) and its encoding
        log.warning("%s unreadable: %s", path, e)
        reason = "not UTF-8 text" if isinstance(e, ValueError) else (e.strerror or type(e).__name__)
        return Problem(503, reason, "unreadable")
    v = next((line.split("=", 1)[1] for line in lines if line.startswith(key + "=")), None)
    return v.strip().strip('"').strip("'") if v is not None and strip_quotes else v


def read_env_value(path, key, strip_quotes=False):
    """KEY=VALUE raw from a file; None if file or key is missing or the file is unreadable (read_env_entry says which)."""
    v = read_env_entry(path, key, strip_quotes)
    return v if isinstance(v, str) else None


def load_json_file(path, what):
    """Parsed JSON file; None if missing or unreadable (with warning). Caller validates shape."""
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError) as e:  # exception-ok: file system and the file's JSON (JSONDecodeError, UnicodeDecodeError)
        log.warning("%s unreadable: %s", what, e)
        return None


def state_dir(cfg):
    """Folder for the files the router writes itself (ADR-0086): router.state_dir, else the folder of config.yaml.
    Files the operator or a root tool writes (config.yaml, agent/, manifest.json, certificates) stay next to config.yaml."""
    return getattr(cfg, "state_dir", None) or os.path.dirname(os.path.abspath(cfg.path))


def open_private(path, mode):
    """Text file for writing ("w" truncates, "a" appends) that only the owner can read (ADR-0056, TM-15): a new file is
    created 0600 and an existing one is tightened to 0600 where the platform has fchmod. Audit log, journal, registry,
    overrides (token hashes) and fallback observations carry client names, addresses and model use."""
    flags = os.O_WRONLY | os.O_CREAT | (os.O_APPEND if mode == "a" else os.O_TRUNC)
    fd = os.open(path, flags, 0o600)
    if hasattr(os, "fchmod"):   # POSIX; Windows has no owner/other mode bits to tighten
        os.fchmod(fd, 0o600)
    return os.fdopen(fd, mode, encoding="utf-8")


def save_json_file(path, data, what, **dump_kw):
    """Atomic write (tmp + replace). False with warning on failure; state remains with caller in memory."""
    tmp = path + ".tmp"
    try:
        with open_private(tmp, "w") as f:
            json.dump(data, f, **dump_kw)
        os.replace(tmp, path)
    except (OSError, TypeError, ValueError) as e:  # exception-ok: file system boundary; json reports unencodable data only so
        log.warning("%s write: %s", what, e)
        return False
    return True


_TLS_FP = re.compile(r"[0-9a-f]{64}")


def tls_fingerprint(hexfp):
    """'sha256:AB:CD:...' or 64 hex digits -> 64 lowercase hex digits; None if not a SHA-256 fingerprint."""
    fp = str(hexfp or "").lower().removeprefix("sha256:").replace(":", "").strip()
    return fp if _TLS_FP.fullmatch(fp) else None


BASE64 = re.compile(r"(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?")


def basic_credentials(value):
    """(user, password) from Basic-Authorization header value (without 'Basic '), None if not Base64.
    Invalid UTF-8 is replaced - such a password matches no stored one, as rejection did before."""
    value = value.strip()
    if not BASE64.fullmatch(value):
        return None
    user, _, password = base64.b64decode(value).decode("utf-8", errors="replace").partition(":")
    return user, password


def tool_call_ref(value):
    """A tool call's ID as the client sent it, if it can serve as one: a nonempty string. Anything else is left out
    rather than passed on, because Ollama decodes the field as text and would refuse the whole request. The client
    APIs keep these IDs on the native messages (router 0.78.0, ADR-0217)."""
    return value if isinstance(value, str) and value else None


def name_tool_results(messages, by_position=True):
    """Ollama chat messages with every tool result named, for templates that refuse a tool message with neither a tool
    name nor a call ID (router 0.78.0, ADR-0217).

    A role=tool message without `tool_name` takes the name of the call it answers in the assistant turn before it: the
    call with the same `tool_call_id`, or, with `by_position` and where the calls carry no IDs to compare, the first call
    not answered yet that has no ID (else the first one; a named result answers the first open call of its name). A
    result whose ID matches none of the calls that carry IDs is left as it is. Without `by_position` only an ID names a
    result: the client APIs name that way before the privacy check, and position is used only in the body for an Ollama
    node (proxy._backend_body). Messages that need no change come back as they are; a named result is a copy. Anything
    but a list is returned as is."""
    if not isinstance(messages, list):
        return messages
    out, open_calls = [], []   # open_calls: [ID or None, name] of the last assistant turn's calls not answered yet
    for m in messages:
        if isinstance(m, dict) and m.get("role") == "assistant":
            calls = m.get("tool_calls")
            open_calls = []
            for c in calls if isinstance(calls, list) else []:
                fn = c.get("function") if isinstance(c, dict) else None
                name = fn.get("name") if isinstance(fn, dict) else None
                open_calls.append([tool_call_ref(c.get("id")) if isinstance(c, dict) else None,
                                   name if isinstance(name, str) else ""])
        if not (isinstance(m, dict) and m.get("role") == "tool" and open_calls):
            out.append(m)
            continue
        ref, own = tool_call_ref(m.get("tool_call_id")), m.get("tool_name")
        ids = [cid for cid, _ in open_calls]
        if ref is not None and ref in ids:
            at = ids.index(ref)
        elif (ref is not None and any(ids)) or not by_position:
            at = None   # the calls carry IDs and none is this one, or naming by position is not wanted: no guess
        else:
            same = [i for i, (_, name) in enumerate(open_calls) if own and name == own]
            bare = [i for i, cid in enumerate(ids) if cid is None]
            at = (same or bare or [0])[0]
        answered = open_calls.pop(at) if at is not None else None
        if answered and answered[1] and not own:
            m = {**m, "tool_name": answered[1]}
        out.append(m)
    return out


def parse_tool_args(args):
    """Tool-Argumente eines Modells: JSON-Text -> Objekt, leer -> {}, unparsbar -> {"_raw": text}; Objekte gehen 1:1 durch."""
    if not isinstance(args, str):
        return {} if args is None else args
    if not args.strip():
        return {}
    try:
        return json.loads(args)
    except ValueError:  # exception-ok: the model's tool arguments are untrusted JSON; whether they parse shows only the parser
        return {"_raw": args}

_MAC_RE = re.compile(r"[0-9A-Fa-f]{2}([:-]?)(?:[0-9A-Fa-f]{2}\1){4}[0-9A-Fa-f]{2}")


def normalize_mac(mac):
    """'AA-BB-CC-DD-EE-01' / 'aabbccddee01' -> 'aa:bb:cc:dd:ee:01'; None if not a MAC."""
    s = str(mac or "").strip()
    if not _MAC_RE.fullmatch(s):
        return None
    h = re.sub(r"[:-]", "", s).lower()
    return ":".join(h[i:i + 2] for i in range(0, 12, 2))
INFER_PATHS = {"/api/chat", "/api/generate", "/api/embed", "/api/embeddings"}
FORBIDDEN_PATHS = {"/api/pull", "/api/push", "/api/create", "/api/copy", "/api/delete"}


def _why_headers(why):
    """Retry-After only if waiting helps (scheduler.RETRY_AFTER_S) - OpenAI clients (e.g. Hermes Agent) set backoff based on it."""
    if why and why.get("retry_after_s"):
        return {"Retry-After": str(int(why["retry_after_s"]))}
    return None


def ollama_error(status, msg, why=None):
    """`why` (scheduler.unavailable) places base code and blockers machine-readable next to plain text."""
    body = {"error": msg}
    if why:
        body.update(code=why["code"], retry_after=why.get("retry_after_s"), blockers=why["blockers"])
    return web.json_response(body, status=status, headers=_why_headers(why))


async def read_json(request):
    """Read body as JSON; None for invalid JSON. Caller builds error response in client format."""
    try:
        return await request.json()
    # aiohttp raises JSONDecodeError, UnicodeDecodeError, or ClientError depending on case
    except Exception:  # noqa: BLE001  # exception-ok: untrusted request body and the connection it arrives on
        return None


BODY_READ = "read"              # the whole body is read and cached on the request; handlers read it from there
BODY_TOO_LARGE = "too_large"    # it grew past the request's client_max_size while it was read
BODY_UNREADABLE = "unreadable"  # the connection failed while reading; the handler's own read reports it as before
# Request state set by the client middleware when it has read the body (ADR-0129): the stream is used up, the bytes are
# on the request (request.read()). A handler that streams the body itself checks this fact instead of the stream.
BODY_PREREAD = "body_preread"
# aiohttp 3.9 and later take client_max_size in BaseRequest.clone(); 3.8 (Debian 12's python3-aiohttp, the oldest version
# requirements.txt allows) does not. A fact checked once, so with_body_limit() takes the public way where it exists.
CLONE_TAKES_BODY_LIMIT = "client_max_size" in inspect.signature(web.BaseRequest.clone).parameters


def with_body_limit(request, limit):
    """A copy of the request whose read() stops with HTTPRequestEntityTooLarge past `limit` bytes (ADR-0129)."""
    if CLONE_TAKES_BODY_LIMIT:
        return request.clone(client_max_size=limit)
    limited = request.clone()
    # aiohttp 3.8 offers no public way to set it: read() checks this attribute (there with >=, so a body of exactly the
    # limit is refused too; 3.9+ refuses only above it).
    limited._client_max_size = limit
    return limited


async def read_body_bounded(request):
    """Read the request body now, bounded by the request's client_max_size, and report the outcome as a fact
    (BODY_READ, BODY_TOO_LARGE or BODY_UNREADABLE). aiohttp checks the size while it reads, so a body without a declared
    length (chunked) cannot grow past the limit in memory (ADR-0129)."""
    try:
        await request.read()
    except web.HTTPRequestEntityTooLarge:  # exception-ok: aiohttp reports an exceeded client_max_size only by raising
        return BODY_TOO_LARGE
    except Exception:  # noqa: BLE001  # exception-ok: untrusted request body and the connection it arrives on
        return BODY_UNREADABLE
    return BODY_READ


def safe_node_name(name):
    out = "".join(ch for ch in str(name).lower() if ch.isalnum() or ch in "-_.")
    return (out or "node")[:40]


# Node-RED-MCP (llm-call, ai-agent) and other OpenAI clients. Router translates to /api/chat and back,
# so roles, num_ctx per tier, keep_alive, rate stats, and "warm first" apply as with Ollama clients.
# Ollama's own /v1 would reload model without num_ctx using OLLAMA_CONTEXT_LENGTH (HA model lost, 15-20 s).
def openai_error(status, msg, why=None):
    """OpenAI format: base code in error.code (evaluates e.g. Hermes Agent error classification), wait time in
    error.retry_after and Retry-After header, blockers per node in error.skirnir.blockers."""
    e = {"message": msg, "type": "invalid_request_error" if status < 500 else "api_error", "param": None,
         "code": why["code"] if why else None}
    if why:
        e.update(retry_after=why.get("retry_after_s"), skirnir={"blockers": why["blockers"]})
    return web.json_response({"error": e}, status=status, headers=_why_headers(why))


# Anthropic-Messages-API (Claude Code u. a.), siehe anthropic_api.py. Kein Platz (503 im Router) heißt dort 529
# overloaded_error: Claude Code retries 529 automatically, 503 not depending on version.
ANTHROPIC_OVERLOADED = 529
THINK_MODES = ("auto", "on", "off")   # router.anthropic.think: follow client / always / never
ANTHROPIC_ERROR_TYPES = {400: "invalid_request_error", 401: "authentication_error", 403: "permission_error",
                         404: "not_found_error", 413: "request_too_large", 422: "invalid_request_error",
                         429: "rate_limit_error", 529: "overloaded_error"}


def anthropic_error_body(status, msg, why=None):
    """(HTTP status, error object, headers) in Anthropic format; shared for response and `event: error` in stream.
    Base code, wait time, and blockers per node in error.skirnir like OpenAI error.code/skirnir."""
    if status == 503:
        status = ANTHROPIC_OVERLOADED
    typ = ANTHROPIC_ERROR_TYPES.get(status) or ("api_error" if status >= 500 else "invalid_request_error")
    e = {"type": typ, "message": msg}
    if why:
        e["skirnir"] = {"code": why["code"], "retry_after": why.get("retry_after_s"), "blockers": why["blockers"]}
    return status, {"type": "error", "error": e}, _why_headers(why)


def anthropic_error(status, msg, why=None):
    status, body, headers = anthropic_error_body(status, msg, why)
    return web.json_response(body, status=status, headers=headers)


def split_listen(s):
    host, _, port = s.rpartition(":")
    return host or "0.0.0.0", int(port)
