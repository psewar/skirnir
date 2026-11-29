"""Smoke test of a built IIS package (ADR-0154), Windows only: run it with the package's own Python.

    dist\\skirnir-router-iis-<version>-win-amd64\\python\\python.exe test\\smoke_iis_package.py dist\\skirnir-router-iis-<version>-win-amd64

Checks the embedded interpreter and its locked packages, router.py --check with the starting configuration
(iis/config.iis.yaml), web-config and its refusal, the manifest, a start as the ASP.NET Core Module would do it (port
in ASPNETCORE_PORT) below a base path, the web UI under the control prefix, a clean stop on Ctrl+Break, and that running wrote nothing into
the package. Synthetic credentials, loopback only.
"""
import base64
import os
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

import yaml

PKG = os.path.abspath(sys.argv[1])
PY = os.path.join(PKG, "python", "python.exe")
PORT = "28435"
BASE = "/skirnir/dev"   # published as an IIS application below another site (ADR-0157)
PASSWORD = "synthetic-smoke-password"
results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""), flush=True)


def run(*args, env=None):
    return subprocess.run([PY, *args], capture_output=True, text=True, cwd=PKG, env=env)


def get(path, headers=None):
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{BASE}{path}", headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read().decode(errors="replace")
    except urllib.error.HTTPError as e:   # an HTTP status is the answer here
        return e.code, ""
    except (urllib.error.URLError, ConnectionError):   # not listening yet
        return None, ""


def main():
    with tempfile.TemporaryDirectory() as tmp:
        r = run("-c", "import aiohttp, yaml, cryptography, yarl, multidict; print('ok')")
        check("embedded Python imports the locked packages", r.returncode == 0 and r.stdout.strip() == "ok", r.stderr[-200:])
        stored = run("router\\router.py", "--hash", PASSWORD).stdout.strip()
        with open(os.path.join(PKG, "iis", "config.iis.yaml"), encoding="utf-8") as f:
            raw = yaml.safe_load(f)
        raw["router"]["state_dir"] = os.path.join(tmp, "state")
        os.makedirs(raw["router"]["state_dir"])
        raw["router"]["control_auth"]["users"] = {"admin": stored}
        raw["router"]["hosting"]["base_path"] = BASE
        cfg = os.path.join(tmp, "config.yaml")
        with open(cfg, "w", encoding="utf-8") as f:
            yaml.safe_dump(raw, f)
        r = run("router\\router.py", "--check", cfg)
        check("router.py --check with the starting configuration", r.returncode == 0, (r.stdout + r.stderr)[-200:])
        r = run("iis\\package.py", "web-config", "--variant", "ancm", "--config", cfg, "--logs", os.path.join(tmp, "logs"))
        check("web-config renders the ancm variant", r.returncode == 0 and "AspNetCoreModuleV2" in r.stdout, r.stderr[-200:])
        r = run("iis\\package.py", "web-config", "--variant", "httpplatform", "--config", cfg, "--logs", tmp)
        check("web-config refuses a variant the configuration does not fit", r.returncode == 2 and not r.stdout)
        r = run("iis\\package.py", "verify")
        check("the package matches its manifest", r.returncode == 0, (r.stdout + r.stderr)[-200:])
        env = {**os.environ, "ASPNETCORE_PORT": PORT, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1"}
        with open(os.path.join(tmp, "router.log"), "w+b") as log:
            p = subprocess.Popen([PY, "router\\router.py", cfg], cwd=PKG, env=env, stdout=log, stderr=subprocess.STDOUT,
                                 creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
            up = False
            for _ in range(150):
                if get("/api/version")[0] == 200:
                    up = True
                    break
                time.sleep(0.2)
            check("the packaged router answers on the port IIS passes", up)
            if up:
                check("the control app asks for the login", get("/control/", {"X-Forwarded-For": "198.51.100.7"})[0] == 401)
                login = {"Authorization": "Basic " + base64.b64encode(f"admin:{PASSWORD}".encode()).decode(),
                         "X-Forwarded-For": "198.51.100.7:52786"}
                status, body = get("/control/", login)
                check("the web UI under the control prefix", status == 200 and "ui.js" in body, status)
            p.send_signal(signal.CTRL_BREAK_EVENT)
            try:
                code = p.wait(timeout=30)
            except subprocess.TimeoutExpired:   # the stop did not arrive: end it and fail
                p.kill()
                code = "timeout"
            check("Ctrl+Break ends the router cleanly", code == 0, code)
            log.seek(0)
            print("\n".join(log.read().decode(errors="replace").splitlines()[-8:]))
        r = run("iis\\package.py", "verify")
        check("running wrote nothing into the package", r.returncode == 0, (r.stdout + r.stderr)[-200:])
    print(f"{results.count(False)} failure(s) of {len(results)}")
    sys.exit(1 if False in results else 0)


main()
