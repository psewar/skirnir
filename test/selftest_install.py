#!/usr/bin/env python3
"""Self-test (ADR-0069): router/install.sh in its staging mode (--root DIR --no-venv), on Linux.

Checks the file layout (program files, units, configuration folder 0750), a second run as upgrade, --check, the
refusals (other distribution, unknown option, not root without --root), and the configuration step: without one it
names `router.py --init`; with a valid one (written by --init, certificate files present) it passes --check --files and
prints the posture; a broken one is refused while the program files stay installed. apt and systemctl are not exercised here
(staging mode skips them by design). VenvTests run the venv step of install.sh and deploy.py for real: a venv made by
another Python version, as a distribution upgrade leaves it, is created again (ADR-0214). Synthetic values only."""
import ast
import base64
import glob
import io
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
INSTALL = os.path.join(HERE, "..", "router", "install.sh")


def unit_scripts(pattern, prefix):
    """Names of the shell scripts below prefix that the systemd units start directly (Exec...= lines)."""
    names = set()
    for path in glob.glob(pattern):
        with open(path, encoding="utf-8") as f:
            names |= set(re.findall(r"^Exec\w+=[-+!:@]*" + re.escape(prefix) + r"([\w.-]+\.sh)\b", f.read(), re.M))
    return names


@unittest.skipUnless(sys.platform.startswith("linux"), "install.sh targets Debian/Ubuntu; CI runs it on Linux")
class InstallTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.tmp.name, "root")
        self.os_release = os.path.join(self.tmp.name, "os-release")
        with open(self.os_release, "w", encoding="utf-8") as f:
            f.write("ID=debian\nVERSION_ID=12\n")
        # python3 for the checks is this interpreter, which has the router's packages (as the venv would)
        self.env = {**os.environ, "PATH": os.path.dirname(sys.executable) + os.pathsep + os.environ.get("PATH", "")}

    def tearDown(self):
        self.tmp.cleanup()

    def install(self, *extra, os_release=None):
        r = subprocess.run(["bash", INSTALL, "--root", self.root, "--no-venv", "--os-release", os_release or self.os_release, *extra],
                           capture_output=True, text=True, env=self.env)
        return r.returncode, r.stdout, r.stdout.strip().splitlines()[-1] if r.stdout.strip() else ""

    def test_layout_upgrade_and_check(self):
        rc, out, last = self.install()
        self.assertEqual((rc, last), (0, "STATE: installed"), out)
        prefix = os.path.join(self.root, "opt", "skirnir-router")
        for f in ("router.py", "skirnir_router/app.py", "ui.html", "ui.js", "ui.css", "config.minimal.yaml", "config.example.yaml", "install.sh"):
            self.assertTrue(os.path.exists(os.path.join(prefix, f)), f)
        self.assertFalse(any("__pycache__" in d for d, _, _ in os.walk(prefix)), "no bytecode caches copied")
        self.assertTrue(os.path.exists(os.path.join(self.root, "etc", "systemd", "system", "skirnir-router.service")))
        conf = os.path.join(self.root, "etc", "skirnir-router")
        self.assertEqual(stat.S_IMODE(os.stat(conf).st_mode), 0o750)
        self.assertIn("router.py --init", out, "without a configuration the next step is --init")
        rc, out, last = self.install()
        self.assertEqual((rc, last), (0, "STATE: installed"), "a second run upgrades in place")
        self.assertFalse([n for n in os.listdir(prefix) if n.startswith(".install.") or n.endswith(".old")], "no staging leftovers")
        rc, out, last = self.install("--check")
        self.assertEqual((rc, last), (0, "STATE: checked"), out)

    def test_refusals(self):
        other = os.path.join(self.tmp.name, "fedora")
        with open(other, "w", encoding="utf-8") as f:
            f.write("ID=fedora\n")
        rc, out, last = self.install(os_release=other)
        self.assertEqual((rc, last), (2, "STATE: refused"), out)
        self.assertFalse(os.path.exists(os.path.join(self.root, "opt")), "a refused run changes nothing")
        rc, out, last = self.install("--bogus")
        self.assertEqual((rc, last), (2, "STATE: refused"))
        if os.geteuid() != 0:
            r = subprocess.run(["bash", INSTALL, "--os-release", self.os_release], capture_output=True, text=True, env=self.env)
            self.assertEqual((r.returncode, r.stdout.strip().splitlines()[-1]), (2, "STATE: refused"), "root is required without --root")

    def test_configuration_is_checked_like_the_service_reads_it(self):
        self.assertEqual(self.install()[0], 0)
        conf = os.path.join(self.root, "etc", "skirnir-router")
        cert, key = os.path.join(self.tmp.name, "fullchain.pem"), os.path.join(self.tmp.name, "privkey.pem")
        for path in (cert, key):
            with open(path, "w", encoding="utf-8") as f:
                f.write("synthetic\n")
        init = subprocess.run([sys.executable, os.path.join(self.root, "opt", "skirnir-router", "router.py"), "--init", conf,
                               "--public-url", "https://router.example.invalid:11435", "--cert", cert, "--key", key],
                              input="synthetic-password-1234\n", capture_output=True, text=True, env=self.env)
        self.assertEqual(init.returncode, 0, init.stdout + init.stderr)
        rc, out, last = self.install()
        self.assertEqual((rc, last), (0, "STATE: installed"), out)
        self.assertIn("configuration ok", out)
        self.assertIn("POSTURE:", out)
        with open(os.path.join(conf, "config.yaml"), "w", encoding="utf-8") as f:
            f.write("router: {unknown_key: 1}\n")
        rc, out, last = self.install()
        self.assertEqual((rc, last), (2, "STATE: refused"), out)
        self.assertTrue(os.path.exists(os.path.join(self.root, "opt", "skirnir-router", "router.py")), "program files stay installed")

    def test_scripts_the_units_start_are_executable(self):
        """systemd starts them directly: without the execute bit the unit fails with 203/EXEC."""
        router = os.path.join(HERE, "..", "router")
        scripts = unit_scripts(os.path.join(router, "*.service"), "/opt/skirnir-router/")
        self.assertEqual(scripts, {"render-env.sh", "router-layout.sh"})
        # whatever mode the source has: a checkout or copy may have lost it
        source = os.path.join(self.tmp.name, "router")
        shutil.copytree(router, source, ignore=shutil.ignore_patterns("__pycache__"))
        for script in scripts:
            os.chmod(os.path.join(source, script), 0o644)
        r = subprocess.run(["bash", os.path.join(source, "install.sh"), "--root", self.root, "--no-venv", "--os-release", self.os_release],
                           capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for script in scripts:
            mode = stat.S_IMODE(os.stat(os.path.join(self.root, "opt", "skirnir-router", script)).st_mode)
            self.assertEqual(oct(mode), "0o755", script)

    def test_the_repository_marks_the_units_scripts_executable(self):
        """For an installation by hand, which copies the folder from a checkout or the release archive."""
        for folder, prefix in (("router", "/opt/skirnir-router/"), ("monitoring", "/opt/skirnir-monitoring/")):
            scripts = unit_scripts(os.path.join(HERE, "..", folder, "*.service"), prefix)
            self.assertTrue(scripts, folder)
            for script in scripts:
                self.assertTrue(os.access(os.path.join(HERE, "..", folder, script), os.X_OK), f"{folder}/{script}")

    def test_without_mqtt(self):
        """ADR-0104: --without-mqtt leaves out the MQTT library; refused while the configuration names a broker."""
        rc, out, last = self.install("--help")
        self.assertIn("--without-mqtt", out)
        rc, out, last = self.install("--without-mqtt")
        self.assertEqual((rc, last), (0, "STATE: installed"), out)
        self.assertNotIn("python3-paho-mqtt", out, "the MQTT package is neither installed nor reported missing")
        conf = os.path.join(self.root, "etc", "skirnir-router")
        cert, key = os.path.join(self.tmp.name, "fullchain.pem"), os.path.join(self.tmp.name, "privkey.pem")
        for path in (cert, key):
            with open(path, "w", encoding="utf-8") as f:
                f.write("synthetic\n")
        init = subprocess.run([sys.executable, os.path.join(self.root, "opt", "skirnir-router", "router.py"), "--init", conf,
                               "--public-url", "https://router.example.invalid:11435", "--cert", cert, "--key", key],
                              input="synthetic-password-1234\n", capture_output=True, text=True, env=self.env)
        self.assertEqual(init.returncode, 0, init.stdout + init.stderr)
        rc, out, last = self.install("--without-mqtt")
        self.assertEqual((rc, last), (0, "STATE: installed"), out)
        self.assertIn("names no MQTT broker", out)
        with open(os.path.join(conf, "config.yaml"), "a", encoding="utf-8") as f:
            f.write("mqtt:\n  host: broker.example.invalid\n")
        marker = os.path.join(self.root, "opt", "skirnir-router", "ui.html")
        os.remove(marker)
        rc, out, last = self.install("--without-mqtt")
        self.assertEqual((rc, last), (2, "STATE: refused"), out)
        self.assertIn("names an MQTT broker", out)
        self.assertFalse(os.path.exists(marker), "a refused run changes no program file")
        rc, out, last = self.install()
        self.assertEqual((rc, last), (0, "STATE: installed"), "without the option the default (with MQTT) is unchanged: " + out)


def base_python_meets_requirements():
    """True when a venv of this interpreter needs nothing from pip: the venv tests then run without network."""
    if sys.prefix != sys.base_prefix:
        return False   # a venv made from here sees the base interpreter's packages, not this environment's
    router = os.path.join(HERE, "..", "router")
    r = subprocess.run([sys.executable, os.path.join(router, "skirnir_router", "pydeps.py"), "plan", "--requirements",
                        os.path.join(router, "requirements-session.txt"), "--lock", os.path.join(router, "requirements-lock.txt")],
                       capture_output=True, text=True)
    return r.returncode == 0 and not r.stdout.strip()


@unittest.skipUnless(sys.platform.startswith("linux"), "install.sh targets Debian/Ubuntu; CI runs it on Linux")
class VenvTests(unittest.TestCase):
    """The venv follows the system's python3 to a new version, its packages do not (ADR-0214)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.tmp.name, "root")
        self.os_release = os.path.join(self.tmp.name, "os-release")
        with open(self.os_release, "w", encoding="utf-8") as f:
            f.write("ID=debian\nVERSION_ID=13\n")
        # deploy.py's step asks dpkg for python3-venv and would call apt-get; neither belongs into a test
        shims = os.path.join(self.tmp.name, "shims")
        os.makedirs(shims)
        with open(os.path.join(shims, "dpkg"), "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\nexit 0\n")
        os.chmod(os.path.join(shims, "dpkg"), 0o755)
        self.env = {**os.environ, "PATH": os.pathsep.join([shims, os.path.dirname(sys.executable), os.environ.get("PATH", "")])}
        self.venv = os.path.join(self.root, "opt", "skirnir-router", "venv")
        self.lib = os.path.join(self.venv, "lib", "python%d.%d" % sys.version_info[:2])
        self.old_lib = os.path.join(self.venv, "lib", "python3.9")

    def tearDown(self):
        self.tmp.cleanup()

    def install(self, *extra):
        r = subprocess.run(["bash", INSTALL, "--root", self.root, "--os-release", self.os_release, *extra],
                           capture_output=True, text=True, env=self.env)
        return r.returncode, r.stdout + r.stderr, r.stdout.strip().splitlines()[-1] if r.stdout.strip() else ""

    def make_venv(self):
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", "--system-site-packages", self.venv], check=True)

    def make_outdated(self):
        """As after a distribution upgrade: bin/python runs today's Python, the packages belong to an older one."""
        os.rename(self.lib, self.old_lib)
        cfg = os.path.join(self.venv, "pyvenv.cfg")
        with open(cfg, encoding="utf-8") as f:
            lines = ["version = 3.9.2\n" if line.startswith("version ") else line for line in f]
        with open(cfg, "w", encoding="utf-8") as f:
            f.writelines(lines)

    def mark(self):
        with open(os.path.join(self.venv, "marker"), "w", encoding="utf-8") as f:
            f.write("kept unless the venv is created again\n")

    def marked(self):
        return os.path.exists(os.path.join(self.venv, "marker"))

    def test_check_reports_only_an_outdated_venv(self):
        self.assertNotIn("Outdated venv", self.install("--check")[1], "no venv yet")
        self.make_venv()
        self.assertNotIn("Outdated venv", self.install("--check")[1], "the venv belongs to this Python")
        self.make_outdated()
        self.mark()
        rc, out, last = self.install("--check")
        self.assertEqual((rc, last), (0, "STATE: checked"), out)
        self.assertIn("Outdated venv", out)
        self.assertIn("made by Python 3.9.2", out)
        self.assertTrue(self.marked() and os.path.isdir(self.old_lib), "--check changes nothing")
        self.assertNotIn("Outdated venv", self.install("--check", "--no-venv")[1])
        os.remove(os.path.join(self.venv, "bin", "python"))
        self.assertIn("Outdated venv", self.install("--check")[1], "a venv whose Python is gone")

    @unittest.skipUnless(base_python_meets_requirements(), "this Python lacks the router's packages (CI installs them)")
    def test_install_creates_an_outdated_venv_again(self):
        rc, out, last = self.install()
        self.assertEqual((rc, last), (0, "STATE: installed"), out)
        self.assertNotIn("made by", out, "the first run creates the venv")
        self.mark()
        rc, out, last = self.install()
        self.assertEqual((rc, last), (0, "STATE: installed"), out)
        self.assertTrue(self.marked(), "a venv of this Python is kept")
        self.make_outdated()
        rc, out, last = self.install()
        self.assertEqual((rc, last), (0, "STATE: installed"), out)
        self.assertIn("made by Python 3.9.2", out)
        self.assertTrue(os.path.isdir(self.lib))
        self.assertFalse(self.marked() or os.path.exists(self.old_lib), "nothing of the old venv stays")

    @unittest.skipUnless(base_python_meets_requirements(), "this Python lacks the router's packages (CI installs them)")
    def test_deploy_creates_an_outdated_venv_again(self):
        command, bundle = self.deploy_step()

        def step():
            r = subprocess.run(["bash", "-c", command], input=bundle, capture_output=True, text=True, env=self.env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("venv ok", r.stdout)
        step()
        self.mark()
        step()
        self.assertTrue(self.marked(), "a venv of this Python is kept")
        self.make_outdated()
        step()
        self.assertTrue(os.path.isdir(self.lib))
        self.assertFalse(self.marked() or os.path.exists(self.old_lib), "nothing of the old venv stays")

    def deploy_step(self):
        """deploy.py's own command and stdin for a venv below the test folder; its imports need a deploy.env."""
        repo = os.path.join(HERE, "..")
        with open(os.path.join(repo, "deploy", "deploy.py"), encoding="utf-8") as f:
            tree = ast.parse(f.read())
        names = {"_venv_command", "_venv_bundle"}
        body = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
        self.assertEqual({n.name for n in body}, names)
        scope = {"base64": base64, "io": io, "os": os, "tarfile": tarfile, "ROUTER_DIR": os.path.join(repo, "router"),
                 "PKG_DIR": os.path.join(repo, "router", "skirnir_router")}
        exec(compile(ast.Module(body=body, type_ignores=[]), "deploy.py", "exec"), scope)
        return scope["_venv_command"](self.venv), scope["_venv_bundle"]()


class RouterWithoutPahoTests(unittest.TestCase):
    """The router needs the MQTT library only for an mqtt: section (ha.py checks for it with find_spec)."""

    def test_check_and_import_without_paho(self):
        router_dir = os.path.join(HERE, "..", "router")
        code = ("import runpy, sys\n"
                "sys.modules['paho'] = None   # find_spec('paho') is None, as without the package\n"
                f"sys.path.insert(0, {router_dir!r})\n"
                "from skirnir_router import ha, app\n"
                "assert ha.mqtt is None, 'paho blocked'\n"
                f"sys.argv = ['router.py', '--check', {os.path.join(router_dir, 'config.minimal.yaml')!r}, '--pure']\n"
                f"runpy.run_path({os.path.join(router_dir, 'router.py')!r}, run_name='__main__')\n")
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=1)
