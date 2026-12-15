#!/usr/bin/env python3
"""Self-test (TM-18; ADR-0207, ADR-0208, ADR-0209): the router's TLS links prefer a hybrid post-quantum key exchange.

Real TLS handshakes in memory (ssl.MemoryBIO, no network, a synthetic certificate for router.example.net) between the
router's listener context (tls_policy.server_context) and client contexts:

- hybrid_preferred serves a default client with X25519MLKEM768 where the runtime has ML-KEM (OpenSSL 3.5) and a client
  without a hybrid group with a classical one (fallback);
- hybrid_required refuses a classical client and a TLS 1.2 client and serves a hybrid one; the outgoing contexts the
  router's HTTP client builds (aiohttp) offer the hybrid group;
- runtimes without ML-KEM or without ssl.SSLContext.set_groups (Python before 3.15) are refused hybrid_required at start
  with the state and the next step, decided from stand-in ssl modules for every combination;
- the configuration key router.control_tls.key_exchange, the posture findings tls_key_exchange_classical,
  tls_key_exchange_at_proxy and tunnel_key_exchange_classical, the agent's fact on the node, and `router.py` refusing
  to start with hybrid_required on a runtime that cannot honour it.

Which branch the handshakes exercise depends on the Python running the test: CI's router job (Python 3.11, OpenSSL 3.0)
the classical one, the container job (the router image: Python 3.15, OpenSSL 3.5) the hybrid one, where
`test_image_runtime_can_require_hybrid` makes sure nothing is skipped. Synthetic values only."""
import copy
import datetime
import os
import ssl
import subprocess
import sys
import tempfile
import time
import unittest

import yaml
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "router"))
import aiohttp.connector  # noqa: E402
from skirnir_router import config, nodes, poll, posture, registry, state, tls_policy  # noqa: E402
from skirnir_router.outcome import failed  # noqa: E402

EXAMPLE = os.path.join(HERE, "..", "router", "config.example.yaml")
ROUTER = os.path.join(HERE, "..", "router", "router.py")
NAME = "router.example.net"
RUNTIME = tls_policy.support()


def make_cert(folder):
    """A self-signed P-256 certificate for NAME, as PEM files; returns (cert, key)."""
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, NAME)])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(NAME)]), critical=False)
            .sign(key, hashes.SHA256()))
    cert_path, key_path = os.path.join(folder, "cert.pem"), os.path.join(folder, "key.pem")
    with open(cert_path, "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    with open(key_path, "wb") as f:
        f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return cert_path, key_path


def client(cafile, classical=False, tls12=False):
    """A verifying client context like the router's own outgoing ones; classical: offers prime256v1 only (works on every
    Python through set_ecdh_curve); tls12: TLS 1.2 at most."""
    ctx = ssl.create_default_context(cafile=cafile)
    if classical:
        ctx.set_ecdh_curve("prime256v1")
    if tls12:
        ctx.maximum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def handshake(server_ctx, client_ctx):
    """Handshake both contexts in memory. Returns (True, server_group, client_group) or (False, reason, None); a group is
    None where this Python cannot name it (before 3.15)."""
    s_in, s_out, c_in, c_out = ssl.MemoryBIO(), ssl.MemoryBIO(), ssl.MemoryBIO(), ssl.MemoryBIO()
    srv = server_ctx.wrap_bio(s_in, s_out, server_side=True)
    cli = client_ctx.wrap_bio(c_in, c_out, server_hostname=NAME)
    done = {"srv": False, "cli": False}
    for _ in range(20):
        for side, obj in (("cli", cli), ("srv", srv)):
            if not done[side]:
                try:
                    obj.do_handshake()
                    done[side] = True
                except (ssl.SSLWantReadError, ssl.SSLWantWriteError):   # more bytes from the other side needed
                    pass
                except ssl.SSLError as e:   # the refusal under test: an alert in the handshake
                    return False, e.reason, None
        s_in.write(c_out.read())
        c_in.write(s_out.read())
        if all(done.values()):
            group = getattr(srv, "group", None)
            return True, group() if group else None, cli.group() if group else None
    return False, "no progress", None


class StandIn:
    """A stand-in ssl module: version, and the Python-3.15 attributes only when `py315`."""

    def __init__(self, version, info, py315, groups=()):
        self.OPENSSL_VERSION, self.OPENSSL_VERSION_INFO = version, info
        self.PROTOCOL_TLS_CLIENT = 16
        ctx = {"__init__": lambda s, proto: None}
        sock = {}
        if py315:
            ctx.update(set_groups=lambda s, g: None, get_groups=lambda s, include_aliases=False: list(groups))
            sock["group"] = lambda s: None
        self.SSLContext = type("SSLContext", (), ctx)
        self.SSLSocket = type("SSLSocket", (), sock)


OPENSSL_30 = ("OpenSSL 3.0.13 30 Jan 2024", (3, 0, 0, 13, 0))
OPENSSL_35 = ("OpenSSL 3.5.9 29 Sep 2026", (3, 5, 0, 9, 0))
WITH_MLKEM = ("secp256r1", "X25519", "X25519MLKEM768", "SecP256r1MLKEM768", "SecP384r1MLKEM1024")


class SupportTests(unittest.TestCase):
    def test_runtime_matrix(self):
        cases = [
            ("OpenSSL 3.0 (Debian 12, Ubuntu 24.04)", StandIn(*OPENSSL_30, py315=False), (False, False, False)),
            ("OpenSSL 3.0 with Python 3.15", StandIn(*OPENSSL_30, py315=True, groups=("X25519",)), (False, True, True)),
            ("OpenSSL 3.5, Python 3.13 (Debian 13)", StandIn(*OPENSSL_35, py315=False), (True, False, False)),
            ("OpenSSL 3.5, Python 3.15 (router image)", StandIn(*OPENSSL_35, py315=True, groups=WITH_MLKEM), (True, True, True)),
            ("OpenSSL 3.5 built without ML-KEM", StandIn(*OPENSSL_35, py315=True, groups=("X25519", "secp256r1")),
             (False, True, True)),
            ("LibreSSL", StandIn("LibreSSL 4.1.0", (4, 1, 0, 0, 0), py315=False), (False, False, False)),
        ]
        for label, module, want in cases:
            sup = tls_policy.support(module, python="3.x")
            self.assertEqual((sup.hybrid, sup.settable, sup.observable), want, label)
            self.assertIn(module.OPENSSL_VERSION, sup.runtime())

    def test_refusal_names_state_and_next_step(self):
        classical = tls_policy.support(StandIn(*OPENSSL_30, py315=False), python="3.12.3")
        unsettable = tls_policy.support(StandIn(*OPENSSL_35, py315=False), python="3.13.5")
        full = tls_policy.support(StandIn(*OPENSSL_35, py315=True, groups=WITH_MLKEM), python="3.15.2")
        for sup in (classical, unsettable, full):
            self.assertIsNone(tls_policy.refusal("hybrid_preferred", sup))
        msg = tls_policy.refusal("hybrid_required", classical)
        self.assertIn("OpenSSL 3.5", msg)
        self.assertIn("Python 3.12.3 with OpenSSL 3.0.13", msg)
        self.assertIn("hybrid_preferred", msg)
        msg = tls_policy.refusal("hybrid_required", unsettable)
        self.assertIn("Python 3.15", msg)
        self.assertIn("set_groups", msg)
        self.assertIsNone(tls_policy.refusal("hybrid_required", full))

    def test_describe(self):
        self.assertIn("classical only", tls_policy.describe(tls_policy.support(StandIn(*OPENSSL_30, py315=False))))
        line = tls_policy.describe(tls_policy.support(StandIn(*OPENSSL_35, py315=False)))
        self.assertIn("X25519MLKEM768 preferred", line)
        self.assertIn("cannot require it", line)

    def test_image_runtime_can_require_hybrid(self):
        """Where Python and OpenSSL are new enough (the router image), nothing below may be skipped."""
        if sys.version_info >= (3, 15) and ssl.OPENSSL_VERSION.startswith("OpenSSL ") \
                and ssl.OPENSSL_VERSION_INFO[:3] >= tls_policy.OPENSSL_WITH_MLKEM:
            self.assertTrue(RUNTIME.hybrid and RUNTIME.settable and RUNTIME.observable, RUNTIME)
            self.assertIsNone(tls_policy.refusal("hybrid_required", RUNTIME))
        print(f"runtime: {tls_policy.describe(RUNTIME)}")


class HandshakeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.cert, cls.key = make_cert(cls.tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_preferred_serves_default_client(self):
        ok, server_group, client_group = handshake(tls_policy.server_context(self.cert, self.key), client(self.cert))
        self.assertTrue(ok, server_group)
        if RUNTIME.observable:
            self.assertEqual(server_group, client_group)
            self.assertEqual(server_group == tls_policy.HYBRID_GROUPS[0], RUNTIME.hybrid, server_group)

    def test_preferred_falls_back_for_classical_client(self):
        ok, server_group, _ = handshake(tls_policy.server_context(self.cert, self.key), client(self.cert, classical=True))
        self.assertTrue(ok, server_group)
        if RUNTIME.observable:
            self.assertFalse(tls_policy.is_post_quantum(server_group), server_group)
        ok, reason, _ = handshake(tls_policy.server_context(self.cert, self.key), client(self.cert, tls12=True))
        self.assertTrue(ok, f"hybrid_preferred keeps serving TLS 1.2 clients: {reason}")

    def test_required_refuses_classical_and_tls12_clients(self):
        if tls_policy.refusal("hybrid_required", RUNTIME):
            self.skipTest(f"{RUNTIME.runtime()} cannot require it; the refusal at start is tested in StartTests")
        required = tls_policy.server_context(self.cert, self.key, "hybrid_required")
        ok, reason, _ = handshake(required, client(self.cert, classical=True))
        self.assertFalse(ok, "a client without a hybrid group must be refused")
        ok, reason, _ = handshake(required, client(self.cert, tls12=True))
        self.assertFalse(ok, "a TLS 1.2 client must be refused: the hybrid groups exist in TLS 1.3 only")
        ok, server_group, _ = handshake(required, client(self.cert))
        self.assertTrue(ok, server_group)
        self.assertEqual(server_group, tls_policy.HYBRID_GROUPS[0])

    def test_outgoing_contexts_offer_hybrid(self):
        """aiohttp's own contexts (verified, and unverified with a pinned fingerprint for a node's TLS proxy) write no
        group list, so they offer what OpenSSL offers: a hybrid-only listener accepts them where the runtime has ML-KEM."""
        if tls_policy.refusal("hybrid_required", RUNTIME):
            self.skipTest(f"{RUNTIME.runtime()} cannot restrict a listener to the hybrid groups")
        required = tls_policy.server_context(self.cert, self.key, "hybrid_required")
        verified = aiohttp.connector._make_ssl_context(True)
        verified.load_verify_locations(self.cert)
        for label, ctx in (("verified", verified), ("unverified", aiohttp.connector._make_ssl_context(False))):
            ok, server_group, _ = handshake(required, ctx)
            self.assertTrue(ok, f"{label}: {server_group}")
            self.assertEqual(server_group, tls_policy.HYBRID_GROUPS[0], label)


def raw_config(tls=None, proxied=False):
    raw = copy.deepcopy(config.load_yaml(EXAMPLE))
    r = raw["router"]
    if tls is not None:
        r["control_tls"] = tls
    if proxied:
        r["hosting"] = {"mode": "proxy", "listen": "127.0.0.1:11400", "trusted_proxies": ["127.0.0.1/32"]}
    return raw


def load(raw, folder):
    path = os.path.join(folder, "config.yaml")
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(raw, f)
    return config.Config.load(path, use_overrides=False)


class ConfigTests(unittest.TestCase):
    def test_key_exchange_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            cert = {"cert": "/etc/skirnir-router/certs/fullchain.pem", "key": "/etc/skirnir-router/certs/privkey.pem"}
            cfg = load(raw_config(cert), tmp)
            self.assertFalse(failed(cfg), getattr(cfg, "message", ""))
            self.assertEqual(cfg.control_tls_key_exchange, "hybrid_preferred", "absent = the previous behaviour")
            for mode in tls_policy.MODES:
                cfg = load(raw_config({**cert, "key_exchange": mode}), tmp)
                self.assertFalse(failed(cfg), getattr(cfg, "message", ""))
                self.assertEqual(cfg.control_tls_key_exchange, mode)
            for bad in ("pq", "X25519MLKEM768", True, ["hybrid_required"]):
                cfg = load(raw_config({**cert, "key_exchange": bad}), tmp)
                self.assertTrue(failed(cfg), bad)
                self.assertIn("router.control_tls.key_exchange must be one of", cfg.message)

    def test_required_needs_own_tls_listener(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load(raw_config({"key_exchange": "hybrid_required"}), tmp)
            self.assertTrue(failed(cfg))
            self.assertIn("needs control_tls.cert and control_tls.key", cfg.message)
            cert = {"cert": "/etc/skirnir-router/certs/fullchain.pem", "key": "/etc/skirnir-router/certs/privkey.pem"}
            raw = raw_config({**cert, "key_exchange": "hybrid_required"}, proxied=True)
            cfg = load(raw, tmp)
            self.assertTrue(failed(cfg), "behind a reverse proxy the router cannot require it")
            self.assertIn("reverse proxy", cfg.message)


def finding_codes(found):
    return {f.code: f for f in found}


class PostureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = load(raw_config(), self.tmp.name)
        self.assertFalse(failed(self.cfg))

    def tearDown(self):
        self.tmp.cleanup()

    def test_classical_runtime_is_a_finding(self):
        classical = tls_policy.support(StandIn(*OPENSSL_30, py315=False), python="3.12.3")
        f = finding_codes(posture.findings(self.cfg, environ={}, tls=classical))["tls_key_exchange_classical"]
        self.assertEqual((f.severity, f.risk), (posture.MEDIUM, "TM-18"))
        self.assertIn("Python 3.12.3 with OpenSSL 3.0.13", f.text)
        self.assertIn("OpenSSL 3.5", f.next_step)
        for sup in (tls_policy.support(StandIn(*OPENSSL_35, py315=False)), None):
            self.assertNotIn("tls_key_exchange_classical", finding_codes(posture.findings(self.cfg, environ={}, tls=sup)))
        lines, _ = posture.report(self.cfg, environ={}, tls=classical)
        self.assertTrue(any("tls_key_exchange_classical" in line for line in lines))

    def test_reverse_proxy_names_the_proxy(self):
        raw = raw_config(proxied=True)
        for key in ("control_tls", "api_tls"):   # behind a proxy TLS belongs to the proxy (ADR-0153)
            raw["router"].pop(key, None)
        proxied = load(raw, self.tmp.name)
        self.assertFalse(failed(proxied), getattr(proxied, "message", ""))
        sup = tls_policy.support(StandIn(*OPENSSL_35, py315=True, groups=WITH_MLKEM))
        f = finding_codes(posture.findings(proxied, environ={}, tls=sup))["tls_key_exchange_at_proxy"]
        self.assertEqual(f.severity, posture.INFO)
        self.assertNotIn("tls_key_exchange_at_proxy", finding_codes(posture.findings(self.cfg, environ={}, tls=sup)))

    def test_tunnel_key_exchange_node_finding(self):
        def found(group):
            return finding_codes(posture.node_findings(self.cfg, {"gpu-a": {"ollama_env": None, "models": [],
                                                                             "tunnel_key_exchange": group}}))
        for group in ("X25519", "CurveP384", "rsa"):
            f = found(group)["tunnel_key_exchange_classical"]
            self.assertEqual((f.severity, f.risk), (posture.MEDIUM, "TM-18"))
            self.assertIn(group, f.text)
        self.assertIn("without TLS", found("none")["tunnel_key_exchange_classical"].text)
        for group in (*tls_policy.HYBRID_GROUPS, "MLKEM1024", None, "", "X25519 (forged)", "<b>x</b>", 25519, "A" * 40):
            self.assertEqual(found(group), {}, group)


class NodeTests(unittest.TestCase):
    def test_agent_fact_reaches_the_node_view(self):
        with tempfile.TemporaryDirectory() as tmp:
            state.CFG = load(raw_config(), tmp)
            for reported, want in (("X25519MLKEM768", "X25519MLKEM768"), ("X25519", "X25519"), (None, None),
                                   ("X25519; rm -rf /", None)):
                facts = {"hostname": "gpu-a"} if reported is None else {"hostname": "gpu-a", "tunnel_key_exchange": reported}
                spec = registry.node_spec_from_entry({"name": "gpu-a", "facts": facts, "policy": {}})
                self.assertEqual(spec["tunnel_key_exchange"], want, reported)
                node = nodes.Node("gpu-a", spec)
                self.assertEqual(node.tunnel_key_exchange, want)
                self.assertEqual(node.snapshot(0)["tunnel_key_exchange"], want)
                node.apply_spec({**spec, "tunnel_key_exchange": "X25519"})
                self.assertEqual(node.tunnel_key_exchange, "X25519", "a new login's fact replaces the old one")


class HeartbeatTests(unittest.TestCase):
    """The node finding is logged once and shown in the node view, through the heartbeat path (poll.note_env_posture)."""

    def setUp(self):
        self.previous, self.real_evaluate = state.CFG, poll.evaluate
        self.tmp = tempfile.TemporaryDirectory()
        state.CFG = load(raw_config(), self.tmp.name)
        poll.evaluate = lambda node, now: None

    def tearDown(self):
        poll.evaluate, state.CFG = self.real_evaluate, self.previous
        self.tmp.cleanup()

    def test_classical_tunnel_logged_once_and_in_view(self):
        hb = {"gpu_util_pct": 0, "vram_total_mib": 32563, "vram_used_mib": 7200, "vram_free_mib": 25363}
        node = nodes.Node("synthetic-node", {"vram_total_gib": 31.8, "tunnel_key_exchange": "X25519"})
        now = time.time()
        with self.assertLogs("router", "INFO") as logs:
            for i in range(3):
                poll.apply_heartbeat(node, hb, now + i)
        lines = [r for r in logs.output if "tunnel_key_exchange_classical" in r]
        self.assertEqual(len(lines), 1, logs.output)
        self.assertIn("node synthetic-node's agent reports the classical key exchange X25519", lines[0])
        self.assertEqual([p["code"] for p in node.snapshot(now)["posture"]], ["tunnel_key_exchange_classical"])
        node.apply_spec({"vram_total_gib": 31.8, "tunnel_key_exchange": "X25519MLKEM768"})   # a new login, now hybrid
        poll.apply_heartbeat(node, hb, now + 4)
        self.assertEqual(node.snapshot(now)["posture"], [])


class StartTests(unittest.TestCase):
    def test_router_refuses_required_it_cannot_honour(self):
        if not tls_policy.refusal("hybrid_required", RUNTIME):
            self.skipTest(f"{RUNTIME.runtime()} can require it; the listener's refusals are tested in HandshakeTests")
        with tempfile.TemporaryDirectory() as tmp:
            cert, key = make_cert(tmp)
            raw = raw_config({"cert": cert, "key": key, "key_exchange": "hybrid_required"})
            raw["router"].update(state_dir=tmp, listen="127.0.0.1:0", control_listen="127.0.0.1:0")
            path = os.path.join(tmp, "config.yaml")
            with open(path, "w", encoding="utf-8") as f:
                yaml.safe_dump(raw, f)
            run = subprocess.run([sys.executable, ROUTER, path], capture_output=True, text=True, timeout=120,
                                 env={**os.environ, "ROUTER_LOG": "INFO"})
            self.assertEqual(run.returncode, 2, run.stdout[-2000:] + run.stderr[-2000:])
            self.assertIn("router does not start: router.control_tls.key_exchange hybrid_required needs", run.stdout)
            self.assertIn("TLS key exchange:", run.stdout, "the runtime fact is logged before the refusal")


if __name__ == "__main__":
    unittest.main(verbosity=2)
