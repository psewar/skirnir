---
status: accepted
date: 2026-11-29
decision-makers: maintainer (drafted by Claude; the operator publishes the router as IIS applications below an existing site)
---

# The router can run under a base path behind a proxy

> Extends [ADR-0153](0153-the-router-can-run-behind-a-reverse-proxy-on-one-loopback-port.md) (behind a reverse proxy),
> which left this as an open question. Package: [ADR-0154](0154-the-router-runs-on-iis-as-a-self-contained-package.md).
> Design: [design/proxy-hosting.md](../../design/proxy-hosting.md).

## Context and Problem Statement

ADR-0153 publishes the router at the root of a host name of its own. Shared web servers often have one site with one
host name and certificate, and applications live below it as paths, for example IIS applications `/skirnir/dev` and
`/skirnir/test` below an existing site, as other applications on the same servers do. IIS forwards such a request with
its full path (`/skirnir/dev/api/tags`) to the process it starts; the ASP.NET Core Module and HttpPlatformHandler do not
strip the application's path. The router's routes, its client authentication exemptions, the paths it forwards to the
nodes and its calls to itself all assumed the host root, so every request below a path would have been answered 404.

## Decision Drivers

* Use the site, host name, certificate and certificate renewal that already exist, instead of a host name per
  environment.
* Routes, checks and forwarded paths stay the router's own (`/api/...`, `/v1/...`, `/control/...`), whatever path the
  proxy publishes it under.
* Nothing changes without the setting.

## Considered Options

* **`router.hosting.base_path`**: in proxy mode, the router mounts the API (and the control app below it) under the
  configured path, and every check and forwarded path uses the path without it.
* **Let the proxy strip the path** (URL Rewrite and Application Request Routing). Rejected: it needs ARR enabled
  server-wide on a shared server and a router outside IIS's process management, and redirects and the web UI would see
  paths the browser does not use.
* **A host name per environment** (ADR-0153's layout). Kept for installations that have one; rejected where the site's
  paths are the convention, because every environment would need DNS, a certificate and its renewal.

## Decision Outcome

Chosen option: "`router.hosting.base_path`", because the router keeps its own paths and needs nothing from the proxy
beyond forwarding.

* `base_path` (mode proxy only) is one to four lower-case segments without a trailing slash, e.g. `/skirnir/dev`;
  absent or empty means the host root, as before.
* `app.mount` mounts the API app (with the control app under `control_prefix`) under the base path; nothing answers
  outside it. The redirect from the control prefix to its root keeps the base path.
* `hosting.app_path` gives the path without the base: the client authentication's exemptions (`/`, `/api/version`), the
  error format, the rights of clients without inference, the control app's path checks, the memory gateway and the path
  forwarded to a node use it. Logs and audit lines keep the full path.
* The router's calls to itself (`hosting.self_url`: UI *Try it*, load test, the decision engine's local LLM) include the
  base path.
* The web UI already builds its URLs from the path it was loaded from; agents and clients use URLs with the base path
  (`https://<host>/skirnir/dev/control`, `https://<host>/skirnir/dev/v1`).
* The rendered web.config removes the handlers `aspNetCore` and `httpPlatformHandler` before adding its own, so an
  ASP.NET Core or HttpPlatformHandler parent site does not answer the application's requests.

### Consequences

* Good, because the router can live below an existing site and reuse its host name, certificate and renewal.
* Good, because routes and checks do not depend on where the proxy publishes the router.
* Bad, because Ollama clients that only accept a host (no path) cannot reach a router under a base path; OpenAI and
  Anthropic clients take a base URL with a path.
* Bad, because the base path is case-sensitive in the router while IIS matches applications case-insensitively; a
  request with other capitalisation reaches the application and gets 404.

### Confirmation

`test/selftest_proxy_hosting.py`: invalid base paths refused, base path only in proxy mode; the path the routes see and
the control path below the base; `/api/version` exempt and the OpenAI error format under it; routes, tunnel, UI and the
redirect under the base path and nothing outside; the self-call URL. `test/selftest_iis_package.py`: the web.config
removes the parent's handlers. `test/smoke_iis_package.py` starts the packaged router below `/skirnir/dev`.
