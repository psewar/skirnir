"""How the router is hosted (ADR-0153): standalone, or behind a reverse proxy on one loopback port.

standalone (the default) owns its edge: API and control port, its own TLS, the socket peer as the client address.
proxy runs as an application of a web server that owns the public port and the certificate (IIS, nginx, an ingress):
one loopback listener serves the API at the root and the control app under a fixed prefix, and the address every
address-based check sees is taken from the proxy's forwarded header, but only when the socket peer is a trusted proxy.
"""
import os
import re
import sys
from dataclasses import dataclass

from .outcome import conflict, failed, invalid
from .values import LOOPBACK_HOSTS, in_networks, ip_address, ip_network

STANDALONE, PROXY = "standalone", "proxy"
MODES = (STANDALONE, PROXY)
FIELDS = ("mode", "listen", "listen_env", "base_path", "control_prefix", "trusted_proxies", "client_address_header")
DEFAULT_PREFIX = "/control"
DEFAULT_HEADER = "X-Forwarded-For"
PREFIX = re.compile(r"/[a-z0-9][a-z0-9_-]{0,31}")
# ADR-0157: the path under which the proxy publishes the router, e.g. an IIS application /skirnir/dev; one to four segments
BASE_PATH = re.compile(r"(?:/[a-z0-9][a-z0-9_.-]{0,63}){1,4}")
# first path segments the API answers (app.build_apps; sessions and memory live under /v1/skirnir): the control prefix
# must not be one of them; app.mount checks the built routes again
API_SEGMENTS = frozenset({"api", "v1", "rerank", "info"})
HEADER = re.compile(r"[A-Za-z0-9-]{1,64}")
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
LOCK_NAME = "router.lock"
# a forwarded entry with an optional port: [IPv6] or [IPv6]:port, IPv4:port (a bare IPv4 or IPv6 address is taken as is)
FORWARDED = re.compile(r"\[(?P<v6>[0-9A-Fa-f:.]+)\](?::(?P<port>\d{1,5}))?|(?P<v4>\d{1,3}(?:\.\d{1,3}){3}):(?P<port4>\d{1,5})")


@dataclass(frozen=True)
class Hosting:
    mode: str = STANDALONE
    listen: str = ""                  # proxy: the one loopback listener (host:port, the port possibly from listen_env)
    control_prefix: str = ""          # proxy: path of the control app on that listener
    trusted_proxies: tuple = ()       # proxy: networks whose forwarded header is believed
    client_address_header: str = ""   # proxy: header that carries the client address
    base_path: str = ""               # proxy: path the proxy publishes the router under ("" = the host root, ADR-0157)

    @property
    def proxied(self):
        return self.mode == PROXY


STANDALONE_HOSTING = Hosting()


def _port(text, what):
    if not isinstance(text, str) or not text.isdigit() or not 1 <= int(text) <= 65535:
        return invalid(f"{what}: port 1-65535 expected, not {text!r}")
    return int(text)


def parse_hosting(raw, environ=None):
    """router.hosting -> Hosting, or Problem 400. Keys other than mode belong to mode: proxy only."""
    environ = os.environ if environ is None else environ
    if raw is None:
        return STANDALONE_HOSTING
    if not isinstance(raw, dict):
        return invalid("router.hosting must be a mapping")
    mode = raw.get("mode", STANDALONE)
    if mode not in MODES:
        return invalid(f"router.hosting.mode must be one of {MODES}, not {mode!r}")
    if mode == STANDALONE:
        extra = sorted(k for k in raw if k != "mode")
        if extra:
            return invalid(f"router.hosting.{extra[0]} applies only with mode: proxy")
        return STANDALONE_HOSTING
    listen = raw.get("listen")
    if not isinstance(listen, str) or ":" not in listen:
        return invalid("router.hosting.listen must be host:port on loopback (mode: proxy)")
    host, _, port = listen.rpartition(":")
    host = host.strip("[]")
    if host not in LOOPBACK_HOSTS:
        # a client that reaches the listener directly could write the forwarded header itself
        return invalid("router.hosting.listen must be literal loopback (127.0.0.1 or ::1): only the proxy may reach it")
    if failed(p := _port(port, "router.hosting.listen")):
        return p
    env = raw.get("listen_env")
    if env is not None:
        if not isinstance(env, str) or not ENV_NAME.fullmatch(env):
            return invalid("router.hosting.listen_env must be an environment variable name")
        if env in environ and failed(given := _port(environ[env], f"environment variable {env}")):
            return given
    prefix = raw.get("control_prefix", DEFAULT_PREFIX)
    if not isinstance(prefix, str) or not PREFIX.fullmatch(prefix) or prefix[1:] in API_SEGMENTS:
        return invalid("router.hosting.control_prefix must be one path segment such as /control, not one the API uses "
                       f"({', '.join(sorted('/' + s for s in API_SEGMENTS))})")
    nets = raw.get("trusted_proxies")
    if not isinstance(nets, list) or not nets:
        return invalid('router.hosting.trusted_proxies must list the proxy\'s networks (CIDR), e.g. ["127.0.0.1/32", "::1/128"]')
    trusted = []
    for i, item in enumerate(nets):
        if failed(net := ip_network(item, f"router.hosting.trusted_proxies[{i}]")):
            return net
        trusted.append(net)
    header = raw.get("client_address_header", DEFAULT_HEADER)
    if not isinstance(header, str) or not HEADER.fullmatch(header):
        return invalid("router.hosting.client_address_header must be a header name such as X-Forwarded-For")
    base = raw.get("base_path", "")
    if base != "" and (not isinstance(base, str) or not BASE_PATH.fullmatch(base)):
        return invalid("router.hosting.base_path must be the path the proxy publishes the router under, such as /skirnir/dev "
                       "(lower case, one to four segments, no trailing slash), or empty for the host root")
    if env is not None and env in environ:
        p = int(environ[env])   # the hosting module chose the port
    return Hosting(PROXY, f"{host}:{p}", prefix, tuple(trusted), header, base)   # common.split_listen takes ::1:port as is


def check_proxy_config(cfg):
    """What would weaken a check behind a local proxy, refused when the configuration loads. None or Problem 400."""
    h = cfg.hosting
    if not h.proxied:
        return None
    if cfg.api_tls or cfg.control_tls:
        return invalid("router.hosting.mode proxy: TLS belongs to the proxy; remove router.api_tls and router.control_tls")
    if cfg.control_open_loopback:
        # ADR-0053: behind a local proxy every request arrives from loopback, so the switch would open the control app
        return invalid("router.hosting.mode proxy refuses router.control_auth.allow_unauthenticated_loopback: every "
                       "request arrives from loopback through the proxy")
    if not cfg.control_users:
        return invalid("router.hosting.mode proxy needs router.control_auth.users")
    for name, spec in sorted((cfg.client_auth.get("clients") or {}).items()):
        for ip in spec.get("ip") or []:
            if ip in LOOPBACK_HOSTS or in_networks(ip, h.trusted_proxies):
                return invalid(f"router.client_auth.clients.{name}.ip lists {ip}, a loopback or trusted proxy address: "
                               "behind the proxy it identifies no client")
    return None


def _hosting():
    from . import state
    return getattr(state.CFG, "hosting", None) or STANDALONE_HOSTING


def forwarded_host(entry):
    """One forwarded entry as an address in normal form, or "" (ADR-0155). IIS writes the client's port by default
    (ARR includePortInXForwardedFor, the ASP.NET Core Module), so IPv4:port and [IPv6]:port count as their address; a
    bare IPv6 address counts as itself. Anything else (a name, a network, `unknown`, a port above 65535) is no address."""
    m = FORWARDED.fullmatch(entry)
    if m:
        port = m.group("port") or m.group("port4")
        if port and int(port) > 65535:
            return ""
        entry = m.group("v6") if m.group("v6") is not None else m.group("v4")
    address = ip_address(entry, "forwarded address")
    return "" if failed(address) else address


def client_address(request):
    """The address every address-based check uses. Standalone, or a peer that is no trusted proxy: the socket peer,
    and a forwarded header is ignored. A trusted proxy: the right-most address of its header that is not itself a
    trusted proxy (addresses further left were written by the client); none, or an unusable entry: no address ("")."""
    peer = request.remote or ""
    h = _hosting()
    if not h.proxied or not in_networks(peer, h.trusted_proxies):
        return peer
    values = request.headers.getall(h.client_address_header, []) if hasattr(request.headers, "getall") \
        else [request.headers[h.client_address_header]] if h.client_address_header in request.headers else []
    entries = [forwarded_host(e.strip()) for v in values for e in str(v).split(",")]
    for entry in reversed(entries):
        if not entry:
            return ""   # a proxy that appends writes addresses; anything else ends the trusted chain
        if not in_networks(entry, h.trusted_proxies):
            return entry
    return ""


def forwarded(request):
    """Whether a trusted proxy forwarded the request (mode proxy, the peer is a trusted proxy and sent the header)."""
    h = _hosting()
    return h.proxied and in_networks(request.remote or "", h.trusted_proxies) and h.client_address_header in request.headers


def app_path(request):
    """The request's path as the router's routes name it: without router.hosting.base_path (ADR-0157). The full path
    stays in logs and audit lines; every check and every forwarded path uses this one."""
    base = _hosting().base_path
    path = request.path
    if base and (path == base or path.startswith(base + "/")):
        return path[len(base):] or "/"
    return path


def in_control(request):
    """Whether the request belongs to the control app mounted under the prefix (mode: proxy)."""
    h = _hosting()
    path = app_path(request)
    return h.proxied and (path == h.control_prefix or path.startswith(h.control_prefix + "/"))


def control_path(request):
    """The request's path as the control app sees it: without base path and prefix in mode proxy, unchanged otherwise."""
    return app_path(request)[len(_hosting().control_prefix):] if in_control(request) else request.path


def self_url(path, cfg=None):
    """URL of the router's own API on its listener, for the router's calls to itself (UI Try it, load test, the decision
    engine's local LLM): loopback, the listener's port, and the base path behind a proxy."""
    from . import state
    from .common import split_listen
    cfg = cfg or state.CFG
    _, port = split_listen(cfg.listen)
    base = getattr(getattr(cfg, "hosting", None), "base_path", "") or ""
    return f"{'https' if cfg.api_tls else 'http'}://127.0.0.1:{port}{base}{path}"


def acquire_lock(state_dir):
    """mode proxy: one router per state folder (a host's overlapping restart would start a second one). Returns the
    open lock file to keep for the process's lifetime, or a Problem 409 naming the folder."""
    path = os.path.join(state_dir, LOCK_NAME)
    fh = open(path, "a+b")
    try:
        if sys.platform == "win32":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:  # exception-ok: the OS reports a lock held by another process only by failing the call
        fh.close()
        return conflict(f"another router already runs on the state folder {state_dir} ({LOCK_NAME} is locked)")
    return fh


def install_stop_handlers(loop, stop, sig=None):
    """Where the event loop has no signal handlers (Windows), console stop events (Ctrl+C, Ctrl+Break) set the stop
    event, so the closing steps run (tunnels closed, registry, usage and metrics saved). Returns the signal names."""
    import signal as signal_module
    sig = sig or signal_module
    names = [n for n in ("SIGINT", "SIGBREAK") if hasattr(sig, n)]
    for n in names:
        sig.signal(getattr(sig, n), lambda *_: loop.call_soon_threadsafe(stop.set))
    return names
