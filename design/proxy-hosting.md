# Hosting behind a reverse proxy

> Status: proposal, not implemented. Decision and reasons: [ADR-0153](../docs/adr/0153-the-router-can-run-behind-a-reverse-proxy-on-one-loopback-port.md).

The router can run in two ways. **Standalone** (today, the default) owns its network edge: two listeners, its own TLS
certificate, a service manager that sends it signals. **Behind a proxy** it runs as an application of a web server
that owns the public port and the certificate and starts the router process: IIS on a shared Windows server, nginx,
or a Kubernetes ingress. Routing, roles, the agent protocol and the client APIs are the same in both; only the edge
differs.

## The two profiles

| | `standalone` | `proxy` |
|---|---|---|
| Listeners | API `listen` (11434) and control `control_listen` (11435) | one loopback listener; host and port from the configuration or an environment variable the host sets |
| Paths | API and control both at `/` on their own port | API at `/`, control app under `/control` |
| TLS | router (`control_tls`, `api_tls`) | the proxy; plain HTTP on loopback |
| Client address | socket peer | socket peer, or the forwarded address when the peer is a trusted proxy |
| Process | systemd unit or container; SIGTERM/SIGHUP | started by the web server or a service manager; console stop events on Windows |
| Public URL | `https://router.example.org:11435` | `https://ai.example.org/control` |

```yaml
router:
  hosting:
    mode: proxy                     # standalone (default) | proxy
    listen: 127.0.0.1:18434         # loopback only; or listen_env names a variable with the port
    listen_env: HTTP_PLATFORM_PORT  # optional: port given by the hosting module
    control_prefix: /control        # fixed path of the control app on the shared port
    trusted_proxies: [127.0.0.1/32, ::1/128]
    client_address_header: X-Forwarded-For
  public_url: https://ai.example.org/control
```

Without `hosting`, or with `mode: standalone`, nothing changes.

## One port, two audiences

The control app is mounted under `control_prefix`; the API keeps its paths at the root, so Ollama, OpenAI and
Anthropic clients use the proxy's host as before (`https://ai.example.org`, `https://ai.example.org/v1`).

| Audience | Paths |
|---|---|
| Clients | `/`, `/api/*`, `/v1/*` (OpenAI, Anthropic `/v1/messages`), `/rerank`, `/info`, session and memory paths |
| Operators | `/control/` (UI and its files), `/control/admin/*`, `/control/metrics` |
| Agents | `/control/v1/tunnel`, `/control/v1/agent/binary/{name}`, `/control/v1/heartbeat/{node}` |

The prefix is needed because the API's `/v1/{rest}` catch-all would otherwise also take `/v1/tunnel`. Both apps keep
their own middlewares, so the control paths keep Basic Auth, the admin networks and the browser headers, and the API
paths keep client authentication.

- **Agents** set `router.url: https://ai.example.org/control`. The agent appends `/v1/tunnel` to that URL, and the
  router builds agent download links from `public_url`, so no agent change is needed.
- **The web UI** builds every URL from one base (its `api()` helper and the few direct `fetch` calls), taken from the
  path it was loaded from.
- **The UI's self-call** (*Try it*, load test) goes straight to the loopback listener, not through the proxy, and keeps
  the internal token's loopback rule.

A proxy that publishes the router under a sub-path (`https://www.example.org/ai/`) needs a base path in front of both
parts. That is possible, but many Ollama clients assume the API at the host root, so a host name of its own for the
router is the recommended layout.

## Client address

Behind a proxy, the socket peer of every request is the proxy. The router therefore takes the address it checks from
one helper:

1. If the socket peer is not in `trusted_proxies`, the client address is the socket peer. A forwarded header is
   ignored.
2. If it is, the router reads `client_address_header` and takes the right-most address that is not itself a trusted
   proxy. Addresses further left were written by the client and are not used.
3. If a trusted proxy sends no usable header, the request has no client address. It matches no IP client identity,
   lies outside every network list, and is counted under a fixed key for the login failure counter.

The helper replaces the direct use of the socket peer in:

| Check | Today | Behind a proxy |
|---|---|---|
| IP client identities (`client_auth.clients.<c>.ip`) | socket peer | client address |
| Unauthenticated-source statistics and audit | socket peer | client address |
| Admin networks (ADR-0143) | socket peer | client address |
| Login failure counter (5 per address and minute) | socket peer | client address; without it one attacker would lock every operator out |
| Enrollment networks (ADR-0136) and the tunnel's logged address | socket peer | client address |
| Internal token of the UI self-call | loopback peer | unchanged: the self-call does not pass the proxy |

## What the configuration refuses

`router.py --check` and the start refuse a `proxy` configuration with the reason when:

- the listener is not a loopback address (a client that reaches it directly could forge the header);
- `api_tls` or `control_tls` is set (TLS belongs to the proxy);
- `control_auth.allow_unauthenticated_loopback` is set: behind a local proxy every request is loopback
  ([ADR-0053](../docs/adr/0053-control-port-requires-users-even-on-loopback.md));
- `control_auth.users` is empty;
- `trusted_proxies` is empty or not a list of CIDR networks;
- an IP client identity is loopback or lies in `trusted_proxies`;
- `admin_networks` is set but contains only loopback or proxy addresses, which would admit every proxied request.

The posture report adds `tls_terminated_by_proxy` (info) and lists the trusted proxies.

## Process and state

- **Stop.** On Windows, `loop.add_signal_handler` is not available. In `proxy` mode, and on Windows in general, the
  router registers `signal.signal` handlers for `SIGINT` and `SIGBREAK` that set the stop event through
  `loop.call_soon_threadsafe`, so the closing steps run: tunnels closed, registry, usage and metrics saved.
- **Stop without notice.** A hosting module may end the process without a console event. The router already saves
  usage and metrics periodically and the node registry on every change, so such a stop loses at most the last save
  interval; nothing depends on the closing steps for correctness.
- **One process.** The router keeps queues, circuit breakers and tunnels in memory and writes one state folder. The
  host must run exactly one instance: no overlapping restart, no idle shutdown, no periodic recycling. Two instances on
  the same state folder are a misconfiguration; the router takes a lock file in `state_dir` at start and refuses to run
  as a second instance.
- **Reload.** Without SIGHUP, a configuration change is applied by restarting the process or through the control API's
  existing configuration endpoint.
- **Files.** Configuration path from the command line, everything written under `state_dir`
  ([ADR-0086](../docs/adr/0086-router-runs-as-its-own-account.md)), secrets from the environment or
  `secrets.env`. Windows paths work as they are.

## The proxy's side

The router cannot check all of these, so each adapter documents them and the first deployment verifies them:

| Requirement | Why |
|---|---|
| Responses are not buffered | streaming answers (NDJSON, SSE) must reach the client token by token |
| Request timeout at least `request_timeout_s` (600 s) | non-streaming answers can take minutes without a byte |
| WebSockets are passed through | the agent tunnel is one long-lived WebSocket |
| A client disconnect closes the upstream request | the router cancels the model request and frees the node |
| `client_address_header` is set, and replaced rather than appended from untrusted input where the proxy allows it | the client address rule above |
| Exactly one process, always running | see *One process* |
| Request bodies up to the router's limit (64 MiB) | long prompts and images |

## Adapters

**IIS (first target).** The router runs with an embedded Python distribution and the hash-locked wheels
([ADR-0074](../docs/adr/0074-hash-locked-python-installs.md)); nothing is installed on the server. Two ways to
attach it, to be decided by the spike:

- *IIS starts the process* through a process-managing module that passes the port in an environment variable
  (`listen_env`). The application pool runs always, without idle timeout, recycling or overlapping restarts.
- *IIS forwards* with URL Rewrite and Application Request Routing to a router that runs as a Windows service.
  This needs ARR enabled on the server, which affects every site on it.

Both need the IIS WebSocket feature for the agent tunnel. The spike measures, for each: token-by-token streaming on
`/api/chat` and `/v1/chat/completions` with `stream: true`, a ten-minute non-streaming request, the tunnel across a
proxy restart, cancellation on client disconnect, the forwarded header, and what the process sees when IIS stops it.

**nginx and Kubernetes ingress.** Same profile: buffering off for the router's location, read timeout above
`request_timeout_s`, WebSocket upgrade passed, `X-Forwarded-For` set by the proxy.

## Planned tests

`test/selftest_proxy_hosting.py`, with the rejected cases first:

- header from an untrusted peer ignored; spoofed left-most address ignored; trusted proxy without header gives no
  address and fails the admin and enrollment networks;
- every refusal in *What the configuration refuses*, each with its reason;
- `/control/v1/tunnel` reaches the tunnel handler; no API route answers under `/control`; no control handler answers
  outside it; dot segments and encoded slashes do not cross the prefix;
- login failures of two clients behind the same proxy are counted separately;
- on Windows, a console stop event runs the closing steps.

`selftest_admin_networks.py`, `selftest_security.py` and the posture tests gain the proxy cases; the end-to-end suite
gets a run with a local reverse proxy in front of the router.

## Open questions

- Should the API part also be available under a base path, for hosts that cannot give the router its own host name?
- Should `proxy` mode accept the standardised `Forwarded` header in addition to `X-Forwarded-For`?
- Which IIS attachment the spike recommends, and whether its stop behaviour needs more than the console handler.
