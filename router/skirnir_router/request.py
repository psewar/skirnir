"""Stage 1 (design/roadmap.md): Request semantics - the client describes, the router decides.

A request optionally carries a `routing` block, in the same form natively (/api/chat, /api/generate, /api/embed) and
OpenAI-compatible (/v1/*). It is NOT forwarded to Ollama.

    routing:
      require: [tools, vision, thinking, structured, embedding, insert]  # Mandatory: tiers without these capabilities are excluded
      prefer:  [thinking]        # Preference: if a tier can serve this, only such tiers are considered
      min_context: 32768         # Lower bound for the tier's context (the context ladder remains the fit mechanism)
      session_id: "..."          # Affinity: same node + same model as last time, as long as it is warm there
                                 # (without it, a role with prefix_affinity on derives one from the conversation's start)
      request_id: "..."          # mirrored in response (routing block), header X-Skirnir-Request-Id and decision log

The router also derives requirements from the request itself: tools -> tools, images -> vision, think -> thinking,
format as Schema/json -> structured, suffix -> insert (embedding only on explicit require). Capabilities come from Ollama's
/api/show (state.CAPS), supplemented by catalog overrides `models.<name>.capabilities: {structured: false, ...}` - Ollama
does not know `structured` as a capability, gpt-oss responds to a schema with HTTP 500.

Response: Headers X-Skirnir-Request-Id/-Node/-Model/-Tier/-Warm always; the `routing` block in the body only if the client
sent a `routing` block (legacy clients like the HA-Ollama integration see an unchanged body).
"""

import hmac
import json
import secrets
import time
from dataclasses import dataclass, field

from . import answer_check, cloud, nodes, reasoning, state, values
from .managed import parse as parse_session_request
from .memory_config import parse_memory_request
from .outcome import failed, invalid
from .common import DATA_CLASSES_DEFAULT, PRIORITIES

KNOWN_CAPS = ("completion", "tools", "vision", "thinking", "structured", "embedding", "insert")
# Ollama does not report these as capabilities; they apply unless the catalog says otherwise
DEFAULT_TRUE = {"structured", "completion"}
ROUTING_KEYS = {"require", "prefer", "min_context", "session_id", "request_id", "priority", "deadline_ms", "idempotency_key",
                "execution", "data_class", "memory", "session"}
EXECUTIONS = ("auto", "local", "cloud")   # Stage 5: auto = role order, local = opt-out, cloud = cloud tiers first
MAX_ID_LEN = 128
REQUEST_ID_BYTES = 6   # "skirnir-" + 12 hex chars: unique enough for logs and decision log, short enough to type


def new_request_id():
    return "skirnir-" + secrets.token_hex(REQUEST_ID_BYTES)


def overrides(model):
    twin = state.CFG.catalog_twin(model) or {}
    return twin.get("capabilities") or {}


def lacks(model, caps):
    """Which of the required capabilities does the model demonstrably lack? Unknown (no /api/show yet) does not block -
    the router only blocks what it knows; Ollama reports the rest itself."""
    raw = state.CAPS.get(model)
    over = overrides(model)
    missing = []
    for c in caps:
        if c in over:
            if not over[c]:
                missing.append(c)
            continue
        if c in DEFAULT_TRUE:
            continue
        if raw is None:
            continue
        if c not in raw:
            missing.append(c)
    return missing


def effective_caps(model):
    """For /admin/state: reported capabilities + catalog overrides; None until known."""
    raw = state.CAPS.get(model)
    over = overrides(model)
    if raw is None and not over:
        return None
    caps = set(raw or []) | DEFAULT_TRUE
    for c, v in over.items():
        (caps.add if v else caps.discard)(c)
    return sorted(caps)


def implicit_caps(body, path):
    caps = set()
    # /api/embed does NOT derive an 'embedding' requirement: Ollama only lists the capability for pure embedding models,
    # Chat models can still embed (and those that cannot report 501 - the router passes this through 1:1).
    if body.get("tools"):
        caps.add("tools")
    msgs = body.get("messages") or []
    if body.get("images") or any(isinstance(m, dict) and m.get("images") for m in msgs):
        caps.add("vision")
    think = body.get("think")   # normalized by parse (ADR-0166): false, true or a level
    if think is True or think in reasoning.LEVELS:
        caps.add("thinking")
    fmt = body.get("format")
    if isinstance(fmt, dict) or fmt == "json":
        caps.add("structured")
    if body.get("suffix"):
        caps.add("insert")
    return caps


def count_images(body):
    n = len(body.get("images") or [])
    for m in body.get("messages") or []:
        if isinstance(m, dict):
            n += len(m.get("images") or [])
    return n


class Routing:
    @classmethod
    def fresh(cls):
        """Empty routing specs with a new request ID (internal requests without client body, e.g. shadow run)."""
        r = cls()
        r.request_id = new_request_id()
        return r

    def __init__(self):
        self.require = set()
        self.prefer = set()
        self.min_context = None
        self.session_id = None
        self.request_id = None
        self.explicit = False      # Client sent a routing block -> routing info in the body
        self.skipped = []          # [{"tier", "model", "ctx", "reason"}] of the last selection
        self.reason = None         # affinity | warm-first | rank
        self.candidates = []       # Stage 3: candidates of the chosen tier with score
        self.priority = None       # Stage 3: interactive | normal | batch (role as default, client truncates)
        self.deadline_ms = None    # Stage 3: longest wait for a slot
        self.queued_ms = 0
        self.canary = None         # Stage 6: model of the canary tier, if this request was selected
        self.execution = "auto"    # Stage 5
        self.data_class = None
        self.data_class_effective = None
        self.cloud_block = None    # Reason why this request cannot go to the cloud (applies to all cloud tiers)
        self.cloud_privacy = False   # personal data class, client opted into the content check (privacy.py) before a cloud tier
        self.session = None
        self.memory_context = None
        self.memory_items = []
        self.memory_state = None   # State of the recall (memory.Recall.state), as header X-Skirnir-Memory-State
        self.memory_operation = None   # operation id an automatic retain of this answer uses (X-Skirnir-Memory-Operation)
        self.context_sensitive = False
        self.memory = None
        self.memory_scope = None
        self.decision = None       # Decision Engine: result (as_dict), if the auto role was requested
        # ADR-0160: what a tier's context must hold for this request (context_check.fit_need), None = no tier can be too
        # small (context fit off for the role, managed session, or the prompt fits every tier)
        self.context_need = None
        # ADR-0169: set once the first answer failed and a later tier tries once more: {code, tier, model, node, blocked:
        # ids of the tiers left out (the failed one, those before it, those with its model), answer_check: code of the
        # retry's answer if it failed too}
        self.retry = None
        # ADR-0219: whose failure the last attempt's failure before the first byte was (nodes.NODE or nodes.MODEL, set
        # by proxy._Relay._fail), None when it did not fail that way; the selection leaves out only what failed
        self.failed_scope = None
        # ADR-0175: PrefixKey (client, keyed hash of the conversation's start) when the role has prefix affinity on and no
        # session id was sent (prefix_key), else None. The hash is never logged, journalled or sent; the routing block
        # says only affinity: "prefix".
        self.prefix_key = None

    def retry_blocks(self, tier):
        """Whether the retry after a failed answer leaves this tier out (ADR-0169). Tiers are compared by identity: the
        request's own tier list, which the selection passes unchanged."""
        return self.retry is not None and id(tier) in self.retry["blocked"]

    def tier_blocked(self, tier):
        """Reason why this tier is not suitable for the request - or None."""
        if self.retry_blocks(tier):
            return answer_check.SKIPPED
        if tier.get("cloud"):
            why = self.cloud_block or cloud.provider_block_reason(tier, self)
            if why:
                return why
        if self.min_context and tier["num_ctx"] < self.min_context:
            return f"num_ctx {tier['num_ctx']} < min_context {self.min_context}"
        missing = lacks(tier["model"], sorted(self.require))
        if missing:
            return "missing capability: " + ", ".join(missing)
        return None

    def info(self, role, tier_idx, tier, ctx, node, warm, via, client=None):
        d = {"request_id": self.request_id, "role": role["name"], "model": tier["model"], "node": node.name,
             "tier": tier_idx, "ctx": ctx, "warm": warm, "via": via, "reason": self.reason,
             "node_state": node.state, "skipped": list(self.skipped)}
        if self.session_id:
            d["session_id"] = self.session_id
        if client:
            d["client"] = client
        if self.require:
            d["required"] = sorted(self.require)
        d["candidates"] = list(self.candidates)
        d["priority"] = self.priority
        d["queued_ms"] = round(self.queued_ms)
        d["canary"] = bool(self.canary) and tier["model"] == self.canary
        if self.decision:
            d["decision"] = self.decision
        d["cloud"] = bool(tier.get("cloud"))
        d["execution"] = self.execution
        if self.data_class_effective:
            d["data_class"] = self.data_class_effective
        if self.memory_state:
            d["memory_state"] = self.memory_state
        if self.memory_operation:
            d["memory_operation"] = self.memory_operation
        if self.retry is not None:   # ADR-0169: this attempt replaces a failed answer; the code says why
            d["retry"] = self.retry["code"]
        if self.prefix_key is not None:   # ADR-0175: the fact that the affinity was derived, never the hash
            d["affinity"] = "prefix"
        return d


def parse(body, path, headers=None):
    """Take the routing block from the body and check it, derive requirements. Returns Routing or a Problem 400 with
    plain text (until 0.8.8 a ValueError caught by proxy._prepare)."""
    rb = body.pop("routing", None)
    r = Routing()
    if rb is not None:
        if not isinstance(rb, dict):
            return invalid("routing must be an object")
        unknown = set(rb) - ROUTING_KEYS
        if unknown:
            return invalid(f"routing: unknown field(s) {', '.join(sorted(unknown))}; known: {', '.join(sorted(ROUTING_KEYS))}")
        for key in ("require", "prefer"):
            vals = rb.get(key) or []
            if not isinstance(vals, list) or not all(isinstance(v, str) for v in vals):
                return invalid(f"routing.{key} must be a list of capability names")
            bad = [v for v in vals if v not in KNOWN_CAPS]
            if bad:
                return invalid(f"routing.{key}: unknown capability {', '.join(bad)}; known: {', '.join(KNOWN_CAPS)}")
            setattr(r, key, set(vals))
        mc = rb.get("min_context")
        if mc is not None:
            if not isinstance(mc, int) or isinstance(mc, bool) or mc <= 0:
                return invalid("routing.min_context must be a positive integer")
            r.min_context = mc
        for key in ("session_id", "request_id"):
            v = rb.get(key)
            if v is not None:
                v = str(v)
                if not v or len(v) > MAX_ID_LEN:
                    return invalid(f"routing.{key} must be 1-{MAX_ID_LEN} characters")
                setattr(r, key, v)
        pr = rb.get("priority")
        if pr is not None:
            if pr not in PRIORITIES:
                return invalid(f"routing.priority must be one of {', '.join(PRIORITIES)}")
            r.priority = pr
        dl = rb.get("deadline_ms")
        if dl is not None:
            if not isinstance(dl, int) or isinstance(dl, bool) or dl <= 0:
                return invalid("routing.deadline_ms must be a positive integer")
            r.deadline_ms = dl
        ex = rb.get("execution")
        if ex is not None:
            if ex not in EXECUTIONS:
                return invalid(f"routing.execution must be one of {', '.join(EXECUTIONS)}")
            r.execution = ex
        dc = rb.get("data_class")
        if dc is not None:
            classes = state.CFG.cloud.get("data_classes") or DATA_CLASSES_DEFAULT
            if dc not in classes:
                return invalid(f"routing.data_class must be one of {', '.join(classes)}")
            r.data_class = dc
        r.session = parse_session_request(rb.get("session"))
        r.memory = parse_memory_request(rb.get("memory"))
        for parsed in (r.session, r.memory):
            if failed(parsed):
                return invalid(parsed.message)
        r.explicit = True
    if "think" in body:   # ADR-0166: one scale for every client format; "none" is false, null no wish, the rest refused
        think = reasoning.parse(body["think"])
        if failed(think):
            return think
        if think is None:
            del body["think"]
        else:
            body["think"] = think
    opts = _check_options(body)
    if failed(opts):
        return opts
    r.require |= implicit_caps(body, path)
    if not r.request_id:
        hdr = (headers or {}).get("X-Request-Id") if headers is not None else None
        r.request_id = str(hdr)[:MAX_ID_LEN] if hdr else new_request_id()
    return r


def _check_options(body):
    """Ollama's `options` must be an object, and its `num_ctx` and `num_predict` whole numbers (`num_ctx` not negative;
    `num_predict` -1/-2 mean "until the context is full"). Numeric text and 4096.0 become ints, so every reader further on
    (context fit, answer check, cloud adapters, the node) gets the same number. Returns None or a Problem 400. Until
    router 0.64.1 a non-numeric `num_ctx` ended in a 500, and `options` as a list or text in a 500 for every reader."""
    opts = body.get("options")
    if opts is None:
        return None
    if not isinstance(opts, dict):
        return invalid("options must be an object")
    for key in ("num_ctx", "num_predict"):
        if opts.get(key) is None:
            continue
        n = values.number(opts[key], f"options.{key}", integer=True)
        if failed(n):
            return n
        if key == "num_ctx" and n < 0:
            return invalid("options.num_ctx must not be negative")
        opts[key] = n
    return None


def check_limits(body):
    """Request size limits (router.limits) - 413 plain text or None. Coarse, but before the backend."""
    lim = state.CFG.limits
    n = count_images(body)
    if n > lim["max_images"]:
        return f"too many images ({n} > {lim['max_images']})"
    n = len(body.get("tools") or [])
    if n > lim["max_tools"]:
        return f"too many tools ({n} > {lim['max_tools']})"
    n = len(body.get("messages") or [])
    if n > lim["max_messages"]:
        return f"too many messages ({n} > {lim['max_messages']})"
    return None


def headers_for(info):
    h = {"X-Skirnir-Request-Id": str(info["request_id"]), "X-Skirnir-Node": info["node"], "X-Skirnir-Model": info["model"],
         "X-Skirnir-Tier": str(info["tier"]), "X-Skirnir-Warm": "1" if info["warm"] else "0"}
    if info.get("memory_state"):   # only for recall: a failure (even under fail_open) never looks like "no knowledge"
        h["X-Skirnir-Memory-State"] = info["memory_state"]
    if info.get("memory_operation"):   # retained only if the answer qualifies; delete it via the memory operations API
        h["X-Skirnir-Memory-Operation"] = info["memory_operation"]
    if "think" in info:   # ADR-0166: what the serving target got - false, true or the level after mapping to what it takes
        think = info["think"]
        h["X-Skirnir-Think"] = ("true" if think else "false") if isinstance(think, bool) else str(think)
    if info.get("retry"):   # ADR-0169: the answer of a retry, with the code of the failed answer it replaces
        h["X-Skirnir-Retry"] = info["retry"]
    return h


def upstream_profile_header(profile):
    """X-Skirnir-Upstream-Profile (ADR-0172): the node's server profile as compact JSON with sorted keys, the same object
    as in /admin/state and the routing block. Its values passed poll.note_upstream_profile: printable ASCII without quotes
    or backslashes, so the header carries them unchanged."""
    return json.dumps(profile, sort_keys=True, separators=(",", ":"))


def offload_gib(node, model):
    """GiB of the answering local model in system RAM, when the router's latest /api/ps view of the node has at least
    nodes.RAM_SPILL_MIN_GIB of it there (below is rounding; ADR-0161), else None: the value of X-Skirnir-Offload."""
    gib = node.offload_gib(model)
    return gib if gib is not None and gib >= nodes.RAM_SPILL_MIN_GIB else None


# --- Session affinity (small, §10): same node + same model, as long as warm; entries expire ---

def affinity(session_id):
    e = state.SESSIONS.get(session_id)
    if not e:
        return None
    if time.time() - e["t"] > state.CFG.session_ttl_s:
        state.SESSIONS.pop(session_id, None)
        return None
    return e


def remember_session(session_id, node_name, model):
    if not session_id:
        return
    now = time.time()
    state.SESSIONS[session_id] = {"node": node_name, "model": model, "t": now}
    if len(state.SESSIONS) > 5000:   # Cleanup: remove expired, oldest first in case of doubt
        for k in sorted(state.SESSIONS, key=lambda k: state.SESSIONS[k]["t"])[:1000]:
            state.SESSIONS.pop(k, None)


# --- Prefix affinity (router 0.60.0, ADR-0175): without a session id, the conversation's start picks the warm node -------
# Only a keyed hash is kept: HMAC-SHA256 with a random key per process over the client's identity and the messages up to
# and including the first user message. No content is stored, and the hash never reaches a log, header or the journal.
# Each client has its own table with its own bound, so one client's many conversations never push out another's.

PREFIX_PATHS = ("/api/chat",)   # the OpenAI and Anthropic chat forms arrive as it; /api/generate has no conversation
PREFIX_MAX = 1000               # entries per client; the least recently used go first
_PREFIX_KEY = secrets.token_bytes(32)   # per process: a hash means nothing outside it and nothing after a restart


@dataclass(frozen=True, slots=True)
class PrefixKey:
    """Where a conversation is remembered: its client's table and the keyed hash of its start. The repr leaves the hash
    out, so a stray log line or debug print cannot show it."""
    client: str
    digest: bytes = field(repr=False)


def prefix_key(body, path, role, client, req):
    """The PrefixKey under which this request's conversation is remembered, or None when it takes no part: the role has
    prefix affinity off (concrete models have no role, so no switch), the client sent routing.session_id (the explicit id
    wins) or a managed session, the request has no client identity (one anonymous identity cannot be kept apart from
    another), it is not a chat, or no message has the role user. The prefix is every message up to and including the first
    user message as the client sent it, before recall changes the body; a changed system prompt is a new conversation."""
    if not role.get("prefix_affinity") or req.session_id or req.session is not None or not client or path not in PREFIX_PATHS:
        return None
    msgs = body.get("messages")
    if not isinstance(msgs, list):
        return None
    first_user = next((i for i, m in enumerate(msgs) if isinstance(m, dict) and m.get("role") == "user"), None)
    if first_user is None:
        return None
    # ASCII JSON with sorted keys: the same messages give the same bytes; the client's name comes first, in the same array,
    # so one client's prefix can never produce another client's hash
    material = json.dumps([str(client), msgs[:first_user + 1]], sort_keys=True, separators=(",", ":"))
    return PrefixKey(str(client), hmac.digest(_PREFIX_KEY, material.encode("ascii"), "sha256"))


def prefix_affinity(key):
    """{node, model, t} remembered for this key and not older than router.session_affinity_ttl_s, else None."""
    if key is None:
        return None
    table = state.PREFIX_AFFINITY.get(key.client) or {}
    e = table.get(key.digest)
    if e is None:
        return None
    if time.time() - e["t"] > state.CFG.session_ttl_s:
        table.pop(key.digest, None)
        return None
    return e


def remember_prefix(key, node_name, model):
    """Remember the node and model serving this conversation in its client's table. Each table stays ordered oldest
    first: an updated entry moves to the end, above PREFIX_MAX the oldest of that client go, and expired entries at the
    front of every client's table are dropped (the number of tables is bounded by the configured client identities)."""
    if key is None:
        return
    now = time.time()
    table = state.PREFIX_AFFINITY.setdefault(key.client, {})
    table.pop(key.digest, None)
    table[key.digest] = {"node": node_name, "model": model, "t": now}
    while len(table) > PREFIX_MAX:
        del table[next(iter(table))]
    drop_expired_prefixes(now)


def drop_expired_prefixes(now):
    """Drop the entries older than router.session_affinity_ttl_s at the front of every client's table (each is ordered
    oldest first) and the tables left empty. Called on every remember and every count, so entries also go once traffic
    stops or the switch is turned off (router 0.62.0; before, only a new remember dropped them)."""
    ttl = state.CFG.session_ttl_s
    for client in list(state.PREFIX_AFFINITY):
        entries = state.PREFIX_AFFINITY[client]
        while entries and now - next(iter(entries.values()))["t"] > ttl:
            del entries[next(iter(entries))]
        if not entries:
            del state.PREFIX_AFFINITY[client]


def prefix_count():
    """Number of remembered conversations over all clients (/admin/state, /metrics), the expired ones dropped first:
    a count of live entries, never a key. The metrics scrape calls it regularly, so expired entries do not stay in
    memory until a restart."""
    drop_expired_prefixes(time.time())
    return sum(len(entries) for entries in state.PREFIX_AFFINITY.values())
