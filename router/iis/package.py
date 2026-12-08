#!/usr/bin/env python3
"""The router as an IIS application on Windows (ADR-0154): build the package, render its web.config, verify it.

    python router/iis/package.py build [--out dist] [--cache DIR]
        Router files, the Windows embeddable CPython of python-embed.json (SHA-256 checked) and the router's locked
        dependency closure (router/requirements-container-lock.txt, --require-hashes, win_amd64 wheels only) into
        <out>/skirnir-router-iis-<version>-win-amd64/ and a .zip of it, with MANIFEST.sha256 and BUILD-INFO.json.
        Runs on Linux or Windows with Python 3.11+ and pip.

    python\\python.exe iis\\package.py web-config --variant ancm|httpplatform|arr --config <config.yaml> --logs <dir>
        In the unpacked package: check that the router configuration runs behind a proxy with the listener the variant
        needs (router.hosting, ADR-0153), then print web.config for the application folder.

    python\\python.exe iis\\package.py verify [<package folder>]
        Every file against MANIFEST.sha256: nothing missing, changed or added.

Variants: ancm (ASP.NET Core Module V2, out of process, port in ASPNETCORE_PORT), httpplatform (HttpPlatformHandler,
port in HTTP_PLATFORM_PORT) - IIS starts and restarts the router; arr (URL Rewrite + Application Request Routing to a
router that runs as its own service on hosting.listen).
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from xml.sax.saxutils import quoteattr

HERE = os.path.dirname(os.path.abspath(__file__))
# in the repository this file is router/iis/package.py, in the package iis/package.py next to router/
ROUTER = os.path.dirname(HERE) if os.path.exists(os.path.join(os.path.dirname(HERE), "router.py")) \
    else os.path.join(os.path.dirname(HERE), "router")
EMBED = os.path.join(HERE, "python-embed.json")
LOCK = os.path.join(ROUTER, "requirements-container-lock.txt")
REQUIREMENTS = os.path.join(ROUTER, "requirements.txt")
# the router's program files besides its package, as router/Dockerfile copies them (selftest_iis_package keeps them in step)
PROGRAM_FILES = ("router.py", "ui.html", "ui.js", "ui.css", "skirnir.png", "favicon.png", "config.example.yaml",
                 "config.minimal.yaml", "decision-tfidf.json", "quality-probes.example.yaml")
IIS_FILES = ("package.py", "python-embed.json", "config.iis.yaml")
MANIFEST, BUILD_INFO = "MANIFEST.sha256", "BUILD-INFO.json"
PORT_ENV = {"ancm": "ASPNETCORE_PORT", "httpplatform": "HTTP_PLATFORM_PORT"}
VARIANTS = ("ancm", "httpplatform", "arr")
MAX_BODY = 64 * 1024 * 1024 + 1024 * 1024   # the router's request limit (64 MiB) plus room for headers and framing
ENTRY = re.compile(r"([A-Za-z0-9._-]+)==(\S+)")


def fail(message):
    print(f"ERROR: {message}", file=sys.stderr)
    sys.exit(2)


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def router_version():
    with open(os.path.join(ROUTER, "skirnir_router", "common.py"), encoding="utf-8") as f:
        m = re.search(r'^VERSION = "([^"]+)"', f.read(), re.M)
    return m.group(1) if m else fail("VERSION not found in skirnir_router/common.py")


def load_embed():
    with open(EMBED, encoding="utf-8") as f:
        spec = json.load(f)
    v = spec.get("version", "")
    if not re.fullmatch(r"3\.\d+\.\d+", v) or spec.get("url") != f"https://www.python.org/ftp/python/{v}/python-{v}-embed-amd64.zip" \
            or not re.fullmatch(r"[0-9a-f]{64}", spec.get("sha256", "")):
        fail(f"{EMBED}: version, python.org url of that version and a sha256 expected")
    return spec


def linux_only(requirements_path=REQUIREMENTS):
    """Packages router/requirements.txt marks as not for Windows (sys_platform != "win32")."""
    names = set()
    with open(requirements_path, encoding="utf-8") as f:
        for line in f:
            code = line.split("#", 1)[0]
            if 'sys_platform != "win32"' in code.replace("'", '"') and (m := re.match(r"\s*([A-Za-z0-9._-]+)", code)):
                names.add(m.group(1).lower())
    return names


def windows_lock(lock_path=LOCK, exclude=None):
    """The lock's entries (with their hashes) without the Linux-only packages; returns (text, kept, dropped)."""
    exclude = linux_only() if exclude is None else exclude
    out, kept, dropped, current = [], [], [], None
    with open(lock_path, encoding="utf-8") as f:
        for line in f:
            if line.startswith("#") or not line.strip():
                continue
            if not line[0].isspace():
                m = ENTRY.match(line)
                if not m:
                    fail(f"{lock_path}: unexpected line {line.strip()!r}")
                current = m.group(1).lower() not in exclude
                (kept if current else dropped).append(f"{m.group(1)}=={m.group(2)}")
            if current:
                out.append(line.rstrip("\n"))
    return "\n".join(out) + "\n", kept, dropped


def pth_text(version):
    """The embeddable interpreter's search path: its standard library, the locked packages and the router; nothing
    from the environment or the user's site folder."""
    minor = "".join(version.split(".")[:2])
    return f"python{minor}.zip\n.\nLib\\site-packages\n..\\router\n"


def download(spec, cache):
    name = spec["url"].rsplit("/", 1)[1]
    path = os.path.join(cache, name)
    if not (os.path.exists(path) and sha256_file(path) == spec["sha256"]):
        os.makedirs(cache, exist_ok=True)
        with urllib.request.urlopen(spec["url"], timeout=120) as r, open(path + ".part", "wb") as f:
            shutil.copyfileobj(r, f)
        os.replace(path + ".part", path)
    if sha256_file(path) != spec["sha256"]:
        fail(f"{name}: SHA-256 does not match python-embed.json; refusing to use it")
    return path


def write_manifest(root):
    lines = []
    for dirpath, dirnames, files in os.walk(root):
        dirnames.sort()
        for name in sorted(files):
            rel = os.path.relpath(os.path.join(dirpath, name), root).replace(os.sep, "/")
            if rel != MANIFEST:
                lines.append(f"{sha256_file(os.path.join(dirpath, name))}  {rel}")
    with open(os.path.join(root, MANIFEST), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    return len(lines)


def verify(root):
    """(missing, changed, added) relative paths against MANIFEST.sha256."""
    listed = {}
    with open(os.path.join(root, MANIFEST), encoding="utf-8") as f:
        for line in f:
            digest, _, rel = line.rstrip("\n").partition("  ")
            listed[rel] = digest
    present = set()
    for dirpath, _, files in os.walk(root):
        for name in files:
            rel = os.path.relpath(os.path.join(dirpath, name), root).replace(os.sep, "/")
            if rel != MANIFEST and "__pycache__/" not in rel + "/" and not rel.endswith(".pyc"):
                present.add(rel)
    missing = sorted(set(listed) - present)
    added = sorted(present - set(listed))
    changed = sorted(rel for rel in set(listed) & present if sha256_file(os.path.join(root, rel)) != listed[rel])
    return missing, changed, added


def cmd_build(a):
    spec, version = load_embed(), router_version()
    minor = ".".join(spec["version"].split(".")[:2])
    name = f"skirnir-router-iis-{version}-win-amd64"
    root = os.path.join(os.path.abspath(a.out), name)
    if os.path.exists(root):
        shutil.rmtree(root)
    zipped = download(spec, a.cache or os.path.join(os.path.abspath(a.out), ".cache"))
    python_dir = os.path.join(root, "python")
    with zipfile.ZipFile(zipped) as z:
        z.extractall(python_dir)
    pth = [n for n in os.listdir(python_dir) if n.endswith("._pth")]
    if len(pth) != 1:
        fail(f"expected one ._pth file in the embeddable package, found {pth}")
    with open(os.path.join(python_dir, pth[0]), "w", encoding="utf-8", newline="\r\n") as f:
        f.write(pth_text(spec["version"]))
    text, kept, dropped = windows_lock()
    with tempfile.TemporaryDirectory() as tmp:
        req = os.path.join(tmp, "requirements-windows.txt")
        with open(req, "w", encoding="utf-8") as f:
            f.write(text)
        # --no-compile: no bytecode in the package (the router runs with PYTHONDONTWRITEBYTECODE, MANIFEST stays exact)
        cmd = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--no-input", "--require-hashes",
               "--no-deps", "--no-compile", "--only-binary=:all:", "--platform", "win_amd64", "--implementation", "cp",
               "--python-version", minor, "--target", os.path.join(python_dir, "Lib", "site-packages"), "-r", req]
        if subprocess.run(cmd).returncode != 0:
            fail("pip could not install the locked wheels for win_amd64 (a package without a wheel for "
                 f"CPython {minor} on Windows, or a hash mismatch)")
    router_out = os.path.join(root, "router")
    shutil.copytree(os.path.join(ROUTER, "skirnir_router"), os.path.join(router_out, "skirnir_router"),
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    for f in PROGRAM_FILES:
        shutil.copy2(os.path.join(ROUTER, f), router_out)
    os.makedirs(os.path.join(root, "iis"))
    for f in IIS_FILES:
        shutil.copy2(os.path.join(HERE, f), os.path.join(root, "iis"))
    info = {"router_version": version, "python": spec, "lock": os.path.basename(LOCK), "lock_sha256": sha256_file(LOCK),
            "packages": kept, "left_out_linux_only": dropped, "source_commit": git_commit()}
    with open(os.path.join(root, BUILD_INFO), "w", encoding="utf-8", newline="\n") as f:
        json.dump(info, f, indent=1)
    count = write_manifest(root)
    archive = shutil.make_archive(root, "zip", os.path.dirname(root), name)
    print(f"{root}\n{archive} (sha256 {sha256_file(archive)}): router {version}, Python {spec['version']}, "
          f"{len(kept)} packages, {count} files")


def git_commit():
    if not os.path.isdir(os.path.join(os.path.dirname(ROUTER), ".git")):
        return None
    r = subprocess.run(["git", "-C", os.path.dirname(ROUTER), "rev-parse", "HEAD"], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else None


def check_config(path, variant):
    """The router configuration's hosting block for this variant: None or an error text."""
    sys.path.insert(0, ROUTER)
    from skirnir_router import config
    from skirnir_router.outcome import failed
    cfg = config.Config.load(path, use_overrides=False)
    if failed(cfg):
        return f"{path}: {cfg.message}"
    hosting = cfg.raw["router"].get("hosting") or {}
    if hosting.get("mode") != "proxy":
        return f"{path}: router.hosting.mode must be proxy (ADR-0153)"
    wanted = PORT_ENV.get(variant)
    if hosting.get("listen_env") != wanted:
        return (f"{path}: variant {variant} needs router.hosting.listen_env: {wanted}" if wanted else
                f"{path}: variant arr runs the router as its own service on router.hosting.listen; remove listen_env")
    return None


def web_config(variant, config_path, logs, listen=None):
    """web.config for the package folder. IIS starts python\\python.exe (ancm, httpplatform) or forwards to listen (arr)."""
    body_limit = f'<security><requestFiltering><requestLimits maxAllowedContentLength="{MAX_BODY}" /></requestFiltering></security>'
    if variant == "arr":
        target = f"http://{listen}{{UNENCODED_URL}}"
        inner = ("<rewrite><rules><rule name=\"skirnir-router\" stopProcessing=\"true\"><match url=\".*\" />"
                 f"<action type=\"Rewrite\" url={quoteattr(target)} /></rule></rules></rewrite>")
    else:
        args = f'.\\router\\router.py "{config_path}"'
        module, element = ("AspNetCoreModuleV2", "aspNetCore") if variant == "ancm" else ("httpPlatformHandler", "httpPlatform")
        extra = ' hostingModel="outofprocess" shutdownTimeLimit="30"' if variant == "ancm" else ' startupRetryCount="3" processesPerApplication="1"'
        stdout = os.path.join(logs, "stdout")
        # As an application below another site (base_path, ADR-0157) the parent's handlers are inherited; an ASP.NET Core
        # or HttpPlatformHandler parent would otherwise answer first. Removing an absent entry is allowed.
        inner = ('<handlers><remove name="aspNetCore" /><remove name="httpPlatformHandler" />'
                 f'<add name="skirnir-router" path="*" verb="*" modules="{module}" resourceType="Unspecified" '
                 f'responseBufferLimit="0" /></handlers>'
                 f'<{element} processPath=".\\python\\python.exe" arguments={quoteattr(args)} startupTimeLimit="120" '
                 f'requestTimeout="00:15:00" stdoutLogEnabled="true" stdoutLogFile={quoteattr(stdout)}{extra}>'
                 '<environmentVariables><environmentVariable name="PYTHONUNBUFFERED" value="1" />'
                 '<environmentVariable name="PYTHONDONTWRITEBYTECODE" value="1" /></environmentVariables>'
                 f'</{element}>')
    return ('<?xml version="1.0" encoding="utf-8"?>\n<!-- generated by iis/package.py web-config (ADR-0154); '
            f'variant {variant} -->\n<configuration><system.webServer>{inner}{body_limit}</system.webServer></configuration>\n')


def cmd_web_config(a):
    if a.variant != "arr" and '"' in a.config:
        fail("the configuration path must not contain a double quote")
    problem = check_config(a.config, a.variant)
    if problem:
        fail(problem)
    listen = None
    if a.variant == "arr":
        sys.path.insert(0, ROUTER)
        from skirnir_router import config
        listen = config.Config.load(a.config, use_overrides=False).hosting.listen
        host, _, port = listen.rpartition(":")
        listen = f"[{host}]:{port}" if ":" in host else listen
    sys.stdout.write(web_config(a.variant, os.path.abspath(a.config), os.path.abspath(a.logs), listen))


def cmd_verify(a):
    root = os.path.abspath(a.folder or os.path.dirname(HERE))
    if not os.path.exists(os.path.join(root, MANIFEST)):
        fail(f"{root} has no {MANIFEST}")
    missing, changed, added = verify(root)
    for label, items in (("missing", missing), ("changed", changed), ("added", added)):
        for rel in items:
            print(f"{label}: {rel}")
    if missing or changed or added:
        fail(f"{root} does not match {MANIFEST}")
    print(f"{root}: every file matches {MANIFEST}")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("build")
    s.add_argument("--out", default="dist")
    s.add_argument("--cache")
    s = sub.add_parser("web-config")
    s.add_argument("--variant", choices=VARIANTS, required=True)
    s.add_argument("--config", required=True)
    s.add_argument("--logs", required=True)
    s = sub.add_parser("verify")
    s.add_argument("folder", nargs="?")
    a = p.parse_args(argv)
    {"build": cmd_build, "web-config": cmd_web_config, "verify": cmd_verify}[a.cmd](a)


if __name__ == "__main__":
    main()
