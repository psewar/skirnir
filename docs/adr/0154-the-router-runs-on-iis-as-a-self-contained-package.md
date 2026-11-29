---
status: accepted
date: 2026-11-29
decision-makers: maintainer (drafted by Claude, accepted after the implementation in router 0.46.0 was merged)
---

# The router runs on IIS as a self-contained package

> Builds on [ADR-0153](0153-the-router-can-run-behind-a-reverse-proxy-on-one-loopback-port.md) (behind a reverse
> proxy). Supply chain: [ADR-0055](0055-pin-third-party-references-immutably.md),
> [ADR-0074](0074-hash-locked-python-installs.md), [ADR-0116](0116-an-official-container-image-for-the-router.md). Threat: TM-16.

## Context and Problem Statement

ADR-0153 lets the router run behind a reverse proxy. On a shared Windows web server with IIS, the server usually has no
Python, its operators do not want one installed system-wide for one application, and IIS expects an application folder
it can start, stop and replace. The router's other installations take their packages from the distribution (systemd)
or from the hash-locked container closure (image); neither exists on Windows.

## Decision Drivers

* Nothing installed on the server beyond what IIS needs; replacing the application folder updates the router.
* Every third-party byte pinned by hash, as for the image (ADR-0055, ADR-0074).
* The same router files and package versions as the container image, so a Windows installation tests nothing new.
* An operator cannot produce a web.config that does not fit the router configuration.
* The package is checked in CI on Windows, including a start of the packaged router.

## Considered Options

* **A self-contained package**: the router files, the Windows embeddable CPython pinned by URL and SHA-256, and the
  container lock's closure installed as win_amd64 wheels, with a manifest and a tool that renders web.config.
* **Require a Python installation on the server** and a venv per release. Rejected: a system-wide runtime the server's
  operators must maintain, and the interpreter version is no longer part of the release.
* **The container image on Windows Server.** Rejected for IIS servers: it needs a container runtime and Linux
  containers on the host, which shared web servers usually do not have.
* **A frozen executable (PyInstaller or similar).** Rejected: a further build tool in the supply chain whose output is
  harder to inspect than plain files with a manifest.
* **Port the router to ASP.NET Core.** Rejected as in ADR-0153.

## Decision Outcome

Chosen option: "A self-contained package", because it needs nothing on the server, reuses the image's locked closure
and program files, and stays plain files that a manifest can verify.

* `router/iis/package.py build` downloads the embeddable CPython named in `router/iis/python-embed.json` (python.org
  URL of that version and its SHA-256, taken from python.org's release files) and refuses it on a hash mismatch.
* It installs `router/requirements-container-lock.txt` with `--require-hashes --no-deps --only-binary=:all:` for
  `win_amd64` and the interpreter's minor version, leaving out what `router/requirements.txt` marks
  `sys_platform != "win32"` (uvloop). The lock already holds every published hash of each version, so no Windows lock is
  needed, and the versions are the image's. `--no-compile`: no bytecode in the package.
* The interpreter's `._pth` lists only its standard library, the installed packages and the router, without
  `import site`: nothing from the environment or the user's site folder.
* The program files are those the image copies (a self-test compares the lists). `MANIFEST.sha256` lists every file,
  `BUILD-INFO.json` the router and Python versions, the packages, the lock's hash and the source commit;
  `iis/package.py verify` checks a folder against the manifest (missing, changed, added files).
* `iis/package.py web-config --variant ancm|httpplatform|arr` loads the router configuration, refuses it unless
  `router.hosting.mode` is proxy with the listener the variant needs (`ASPNETCORE_PORT`, `HTTP_PLATFORM_PORT`, or a
  fixed listener for arr), and only then prints web.config: handler with unbuffered responses, a request timeout above
  the router's, the router's body limit, `PYTHONDONTWRITEBYTECODE`, the configuration path escaped.
* CI builds the package on Windows and runs `test/smoke_iis_package.py` with the package's own Python: imports,
  `--check`, web-config and its refusal, manifest, a start on the port IIS would pass, the UI under the prefix, Ctrl+Break,
  and an unchanged manifest after the run.

### Consequences

* Good, because a server needs only IIS and the module of the chosen variant; an update replaces one folder.
* Good, because the package pins its interpreter and every package by hash and can be verified on the server.
* Good, because the configuration check runs before a web.config exists, so a variant that cannot work is refused.
* Bad, because the embeddable CPython must be refreshed in `python-embed.json` when its line gets security fixes, and
  every locked package needs a wheel for that minor version on Windows (the build fails otherwise).
* Bad, because the variants' IIS modules (ASP.NET Core Module, HttpPlatformHandler, ARR) are installed and maintained
  by the server's operators; the package cannot check their versions or server-wide settings.
* Neutral: the arr variant needs a service manager for the router outside IIS.

### Confirmation

`test/selftest_iis_package.py` in CI (Linux): the pin, the program files against the Dockerfile, the Windows lock
(exactly the marked packages dropped, every hash of the rest kept), the closed `._pth`, each web.config parsed and its
settings checked, the configuration check per variant and the command's refusal, the manifest check. The CI job
*Router IIS package* builds and starts the package on Windows (`test/smoke_iis_package.py`).
