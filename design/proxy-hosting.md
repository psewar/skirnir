# Hosting behind a reverse proxy

> Decisions and reasons: [ADR-0153](../docs/adr/0153-the-router-can-run-behind-a-reverse-proxy-on-one-loopback-port.md),
> [ADR-0154](../docs/adr/0154-the-router-runs-on-iis-as-a-self-contained-package.md) (IIS package),
> [ADR-0155](../docs/adr/0155-a-forwarded-client-address-may-carry-a-port.md) (ports in forwarded entries),
> [ADR-0157](../docs/adr/0157-the-router-can-run-under-a-base-path-behind-a-proxy.md) (base path).
> Operator guide: [install-router](../docs/install-router.md#behind-a-reverse-proxy). Code: `router/skirnir_router/hosting.py`,
> `router/iis/package.py`.

The router runs in one of two ways. **Standalone** (the default) owns its network edge: two listeners, its own TLS
certificate, a service manager that sends it signals. **Behind a proxy** it runs as an application of a web server that
owns the public port and the certificate and starts the router process: IIS on a shared Windows server, nginx, or a
Kubernetes ingress. Routing, roles, the agent protocol and the client APIs are the same in both; only the edge differs.

## The two profiles

| | `standalone` | `proxy` |
|---|---|---|
| Listeners | API `listen` (11434) and control `control_listen` (11435) | one loopback listener (`hosting.listen`, port optionally from `listen_env`) |
| Paths | API and control both at `/` on their own port | API at `/` or under `base_path`, control app under `control_prefix` below it |
| TLS | router (`control_tls`, `api_tls`) | the proxy; plain HTTP on loopback |
| Client address | socket peer | forwarded address when the peer is a trusted proxy |
| Instances | one per unit | one per state folder (`router.lock`) |
| Public URL | `https://router.example.org:11435` | `https://ai.example.org/control`, or `https://www.example.org/skirnir/dev/control` with a base path |

In `proxy` the configuration sets `listen` and `control_listen` to the one listener. Everything that calls the router
itself (the UI's *Try it* and load test, the decision engine's local LLM) builds its URL with `hosting.self_url`:
loopback, that listener's port and the base path.

## One port, two audiences

`app.mount` adds the control app as a sub-application under the prefix. Each app keeps its middlewares: the control
paths keep Basic Auth, the admin networks, the CSRF guard and the browser headers; the API paths keep client
authentication, which lets the prefix through (`hosting.in_control`).

| Audience | Paths |
|---|---|
| Clients | `/`, `/api/*`, `/v1/*` (OpenAI, Anthropic `/v1/messages`, sessions and memory under `/v1/skirnir`), `/rerank`, `/info` |
| Operators | `/control/` (UI and its files), `/control/admin/*`, `/control/metrics`; `/control` redirects to `/control/` |
| Agents | `/control/v1/tunnel`, `/control/v1/agent/binary/{name}`, `/control/v1/heartbeat/{node}` |

The prefix is needed because the API's `/v1/{rest}` catch-all would otherwise also take `/v1/tunnel`. It is one path
segment that the API does not use (`/api`, `/v1`, `/rerank`, `/info` are refused), and `app.mount` refuses to start
when a built API route lies under it.

Inside the control app, path checks use `hosting.control_path`, the path without the prefix: the admin-networks
exemption for `/v1/` and the CSRF guard for `/admin/`.

- **Agents** set `router.url` to the public URL including the prefix. The agent appends `/v1/tunnel`, and the router
  builds agent download links from `public_url`, so no agent change is needed.
- **The web UI** derives its base from the path it was loaded from (`BASE` in `ui.js`) and loads its icon and logo
  relative to the page, so the same files work at `/` and under the prefix.

## Base path

A proxy may publish the router below a path of an existing site instead of a host name of its own, for example IIS
applications `/skirnir/dev` and `/skirnir/test` below one site, which then share its host name, certificate and
certificate renewal. IIS forwards the full path. With `router.hosting.base_path: /skirnir/dev`, `app.mount` mounts the
API app (with the control app under its prefix) under that path in an otherwise empty root app; nothing answers
outside it, and the redirect to the control root keeps it.

`hosting.app_path` is the path without the base. The client authentication's exemptions (`/`, `/api/version`), the
error format chosen by path, the rights of clients without inference, the control app's path checks, the memory
gateway and the path forwarded to a node use it; logs and audit lines keep the full path. Clients and agents use URLs
with the base path (`https://www.example.org/skirnir/dev/v1`, `router.url: https://www.example.org/skirnir/dev/control`).
Ollama clients that accept only a host name need a host of their own (no base path).

## Client address

`hosting.client_address(request)` is the address every address-based check uses:

1. If the mode is `standalone` or the socket peer is not in `trusted_proxies`, it is the socket peer; a forwarded
   header is ignored.
2. Otherwise the router reads every `client_address_header` line, splits the entries, and walks them from the right,
   skipping trusted proxies. The first other entry is the client address. Entries further left were written by the
   client and are not used.
3. An entry may carry the client's port, as IIS writes it: `IPv4:port`, `[IPv6]:port` and `[IPv6]` count as their
   address (`hosting.forwarded_host`, [ADR-0155](../docs/adr/0155-a-forwarded-client-address-may-carry-a-port.md)).
4. No header, an entry that is no address (a name, a network, `unknown`, a port above 65535, unbalanced brackets), or
   only trusted entries: no address (`""`). Such a request matches no IP identity and lies outside every network list.

| Check | Uses |
|---|---|
| IP client identities (`client_auth.clients.<c>.ip`) | client address |
| Unauthenticated-source statistics and audit | client address |
| Admin networks (ADR-0143) | client address |
| Login failure counter (5 per address and minute) | client address, so one client behind the proxy cannot lock out the others |
| Enrollment networks (ADR-0136), the tunnel's logged and registered address | client address |
| Internal identity of the UI's self-call | loopback socket peer and no forwarded header: the self-call goes to the listener directly |

## What the configuration refuses

`hosting.parse_hosting` and `hosting.check_proxy_config` refuse, with the reason, when `router.py --check` runs and at
start:

- in `standalone`: any `hosting` key other than `mode`;
- in `proxy`: a listener that is not literal loopback (a client that reached it directly could write the header), an
  invalid port in `listen` or in the `listen_env` variable, `api_tls` or `control_tls`,
  `control_auth.allow_unauthenticated_loopback` (behind a local proxy every request arrives from loopback, ADR-0053),
  missing `control_auth.users`, empty or invalid `trusted_proxies`, a prefix that is not one free path segment, a
  header name that is not a token, and an IP client identity on loopback or in `trusted_proxies`.

ADR-0143's rule that a loopback `control_listen` needs a loopback admin network does not apply in `proxy`, because the
list is checked against the forwarded address. The posture report gives `tls_terminated_by_proxy` instead of
`api_without_tls`, and `admin_from_any_network` while the list is empty, although the listener is loopback.

## Process and state

- **One instance.** The router keeps queues, circuit breakers and tunnels in memory and writes one state folder. In
  `proxy` it takes an exclusive lock on `router.lock` in `state_dir` at start (`hosting.acquire_lock`: `flock` on
  POSIX, `msvcrt.locking` on Windows) and refuses to run as a second instance, which a host's overlapping restart
  would otherwise start.
- **Stop.** The Windows event loop has no signal handlers. On Windows the router registers `SIGINT` and `SIGBREAK`
  handlers (`hosting.install_stop_handlers`) that set the stop event through `loop.call_soon_threadsafe`, so the closing
  steps run: tunnels closed, registry, usage and metrics saved.
- **Stop without notice.** A hosting module may end the process without a console event. The router saves usage and
  metrics periodically and the node registry on every change, so such a stop loses at most the last save interval.
- **Reload.** Without SIGHUP, a configuration change is applied by restarting the process or through the control API's
  configuration endpoint.
- **Files.** Configuration path from the command line, everything written under `state_dir` (a drive path is accepted
  on Windows), secrets from the environment or `secrets.env`.

## The proxy's side

The router cannot check these; the operator guide lists them for each installation:

| Requirement | Why |
|---|---|
| Responses are not buffered | streaming answers (NDJSON, SSE) must reach the client token by token |
| Request timeout at least `request_timeout_s` (600 s) | non-streaming answers can take minutes without a byte |
| WebSockets are passed through | the agent tunnel is one long-lived WebSocket |
| A client disconnect closes the upstream request | the router cancels the model request and frees the node |
| The proxy sets or appends `client_address_header`, without a port | the client address rule above; a passed-through client header would let the client choose its address |
| Exactly one process, always running, no overlapping restart | see *One instance* |
| Request bodies up to the router's limit (64 MiB) | long prompts and images |

nginx and an ingress need buffering off for the router's location, a read timeout above `request_timeout_s`, the
WebSocket upgrade passed and `X-Forwarded-For` set by the proxy.

## The IIS package

On IIS the router runs as a self-contained package
([ADR-0154](../docs/adr/0154-the-router-runs-on-iis-as-a-self-contained-package.md), code `router/iis/package.py`):

```
skirnir-router-iis-<version>-win-amd64/
  python/          Windows embeddable CPython (python-embed.json: URL and SHA-256), Lib/site-packages with the
                   container lock's closure as win_amd64 wheels, a ._pth that lists only these and ../router
  router/          the program files the container image ships
  iis/             package.py (web-config, verify), python-embed.json, config.iis.yaml (starting configuration)
  MANIFEST.sha256  every file's hash        BUILD-INFO.json  versions, packages, lock hash, source commit
```

The configuration, the state folder and the logs live outside the package, so an update replaces the folder and keeps
them. `web-config` checks the configuration against the chosen variant before it prints anything:

| Variant | IIS module | Port | Process |
|---|---|---|---|
| `ancm` | ASP.NET Core Module V2, out of process | `ASPNETCORE_PORT` (`listen_env`) | IIS starts, restarts and stops it |
| `httpplatform` | HttpPlatformHandler | `HTTP_PLATFORM_PORT` (`listen_env`) | IIS starts, restarts and stops it |
| `arr` | URL Rewrite + Application Request Routing | fixed `hosting.listen` | a service manager outside IIS |

The rendered web.config sets the handler's `responseBufferLimit` to 0 (streaming), a request timeout of 15 minutes,
the request body limit above the router's 64 MiB, and `PYTHONDONTWRITEBYTECODE`, so running the router leaves the
package as its manifest describes. All variants need the IIS *WebSocket Protocol* feature for the agent tunnel; for
`arr`, buffering and timeouts are server-wide proxy settings.

## Tests

`test/selftest_iis_package.py` covers the package (pin, program files, Windows lock, interpreter path, web.config per
variant, configuration check, manifest); the CI job *Router IIS package* builds it on Windows and starts the packaged
router (`test/smoke_iis_package.py`).

`test/selftest_proxy_hosting.py` covers the client address rule (untrusted peer, spoofed left-most entry, ports and
brackets, unusable entries, repeated header lines), the control app's middleware under the prefix (admin networks, agents' paths, failure
counter per client, CSRF guard), the API's identities and internal token, enrollment, every configuration refusal, the
mounted route table (tunnel only under the prefix, no admin handler for dot segments or encoded slashes), the lock, the
Windows stop handler and the posture finding.
