#!/usr/bin/env python3
"""Self-test (ADR-0154): the router's IIS package, without network.

router/iis/package.py builds the package from the pinned Windows embeddable CPython and the container lock without the
Linux-only packages, renders web.config for three IIS attachments after checking the router configuration, and verifies
a package against its manifest. Checked here: the pin is a python.org URL of its version with a SHA-256; the program
files are the ones the container image ships; the Windows lock drops exactly what router/requirements.txt marks as not
for Windows and keeps every hash of the rest; the interpreter path holds only the standard library, the locked
packages and the router; each web.config is valid XML with streaming unbuffered, a request timeout above the router's,
the body limit and the configuration path escaped; a configuration that does not fit the variant is refused; a
changed, missing or added file fails the manifest check. The real build and a start of the packaged router run in CI
on Windows (test/smoke_iis_package.py).
"""
import os
import re
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
ROUTER = os.path.join(HERE, "..", "router")
sys.path.insert(0, os.path.join(ROUTER, "iis"))
sys.path.insert(0, ROUTER)
import package  # noqa: E402
from skirnir_router import config  # noqa: E402
from skirnir_router.outcome import failed  # noqa: E402

SCRIPT = os.path.join(ROUTER, "iis", "package.py")
IIS_CONFIG = os.path.join(ROUTER, "iis", "config.iis.yaml")


def write_config(tmp, edit=None):
    with open(IIS_CONFIG, encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    raw["router"]["state_dir"] = os.path.abspath(os.path.join(tmp, "state"))
    if edit:
        edit(raw)
    path = os.path.join(tmp, "config.yaml")
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(raw, f)
    return path


class PinTests(unittest.TestCase):
    def test_the_embeddable_python_is_pinned_by_hash(self):
        spec = package.load_embed()
        self.assertRegex(spec["version"], r"^3\.\d+\.\d+$")
        self.assertEqual(spec["url"], f"https://www.python.org/ftp/python/{spec['version']}/python-{spec['version']}-embed-amd64.zip")
        self.assertRegex(spec["sha256"], r"^[0-9a-f]{64}$")

    def test_the_program_files_are_those_of_the_container_image(self):
        with open(os.path.join(ROUTER, "Dockerfile"), encoding="utf-8") as f:
            text = f.read().replace("\\\n", " ")
        line = next(lin for lin in text.splitlines() if lin.startswith("COPY router.py "))
        self.assertEqual(set(line.split()[1:-1]), set(package.PROGRAM_FILES), "a new program file goes into both")
        for name in (*package.PROGRAM_FILES, "skirnir_router"):
            self.assertTrue(os.path.exists(os.path.join(ROUTER, name)), name)
        for name in package.IIS_FILES:
            self.assertTrue(os.path.exists(os.path.join(ROUTER, "iis", name)), name)


class LockTests(unittest.TestCase):
    def test_the_windows_lock_drops_only_what_is_marked_linux_only(self):
        self.assertEqual(package.linux_only(), {"uvloop"})
        text, kept, dropped = package.windows_lock()
        self.assertEqual([d.split("==")[0] for d in dropped], ["uvloop"])
        with open(package.LOCK, encoding="utf-8") as f:
            lock = f.read()
        entries = re.findall(r"^([A-Za-z0-9._-]+==\S+) \\$", lock, re.M)
        self.assertEqual(sorted(kept + dropped), sorted(entries))
        for entry in kept:
            block = re.search(rf"^{re.escape(entry)} \\\n((?:    --hash=sha256:[0-9a-f]{{64}}(?: \\)?\n)+)", lock, re.M).group(1)
            self.assertIn(entry + " \\\n" + block, text, f"{entry} keeps every hash")
        self.assertNotIn("uvloop", text)

    def test_a_marker_line_is_recognised(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "requirements.txt")
            with open(path, "w", encoding="utf-8") as f:
                f.write("aiohttp>=3\nuvloop>=0.17; sys_platform != 'win32'   # Linux\n# fastlib; sys_platform != \"win32\"\n")
            self.assertEqual(package.linux_only(path), {"uvloop"}, "a commented line is no requirement")

    def test_the_interpreter_path_is_closed(self):
        self.assertEqual(package.pth_text("3.14.10").splitlines(), ["python314.zip", ".", "Lib\\site-packages", "..\\router"],
                         "no 'import site': nothing from the environment or the user's site folder")


class WebConfigTests(unittest.TestCase):
    def render(self, variant, config_path="C:\\skirnir\\config & more.yaml"):
        text = package.web_config(variant, config_path, "C:\\skirnir\\logs", "127.0.0.1:18434")
        return ET.fromstring(text.split("\n", 2)[2]), text

    def test_the_process_variants_start_the_packaged_python(self):
        for variant, module, element in (("ancm", "AspNetCoreModuleV2", "aspNetCore"), ("httpplatform", "httpPlatformHandler", "httpPlatform")):
            with self.subTest(variant=variant):
                root, _ = self.render(variant)
                ws = root.find("system.webServer")
                handler = ws.find("handlers/add")
                self.assertEqual((handler.get("modules"), handler.get("responseBufferLimit")), (module, "0"), "streaming unbuffered")
                self.assertEqual({r.get("name") for r in ws.findall("handlers/remove")}, {"aspNetCore", "httpPlatformHandler"},
                                 "below another site (ADR-0157) the parent's handlers must not answer first")
                proc = ws.find(element)
                self.assertEqual(proc.get("processPath"), ".\\python\\python.exe")
                self.assertEqual(proc.get("arguments"), '.\\router\\router.py "C:\\skirnir\\config & more.yaml"', "escaped")
                h, m, s = (int(x) for x in proc.get("requestTimeout").split(":"))
                self.assertGreater(h * 3600 + m * 60 + s, 600, "above the router's request_timeout_s")
                self.assertEqual(proc.get("stdoutLogFile"), os.path.join("C:\\skirnir\\logs", "stdout"))
                names = {e.get("name"): e.get("value") for e in proc.find("environmentVariables")}
                self.assertEqual(names.get("PYTHONDONTWRITEBYTECODE"), "1", "the package stays as its manifest says")
                limit = int(ws.find("security/requestFiltering/requestLimits").get("maxAllowedContentLength"))
                self.assertGreaterEqual(limit, 64 * 1024 * 1024)
        self.assertEqual(self.render("ancm")[0].find("system.webServer/aspNetCore").get("hostingModel"), "outofprocess")

    def test_arr_forwards_the_unencoded_url_to_the_listener(self):
        root, _ = self.render("arr")
        action = root.find("system.webServer/rewrite/rules/rule/action")
        self.assertEqual((action.get("type"), action.get("url")), ("Rewrite", "http://127.0.0.1:18434{UNENCODED_URL}"))


class ConfigCheckTests(unittest.TestCase):
    def test_the_configuration_must_fit_the_variant(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "state"))
            path = write_config(tmp)
            self.assertFalse(failed(config.Config.load(path, use_overrides=False)), "the starting configuration loads")
            self.assertIsNone(package.check_config(path, "ancm"))
            self.assertIn("HTTP_PLATFORM_PORT", package.check_config(path, "httpplatform"))
            self.assertIn("remove listen_env", package.check_config(path, "arr"))
            arr = write_config(tmp, lambda raw: raw["router"]["hosting"].pop("listen_env"))
            self.assertIsNone(package.check_config(arr, "arr"))
            standalone = write_config(tmp, lambda raw: raw["router"].pop("hosting"))
            self.assertIn("mode must be proxy", package.check_config(standalone, "ancm"))

    def test_the_command_refuses_and_renders(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "state"))
            path = write_config(tmp)

            def run(*args):
                return subprocess.run([sys.executable, SCRIPT, "web-config", *args], capture_output=True, text=True)
            ok = run("--variant", "ancm", "--config", path, "--logs", os.path.join(tmp, "logs"))
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertIn("AspNetCoreModuleV2", ok.stdout)
            refused = run("--variant", "httpplatform", "--config", path, "--logs", tmp)
            self.assertEqual((refused.returncode, refused.stdout), (2, ""), "nothing written when the check fails")
            self.assertIn("HTTP_PLATFORM_PORT", refused.stderr)


class ManifestTests(unittest.TestCase):
    def test_a_changed_missing_or_added_file_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            for rel, body in (("router/router.py", "print(1)\n"), ("python/python.exe", "x"), ("iis/package.py", "y")):
                os.makedirs(os.path.join(tmp, os.path.dirname(rel)), exist_ok=True)
                with open(os.path.join(tmp, rel), "w", encoding="utf-8") as f:
                    f.write(body)
            self.assertEqual(package.write_manifest(tmp), 3)
            self.assertEqual(package.verify(tmp), ([], [], []))
            with open(os.path.join(tmp, "router/router.py"), "a", encoding="utf-8") as f:
                f.write("# changed\n")
            os.remove(os.path.join(tmp, "iis/package.py"))
            with open(os.path.join(tmp, "router/extra.py"), "w", encoding="utf-8") as f:
                f.write("")
            os.makedirs(os.path.join(tmp, "router/__pycache__"))
            with open(os.path.join(tmp, "router/__pycache__/x.cpython-314.pyc"), "wb") as f:
                f.write(b"")
            self.assertEqual(package.verify(tmp), (["iis/package.py"], ["router/router.py"], ["router/extra.py"]),
                             "bytecode caches are ignored, everything else counts")


if __name__ == "__main__":
    unittest.main(verbosity=1)
