#!/usr/bin/env python3
"""Self-test (ADR-0153, TM-01/TM-02/TM-03): the router behind a reverse proxy on one loopback port.

router.hosting.mode proxy: one loopback listener, the API at the root and the control app under a prefix with its own
middlewares; every address-based check (IP identities, admin networks, enrollment networks, the login failure counter)
uses the address from the forwarded header, but only when the socket peer is a trusted proxy and only the right-most
address that is no trusted proxy. The configuration refuses what would weaken a check behind a local proxy; one router
per state folder; console stop events end the router on Windows. Rejected cases first. Synthetic documentation
addresses only; no network.
"""
import asyncio
import base64
import copy
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import yaml
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from multidict import CIMultiDict

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "router"))
from skirnir_router import app, auth, config, hosting, posture, registry, state, values  # noqa: E402
from skirnir_router.outcome import failed  # noqa: E402

EXAMPLE = os.path.join(HERE, "..", "router", "config.example.yaml")
PASSWORD = "synthetic-admin-password"
PROXY = hosting.Hosting(hosting.PROXY, "127.0.0.1:18434", "/control",
                        (values.ip_network("127.0.0.1/32", "t"), values.ip_network("::1/128", "t"),
                         values.ip_network("198.51.100.128/25", "t")), "X-Forwarded-For")


class Request:
    def __init__(self, path, remote, *, method="GET", headers=None):
        self.path, self.remote, self.method = path, remote, method
        self.headers = CIMultiDict(headers or {})


def via_proxy(path, forwarded, **kw):
    headers = {**kw.pop("headers", {}), **({"X-Forwarded-For": forwarded} if forwarded is not None else {})}
    return Request(path, "127.0.0.1", headers=headers, **kw)


class Isolated(unittest.TestCase):
    def setUp(self):
        self.previous = state.CFG
        for table in (auth._BASIC_OK, auth._BASIC_FAIL, auth._BASIC_SRC):
            table.clear()

    def tearDown(self):
        state.CFG = self.previous
        for table in (auth._BASIC_OK, auth._BASIC_FAIL, auth._BASIC_SRC):
            table.clear()


class ClientAddressTests(Isolated):
    def use(self, h):
        state.CFG = SimpleNamespace(hosting=h)

    def test_a_header_from_a_peer_that_is_no_trusted_proxy_is_ignored(self):
        self.use(PROXY)
        req = Request("/api/tags", "203.0.113.9", headers={"X-Forwarded-For": "192.0.2.9"})
        self.assertEqual(hosting.client_address(req), "203.0.113.9")
        self.assertFalse(hosting.forwarded(req))
        self.use(hosting.STANDALONE_HOSTING)
        self.assertEqual(hosting.client_address(via_proxy("/api/tags", "192.0.2.9")), "127.0.0.1",
                         "standalone: the socket peer, header ignored, as before")

    def test_a_spoofed_left_most_address_does_not_win(self):
        self.use(PROXY)
        self.assertEqual(hosting.client_address(via_proxy("/", "192.0.2.9, 203.0.113.9")), "203.0.113.9")
        self.assertEqual(hosting.client_address(via_proxy("/", "192.0.2.9, 203.0.113.9, 198.51.100.200")), "203.0.113.9",
                         "trusted proxies in the chain are skipped from the right")
        two_lines = Request("/", "127.0.0.1", headers=CIMultiDict([("X-Forwarded-For", "192.0.2.9"),
                                                                   ("X-Forwarded-For", "203.0.113.9")]))
        self.assertEqual(hosting.client_address(two_lines), "203.0.113.9", "a repeated header is one list")

    def test_no_usable_address_is_no_address(self):
        self.use(PROXY)
        for forwarded in (None, "", "unknown", "_hidden", "proxy.example.org", "192.0.2.0/24", "127.0.0.1",
                          "198.51.100.201, 127.0.0.1", "203.0.113.9, garbage", "203.0.113.9:99999", "203.0.113.9:",
                          "[203.0.113.9", "2001:db8::1:4711]", "203.0.113.9:4711:1", "[127.0.0.1]:4711"):
            with self.subTest(forwarded=forwarded):
                self.assertEqual(hosting.client_address(via_proxy("/", forwarded)), "",
                                 "fail closed: no IP identity, outside every network list")
        self.assertEqual(hosting.client_address(via_proxy("/", "2001:db8::7")), "2001:db8::7")

    def test_an_entry_with_a_port_counts_as_its_address(self):
        # ADR-0155: IIS (ARR includePortInXForwardedFor, the ASP.NET Core Module) writes the client's port
        self.use(PROXY)
        for forwarded, address in (("203.0.113.9:4711", "203.0.113.9"), ("[2001:db8::1]:4711", "2001:db8::1"),
                                   ("[2001:db8::1]", "2001:db8::1"), ("[2001:DB8::1]:443", "2001:db8::1"),
                                   ("192.0.2.9:1, 203.0.113.9:52786", "203.0.113.9"),
                                   ("203.0.113.9:52786, 127.0.0.1:61000", "203.0.113.9")):
            with self.subTest(forwarded=forwarded):
                self.assertEqual(hosting.client_address(via_proxy("/", forwarded)), address)
        self.assertTrue(hosting.forwarded(via_proxy("/", "203.0.113.9")))
        self.assertFalse(hosting.forwarded(via_proxy("/", None)))

    def test_the_control_path_loses_its_prefix_only_behind_a_proxy(self):
        self.use(PROXY)
        self.assertEqual(hosting.control_path(Request("/control/admin/state", "127.0.0.1")), "/admin/state")
        self.assertEqual(hosting.control_path(Request("/control", "127.0.0.1")), "")
        self.assertEqual(hosting.control_path(Request("/controlx/admin", "127.0.0.1")), "/controlx/admin")
        self.assertFalse(hosting.in_control(Request("/api/tags", "127.0.0.1")))
        self.use(hosting.STANDALONE_HOSTING)
        self.assertEqual(hosting.control_path(Request("/control/admin/state", "127.0.0.1")), "/control/admin/state")


class ControlMiddlewareTests(Isolated):
    @classmethod
    def setUpClass(cls):
        cls.stored = auth.hash_password(PASSWORD)
        cls.login = {"Authorization": "Basic " + base64.b64encode(f"operator:{PASSWORD}".encode()).decode()}

    def configure(self, *networks):
        state.CFG = SimpleNamespace(hosting=PROXY, control_users={"operator": self.stored}, control_listen=PROXY.listen,
                                    control_open_loopback=False, admin_networks=[values.ip_network(n, "t") for n in networks])

    def call(self, request):
        handler = AsyncMock(return_value="allowed")
        result = asyncio.run(auth.basic_auth_middleware(request, handler))
        return (result if result == "allowed" else result.status), handler.await_count

    def test_admin_networks_see_the_forwarded_client_not_the_proxy(self):
        self.configure("192.0.2.0/24")
        self.assertEqual(self.call(via_proxy("/control/admin/state", "203.0.113.9", headers=self.login)), (403, 0),
                         "outside: refused before the login, although the peer is loopback")
        self.assertEqual(self.call(via_proxy("/control/admin/state", "192.0.2.9, 203.0.113.9", headers=self.login)),
                         (403, 0), "a spoofed inside address on the left does not pass")
        self.assertEqual(self.call(via_proxy("/control/admin/state", None, headers=self.login)), (403, 0),
                         "a proxied request without the header has no address")
        self.assertEqual(self.call(via_proxy("/control/admin/state", "192.0.2.9")), (401, 0), "inside: the login decides")
        self.assertEqual(self.call(via_proxy("/control/admin/state", "192.0.2.9", headers=self.login)), ("allowed", 1))

    def test_the_agents_paths_keep_their_own_checks_under_the_prefix(self):
        self.configure("192.0.2.0/24")
        for path in ("/control/v1/tunnel", "/control/v1/agent/binary/skirnir-agent.exe", "/control/v1/heartbeat/n"):
            with self.subTest(path=path):
                self.assertEqual(self.call(via_proxy(path, "203.0.113.9")), ("allowed", 1))

    def test_login_failures_are_counted_per_client_behind_one_proxy(self):
        self.configure()

        def wrong(i):   # a different wrong password each time: a repeated one is answered from the verification cache
            return {"Authorization": "Basic " + base64.b64encode(f"operator:wrong-{i}".encode()).decode()}
        for i in range(auth.BASIC_FAIL_MAX):
            self.assertEqual(self.call(via_proxy("/control/admin/state", "203.0.113.9", headers=wrong(i)))[0], 401)
        self.assertEqual(self.call(via_proxy("/control/admin/state", "203.0.113.9", headers=wrong(99)))[0], 429)
        self.assertEqual(self.call(via_proxy("/control/admin/state", "198.51.100.7", headers=self.login)),
                         ("allowed", 1), "another client behind the same proxy is not locked out")

    def test_the_csrf_guard_applies_under_the_prefix(self):
        self.configure()
        put = via_proxy("/control/admin/config", "198.51.100.7", method="PUT", headers=self.login)
        self.assertEqual(self.call(put), (403, 0))
        put.headers["X-Skirnir-UI"] = "1"
        self.assertEqual(self.call(put), ("allowed", 1))


class ApiIdentityTests(Isolated):
    def configure(self, clients):
        state.CFG = SimpleNamespace(hosting=PROXY, client_auth={"mode": "enforce", "clients": clients})

    def test_an_ip_identity_uses_the_forwarded_address(self):
        self.configure({"tei": {"ip": ["203.0.113.9"], "inference": False}})
        self.assertEqual(auth.resolve_client(via_proxy("/info", "203.0.113.9")), ("tei", "ip"))
        self.assertEqual(auth.resolve_client(via_proxy("/info", "203.0.113.9, 198.51.100.7")), (None, None),
                         "the client's own entry on the left identifies nobody")

    def test_a_forwarded_request_never_gets_the_internal_identity(self):
        self.configure({})
        previous, state.INTERNAL_TOKEN = state.INTERNAL_TOKEN, "synthetic-internal-token"
        try:
            bearer = {"Authorization": "Bearer synthetic-internal-token"}
            self.assertEqual(auth.resolve_client(via_proxy("/api/chat", "203.0.113.9", headers=bearer)), (None, "bad_token"))
            self.assertEqual(auth.resolve_client(Request("/api/chat", "127.0.0.1", headers=bearer)),
                             (state.INTERNAL_CLIENT, "internal"), "the UI's direct self-call keeps it")
        finally:
            state.INTERNAL_TOKEN = previous

    def test_client_authentication_lets_the_control_app_through(self):
        self.configure({})
        handler = AsyncMock(return_value="allowed")
        self.assertEqual(asyncio.run(auth.client_auth_middleware(via_proxy("/control/admin/state", "203.0.113.9"), handler)),
                         "allowed", "the control app's own login applies there")
        result = asyncio.run(auth.client_auth_middleware(via_proxy("/api/tags", "203.0.113.9"), AsyncMock()))
        self.assertEqual(result.status, 401, "the API still requires an identity")


class EnrollmentTests(Isolated):
    def test_enrollment_networks_see_the_forwarded_agent(self):
        state.CFG = SimpleNamespace(hosting=PROXY, agent_enrollment_networks=[values.ip_network("192.0.2.0/24", "t")])
        previous, state.REG = state.REG, SimpleNamespace(nodes={})
        try:
            refused = registry.enrollment_denial("f" * 64, hosting.client_address(via_proxy("/control/v1/tunnel", "203.0.113.9")))
            self.assertIn("outside router.agent_enrollment_networks", refused)
            refused = registry.enrollment_denial("f" * 64, hosting.client_address(via_proxy("/control/v1/tunnel", None)))
            self.assertIn("an unknown address", refused, "no header: no address, refused")
        finally:
            state.REG = previous


def load(edit, environ=None):
    raw = copy.deepcopy(config.load_yaml(EXAMPLE))
    r = raw["router"]
    r.pop("control_tls", None)
    r["api_tls"] = False   # TLS belongs to the proxy
    r["hosting"] = {"mode": "proxy", "listen": "127.0.0.1:18434", "trusted_proxies": ["127.0.0.1/32", "::1/128"]}
    edit(raw)
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "config.yaml")
        with open(path, "w", encoding="utf-8") as f:
            yaml.safe_dump(raw, f)
        if environ is None:
            return config.Config.load(path, use_overrides=False)
        saved = {k: os.environ.get(k) for k in environ}
        os.environ.update(environ)
        try:
            return config.Config.load(path, use_overrides=False)
        finally:
            for k, v in saved.items():
                os.environ.pop(k) if v is None else os.environ.__setitem__(k, v)


class ConfigurationTests(unittest.TestCase):
    def refused(self, edit, fragment):
        problem = load(edit)
        self.assertTrue(failed(problem), f"refused: {fragment}")
        self.assertIn(fragment, problem.message)

    def test_what_would_weaken_a_check_behind_a_proxy_is_refused(self):
        def set_hosting(**kw):
            return lambda raw: raw["router"]["hosting"].update(kw)
        self.refused(set_hosting(listen="0.0.0.0:18434"), "literal loopback")
        self.refused(set_hosting(listen="localhost:18434"), "literal loopback")
        self.refused(set_hosting(listen="127.0.0.1:0"), "port 1-65535")
        self.refused(set_hosting(trusted_proxies=[]), "trusted_proxies")
        self.refused(set_hosting(trusted_proxies=["not-a-network"]), "not an IP network")
        for prefix in ("/api", "/v1", "/rerank", "/info", "control", "/control/x", "/", "/Control"):
            with self.subTest(prefix=prefix):
                self.refused(set_hosting(control_prefix=prefix), "control_prefix")
        self.refused(set_hosting(client_address_header="X-Forwarded-For: x"), "client_address_header")
        self.refused(set_hosting(mode="reverse"), "router.hosting.mode")
        self.refused(lambda raw: raw["router"]["hosting"].update(mode="standalone"), "applies only with mode: proxy")
        self.refused(lambda raw: raw["router"].update(api_tls=True), "TLS belongs to the proxy")
        self.refused(lambda raw: raw["router"].update(control_tls={"cert": "c.pem", "key": "k.pem"}), "TLS belongs to the proxy")
        self.refused(lambda raw: raw["router"]["control_auth"].update(users={}, allow_unauthenticated_loopback=True),
                     "allow_unauthenticated_loopback")
        self.refused(lambda raw: raw["router"]["control_auth"].update(users={}), "needs router.control_auth.users")
        for ip in ("127.0.0.1", "::1"):
            with self.subTest(ip=ip):
                self.refused(lambda raw, ip=ip: raw["router"]["client_auth"]["clients"].update(local={"ip": [ip]}),
                             "identifies no client")
        problem = load(lambda raw: raw["router"]["hosting"].update(listen_env="SKIRNIR_TEST_PORT"),
                       environ={"SKIRNIR_TEST_PORT": "not-a-port"})
        self.assertTrue(failed(problem))
        self.assertIn("SKIRNIR_TEST_PORT", problem.message)

    def test_a_proxy_configuration_loads(self):
        cfg = load(lambda raw: raw["router"].update(admin_networks=["192.0.2.0/24"]))
        self.assertFalse(failed(cfg), getattr(cfg, "message", ""))
        self.assertEqual((cfg.listen, cfg.control_listen, cfg.hosting.control_prefix), ("127.0.0.1:18434",) * 2 + ("/control",),
                         "self-calls reach the one listener; admin networks need no loopback entry behind a proxy")
        self.assertEqual(cfg.hosting.client_address_header, "X-Forwarded-For")
        cfg = load(lambda raw: raw["router"]["hosting"].update(listen="::1:18434", listen_env="SKIRNIR_TEST_PORT"),
                   environ={"SKIRNIR_TEST_PORT": "28434"})
        self.assertEqual(cfg.hosting.listen, "::1:28434", "the hosting module's port wins")
        self.assertEqual(load(lambda raw: raw["router"].pop("hosting")).hosting, hosting.STANDALONE_HOSTING, "absent: standalone")

    @unittest.skipUnless(sys.platform == "win32", "a drive path is absolute only on Windows")
    def test_a_windows_state_folder_is_absolute(self):
        cfg = load(lambda raw: raw["router"].update(state_dir="D:\\skirnir\\state"))
        self.assertFalse(failed(cfg), getattr(cfg, "message", ""))


class AppTests(unittest.TestCase):
    def setUp(self):
        self.previous = state.CFG
        state.CFG = load(lambda raw: None)

    def tearDown(self):
        state.CFG = self.previous

    def test_one_app_with_the_control_app_under_the_prefix(self):
        async def build():
            api, ctl = app.build_apps()
            api_routes = {r.resource.canonical for r in api.router.routes() if r.resource is not None}
            both = app.mount(api, ctl)
            self.assertFalse(failed(both))
            both.freeze()
            ctl_routes = {r.resource.canonical for r in ctl.router.routes() if r.resource is not None}
            found = {}
            for path in ("/control/v1/tunnel", "/v1/tunnel", "/control/admin/state", "/admin/state", "/control/api/tags",
                         "/control/../admin/state", "/control/v1/../admin/state", "/control%2Fadmin/state",
                         "/control/v1/%2e%2e/admin/state", "/control", "/control/"):
                info = await both.router.resolve(make_mocked_request("GET", path, app=both))
                found[path] = info.http_exception.status if info.http_exception else info.handler
            return api_routes, ctl_routes, found
        api_routes, ctl_routes, found = asyncio.run(build())
        self.assertTrue(all(p.startswith("/control/") or p == "/control" for p in ctl_routes), sorted(ctl_routes))
        self.assertFalse([p for p in api_routes if p.startswith("/control/")], "no API route under the prefix")
        self.assertIs(found["/control/v1/tunnel"], registry.handle_tunnel_v2)
        self.assertIsNot(found["/v1/tunnel"], registry.handle_tunnel_v2, "the tunnel is not at the root any more")
        self.assertEqual(found["/control/admin/state"].__name__, "handle_state")
        for path in ("/admin/state", "/control/api/tags", "/control/../admin/state", "/control/v1/../admin/state",
                     "/control%2Fadmin/state", "/control/v1/%2e%2e/admin/state"):
            with self.subTest(path=path):
                outcome = found[path]
                self.assertTrue(outcome in (404, 405) or getattr(outcome, "__name__", "") == "handle_oa_unknown",
                                f"{path} reaches {outcome}, no admin handler")
        self.assertEqual(found["/control/"].__name__, "handle_ui")
        self.assertEqual(found["/control"].__name__, "to_control_root")

    def test_an_api_route_under_the_prefix_is_refused(self):
        api, ctl = app.build_apps()
        api.router.add_get("/control/x", AsyncMock())
        problem = app.mount(api, ctl)
        self.assertTrue(failed(problem))
        self.assertIn("also an API path", problem.message)


class BasePathTests(unittest.TestCase):
    """ADR-0157: the proxy publishes the router under a path (an IIS application such as /skirnir/dev) and forwards it."""
    BASE = "/skirnir/dev"

    def setUp(self):
        self.previous = state.CFG
        state.CFG = load(lambda raw: raw["router"]["hosting"].update(base_path=self.BASE))
        self.assertFalse(failed(state.CFG), getattr(state.CFG, "message", ""))

    def tearDown(self):
        state.CFG = self.previous

    def test_invalid_base_paths_are_refused(self):
        for bad in ("skirnir", "/Skirnir", "/skirnir/", "/a//b", "/a/b/c/d/e", "/a b", 5, "/../x"):
            with self.subTest(bad=bad):
                problem = load(lambda raw, bad=bad: raw["router"]["hosting"].update(base_path=bad))
                self.assertTrue(failed(problem))
                self.assertIn("base_path", problem.message)
        problem = load(lambda raw: raw["router"].update(hosting={"mode": "standalone", "base_path": "/x"}))
        self.assertIn("applies only with mode: proxy", problem.message)
        self.assertEqual(load(lambda raw: None).hosting.base_path, "", "absent: the host root, as before")

    def test_the_path_the_routes_see(self):
        for path, app_path, control in (("/skirnir/dev/api/tags", "/api/tags", False), ("/skirnir/dev", "/", False),
                                        ("/skirnir/dev/control/admin/state", "/control/admin/state", True),
                                        ("/skirnir/devx/api/tags", "/skirnir/devx/api/tags", False),
                                        ("/api/tags", "/api/tags", False)):
            with self.subTest(path=path):
                request = Request(path, "127.0.0.1")
                self.assertEqual(hosting.app_path(request), app_path)
                self.assertEqual(hosting.in_control(request), control)
        self.assertEqual(hosting.control_path(Request("/skirnir/dev/control/v1/tunnel", "127.0.0.1")), "/v1/tunnel",
                         "the admin networks' /v1/ exemption keeps working under the base path")
        self.assertEqual(hosting.self_url("/api/chat"), "http://127.0.0.1:18434/skirnir/dev/api/chat")

    def test_health_check_and_identity_under_the_base_path(self):
        state.CFG.client_auth["mode"] = "enforce"
        handler = AsyncMock(return_value="allowed")
        self.assertEqual(asyncio.run(auth.client_auth_middleware(via_proxy(self.BASE + "/api/version", "203.0.113.9"), handler)),
                         "allowed", "/api/version stays exempt for health checks")
        result = asyncio.run(auth.client_auth_middleware(via_proxy(self.BASE + "/api/tags", "203.0.113.9"), AsyncMock()))
        self.assertEqual(result.status, 401)
        result = asyncio.run(auth.client_auth_middleware(via_proxy(self.BASE + "/v1/models", "203.0.113.9"), AsyncMock()))
        self.assertEqual(result.content_type, "application/json")
        self.assertIn(b'"error"', result.body, "the OpenAI error format is chosen from the path without the base")

    def test_everything_is_mounted_under_the_base_path(self):
        async def build():
            api, ctl = app.build_apps()
            root = app.mount(api, ctl)
            self.assertFalse(failed(root))
            root.freeze()
            found = {}
            for path in (self.BASE + "/api/tags", self.BASE + "/control/v1/tunnel", self.BASE + "/control/",
                         self.BASE + "/control", "/api/tags", "/control/v1/tunnel", "/skirnir/devx/api/tags"):
                info = await root.router.resolve(make_mocked_request("GET", path, app=root))
                found[path] = info.http_exception.status if info.http_exception else info.handler
            redirect = await found[self.BASE + "/control"](make_mocked_request("GET", self.BASE + "/control", app=root))
            return found, redirect
        found, redirect = asyncio.run(build())
        self.assertEqual(found[self.BASE + "/api/tags"].__name__, "handle_tags")
        self.assertIs(found[self.BASE + "/control/v1/tunnel"], registry.handle_tunnel_v2)
        self.assertEqual(found[self.BASE + "/control/"].__name__, "handle_ui")
        self.assertEqual(redirect.headers["Location"], self.BASE + "/control/", "the redirect keeps the base path")
        for path in ("/api/tags", "/control/v1/tunnel", "/skirnir/devx/api/tags"):
            with self.subTest(path=path):
                self.assertEqual(found[path], 404, "nothing answers outside the base path")

    def test_the_api_body_limit_holds_under_the_base_path(self):
        # aiohttp sizes a request by the top-level application, here the root app.mount adds for the base path. With its
        # default of 1 MiB an inference with an image (read_json) came back as invalid JSON behind the proxy.
        async def send(size):
            api, ctl = web.Application(client_max_size=app.API_BODY_LIMIT), web.Application()

            async def probe(request):
                return web.json_response({"bytes": len(await request.read())})

            api.router.add_post("/probe", probe)
            root = app.mount(api, ctl)
            self.assertFalse(failed(root))
            async with TestClient(TestServer(root)) as client:
                response = await client.post(self.BASE + "/probe", data=b"x" * size)
                return response.status, (await response.json() if response.status == 200 else None)
        self.assertEqual(asyncio.run(send(2 * 1024 * 1024)), (200, {"bytes": 2 * 1024 * 1024}))
        self.assertEqual(asyncio.run(send(app.API_BODY_LIMIT + 1))[0], 413, "the API's own limit still applies")


class ProcessTests(unittest.TestCase):
    def test_one_router_per_state_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = hosting.acquire_lock(tmp)
            self.assertFalse(failed(first))
            second = hosting.acquire_lock(tmp)
            self.assertTrue(failed(second), "a second router on the same folder is refused")
            self.assertEqual(second.status, 409)
            first.close()
            third = hosting.acquire_lock(tmp)
            self.assertFalse(failed(third), "after the first one ended, a new one starts")
            third.close()

    def test_console_stop_events_run_the_closing_steps(self):
        installed = {}
        fake = SimpleNamespace(SIGINT=2, SIGBREAK=21, signal=lambda sig, handler: installed.__setitem__(sig, handler))

        async def run():
            stop = asyncio.Event()
            names = hosting.install_stop_handlers(asyncio.get_running_loop(), stop, sig=fake)
            installed[21](21, None)   # what Windows delivers for Ctrl+Break
            await asyncio.wait_for(stop.wait(), timeout=2)
            return names
        self.assertEqual(asyncio.run(run()), ["SIGINT", "SIGBREAK"])


class PostureTests(unittest.TestCase):
    def test_the_report_names_tls_at_the_proxy(self):
        cfg = load(lambda raw: None)
        found = {f.code: f for f in posture.findings(cfg, {})}
        self.assertEqual(found["tls_terminated_by_proxy"].severity, "info")
        self.assertIn("127.0.0.1/32", found["tls_terminated_by_proxy"].text)
        self.assertNotIn("api_without_tls", found, "TLS belongs to the proxy there")
        self.assertIn("admin_from_any_network", found, "the listener is loopback, but the proxy publishes the admin part")
        segmented = load(lambda raw: raw["router"].update(admin_networks=["192.0.2.0/24"]))
        self.assertNotIn("admin_from_any_network", {f.code for f in posture.findings(segmented, {})})
        standalone = load(lambda raw: raw["router"].pop("hosting"))
        self.assertNotIn("tls_terminated_by_proxy", {f.code for f in posture.findings(standalone, {})})


if __name__ == "__main__":
    unittest.main(verbosity=1)
