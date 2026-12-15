"""Assembly of the two aiohttp apps, main loop, and CLI."""

import asyncio
import importlib.util
import logging
import os
import secrets
import signal
import socket
import sys

from aiohttp import ClientSession, web

from . import admin, agentupdate, anthropic_api, auth, cloud, config, ha, metrics, nodes, ollamaupdate, openai_api, perf, poll, proxy, registry, state
from . import decision, fallback_observation, grants, memory, privacy, quiet, rerank, responses_api, session_api, context_ops, speech
from .unexpected import unexpected_error_middleware
from . import hosting, posture, process_view, tls_policy
from . import browser_headers
from . import unload
from .common import log, INFER_PATHS, FORBIDDEN_PATHS, split_listen
from .outcome import failed, invalid

# TCP keepalive on the API port: first probe after 60 s idle, then every 15 s; connection considered dead after 4 unanswered probes
KEEPALIVE = (("TCP_KEEPIDLE", 60), ("TCP_KEEPINTVL", 15), ("TCP_KEEPCNT", 4))


def keepalive_socket(listen):
    """Listening socket with TCP keepalive. Trigger 2026-10-01: a non-streaming request took 6.6 min, no bytes flowed during that time;
    the connection state on the path to the client (WSL mirrored) silently expired, the finished response never arrived, and the
    router counted it as ok. Probes keep the path state fresh and let dead connections surface as errors.
    Linux propagates the options to every accepted connection (selftest_keepalive.py verifies this); where TCP_KEEP* is unavailable
    (Windows test env), it falls back to SO_KEEPALIVE with system defaults."""
    h, p = split_listen(listen)
    sock = socket.create_server((h, p))
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    for name, value in KEEPALIVE:
        if hasattr(socket, name):
            sock.setsockopt(socket.IPPROTO_TCP, getattr(socket, name), value)
    return sock


# Largest request body the API accepts (inference with images); a client's max_body_mib can only lower it. aiohttp takes
# the limit from the top-level application that creates the request, so app.mount gives its root app the same value.
API_BODY_LIMIT = 64 * 1024 * 1024


def build_apps():
    api = web.Application(client_max_size=API_BODY_LIMIT, middlewares=[unexpected_error_middleware, auth.client_auth_middleware])
    session_api.register(api)
    memory.register(api)
    api.cleanup_ctx.append(context_ops.lifecycle)
    api.cleanup_ctx.append(privacy.lifecycle)   # router 0.73.2: closes the classifier session at shutdown (ADR-0204)
    api.router.add_get("/", proxy.handle_root)
    api.router.add_get("/api/tags", proxy.handle_tags)
    api.router.add_post("/api/show", proxy.handle_show)
    api.router.add_get("/api/ps", proxy.handle_ps)
    api.router.add_get("/api/version", proxy.handle_version)
    api.router.add_get("/v1/skirnir/availability/{model}", proxy.handle_availability)   # Register before the /v1 catch-all
    api.router.add_post("/rerank", rerank.handle_rerank)   # TEI reranking (router.rerank, default off -> 404); always registered, Reload toggles it
    api.router.add_get("/info", rerank.handle_info)        # TEI ID; Hindsight TEI client fetches it before the first /rerank
    if state.CFG.anthropic_enabled:   # Anthropic Messages API (Claude Code): custom translation to /api/chat
        api.router.add_post("/v1/messages", anthropic_api.handle_messages)
        api.router.add_post("/v1/messages/count_tokens", anthropic_api.handle_count_tokens)
    if state.CFG.responses_enabled:   # OpenAI Responses API (Codex CLI, agent SDKs), stateless (ADR-0189); off by default
        api.router.add_post("/v1/responses", responses_api.handle_responses)
        api.router.add_route("*", "/v1/responses/{rest:.*}", responses_api.handle_unsupported)
    for p in INFER_PATHS:
        api.router.add_post(p, proxy.handle_infer)
    for p in FORBIDDEN_PATHS:
        api.router.add_route("*", p, proxy.handle_forbidden)
    if state.CFG.openai_enabled:   # OpenAI-compatible (Node-RED-MCP etc.); Bearer token is ignored like in Ollama
        api.router.add_get("/v1/models", openai_api.handle_oa_models)
        api.router.add_get("/v1/models/{model}", openai_api.handle_oa_model)
        api.router.add_post("/v1/chat/completions", openai_api.handle_oa_chat)
        api.router.add_post("/v1/completions", openai_api.handle_oa_completions)
        api.router.add_post("/v1/embeddings", openai_api.handle_oa_embeddings)
        api.router.add_route("*", "/v1/{rest:.*}", openai_api.handle_oa_unknown)
    ctl = web.Application(middlewares=[unexpected_error_middleware, auth.basic_auth_middleware])
    ctl[context_ops.API_KEY] = api
    ctl.router.add_get("/admin/context", context_ops.handle)
    ctl.router.add_post("/admin/memory/reconcile-deletions", context_ops.handle_reconcile_deletions)   # ADR-0076
    ctl.router.add_get("/", admin.handle_ui)
    ctl.router.add_get("/ui.js", admin.handle_ui_script)   # ADR-0128: the UI's script is a file, not inline
    ctl.router.add_get("/ui.css", admin.handle_ui_style)   # ADR-0130: so are its styles
    ctl.router.add_get(r"/{name:(skirnir\.png|favicon\.png|favicon\.ico)}", admin.handle_asset)
    ctl.router.add_post("/v1/heartbeat/{node}", poll.handle_heartbeat)   # Heartbeat injection with heartbeat_token (tests, diagnostics)
    ctl.router.add_get("/v1/tunnel", registry.handle_tunnel_v2)
    ctl.router.add_get("/v1/agent/binary/{name}", agentupdate.handle_binary)   # Download with one-time token from the update task
    ctl.router.add_get("/admin/agent-update", agentupdate.handle_manifest)
    ctl.router.add_get("/admin/ollama-update", ollamaupdate.handle_status)        # Latest Ollama version, window, pending nodes
    ctl.router.add_post("/admin/ollama-update/check", ollamaupdate.handle_check)  # Version check now
    ctl.router.add_post("/admin/ollama-update/quality/override", ollamaupdate.handle_quality_override)  # ADR-0176
    ctl.router.add_get("/admin/nodes", registry.handle_nodes)
    ctl.router.add_post("/admin/nodes/{fp}/quiet", quiet.handle_start)     # 0.21.0: quiet for a measurement (ADR-0061)
    ctl.router.add_delete("/admin/nodes/{fp}/quiet", quiet.handle_end)
    ctl.router.add_post("/admin/nodes/{fp}/unload", unload.handle_unload)   # 0.44.0: answers once runner memory is released (ADR-0149)
    ctl.router.add_post("/admin/nodes/{fp}/{action}", registry.handle_node_action)
    ctl.router.add_delete("/admin/nodes/{fp}", registry.handle_node_delete)
    ctl.router.add_get("/admin/state", admin.handle_state)
    ctl.router.add_route("*", "/admin/client_auth", admin.handle_client_auth)
    ctl.router.add_get("/admin/config", admin.handle_config_get)
    ctl.router.add_get("/admin/roles", admin.handle_roles)   # 0.43.1: role -> model@context, read only (ADR-0147)
    ctl.router.add_put("/admin/config", admin.handle_config_put)
    ctl.router.add_post("/admin/clients/{name}/token", admin.handle_client_token)   # Clients tab: new secret (plaintext shown once)
    ctl.router.add_post("/admin/clients/{name}/temporary-grant", grants.handle_start)   # 0.58.0: measuring window (ADR-0173)
    ctl.router.add_delete("/admin/clients/{name}/temporary-grant", grants.handle_end)
    ctl.router.add_post("/admin/try", admin.handle_try)
    ctl.router.add_post("/admin/loadtest", admin.handle_loadtest)
    ctl.router.add_post("/admin/decide", admin.handle_decide)            # Decision Engine direkt fragen (UI, Auswertung)
    ctl.router.add_get("/admin/decision", admin.handle_decision_status)   # Load test with priority probes (UI, Try it)
    ctl.router.add_get("/admin/ha", ha.handle_ha)
    ctl.router.add_get("/admin/problems", admin.handle_problems)   # 0.35.0: structured problems (ADR-0101)
    ctl.router.add_get("/admin/usage", admin.handle_usage)   # Stage 4
    ctl.router.add_get("/metrics", admin.handle_metrics)     # Stage 4: Prometheus (Basic Auth like /admin)
    ctl.router.add_post("/admin/measure", perf.handle_measure)
    ctl.router.add_post("/admin/bench", perf.handle_bench)
    browser_headers.install(api, ctl)   # ADR-0065, ADR-0128 (TM-03)
    return api, ctl


def mount(api, ctl):
    """mode proxy (ADR-0153): one app for the one loopback listener. The API keeps its paths at the root, the control app
    answers under the prefix with its own middlewares (Basic Auth, admin networks, browser headers); the API's client
    authentication lets the prefix through (auth.client_auth_middleware). With router.hosting.base_path (ADR-0157) both
    are mounted under it, so the proxy may forward its full path. Returns the app, or a Problem when an API route would
    lie under the prefix."""
    prefix = state.CFG.hosting.control_prefix
    base = state.CFG.hosting.base_path
    clash = sorted(r.resource.canonical for r in api.router.routes()
                   if r.resource is not None and (r.resource.canonical == prefix or r.resource.canonical.startswith(prefix + "/")))
    if clash:
        return invalid(f"router.hosting.control_prefix {prefix} is also an API path ({clash[0]})")

    async def to_control_root(request):
        return web.Response(status=308, headers={"Location": base + prefix + "/"})

    api.router.add_get(prefix, to_control_root)
    api.add_subapp(prefix, ctl)
    if not base:
        return api
    # No middlewares of its own: the API's and the control app's apply below the base path. The body limit is the API's:
    # aiohttp sizes every request by the application that creates it, the root here, and ignores the sub-application's
    # limit; with aiohttp's default of 1 MiB an inference with an image read as invalid JSON behind a base path.
    root = web.Application(client_max_size=API_BODY_LIMIT)
    root.add_subapp(base, api)
    return root


def install_uvloop():
    """uvloop instead of the standard loop, if installed (Router-CT: python3-uvloop 0.17). Less CPU per connection/frame;
    on Windows (tests, dev env) uvloop is unavailable -> standard loop remains."""
    if importlib.util.find_spec("uvloop") is None:
        return False
    import uvloop
    asyncio.set_event_loop_policy(uvloop.EventLoopPolicy())
    return True


async def main(cfg_path):
    cfg = config.Config.load(cfg_path)
    if failed(cfg):
        log.error("configuration invalid, router does not start: %s", cfg.message)
        sys.exit(2)
    state.CFG = cfg
    # ADR-0086: everything the router writes goes to its state folder; checked first, so a missing or read-only
    # folder is named instead of failing later on the first write
    if not os.path.isdir(cfg.state_dir) or not os.access(cfg.state_dir, os.W_OK):
        log.error("router does not start: state folder %s is missing or not writable by this process "
                  "(router.state_dir, ADR-0086)", cfg.state_dir)
        sys.exit(2)
    if cfg.hosting.proxied:
        # ADR-0153: a host's overlapping restart could start a second router on the same state folder
        lock = hosting.acquire_lock(cfg.state_dir)
        if failed(lock):
            log.error("router does not start: %s", lock.message)
            sys.exit(2)
        state.HOSTING_LOCK = lock   # held, never read: the lock lasts as long as the file stays open
    # ADR-0207/0209: what this runtime offers for the key exchange of every TLS link, as a fact on every start
    tls_support = tls_policy.support()
    log.info("%s", tls_policy.describe(tls_support))
    # ADR-0064: what the configuration allows, as facts on every start; ADR-0083: also with this process's file-system view
    lines, summary = posture.report(cfg, view=process_view.ProcessView.current(), tls=tls_support)
    for line in lines:
        log.warning("posture %s", line)
    log.info("%s", summary)
    state.INTERNAL_TOKEN = secrets.token_urlsafe(32)   # Self-call of the UI (Try it) in enforce mode, localhost only
    decision.init()   # Auto role (decision_engine), if configured
    state.NODES = {name: nodes.Node(name, spec) for name, spec in state.CFG.nodes.items()}
    state.REG = registry.NodeRegistry(os.path.join(cfg.state_dir, "nodes.json")).load()
    for fp, e in list(state.REG.nodes.items()):
        if e.get("state") == "approved":
            registry.activate_node(fp)
    log.info("node register: %d entries (%d approved)", len(state.REG.nodes), sum(1 for e in state.REG.nodes.values() if e["state"] == "approved"))
    perf.perf_load()
    fallback_observation.adopt_file_before_0_9()   # anfragen.jsonl -> requests.jsonl (0.9.0)
    metrics.usage_load()
    n_met = metrics.metrics_load()
    if n_met:
        log.info("metrics: %d series taken from metrics.json (total since %s)", n_met, state.METRICS.get("since"))
    n_dec = state.decisions_load()
    if n_dec:
        log.info("decision journal: %d entries taken from events.jsonl", n_dec)
    cloud.setup()
    state.SESSION = ClientSession()
    api, ctl = build_apps()
    runners = []
    ctl_ssl = None
    blocked = config.unreadable_files(state.CFG)
    if blocked:
        log.error("router does not start: %s not readable by this process (check owner and mode; the service runs without "
                  "capabilities, ADR-0044)", ", ".join(f"{setting} {path}" for setting, path in blocked))
        sys.exit(2)
    if state.CFG.control_tls:
        # ADR-0208: hybrid_required only where this Python can set the groups and OpenSSL has ML-KEM
        refused = tls_policy.refusal(state.CFG.control_tls_key_exchange, tls_support)
        if refused:
            log.error("router does not start: %s", refused)
            sys.exit(2)
        ctl_ssl = tls_policy.server_context(state.CFG.control_tls[0], state.CFG.control_tls[1],
                                            state.CFG.control_tls_key_exchange)
        if state.CFG.control_tls_key_exchange == "hybrid_required":
            log.info("TLS listeners require a hybrid post-quantum key exchange (%s); clients without one are refused",
                     ", ".join(tls_policy.HYBRID_GROUPS))
    elif state.CFG.control_users and not state.CFG.hosting.proxied:   # behind a proxy TLS ends there (ADR-0153)
        log.warning("basic auth without TLS: passwords cross the network in plain text (set control_tls)")
    if not state.CFG.control_users:
        log.warning("control_auth has no users: the control port answers 503%s (ADR-0053)",
                    " except unauthenticated loopback requests (allow_unauthenticated_loopback: development only)"
                    if state.CFG.control_open_loopback else "")
    if state.CFG.api_tls and ctl_ssl is None:
        log.error("api_tls: true needs control_tls (certificate) - router does not start")
        sys.exit(2)
    sites = ((api, state.CFG.listen, ctl_ssl if state.CFG.api_tls else None, True),
             (ctl, state.CFG.control_listen, ctl_ssl, False))
    if state.CFG.hosting.proxied:
        # ADR-0153: one loopback listener for both; the proxy terminates TLS. Keepalive as on the API port.
        both = mount(api, ctl)
        if failed(both):
            log.error("router does not start: %s", both.message)
            sys.exit(2)
        sites = ((both, state.CFG.hosting.listen, None, True),)
        log.info("behind a reverse proxy: API at /, control app at %s/, client addresses from %s of %s",
                 state.CFG.hosting.control_prefix, state.CFG.hosting.client_address_header,
                 ", ".join(str(n) for n in state.CFG.hosting.trusted_proxies))
    for app, listen, sslctx, keepalive in sites:
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        h, p = split_listen(listen)
        if keepalive:   # API port: long requests without stream (minutes without bytes) - see keepalive_socket
            await web.SockSite(runner, keepalive_socket(listen), ssl_context=sslctx).start()
        else:           # Control port: tunnel has its own heartbeats, UI/admin requests are short
            await web.TCPSite(runner, h, p, ssl_context=sslctx).start()
        runners.append(runner)
        log.info("listening on %s://%s:%d%s", "https" if sslctx else "http", h, p, " (TCP-Keepalive)" if keepalive else "")
    # ADR-0173: a temporary grant is not restored; its end goes into the audit log. Only once this process owns its
    # listeners: a second router started on the same state folder stops at the port bind (direct mode has no state-folder
    # lock) and must not end the running process's grants (router 0.62.0). Between the control listener's start and this
    # call the event loop turns once (asyncio's create_server yields after it starts serving): too short for a request
    # to be accepted, authenticated (a thread) and read, so no new grant is recorded before the old record is ended.
    grants.end_after_restart()
    started = await speech.start(state.CFG)   # ADR-0185: a Wyoming listener per speech service
    if failed(started):
        log.error("router does not start: %s", started.message)
        sys.exit(2)
    tasks = [asyncio.create_task(poll.poll_loop()), asyncio.create_task(poll.tick_loop()), asyncio.create_task(agentupdate.rollout_loop()),
             asyncio.create_task(ollamaupdate.rollout_loop())]
    ha_pub = None
    if state.CFG.mqtt and state.CFG.mqtt.get("host"):
        ha_pub = ha.HAPublisher(state.CFG.mqtt)
        state.HA_PUB = ha_pub
        ha_pub.start()
        tasks.append(asyncio.create_task(ha_pub.loop()))

    loop = asyncio.get_running_loop()
    stop = asyncio.Event()

    def on_hup():
        services_before = dict(state.CFG.services or {})
        problem = state.CFG.reload()   # Checks against a probe first: invalid = nothing changed
        if failed(problem):
            log.error("config reload failed, keeping old: %s", problem.message)
            return
        speech.reload_check(services_before, state.CFG.services)
        cloud.setup()
        decision.ensure()
        log.info("config reloaded")

    if sys.platform != "win32":
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        loop.add_signal_handler(signal.SIGHUP, on_hup)
    else:   # the Windows event loop has no signal handlers; console stop events end the router cleanly (ADR-0153)
        hosting.install_stop_handlers(loop, stop)
    await stop.wait()
    await speech.stop()
    if ha_pub:
        ha_pub.stop()
    for t in tasks:
        t.cancel()
    # Close open tunnels, otherwise runner.cleanup() waits for WebSocket handlers (29 s in deploy 2026-09-07)
    for tun in [n.tunnel for n in state.NODES.values() if n.tunnel is not None] + list(state.PENDING.values()):
        await asyncio.wait({asyncio.ensure_future(registry.close_ws(tun.ws))}, timeout=3)
    if state.REG is not None and state.REG.dirty:
        state.REG.save()
    metrics.usage_save()     # Last state instead of up to 10 s loss
    metrics.metrics_save()   # Counters/histograms survive restart
    for r in runners:
        await r.cleanup()
    await state.SESSION.close()


USAGE = """Skirnir router
  router.py [config.yaml]                 run the router (default /etc/skirnir-router/config.yaml)
  router.py --init <dir> [--public-url https://name:11435] [--user admin] [--client my-client]
                         [--cert fullchain.pem] [--key privkey.pem]
                                          write a first, safe configuration (ADR-0067): asks the control password,
                                          generates a client token (shown once), then checks it
  router.py --check <config> [--pure] [--files]    validate a configuration (--files: its files are readable)
  router.py --posture <config> [--pure]            security posture of a configuration as facts (ADR-0064)
  router.py --hash [password]             PBKDF2 hash for control_auth.users (asks without echo when omitted)
  --pure ignores an adjacent roles.yaml (changes made in the web UI)."""


def _option(name, default=None):
    """Value after `name` on the command line, or default."""
    if name in sys.argv and sys.argv.index(name) + 1 < len(sys.argv):
        return sys.argv[sys.argv.index(name) + 1]
    return default


def cli():
    """Command line; see USAGE."""
    if len(sys.argv) > 1 and sys.argv[1] in ("--help", "-h"):
        print(USAGE)
        sys.exit(0)
    if len(sys.argv) > 1 and sys.argv[1] == "--hash":
        # Without an argument the password is asked without echo, so it does not land in the shell history.
        import getpass
        print(auth.hash_password(sys.argv[2] if len(sys.argv) > 2 else getpass.getpass("Password: ")))
        sys.exit(0)
    if len(sys.argv) > 2 and sys.argv[1] == "--init":
        from . import setup_init
        sys.exit(setup_init.init(sys.argv[2], public_url=_option("--public-url"), user=_option("--user", "admin"),
                                 client=_option("--client", "my-client"), cert=_option("--cert"), key=_option("--key")))
    if len(sys.argv) > 1 and sys.argv[1].startswith("--") and sys.argv[1] not in ("--check", "--posture"):
        print(f"unknown option {sys.argv[1]}\n\n{USAGE}")
        sys.exit(2)
    if len(sys.argv) > 2 and sys.argv[1] == "--check":
        # Stage 6: Validate configuration against schema and parser (deploy.py: local without, on CT with roles.yaml).
        # rc 0 = ok, 2 = invalid. --pure ignores an adjacent roles.yaml.
        cfg = config.Config.load(sys.argv[2], use_overrides="--pure" not in sys.argv)
        if failed(cfg):
            print(f"ERROR: {cfg.message}")
            sys.exit(2)
        # --files: also check that the files the configuration names are readable (deploy.py runs this on the target
        # without capabilities, as the service will run); the local check skips it, the paths belong to the target.
        blocked = config.unreadable_files(cfg) if "--files" in sys.argv else []
        if blocked:
            print("ERROR: not readable by this process: " + ", ".join(f"{setting} {path}" for setting, path in blocked))
            sys.exit(2)
        print(f"configuration ok: {len(cfg.roles)} roles, {len(cfg.models)} models in the catalog, {len(cfg.nodes)} static nodes, "
              f"client_auth {cfg.client_auth['mode']}" + ("" if "--pure" in sys.argv or not os.path.exists(cfg.overrides_path) else " (with roles.yaml)"))
        sys.exit(0)
    if len(sys.argv) > 2 and sys.argv[1] == "--posture":
        # ADR-0064: security posture of a configuration as facts; rc 0 also with findings, 2 only for an invalid config.
        cfg = config.Config.load(sys.argv[2], use_overrides="--pure" not in sys.argv)
        if failed(cfg):
            print(f"ERROR: {cfg.message}")
            sys.exit(2)
        lines, summary = posture.report(cfg, tls=tls_policy.support())   # this Python's TLS library (ADR-0207)
        for line in [*lines, summary]:
            print(line)
        sys.exit(0)
    logging.basicConfig(level=os.environ.get("ROUTER_LOG", "INFO"),
                        format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
    uv = install_uvloop()
    logging.getLogger('skirnir-router').info('event loop: %s', 'uvloop' if uv else 'asyncio')
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "/etc/skirnir-router/config.yaml"))
