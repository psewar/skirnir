"""Security posture of a loaded configuration as facts (TM-01, TM-11, TM-18; ADR-0064).

`router.py --posture <config.yaml>` and the start of the router report what the configuration allows that the threat
model calls risky: an API port that serves unknown callers, a client policy changeable from the UI, clients recognised
only by their source address or sharing one token, a control port open without login or whose admin part answers every
network (ADR-0143), a node proxy that gets the router-wide token (ADR-0196), plaintext transport to a node's
Ollama, the session store, or an API port without TLS, and an audit log the router does not rotate (ADR-0205). Each
finding names its code, severity, the risk it maps to and the next step; no secret, token, hash or connection string is printed. The check reads the configuration and, for the
session store, the sslmode of the DSN in the environment (never the DSN itself), or for a SQLite URL the file's location
and mode (ADR-0114). At start the router also passes its own
view of the file system (process_view.py, ADR-0083) and reports TLS files it could change; the CLI runs outside the
unit and cannot see that view, so it leaves this check out. Both pass the TLS library of the Python that runs them
(tls_policy.support, ADR-0207/0209): one without ML-KEM gives every link a classical key exchange
(tls_key_exchange_classical, TM-18), and behind a reverse proxy the proxy decides it (tls_key_exchange_at_proxy).

Findings are facts, not errors: the router still starts. A finding the operator accepts stays visible on every start.

`node_findings` (ADR-0162) adds what only the running router knows: the Ollama settings an agent reports for its Ollama
child, against the role tiers on that node. They are no security risk but a configuration fact the operator reads in the
same place (risk "performance"); the router logs them when a node's report changes them and shows them in the node view.
The key exchange an agent reports for its tunnel (ADR-0209) is one: a group without ML-KEM is
tunnel_key_exchange_classical (TM-18).
"""
import hashlib
import ipaddress
import os
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

from .outcome import failed
from .session_url import parse_store_url
from . import tls_policy

HIGH, MEDIUM, INFO = "high", "medium", "info"
# sha256 of placeholder tokens from examples and tutorials; a client still using one has no real secret (ADR-0067).
EXAMPLE_TOKEN_HASHES = frozenset(hashlib.sha256(t.encode()).hexdigest() for t in
                                 ("changeme", "change-me", "secret", "password", "token", "test", "example"))


@dataclass(frozen=True)
class Finding:
    code: str
    severity: str
    risk: str
    text: str
    next_step: str

    def line(self):
        return f"{self.severity.upper():6} {self.code} ({self.risk}): {self.text} Next: {self.next_step}"


def _loopback(host):
    if host in ("localhost",):
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:  # exception-ok: ip_address is the only full validity check; a host name is simply not a literal IP
        return False


def findings(cfg, environ=None, view=None, tls=None):
    environ = os.environ if environ is None else environ
    out = []
    # TM-18, ADR-0207: a TLS library without ML-KEM gives every link a classical key exchange. `tls` is the runtime's
    # tls_policy.Support (the router's own at start, the CLI's with --posture); None leaves the check out.
    if tls is not None and not tls.hybrid:
        out.append(Finding("tls_key_exchange_classical", MEDIUM, "TM-18",
                           f"{tls.runtime()} has no ML-KEM: the control and API port, the agents' tunnels and the router's "
                           "own connections (cloud, Hindsight, session store) use a classical key exchange, and a recording "
                           "of them could be decrypted once a quantum computer breaks it.",
                           "run the router with OpenSSL 3.5 or newer (Debian 13, Ubuntu 26.04 LTS or newer, the router "
                           "image or the IIS package) (ADR-0207)"))
    if tls is not None and getattr(getattr(cfg, "hosting", None), "proxied", False):
        out.append(Finding("tls_key_exchange_at_proxy", INFO, "TM-18",
                           "TLS from clients and agents ends at the reverse proxy: its key exchange decides whether a "
                           "recording of that traffic stays confidential against a future quantum computer.",
                           f"let the proxy offer {tls_policy.HYBRID_GROUPS[0]} (nginx or HAProxy with OpenSSL 3.5 by "
                           "default; IIS through Schannel only once the group is enabled); each agent's "
                           "tunnel_key_exchange fact (node view) shows what its tunnel got (ADR-0209)"))
    # TM-14, ADR-0083: root helpers write the certificates; a file the router could change or replace would let a
    # compromised router steer what they write and where. Only the running router knows its unit's view (view).
    control_tls = getattr(cfg, "control_tls", None)
    if view is not None and control_tls:
        for setting, path in (("control_tls.cert", control_tls[0]), ("control_tls.key", control_tls[1])):
            if view.changeable(path):
                out.append(Finding("tls_files_changeable", MEDIUM, "TM-14",
                                   f"the router could change or replace {setting} ({path}).",
                                   "keep the files in /etc/skirnir-router/certs or /etc/skirnir-router/tls, which the "
                                   "router unit sees read-only (ADR-0073, ADR-0082), or outside the router's writable "
                                   "folders, or make their folder read-only for it (ReadOnlyPaths= in a unit drop-in)"))
    ca = cfg.client_auth or {}
    clients = ca.get("clients") or {}
    # TM-01: who may call the API port, and how the policy can change
    if ca.get("mode") != "enforce":
        out.append(Finding("client_auth_observe", HIGH, "TM-01", "client_auth.mode is observe: callers without identity are served.",
                           "set router.client_auth.mode: enforce"))
    if not ca.get("locked"):
        out.append(Finding("client_auth_unlocked", MEDIUM, "TM-01", "client_auth.locked is false: the mode can be switched in the UI.",
                           "set router.client_auth.locked: true"))
    for name, spec in sorted(clients.items()):
        if spec.get("ip") and not spec.get("token_sha256"):
            # With inference: false the address only opens /rerank and /info (auth.NON_INFERENCE_ALLOWED).
            limited = spec.get("inference") is False
            out.append(Finding("client_ip_only", INFO if limited else MEDIUM, "TM-01",
                               f"client {name} is recognised only by its source address"
                               + (" (inference: false, rerank only)." if limited else "."),
                               f"give {name} a token, or keep the address range minimal and accept the risk"))
    by_hash = {}
    for name, spec in clients.items():
        if spec.get("token_sha256"):
            by_hash.setdefault(spec["token_sha256"], []).append(name)
    for names in sorted(v for v in by_hash.values() if len(v) > 1):
        out.append(Finding("clients_share_token", HIGH, "TM-01", f"clients {', '.join(sorted(names))} share one token.",
                           "rotate the token of all but one (POST /admin/clients/<name>/token)"))
    for name, spec in sorted(clients.items()):
        if spec.get("token_sha256") in EXAMPLE_TOKEN_HASHES:
            out.append(Finding("client_example_token", HIGH, "TM-01", f"client {name} still has a well-known example token.",
                               f"give {name} its own token (router.py --init, or the Clients tab)"))
    # TM-15, ADR-0205: without audit_log_max_mib the router never rotates the audit log (ADR-0132), and nothing the
    # installation ships bounds it. A tool outside the router may (logrotate); the router cannot see that, so the fact is
    # information and stays visible like every accepted finding.
    if ca.get("audit_log") and not ca.get("audit_log_max_mib"):
        out.append(Finding("audit_log_unrotated", INFO, "TM-15",
                           f"the router does not rotate the audit log {ca['audit_log']} (client_auth.audit_log_max_mib is 0 "
                           "or unset): unless a tool outside the router bounds it, it grows until its disk is full, and the "
                           "router cannot see whether one does.",
                           "set router.client_auth.audit_log_max_mib (e.g. 64) and audit_log_keep, or bound the file with "
                           "logrotate or another external tool instead (ADR-0132)"))
    if not getattr(cfg, "control_users", None):
        out.append(Finding("control_without_users", HIGH, "TM-03", "control_auth has no users: the control port answers 503.",
                           "add router.control_auth.users (router.py --hash, or router.py --init)"))
    control_host = str(getattr(cfg, "control_listen", "") or "").rsplit(":", 1)[0]
    if not getattr(cfg, "control_tls", None) and not _loopback(control_host):
        out.append(Finding("control_without_tls", HIGH, "TM-03",
                           "control port without TLS on a network address: admin login and the agents' tunnel are plaintext.",
                           "set router.control_tls (cert, key)"))
    elif not _loopback(control_host):
        out.append(Finding("control_on_network", INFO, "TM-03",
                           "control port listens on a network address (needed for remote agents and the web UI).",
                           "firewall it to your GPU nodes and admin machines"))
    hosted = getattr(cfg, "hosting", None)
    proxied = hosted is not None and hosted.proxied
    # behind a proxy the listener is loopback, but the proxy publishes the admin part to everyone it serves (ADR-0153)
    if (proxied or not _loopback(control_host)) and not getattr(cfg, "admin_networks", None):
        # ADR-0143: the agents need the control port, the admin part need not answer their networks. Information like
        # control_on_network: --init cannot know the admin networks and writes no medium finding (ADR-0067).
        out.append(Finding("admin_from_any_network", INFO, "TM-03",
                           "the web UI, /admin/* and /metrics answer every address that reaches the control port, "
                           "including the networks of the agents.",
                           "set router.admin_networks to your admin machines, Prometheus and a reverse proxy's address; "
                           "agents keep reaching /v1/"))
    if getattr(cfg, "control_open_loopback", False):
        out.append(Finding("control_open_loopback", MEDIUM, "TM-03", "control port is open without login from loopback.",
                           "remove router.control_auth.allow_unauthenticated_loopback (development only)"))
    if proxied:
        # ADR-0153: one loopback listener behind a reverse proxy; TLS and the public port belong to the proxy
        out.append(Finding("tls_terminated_by_proxy", INFO, "TM-02",
                           f"behind a reverse proxy: TLS ends at the proxy, the router listens on {hosted.listen} and takes "
                           f"client addresses from {hosted.client_address_header} of "
                           + ", ".join(str(n) for n in hosted.trusted_proxies) + ".",
                           "serve HTTPS at the proxy, let only it reach the listener, and make it set or append the "
                           "header (docs/install-router.md#behind-a-reverse-proxy)"))
    elif not getattr(cfg, "api_tls", False):
        out.append(Finding("api_without_tls", MEDIUM, "TM-01", "API port serves plain HTTP: tokens cross the network unencrypted.",
                           "set router.api_tls: true with control_tls certificates"))
    # TM-17: a speech listener (ADR-0184) has no authentication and no TLS; only its allow list keeps hosts out
    for name, svc in sorted((getattr(cfg, "services", None) or {}).items()):
        if _loopback(svc.listen.rpartition(":")[0]):
            continue
        broad = [str(n) for n in svc.allow if n.prefixlen < (24 if n.version == 4 else 64)]
        if broad:
            out.append(Finding("speech_allow_broad", MEDIUM, "TM-17",
                               f"speech service {name} listens on {svc.listen} and allows {', '.join(broad)}: every host "
                               "there can use it without authentication, and audio and text cross the network unencrypted.",
                               f"narrow services.{name}.allow to the Home Assistant host(s), e.g. 192.0.2.10/32"))
        else:
            out.append(Finding("speech_listener_on_network", INFO, "TM-17",
                               f"speech service {name} listens on {svc.listen}: Wyoming carries audio and text without "
                               "authentication or TLS; only the allow list keeps other hosts out.",
                               "keep the listener on a trusted network and allow single hosts only"))
    # TM-11: transport to the backends the router talks to directly
    for name, spec in sorted((getattr(cfg, "nodes", None) or {}).items()):
        url = urlsplit(str(spec.get("ollama") or ""))
        if url.scheme == "http" and not _loopback(url.hostname or "") and not spec.get("ollama_tls_fingerprint"):
            out.append(Finding("node_plain_http", MEDIUM, "TM-11", f"static node {name} is reached over plain HTTP.",
                               "use an agent (tunnel) or HTTPS with ollama_tls_fingerprint"))
        if url.scheme == "https":
            out.extend(_proxy_token(name, spec, getattr(cfg, "heartbeat_token", ""), environ))
    # TM-10, ADR-0188: through the MCP endpoint a writer's agent writes into a shared scope by a model's decision; with
    # review the write waits for a reviewer before any other client recalls it (ADR-0145)
    hindsight_cfg = getattr(cfg, "hindsight", None)
    if getattr(hindsight_cfg, "enabled", False) and getattr(hindsight_cfg, "mcp_enabled", False):
        for alias, shared in sorted((getattr(cfg, "memory_scopes", None) or {}).items()):
            if shared.get("writers") and not shared.get("review"):
                out.append(Finding("memory_mcp_unreviewed_scope", MEDIUM, "TM-10",
                                   f"shared memory scope {alias} has writers but no review: their agents' MCP writes "
                                   "reach every reader at once.",
                                   f"set memory_scopes.{alias}.review: true with reviewers (ADR-0145), or accept it"))
    store = getattr(cfg, "session_store", None)
    if store is not None and getattr(store, "enabled", False):
        dsn = environ.get(store.dsn_env, "")
        target = parse_store_url(dsn, lambda: _state_dir(cfg)) if dsn else None
        if dsn and failed(target):
            out.append(Finding("session_store_url_unsupported", MEDIUM, "TM-11",
                               f"{store.dsn_env} names no supported engine: the router refuses to start the session store.",
                               "use postgresql://... or sqlite:///<file> (a relative file lies in router.state_dir)"))
        elif dsn and target.engine == "sqlite":
            out.extend(_sqlite_file(target.path))
        elif dsn:
            query = parse_qs(urlsplit(dsn).query) if "://" in dsn else {}
            mode = (query.get("sslmode") or [""])[0]
            host = urlsplit(dsn).hostname or "" if "://" in dsn else ""
            if mode not in ("verify-ca", "verify-full") and not _loopback(host):
                out.append(Finding("session_store_unverified_tls", MEDIUM, "TM-11",
                                   f"session store DSN uses sslmode={mode or 'default'} to a non-loopback host.",
                                   "use sslmode=verify-full (or verify-ca) with sslrootcert"))
        else:
            out.append(Finding("session_store_dsn_unset", INFO, "TM-11", f"session store enabled, {store.dsn_env} not set here.",
                               "run the posture check where the service environment is loaded"))
        # ADR-0076: retention and deletion are choices; the report names the ones that keep content indefinitely
        if not store.retention_days and not store.archived_retention_days:
            out.append(Finding("session_retention_off", INFO, "TM-12", "sessions are kept until their owner deletes them.",
                               "set session_store.retention_days / archived_retention_days if sessions should expire"))
        memory_cfg = getattr(cfg, "hindsight", None)
        if memory_cfg is not None and getattr(memory_cfg, "enabled", False) and not store.delete_memory_with_session:
            out.append(Finding("memory_kept_on_session_delete", INFO, "TM-12",
                               "deleting a session keeps the memory retained from its answers.",
                               "set session_store.delete_memory_with_session: true if it should go with the session"))
        if memory_cfg is not None and getattr(memory_cfg, "outbox_enabled", False) and not getattr(memory_cfg, "outbox_retention_days", 0):
            out.append(Finding("outbox_payload_retention_off", INFO, "TM-12",
                               "finished memory jobs keep their content in the outbox indefinitely.",
                               "set hindsight.outbox_retention_days to drop it after that many days (the job id stays)"))
    return out


PROXY_TOKEN_MIN_LEN = 32   # ADR-0196: a node's own proxy token shorter than this is reported as weak


def _proxy_token(name, spec, heartbeat_token, environ):
    """ADR-0196 (TM-07): which token the agent's ollama_proxy of a static https node gets. The router-wide heartbeat_token
    lets whoever reads it on one node call every other node's proxy and inject heartbeats, TLS fingerprints included, for
    any node; a node's own token (proxy_token_env) opens only that node's proxy. Only the variable's presence and length
    are read here, never its value in a finding."""
    env = spec.get("proxy_token_env")
    if not env:
        if not heartbeat_token:
            return []
        return [Finding("node_proxy_token_shared", MEDIUM, "TM-07",
                        f"static node {name} gets the router-wide heartbeat_token for its ollama_proxy: whoever reads it on "
                        "one node can call every other node's proxy and inject heartbeats for any node.",
                        f"give the node its own token: nodes.{name}.proxy_token_env naming a *_PROXY_TOKEN variable of the router "
                        "with the value of router.token in that agent's configuration (ADR-0196)")]
    value = environ.get(env, "")
    if not value:
        return [Finding("node_proxy_token_missing", MEDIUM, "TM-07",
                        f"static node {name} names proxy_token_env {env}, which is not set here: the router does not "
                        "reach the node over its proxy.",
                        f"set {env} in the router's environment (render-env.sh: EXTRA_SECRET_KEYS), or run the posture "
                        "check where the service environment is loaded")]
    if len(value) < PROXY_TOKEN_MIN_LEN or hashlib.sha256(value.encode("utf-8", errors="replace")).hexdigest() in EXAMPLE_TOKEN_HASHES:
        return [Finding("node_proxy_token_weak", MEDIUM, "TM-07",
                        f"the proxy token of static node {name} ({env}) is shorter than {PROXY_TOKEN_MIN_LEN} characters "
                        "or an example value.",
                        "use a random token, e.g. openssl rand -hex 32, on the router and as router.token on the node")]
    return []


LARGE_CONTEXT_TOKENS = 32768   # a role tier with at least this num_ctx has a large KV cache (ADR-0162)


def ollama_num_parallel(env):
    """OLLAMA_NUM_PARALLEL of an agent's reported Ollama settings as a whole number, or None when it is not set or not a
    number (then Ollama decides, and nothing is claimed). Read as Ollama reads its variables: surrounding spaces and quotes
    do not count, so a value set with its quotes ("2") is 2."""
    raw = str((env or {}).get("OLLAMA_NUM_PARALLEL", "")).strip().strip("\"'")
    return int(raw) if raw.isascii() and raw.isdecimal() and len(raw) <= 6 else None


def node_findings(cfg, nodes):
    """ADR-0162: findings from the agents' reports of their Ollama settings. `nodes`: {name: {"ollama_env": {...} or None,
    "models": names of the models the node has}}. An Ollama that runs several requests in parallel (OLLAMA_NUM_PARALLEL
    above 1) may give every slot the role tier's whole context and so need its KV cache that many times: Ollama 0.40.21
    did, and a 27B model at 196k tokens went partly into system RAM. One finding per node with such a tier (local, its
    model on the node, num_ctx of at least LARGE_CONTEXT_TOKENS).

    ADR-0209: `tunnel_key_exchange` (optional) is the group the node's agent reports for its tunnel (agent 0.45.0); one
    without ML-KEM is the finding tunnel_key_exchange_classical. Absent = the agent cannot tell, nothing is claimed."""
    out = []
    for name, seen in sorted(nodes.items()):
        out.extend(_tunnel_key_exchange(name, seen.get("tunnel_key_exchange")))
        parallel = ollama_num_parallel(seen.get("ollama_env"))
        if parallel is None or parallel <= 1:
            continue
        models = set(seen.get("models") or ())
        tiers = sorted({(t["num_ctx"], role["name"], t["model"]) for role in (getattr(cfg, "roles", None) or {}).values()
                        for t in role["tiers"]
                        if not t.get("cloud") and t["model"] in models and t["num_ctx"] >= LARGE_CONTEXT_TOKENS}, reverse=True)
        if not tiers:
            continue
        ctx, role, model = tiers[0]
        others = f" and {len(tiers) - 1} more tier(s)" if len(tiers) > 1 else ""
        out.append(Finding("ollama_parallel_large_context", INFO, "performance",
                           f"node {name} starts Ollama with OLLAMA_NUM_PARALLEL={parallel}, and role {role} runs {model} "
                           f"there at {ctx} tokens{others}: an Ollama that gives every parallel slot the whole context needs "
                           f"its KV cache {parallel} times and can push the model partly into system RAM (slow answers that "
                           "look normal).",
                           "set OLLAMA_NUM_PARALLEL=1 in the env of the agent's Ollama child (children[].env), or lower the "
                           "tier's num_ctx; /admin/state shows each loaded model's ram_gib (loaded_memory)"))
    return out


def _tunnel_key_exchange(name, group):
    """ADR-0209: a tunnel whose agent reports a key exchange without ML-KEM. The recorded tunnel (prompts, answers, the
    node's login) could be decrypted once a quantum computer breaks the classical part ("harvest now, decrypt later")."""
    group = tls_policy.reported_group(group)
    if group is None or tls_policy.is_post_quantum(group):
        return []
    if group == tls_policy.NO_TLS:
        return [Finding("tunnel_key_exchange_classical", MEDIUM, "TM-18",
                        f"node {name}'s tunnel runs without TLS (router.allow_plain_http on the agent).",
                        "point the agent at the router's https:// URL")]
    return [Finding("tunnel_key_exchange_classical", MEDIUM, "TM-18",
                    f"node {name}'s agent reports the classical key exchange {group} for its tunnel: a recording of it "
                    "could be decrypted once a quantum computer breaks that group.",
                    "run the router, or the reverse proxy in front of it, with OpenSSL 3.5 or newer so it offers "
                    f"{tls_policy.HYBRID_GROUPS[0]}; the agent offers it by default (ADR-0207)")]


def _state_dir(cfg):
    """router.state_dir, else the folder of config.yaml (common.state_dir), else the working folder for a bare object."""
    path = getattr(cfg, "path", None)
    return getattr(cfg, "state_dir", None) or os.path.dirname(os.path.abspath(path or "."))


def _sqlite_file(path):
    """ADR-0114: where the SQLite session store lives and who can read it, as facts (TM-15, ADR-0056)."""
    if not os.path.exists(path):
        state = "not created yet; the router creates it owner-only at start"
    elif os.name == "posix":
        state = "mode " + format(os.stat(path).st_mode & 0o777, "04o")
    else:
        state = "access set by Windows ACLs"
    out = [Finding("session_store_sqlite_file", INFO, "TM-15",
                   f"the session store is the SQLite file {path} ({state}); it holds session content and the memory outbox.",
                   f'back it up with sqlite3 {path} ".backup <copy>" (a plain copy of a running store can be torn), protect '
                   "the copy like the file, and never restore deletions.jsonl older than it (ADR-0076)")]
    if os.name == "posix":
        readable = [path + suffix for suffix in ("", "-wal", "-shm")
                    if os.path.isfile(path + suffix) and os.stat(path + suffix).st_mode & 0o077]
        if readable:
            out.append(Finding("session_store_file_readable", MEDIUM, "TM-15",
                               "group or others can access " + ", ".join(readable) + ".",
                               "the router tightens them to 0600 at its next start; find out who created or copied them (ADR-0056)"))
    return out


def report(cfg, environ=None, view=None, tls=None):
    """(lines, summary) for the CLI and the start log."""
    found = findings(cfg, environ, view, tls)
    order = {HIGH: 0, MEDIUM: 1, INFO: 2}
    lines = [f.line() for f in sorted(found, key=lambda f: (order[f.severity], f.code))]
    counts = {s: sum(1 for f in found if f.severity == s) for s in (HIGH, MEDIUM, INFO)}
    summary = "POSTURE: ok" if not found else f"POSTURE: {counts[HIGH]} high, {counts[MEDIUM]} medium, {counts[INFO]} info"
    return lines, summary
