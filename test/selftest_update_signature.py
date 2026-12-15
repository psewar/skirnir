#!/usr/bin/env python3
"""Self-test (router 0.75.0 / agent 0.45.0, ADR-0207; TM-13): the hybrid agent-update signature.

- deploy/agent_keys.py keeps an optional ML-DSA-65 key next to the Ed25519 one (create, next, use-next, replace-lost with
  --mldsa), never without the Ed25519 key and never with a `cryptography` that cannot use it; sign-release then writes
  signature_mldsa65 over the same canonical manifest bytes, and without the key the manifest stays Ed25519-only.
- The cross-language vector in agent/testdata verifies here as agent/updater_mldsa_test.go verifies it in Go.
- The router keeps a well-formed signature_mldsa65 and passes it on in the update order, drops a malformed one, and
  refuses an order to a node that requires the hybrid signature (facts.update_signatures) when the manifest lacks it.
Runs without router process, network and agent."""
import asyncio
import base64
import contextlib
import io
import json
import logging
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "deploy"))
sys.path.insert(0, os.path.join(HERE, "..", "router"))
import agent_keys  # noqa: E402
from skirnir_router import agentupdate, config, nodes, registry, state  # noqa: E402
from cryptography.exceptions import InvalidSignature  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey  # noqa: E402

MLDSA = agent_keys.mldsa_supported()
NEEDS_MLDSA = unittest.skipUnless(MLDSA, "this cryptography cannot use ML-DSA (needs 48 or newer with OpenSSL 3.5)")
CLI = os.path.join(HERE, "..", "deploy", "agent_keys.py")
VECTOR = os.path.join(HERE, "..", "agent", "testdata", "mldsa65-vector.json")


def quiet(fn, *args, **kwargs):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = fn(*args, **kwargs)
    return rc, out.getvalue()


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read().strip()


def mldsa_verifies(pub_b64, sig_b64, data):
    from cryptography.hazmat.primitives.asymmetric.mldsa import MLDSA65PublicKey
    try:
        MLDSA65PublicKey.from_public_bytes(base64.b64decode(pub_b64)).verify(base64.b64decode(sig_b64), data)
    except InvalidSignature:  # exception-ok: cryptography reports a wrong signature only by raising it
        return False
    return True


def ed25519_verifies(pub_b64, sig_b64, data):
    try:
        Ed25519PublicKey.from_public_bytes(base64.b64decode(pub_b64)).verify(base64.b64decode(sig_b64), data)
    except InvalidSignature:  # exception-ok: cryptography reports a wrong signature only by raising it
        return False
    return True


class Folder(unittest.TestCase):
    def setUp(self):
        self.ops = tempfile.mkdtemp(prefix="skirnir-pq-keys-")
        self.addCleanup(shutil.rmtree, self.ops, True)

    def path(self, name):
        return os.path.join(self.ops, name)

    def dist(self):
        dist = self.path("dist")
        os.makedirs(dist, exist_ok=True)
        for name, content in (("skirnir-agent.exe", b"synthetic windows build"), ("skirnir-agent-linux-amd64", b"synthetic linux build")):
            with open(os.path.join(dist, name), "wb") as f:
                f.write(content)
        return dist


@NEEDS_MLDSA
class KeyTests(Folder):
    def test_the_mldsa_key_needs_the_ed25519_key(self):
        rc, out = quiet(agent_keys.create_agent_key, self.ops, agent_keys.MLDSA65)
        self.assertEqual(rc, 2, out)
        self.assertIn("Ed25519", out)
        self.assertFalse(os.path.exists(self.path("agent-update.mldsa65.key")))

    def test_create_rotate_and_replace_the_mldsa_key(self):
        self.assertEqual(quiet(agent_keys.create_agent_key, self.ops)[0], 0)
        ed_seed = read(self.path("agent-update.key"))
        rc, out = quiet(agent_keys.create_agent_key, self.ops, agent_keys.MLDSA65)
        self.assertEqual(rc, 0, out)
        first = agent_keys._public_of(read(self.path("agent-update.mldsa65.key")), agent_keys.MLDSA65)
        self.assertEqual(len(base64.b64decode(first)), 1952, "an ML-DSA-65 public key")
        self.assertIn(first, out)
        self.assertIn("update.mldsa_public_keys", out)
        if hasattr(os, "fchmod"):
            self.assertEqual(stat.S_IMODE(os.stat(self.path("agent-update.mldsa65.key")).st_mode), 0o600)
        self.assertEqual(quiet(agent_keys.create_agent_key, self.ops, agent_keys.MLDSA65)[0], 2, "a second first key")
        state_lines = "\n".join(agent_keys._state_lines(self.ops))
        self.assertIn(first, state_lines)
        self.assertIn(agent_keys._public_of(ed_seed), state_lines)

        rc, out = quiet(agent_keys.new_agent_key, self.ops, agent_keys.MLDSA65)
        nxt = agent_keys._public_of(read(self.path("agent-update.mldsa65.next.key")), agent_keys.MLDSA65)
        self.assertEqual(rc, 0, out)
        self.assertIn(nxt, out)
        self.assertEqual(quiet(agent_keys.use_next_agent_key, self.ops, agent_keys.MLDSA65)[0], 0)
        self.assertEqual(agent_keys._public_of(read(self.path("agent-update.mldsa65.key")), agent_keys.MLDSA65), nxt)
        retired = [n for n in os.listdir(self.ops) if n.startswith("agent-update.mldsa65.retired-")]
        self.assertEqual(len(retired), 1, os.listdir(self.ops))
        self.assertEqual(read(self.path("agent-update.key")), ed_seed, "the Ed25519 key is untouched by the ML-DSA steps")
        self.assertFalse([n for n in os.listdir(self.ops) if n.startswith("agent-update.retired-")])

        self.assertEqual(quiet(agent_keys.replace_lost_agent_key, self.ops, "synthetic: key file deleted", agent_keys.MLDSA65)[0], 2,
                         "not lost while it exists")
        os.remove(self.path("agent-update.mldsa65.key"))
        rc, out = quiet(agent_keys.replace_lost_agent_key, self.ops, "synthetic: key file deleted", agent_keys.MLDSA65)
        self.assertEqual(rc, 0, out)
        new = agent_keys._public_of(read(self.path("agent-update.mldsa65.key")), agent_keys.MLDSA65)
        record = [n for n in os.listdir(self.ops) if n.startswith("agent-update.mldsa65.recovery-")]
        self.assertEqual(len(record), 1)
        text = read(self.path(record[0]))
        self.assertIn("ML-DSA-65", text)
        self.assertIn(new, text)
        self.assertNotIn(read(self.path("agent-update.mldsa65.key")), text, "no secret in the record")
        self.assertEqual(read(self.path("agent-update.key")), ed_seed)

    def test_cli_applies_mldsa_only_to_key_steps(self):
        env = {**{k: v for k, v in os.environ.items() if k != "SKIRNIR_OPS"}, "PYTHONUTF8": "1"}

        def cli(*args):
            return subprocess.run([sys.executable, CLI, "--keys", self.ops, *args], capture_output=True, text=True,
                                  encoding="utf-8", env=env)
        self.assertEqual(cli("create").returncode, 0)
        r = cli("create", "--mldsa")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(os.path.exists(self.path("agent-update.mldsa65.key")))
        self.assertIn("ML-DSA-65 key", cli("state").stdout)
        for args in (("state", "--mldsa"), ("sign-release", self.dist(), "--version", "9.9.9", "--mldsa")):
            r = cli(*args)
            self.assertEqual(r.returncode, 2, r.stdout)
            self.assertIn("--mldsa applies to", r.stdout)


class SignTests(Folder):
    def manifest(self, out):
        with open(os.path.join(out, "manifest.json"), encoding="utf-8") as f:
            return json.load(f)

    @NEEDS_MLDSA
    def test_sign_release_signs_with_both_keys(self):
        quiet(agent_keys.create_agent_key, self.ops)
        quiet(agent_keys.create_agent_key, self.ops, agent_keys.MLDSA65)
        rc, out = quiet(agent_keys.sign_release, self.ops, self.dist(), "9.9.9")
        self.assertEqual(rc, 0, out)
        self.assertIn("Ed25519 and ML-DSA-65", out)
        signed = self.manifest(os.path.join(self.path("dist"), "publish"))
        data = agent_keys.canonical(signed["manifest"])
        self.assertEqual(data, agentupdate.canonical(signed["manifest"]), "signer and router agree on the signed bytes")
        ed_pub = agent_keys._public_of(read(self.path("agent-update.key")))
        pq_pub = agent_keys._public_of(read(self.path("agent-update.mldsa65.key")), agent_keys.MLDSA65)
        self.assertTrue(ed25519_verifies(ed_pub, signed["signature"], data))
        self.assertTrue(mldsa_verifies(pq_pub, signed["signature_mldsa65"], data))
        tampered = agent_keys.canonical({**signed["manifest"], "version": "9.9.10"})
        self.assertFalse(mldsa_verifies(pq_pub, signed["signature_mldsa65"], tampered), "instrument: a changed manifest")
        self.assertEqual(agentupdate.mldsa_signature(signed), signed["signature_mldsa65"], "the router keeps its form")

    def test_without_an_mldsa_key_the_manifest_stays_ed25519_only(self):
        quiet(agent_keys.create_agent_key, self.ops)
        rc, out = quiet(agent_keys.sign_release, self.ops, self.dist(), "9.9.9")
        self.assertEqual(rc, 0, out)
        signed = self.manifest(os.path.join(self.path("dist"), "publish"))
        self.assertEqual(sorted(signed), ["manifest", "signature"])

    def test_an_mldsa_key_this_cryptography_cannot_use_stops_signing(self):
        quiet(agent_keys.create_agent_key, self.ops)
        with open(self.path("agent-update.mldsa65.key"), "w", encoding="utf-8") as f:
            f.write(base64.b64encode(bytes(range(32))).decode())   # a synthetic seed; never read without support
        original = agent_keys.mldsa_supported
        agent_keys.mldsa_supported = lambda: False
        self.addCleanup(setattr, agent_keys, "mldsa_supported", original)
        state, detail = agent_keys.signing_key_state(self.ops)
        self.assertEqual(state, "unusable", detail)
        self.assertIn("cryptography 48", detail)
        rc, out = quiet(agent_keys.sign_release, self.ops, self.dist(), "9.9.9")
        self.assertEqual(rc, 2, out)
        self.assertFalse(os.path.exists(os.path.join(self.path("dist"), "publish", "manifest.json")), "nothing written")
        os.remove(self.path("agent-update.mldsa65.key"))
        rc, out = quiet(agent_keys.create_agent_key, self.ops, agent_keys.MLDSA65)
        self.assertEqual(rc, 2, out)
        self.assertFalse(os.path.exists(self.path("agent-update.mldsa65.key")))

    def test_deploy_signs_with_the_mldsa_key_and_checks_it_before_connecting(self):
        source = read(os.path.join(HERE, "..", "deploy", "deploy.py"))
        self.assertIn("agent_keys.load_mldsa_signing_key(", source)
        main = source[source.index("def main():"):]
        self.assertLess(main.index("signing_key_state("), main.index("connect()"))


@NEEDS_MLDSA
class VectorTests(unittest.TestCase):
    def test_the_cross_language_vector_verifies_in_python(self):
        from cryptography.hazmat.primitives.asymmetric.mldsa import MLDSA65PrivateKey
        with open(VECTOR, encoding="utf-8") as f:
            v = json.load(f)
        key = MLDSA65PrivateKey.from_seed_bytes(bytes.fromhex(v["seed_hex"]))
        self.assertEqual(base64.b64encode(key.public_key().public_bytes_raw()).decode(), v["public_key"])
        self.assertTrue(mldsa_verifies(v["public_key"], v["signature"], v["manifest"].encode("utf-8")))
        self.assertEqual(agentupdate.mldsa_signature({"signature_mldsa65": v["signature"]}), v["signature"])


class SENT(list):
    pass


class RouterTests(Folder):
    def setUp(self):
        super().setUp()
        state.CFG = config.Config(os.path.join(HERE, "..", "router", "config.example.yaml"), use_overrides=False)
        self.agent = self.path("agent")
        os.makedirs(self.agent)
        original = agentupdate.agent_dir
        agentupdate.agent_dir = lambda: self.agent
        self.addCleanup(setattr, agentupdate, "agent_dir", original)
        self.sent = SENT()

        async def send_ctl(tunnel, msg):
            self.sent.append(msg)
        original_send = registry.send_ctl
        registry.send_ctl = send_ctl
        self.addCleanup(setattr, registry, "send_ctl", original_send)
        agentupdate._MANIFEST.update(mtime=None, data=None)

    def write_manifest(self, extra):
        manifest = {"version": "9.9.9", "generated": "2026-01-01T00:00:00",
                    "files": [{"name": "skirnir-agent-9.9.9-windows-amd64.exe", "os": "windows", "arch": "amd64",
                               "sha256": "0" * 64, "size": 3}]}
        path = os.path.join(self.agent, "manifest.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"manifest": manifest, "signature": "AAAA", **extra}, f)
        stamp = os.stat(path).st_mtime + len(json.dumps(extra))   # a new mtime per call, so the cache reloads
        os.utime(path, (stamp, stamp))

    def order(self, facts):
        self.sent.clear()
        e = {"name": "node-a", "state": "approved", "facts": {"os": "windows", "arch": "amd64", "agent_version": "0.45.0", **facts}}

        class Reg:
            nodes = {"fp1": e}

            def save(self):
                pass
        state.REG = Reg()
        n = nodes.Node("node-a", {"vram_total_gib": 24.0})
        n.fp, n.tunnel, n.state = "fp1", object(), "free"
        state.NODES = {"node-a": n}
        return asyncio.run(agentupdate.order_update("fp1", "ui"))

    def test_signature_form(self):
        good = "A" * 4412
        self.assertEqual(agentupdate.mldsa_signature({"signature_mldsa65": good}), good)
        self.assertEqual(agentupdate.mldsa_signature({}), "")
        with self.assertLogs("router", logging.WARNING):
            self.assertEqual(agentupdate.mldsa_signature({"signature_mldsa65": "A" * 4408}), "")
        with self.assertLogs("router", logging.WARNING):
            self.assertEqual(agentupdate.mldsa_signature({"signature_mldsa65": 7}), "")
        self.assertTrue(agentupdate.requires_mldsa({"update_signatures": ["ed25519", "mldsa65"]}))
        for facts in ({"update_signatures": ["ed25519"]}, {}, {"update_signatures": "mldsa65"}):
            self.assertFalse(agentupdate.requires_mldsa(facts), facts)

    def test_a_node_that_requires_it_gets_no_order_without_it(self):
        self.write_manifest({})
        ok, msg = self.order({"update_signatures": ["ed25519", "mldsa65"]})
        self.assertFalse(ok)
        self.assertIn("agent_keys.py create --mldsa", msg)
        self.assertEqual(list(self.sent), [], "nothing sent")
        self.write_manifest({"signature_mldsa65": "A" * 4408})   # malformed: dropped, so refused the same way
        with self.assertLogs("router", logging.WARNING):
            ok, msg = self.order({"update_signatures": ["ed25519", "mldsa65"]})
        self.assertFalse(ok, msg)
        self.assertEqual(list(self.sent), [])

    def test_the_signature_is_passed_on_as_signed(self):
        sig = "B" * 4412
        self.write_manifest({"signature_mldsa65": sig})
        for facts in ({"update_signatures": ["ed25519", "mldsa65"]}, {"update_signatures": ["ed25519"]}, {}):
            ok, msg = self.order(facts)
            self.assertTrue(ok, msg)
            self.assertEqual(self.sent[0]["signature_mldsa65"], sig, facts)
        self.write_manifest({})
        ok, msg = self.order({"update_signatures": ["ed25519"]})
        self.assertTrue(ok, msg)
        self.assertNotIn("signature_mldsa65", self.sent[0], "an Ed25519-only release sends the order as before")

    def test_the_update_view_says_whether_the_release_is_hybrid(self):
        self.write_manifest({"signature_mldsa65": "B" * 4412})
        body = json.loads(asyncio.run(agentupdate.handle_manifest(None)).body)
        self.assertTrue(body["signed_mldsa65"])
        self.write_manifest({})
        body = json.loads(asyncio.run(agentupdate.handle_manifest(None)).body)
        self.assertFalse(body["signed_mldsa65"])


if __name__ == "__main__":
    unittest.main(verbosity=1)
