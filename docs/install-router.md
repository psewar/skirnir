# Installing the router

**English** · [Deutsch](install-router.de.md) · [README](../README.md)

The router is one Python process with a systemd unit. This page covers a fresh installation on Debian or Ubuntu, the
TLS certificate, the firewall, secrets, the optional decision engine and the command-line tools. Docker, Podman, Unraid,
TrueNAS or Synology: see [Container](#container). GPU nodes are in [install-agent.md](install-agent.md), the
configuration in [configuration.md](configuration.md).

## Requirements

| What | Details |
|---|---|
| Operating system | Debian 12 or Ubuntu (or comparable; `install.sh` supports Debian and Ubuntu, elsewhere follow [Manual installation](#manual-installation)). A system container (LXC) is fine; for Docker or Podman use the router image ([Container](#container)). On Windows the router runs with the default event loop (development). Debian 13 (OpenSSL 3.5) also gives the TLS links a post-quantum key exchange, Debian 12 (OpenSSL 3.0) a classical one ([Post-quantum key exchange](#post-quantum-key-exchange)). |
| Python | 3.11 or newer |
| Packages | `python3`, `python3-venv`, `python3-aiohttp`, `python3-yaml`, `python3-cryptography`, `python3-paho-mqtt`, `python3-uvloop`, `curl`, `jq` (`install.sh` installs missing ones). `python3-paho-mqtt` is needed only for Home Assistant over MQTT (`install.sh --without-mqtt` leaves it out). What the distribution lacks or ships too old (on Debian 12: `asyncpg` for a PostgreSQL session store) comes into the venv only from the hash-locked `router/requirements-lock.txt` (ADR-0074). A SQLite session store (`sqlite:///...`, ADR-0114) uses Python's own `sqlite3` and needs SQLite 3.37 or newer (Debian 12 has 3.40). |
| Ports | **11434** for clients (Ollama, OpenAI and Anthropic APIs), **11435** for the agents' tunnel, the web UI, `/admin/*` and `/metrics` |
| Name and certificate | A DNS name that clients and nodes use (`<name>`, e.g. `router.example.net`) and a TLS certificate for it, see [TLS certificate](#tls-certificate) |

## Install with install.sh

From the `router/` folder of a clone or release ([ADR-0069](adr/0069-router-install-script.md)):

```bash
sudo bash router/install.sh            # install or upgrade
sudo bash router/install.sh --check    # only report what is missing or wrong, change nothing
```

Before changing anything the script checks: root, Debian/Ubuntu, Python 3.11 or newer, a complete source folder. Then it

1. installs missing packages with `apt`,
2. replaces the program files in `/opt/skirnir-router` (`router.py`, the package `skirnir_router/`, `ui.html`, `ui.js` and `ui.css`, the example
   configurations, `decision-tfidf.json`, `render-env.sh` …),
3. creates the venv `/opt/skirnir-router/venv` (`--system-site-packages`); `skirnir_router/pydeps.py` lists the
   requirements of `requirements-session.txt` the distribution does not meet, and pip installs exactly those from
   `requirements-lock.txt` with `--require-hashes --no-deps` - pinned versions, every artifact checked against its
   SHA-256; an unmet requirement without a lock entry stops the install (ADR-0074),
4. copies the systemd units to `/etc/systemd/system/` and runs `systemctl daemon-reload`,
5. never touches the configuration: without `/etc/skirnir-router/config.yaml` it prints the `--init` command as the next step;
   with one it checks it as the service will read it (`router.py --check --files` without capabilities, then `--posture`)
   and tells you to start or restart the service.

The last line is always `STATE: installed`, `STATE: checked` or `STATE: refused` (with the reason above it).
**Upgrade** = run the script again from the new release, then `systemctl restart skirnir-router`. Options: `--prefix DIR`
(default `/opt/skirnir-router`), `--config-dir DIR` (default `/etc/skirnir-router`); `--without-mqtt` for a router without
Home Assistant: the MQTT library (`python3-paho-mqtt`, `paho-mqtt` from the lock) is not installed, and the script refuses
while `config.yaml` names an MQTT broker (`mqtt.host`); without the option it is installed as before (ADR-0104).
`--root DIR`, `--no-venv` and `--os-release FILE` are for packaging and tests (`--help` lists them).

**After a distribution upgrade** (for example Debian 12 to 13) run `install.sh` again, then restart the router. The upgrade
brings a new Python version, and the venv's packages belong to the old one: until then the router lacks what pip had
installed there, such as `asyncpg` for a PostgreSQL session store. The script recognises such a venv and creates it again;
`--check` reports it as `Outdated venv` ([ADR-0214](adr/0214-the-router-install-creates-a-venv-of-another-python-version-again.md)).
With a manual installation, delete `/opt/skirnir-router/venv` and create it again as described there.

## First configuration

Easiest ([ADR-0067](adr/0067-guided-first-configuration.md)):

```bash
sudo python3 /opt/skirnir-router/router.py --init /etc/skirnir-router --public-url https://<name>:11435
```

`--init` writes `/etc/skirnir-router/config.yaml` from [router/config.minimal.yaml](../router/config.minimal.yaml):

- asks the password for the web UI and admin API without echo (twice on a terminal, at least 12 characters) and stores only
  its PBKDF2 hash under `control_auth.users` (user `admin`, or `--user <name>`),
- generates one client token (`--client <name>`, default `my-client`), shows it **once** and stores only its sha256,
- sets `client_auth.mode: enforce`, `locked: true`, `api_tls: true` and the role `standard` with `qwen3:8b`,
- takes the certificate paths from `--cert` and `--key` (default `/etc/skirnir-router/certs/fullchain.pem` and `privkey.pem`),
- creates the file owner-only (0600) and refuses if it already exists, then runs the same checks as `--check` and `--posture`.
  The last line is `INIT: written` or `INIT: refused`.

By hand instead: copy [router/config.example.yaml](../router/config.example.yaml) (the full reference) or
`config.minimal.yaml` to `/etc/skirnir-router/config.yaml` (mode 0600) and adapt `public_url`, certificate paths, roles,
catalogue and clients. Password hashes for the UI come from `python3 router.py --hash` (asks without echo); a client hash is
the sha256 of its token:

```bash
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'    # a new token
printf '%s' '<token>' | sha256sum                                # its token_sha256
```

What each section means: [configuration.md](configuration.md).

## TLS certificate

The control port uses `router.control_tls` (`cert`, `key`); with `router.api_tls: true` the API port uses the same
certificate. `api_tls` defaults to `false` and a control port without `control_tls` speaks plain HTTP, so set both
(`config.minimal.yaml` and `--init` do).

Two ways:

- **A public certificate**, e.g. from Let's Encrypt. If the router is not reachable from the internet, use the DNS-01
  challenge (an ACME client with a DNS provider plugin). Agents, Home Assistant and other clients trust it without further
  steps.
- **A private CA.** Every agent then needs `router.ca_file: <pem>` (Linux `setup --ca-file`, see
  [install-agent.md](install-agent.md#trusting-the-routers-certificate)), and every client must trust the CA too (Home
  Assistant, scripts, browsers).

The service runs as root **without capabilities** ([ADR-0044](adr/0044-systemd-hardening-root-kept-for-now.md)): root then
reads only files whose owner permissions allow it, like any other user. Keep the key owned by root with mode 0600 (or 0640)
and the folders on the path traversable. A key readable only through a group or another user fails at start. Check it the way
the service reads it:

```bash
sudo setpriv --inh-caps=-all --bounding-set=-all /opt/skirnir-router/venv/bin/python \
  /opt/skirnir-router/router.py --check /etc/skirnir-router/config.yaml --files
```

`skirnir-router-cert.path` restarts the router when the certificate file changes. It watches
`/etc/skirnir-router/certs/fullchain.pem`, the path `router.py --init` and both example configurations use; if your
`control_tls.cert` is elsewhere, adjust `PathChanged=` in `/etc/systemd/system/skirnir-router-cert.path`. Enable it with
`systemctl daemon-reload && systemctl enable --now skirnir-router-cert.path`.

The router only reads certificate and key. Its unit shows it `/etc/skirnir-router/certs` and `/etc/skirnir-router/tls`
(the folder of installations set up before `router.py --init`) read-only, so a compromised router cannot replace them
([ADR-0073](adr/0073-close-router-paths-to-host-privileges.md), [ADR-0082](adr/0082-older-certificate-folder-read-only-for-the-router.md)).
The rest of `/etc/skirnir-router` stays writable for the router: keep certificate and key in one of these two folders or
outside the router's writable folders (`/etc/skirnir-router`, `/var/lib/skirnir-router`, `/var/log/skirnir-router`).
Make `certs` and `tls` real folders, not symlinks: systemd protects a link's target, but the router could replace the
link itself.

## Post-quantum key exchange

The router's TLS uses the key exchange its OpenSSL offers. From OpenSSL 3.5 on it offers and prefers the hybrid group
X25519MLKEM768 (X25519 combined with ML-KEM-768) on the control and API port and on its own connections (cloud
providers, Hindsight, session store, MQTT), and falls back to a classical group for a peer without it. A recording of a
hybrid session stays confidential even once a quantum computer breaks X25519
([ADR-0207](adr/0207-tls-links-prefer-a-hybrid-post-quantum-key-exchange-with-a-classical-fallback.md)). Nothing needs
to be configured for that.

| Runtime | OpenSSL | Hybrid by default | `hybrid_required` possible |
|---|---|---|---|
| Router image ([Container](#container)) | 3.5 | yes | yes (Python 3.15) |
| Debian 13 (`install.sh`) | 3.5 | yes | no (Python 3.13) |
| Ubuntu 26.04 LTS | 3.5 | yes | only with Python 3.15 or newer |
| IIS package | 3.5 for the router's own connections | IIS decides for clients and agents | no (reverse proxy) |
| Debian 12, Ubuntu 24.04 LTS | 3.0 | no | no |

The start log says what the runtime does, for example
`TLS key exchange: hybrid post-quantum X25519MLKEM768 preferred, classical fallback (Python 3.15.2 with OpenSSL 3.5.9 ...)`
or `TLS key exchange: classical only (...)`. A runtime without ML-KEM is also the posture finding
`tls_key_exchange_classical` (medium) on every start and in `router.py --posture`.

**Requiring it.** `router.control_tls.key_exchange: hybrid_required` restricts both ports to the hybrid groups
X25519MLKEM768, SecP256r1MLKEM768 and SecP384r1MLKEM1024 and therefore to TLS 1.3: an agent, browser or client without
them fails the handshake before it sends anything. It needs `control_tls`, OpenSSL 3.5 and Python 3.15 (the router
image); on another runtime the router does not start (exit code 2) and says what is missing. Behind a reverse proxy the
configuration refuses it, because the proxy decides
([ADR-0208](adr/0208-router-and-agent-can-require-the-hybrid-key-exchange-on-their-links.md)). Before switching it on,
check every client: current browsers, Go 1.24 or newer and curl or Python on OpenSSL 3.5 have the hybrid group, Home
Assistant or scripts on OpenSSL 3.0 do not. The node view shows what each agent's tunnel gets now.

```yaml
router:
  control_tls:
    cert: /etc/skirnir-router/certs/fullchain.pem
    key: /etc/skirnir-router/certs/privkey.pem
    key_exchange: hybrid_required   # default: hybrid_preferred
```

**Per node.** An agent from 0.45.0 on reports the group its tunnel negotiated: `tunnel_key_exchange` in `/admin/state`
and the node view ([ADR-0209](adr/0209-the-key-exchange-of-the-runtime-and-of-each-tunnel-is-reported-as-a-fact.md)).
A group without ML-KEM (`X25519`, `CurveP256`, ... from a router or proxy on OpenSSL 3.0) is the node finding
`tunnel_key_exchange_classical`; `none` means the tunnel runs over plain `ws://`. An agent can require the hybrid group
on its side too, see [install-agent.md](install-agent.md#post-quantum-key-exchange).

**Behind a reverse proxy** the proxy's TLS library decides, and the posture report notes `tls_key_exchange_at_proxy`.
nginx or HAProxy on OpenSSL 3.5 offer the hybrid group by default. IIS uses Windows' Schannel, which according to
Microsoft has it on Windows 11 and Windows Server 2025 with current updates, for TLS 1.3 only and not enabled by
default; Microsoft enables it with `Enable-TlsEccCurve -Name X25519_MLKEM768 -Position 0`.

Certificates and the agents' identities stay classical
([ADR-0210](adr/0210-certificates-node-identities-and-pins-stay-classical-for-now.md)): forging them needs a quantum
computer at the time of the attack, while a recorded key exchange can be broken later. Why and what changes where:
[design/post-quantum-cryptography.md](../design/post-quantum-cryptography.md).

## Start the service

```bash
sudo systemctl enable --now skirnir-router
journalctl -u skirnir-router -f
```

The start log lists the posture findings (lines `posture …`). Then open `https://<name>:11435/` and log in.

| Unit | Purpose |
|---|---|
| `skirnir-router.service` | The router. Runs `/opt/skirnir-router/venv/bin/python router.py /etc/skirnir-router/config.yaml` as its own account `skirnir-router` without capabilities, `NoNewPrivileges`, `ProtectSystem=strict`, `ProtectHome=tmpfs`, `PrivateTmp`, `UMask=0077` (ADR-0086); since router 0.42.15 also without devices, kernel logs, clock, hostname, namespaces or real-time scheduling, `/proc` limited to itself, only IP, Unix and netlink sockets and the system calls of an ordinary service (ADR-0138; `systemd-analyze security` 1.5 instead of 4.9). Writes only its state directory `/var/lib/skirnir-router` (`router.state_dir`) and its log directory `/var/log/skirnir-router`; `/etc/skirnir-router` stays root's and is read through the group. Reads `secrets.env` as environment. `install.sh` and `deploy.py` create the account and set owners and modes with `router-layout.sh`. |
| `skirnir-router-cert.path` + `.service` | Optional: restart on a renewed certificate (see above). |
| `skirnir-router-secrets.service` | Renders `secrets.env` before the router starts (`render-env.sh`, from a secret store or a root-only file); does nothing without `render-env.conf`. A secret store that is not ready does not hold up the start: the router starts with the `secrets.env` it has (ADR-0180). |
| `skirnir-router-secrets.timer` + `-secrets-refresh.service` | Optional: renders 40 s after boot and daily and restarts the router when a secret changed. While the secret store is not ready (no answer or a 5xx status), it tries again every 30 s, at most 40 times an hour (ADR-0180). |

## Firewall

- **11435**: only from the GPU nodes (agent tunnel) and admin machines (web UI, Prometheus). The agents connect outbound to
  it; nodes need no inbound rule.
- **11434**: from the clients (Home Assistant, Node-RED, workstations).
- The default `control_listen` without a configuration entry is `127.0.0.1:11435` ([ADR-0040](adr/0040-authentication-fails-closed-control-port-on-loopback-by-default.md));
  set it (`0.0.0.0:11435` in `config.minimal.yaml`) for remote agents and browsers.
- **Admin part of 11435**: the agents need the port, but the web UI, `/admin/*` and `/metrics` need not answer their
  networks. List the admin machines, Prometheus and a reverse proxy's address in `router.admin_networks` (CIDR, for
  example `[192.0.2.0/24, 127.0.0.1/32]`). Every other address then gets 403 before the login, while `/v1/` (tunnel,
  agent binary, heartbeat) stays reachable. Include `127.0.0.1/32` when `deploy.py` or a local reverse proxy asks from
  the router host. A plain reverse proxy in front of the two ports makes the router see the proxy's address, so segment
  there; with `router.hosting.mode: proxy` the list applies to the forwarded client address instead (see
  [Behind a reverse proxy](#behind-a-reverse-proxy)). Empty or absent means any
  address, as before. A loopback `control_listen` needs a loopback entry, otherwise the configuration is refused. Set
  it in `config.yaml`; the web UI cannot change it ([ADR-0143](adr/0143-the-admin-part-of-the-control-port-answers-only-configured-networks.md), TM-03).

## Secrets

The router reads `/etc/skirnir-router/secrets.env` (root, 0640 for its group `skirnir-router`) as environment: `MQTT_PASSWORD`, `OPENAI_API_KEY`,
`ANTHROPIC_API_KEY`, the keys named in `EXTRA_SECRET_KEYS` (further cloud providers, ADR-0080) and, for the optional memory
layers, the variables their configuration names. Every one of them is optional: `MQTT_PASSWORD` only matters with an
`mqtt:` section. There are three ways to provide them:

1. **By hand**: write `secrets.env` yourself (`KEY=value` per line, root:skirnir-router 0640) and create no
   `render-env.conf`; `render-env.sh` then renders nothing (`STATE: not-configured`).
2. **`render-env.sh` from a root-only file** (`SECRET_SOURCE=file`, `SECRET_FILE=...` in `render-env.conf`): the renderer
   copies the file with the same checks as for a store - only built-in and `EXTRA_SECRET_KEYS` names, no value with a line
   break, a name given twice is skipped. The file must be owned by root, readable by root only (0600) and lie outside the
   router's paths, e.g. `/etc/skirnir-router-secrets/secrets.source.env`. It is read line by line, never sourced.
3. **`render-env.sh` from a secret store** with a universal-auth API (`SECRET_SOURCE=store`, the default): access goes
   into `render-env.conf` (`SECRET_STORE_DOMAIN`, `SECRET_STORE_CLIENT_ID`, `SECRET_STORE_CLIENT_SECRET` or
   `SECRET_STORE_AUTH_FILE`, `PROJECT_ID`, `ENVIRONMENT`).

`render-env.conf` lives in `/etc/skirnir-router-secrets/` (folder 0700 root, file 0600; template
[router/render-env.conf.example](../router/render-env.conf.example)). The renderer works in three steps (ADR-0104): it
checks that its source is ready and says so (store: not ready, login refused, or ready; file: missing, refused, or
ready), then fetches every name on its own (present, missing, or fetch failed), then writes every present name. The
existing file stays when the source is not ready, when any fetch failed (a transient fault drops no secret) and when the
source holds none of the names. Its last line is `STATE: written`, `unchanged`, `kept`, `not-ready`, `not-configured` or
`refused` ([operations.md](operations.md#secrets-renderer)). The daily timer restarts the router when the file changed.
`not-ready` means the secret store gave no answer or answered with a 5xx status, for example because it starts after the
router host; only this state ends with exit code 75, and only the timer's unit tries again on it (ADR-0180).

systemd `LoadCredential=` is an alternative for the values the router reads from a file: point `mqtt.password_file` or a
cloud provider's `secrets_file` at the credential (`/run/credentials/skirnir-router.service/<name>`, a `KEY=value` file).
The session-store and memory variables come only from the environment and need `secrets.env` (or another
`EnvironmentFile`). A client for a further store (e.g. Vault) is not built in; it would be one more source in
`render-env.sh`.

`render-env.conf` and `SECRET_STORE_AUTH_FILE` are sourced by root, so they must not lie in a folder the router may write:
`render-env.sh` refuses such a file (and `SECRET_FILE`) under `/etc/skirnir-router`, `/var/lib/skirnir-router` or
`/var/log/skirnir-router`, or one that is not owned by root or writable by group or others, and the router unit cannot see
`/etc/skirnir-router-secrets` at all. `install.sh` and `deploy.py` move an old `/etc/skirnir-router/render-env.conf` there
(ADR-0073).

## Optional: decision engine for the auto role

The auto role `auto:latest` ([configuration.md](configuration.md#auto-role-the-decision-engine)) uses up to four engines.
Two of them need files on the router host:

- `tfidf`: `decision-tfidf.json` in `/etc/skirnir-router/` (`install.sh` puts it into `/opt/skirnir-router/`; copy it, or
  point `decision_engine.tfidf.model_path` there).
- `embed`: the embedding container from [decision-embed/](../decision-embed/) (`compose.yaml`, binds only `127.0.0.1:8082`).

`config.example.yaml` ships `decision_engine.enabled: true` with the chain `[embed, local_llm, tfidf, rules]`. A missing tfidf
file or an unreachable embed container does not stop the router: it logs a warning and the chain continues with the next
engine. Without them, set `enabled: false` or a shorter chain such as `[local_llm, rules]`. `config.minimal.yaml` has no
decision engine.

## Command reference

| Command | What it does |
|---|---|
| `router.py [config.yaml]` | Run the router (default `/etc/skirnir-router/config.yaml`; log level from `ROUTER_LOG`, default `INFO`) |
| `router.py --help` | List the commands |
| `router.py --init <dir> [--public-url URL] [--user NAME] [--client NAME] [--cert PEM] [--key PEM]` | Write a first, safe configuration (see above) |
| `router.py --check <config> [--pure] [--files]` | Validate a configuration; unknown keys are reported with a suggestion. `--files`: the files it names are readable. Exit code 0 = ok, 2 = invalid |
| `router.py --posture <config> [--pure]` | What the configuration allows that the threat model calls risky (observe mode, unlocked policy, shared or example tokens, address-only clients, control port without login or TLS or with an admin part open to every network, API port without TLS, plaintext backends, an audit log the router does not rotate (`audit_log_unrotated`, info, [ADR-0205](adr/0205-the-posture-report-names-an-audit-log-the-router-does-not-rotate.md)) …), each with severity and next step ([ADR-0064](adr/0064-report-the-security-posture-as-facts.md)). Exit code 0 also with findings. The start log additionally reports TLS files the running router could change or replace (`tls_files_changeable`, [ADR-0083](adr/0083-router-reports-tls-files-it-could-change.md)); the command runs outside the unit and cannot see that. While it runs, the router also reports per node `ollama_parallel_large_context` (info) from its agents' heartbeats, logged once per change ([ADR-0162](adr/0162-the-agent-reports-an-allowlist-of-its-ollama-childs-runtime-settings.md)); the command has no agent reports and cannot show it either |
| `router.py --hash` | PBKDF2 hash for `control_auth.users`; asks without echo |

`--pure` ignores an adjacent `roles.yaml` (changes made in the web UI). Run the commands with the venv's Python
(`/opt/skirnir-router/venv/bin/python`) or the system `python3`; both have the required packages after `install.sh`.

## Manual installation

Without `install.sh` (another distribution, or to see each step):

1. Copy `router/` to `/opt/skirnir-router/` (including the package `skirnir_router/`) and create the venv the unit runs:
   `python3 -m venv --system-site-packages /opt/skirnir-router/venv` and
   `/opt/skirnir-router/venv/bin/pip install -r /opt/skirnir-router/requirements-session.txt`.
2. Write the configuration ([First configuration](#first-configuration)).
3. Check: `python3 /opt/skirnir-router/router.py --check /etc/skirnir-router/config.yaml` and
   `python3 /opt/skirnir-router/router.py --posture /etc/skirnir-router/config.yaml`.
4. Copy the systemd units from `router/` to `/etc/systemd/system/`: `skirnir-router.service`, optionally
   `skirnir-router-cert.path`/`.service` and `skirnir-router-secrets.*`. The optional units start scripts directly, which
   must be executable: `chmod 0755 /opt/skirnir-router/render-env.sh /opt/skirnir-router/router-layout.sh`. Then
   `systemctl daemon-reload`, `systemctl enable --now skirnir-router`.
5. Secrets and, if wanted, the decision engine as above.
6. Install agents and approve them in the UI ([install-agent.md](install-agent.md)).

## Container

The router image runs the same program with the same `config.yaml` and the same paths as `install.sh`
([ADR-0116](adr/0116-an-official-container-image-for-the-router.md),
[ADR-0121](adr/0121-the-router-image-installs-its-own-complete-hash-lock-on-the-official-python-image.md); how it works:
[design/router-container.md](../design/router-container.md)). `router/Dockerfile` builds on the digest-pinned
`python:3.15-slim-trixie` and installs Python packages only from the hash-locked `router/requirements-container-lock.txt`
(wheels only, amd64 and arm64). The router runs as uid/gid 10001 (`skirnir-router`) without capabilities; no secret is
in the image. There is no image in a registry yet: build it from a release or clone.

```bash
docker build -t skirnir-router router/                  # Podman: podman build --format docker -t skirnir-router router/
```

(`--format docker` keeps the image's health check, which Podman's default image format drops; `compose.yaml` repeats it.)

| In the container | From | Contents |
|---|---|---|
| `/etc/skirnir-router` | your folder `config/`, **read-only** | `config.yaml`, `certs/fullchain.pem`, `certs/privkey.pem` |
| `/var/lib/skirnir-router` | volume `state` | `router.state_dir`: roles changed in the web UI, node registry, journals |
| `/var/log/skirnir-router` | volume `logs` | `client_auth.audit_log` |
| environment | `secrets.env` | the variables the `*_env` keys name: `MQTT_PASSWORD`, `OPENAI_API_KEY`, `SKIRNIR_SESSION_DSN` … |
| stdout | `docker compose logs router` | the router's log, including the posture report at start |

**First start.**

1. Copy `router/compose.yaml` into a folder of your own (outside the clone: it will hold your secrets) and work there.
2. First configuration, written by `--init` as root in a one-off container, so `config.yaml` is root's and readable for
   the router's group, as on a host:

   ```bash
   mkdir config
   docker run --rm -it --user 0:0 -v "$PWD/config:/etc/skirnir-router" skirnir-router \
     --init /etc/skirnir-router --public-url https://<name>:11435
   ```

   It asks for the web UI password, shows the client token **once** and prints the posture report.
3. Put the certificate and key for `<name>` into `config/certs/` (`fullchain.pem`, `privkey.pem`) and give the folder to
   group 10001, readable but not writable for it:
   `sudo chown -R root:10001 config && sudo chmod -R g+rX,g-w,o-rwx config`. With rootless Podman the container's group
   10001 is a subordinate group of your user: `podman unshare chown -R 0:10001 config` instead.
4. Secrets: `secrets.env` next to `compose.yaml`, one `KEY=value` per line for the `*_env` keys of your configuration;
   it may be empty (`touch secrets.env && chmod 600 secrets.env`).
5. `docker compose up -d`, then `docker compose ps` (state `healthy`) and `docker compose logs router`.

`compose.yaml` runs the router as uid 10001 on a read-only root file system without capabilities and without privilege
gain; only the two volumes and a small `/tmp` are writable. It publishes both ports on all host addresses: firewall them
as in [Firewall](#firewall), or write `127.0.0.1:11434:11434` behind a reverse proxy. Docker forwards published ports
before ufw's and firewalld's usual rules see them; restrict them in Docker's `DOCKER-USER` chain or publish them on one
host address (`192.0.2.10:11435:11435`). A bind mount instead of a volume
for the state or logs must belong to uid 10001 (`sudo chown 10001:10001 <folder>`, mode 0700). Unraid, TrueNAS and
Synology: the same mounts, environment, user 10001:10001 and the read-only option in their container settings.

**Commands** run in a one-off container with the service's mounts and account, e.g.
`docker compose run --rm router --check /etc/skirnir-router/config.yaml --files`, `... --posture
/etc/skirnir-router/config.yaml`, `... --hash`. **Upgrade:** build the image of the new release under the same name and
run `docker compose up -d`; the state stays in its volume.

**What the systemd install does and you provide here:** there is no secret renderer in the image (`render-env.sh` and its
timer): keep `secrets.env` yourself or use your orchestrator's secrets, and run `docker compose up -d` after a change.
There is no certificate unit (`skirnir-router-cert.path`): renew on the host into `config/certs/`, then
`docker compose restart router`. `router-layout.sh` does not run: the read-only mount is what keeps the router from
changing its configuration and certificates, so the posture report does not list them as changeable.

**Optional services** stay off unless their profile is named: `docker compose --profile sessions up -d` adds PostgreSQL
for `router.session_store` (password in its own `postgres.env`; the posture report keeps `session_store_unverified_tls`
until PostgreSQL has TLS), `--profile decision` the embedding decision service (`docker build -t skirnir-embed
decision-embed/` first, endpoint `http://embed:8082`). Agents stay native binaries on the GPU nodes and connect to
`https://<name>:11435` as with any router.

On a single host the session store needs no PostgreSQL: `SKIRNIR_SESSION_DSN=sqlite:///sessions.db` in `secrets.env` keeps it as an owner-only file in the `state` volume (ADR-0114; the image has Python's `sqlite3`); back it up as `sessions.db` in
[operations](operations.md#what-to-back-up).

## Behind a reverse proxy

On a shared web server (IIS on Windows, nginx, a Kubernetes ingress) the web server owns the public port and the
certificate. `router.hosting.mode: proxy` lets the router run there as an application on one loopback port
([ADR-0153](adr/0153-the-router-can-run-behind-a-reverse-proxy-on-one-loopback-port.md), design:
[proxy-hosting](../design/proxy-hosting.md)):

```yaml
router:
  hosting:
    mode: proxy
    listen: 127.0.0.1:18434            # loopback only
    # listen_env: HTTP_PLATFORM_PORT   # optional: the port a hosting module passes in this environment variable
    control_prefix: /control           # default
    # base_path: /skirnir/dev          # optional: the path the proxy publishes the router under (ADR-0157)
    trusted_proxies: ["127.0.0.1/32", "::1/128"]
    client_address_header: X-Forwarded-For   # default
  public_url: https://ai.example.org/control
```

- **Paths.** The API stays at the root (`https://ai.example.org/api/...`, `/v1/...`), so clients use the proxy's host as
  before. The web UI, `/admin/*`, `/metrics` and the agents' paths move under the prefix: the UI is
  `https://ai.example.org/control/`, agents set `router.url: https://ai.example.org/control` and need no other change.
  `router.listen`, `router.control_listen` and TLS settings are not used in this mode.
- **Base path.** A proxy that publishes the router below a path of an existing site (e.g. an IIS application
  `/skirnir/dev`) forwards that path; set `base_path` to it. Then everything lives below it:
  `https://www.example.org/skirnir/dev/v1/...` for clients, `/skirnir/dev/control/` for the UI,
  `router.url: https://www.example.org/skirnir/dev/control` for agents, and `public_url` ends with `/control` after
  the base path ([ADR-0157](adr/0157-the-router-can-run-under-a-base-path-behind-a-proxy.md)). Ollama clients that
  accept only a host name need a host of their own.
- **Client address.** Only a request whose socket peer lies in `trusted_proxies` has its header read; the router takes
  the right-most address in it that is no trusted proxy. IP client identities, `admin_networks`,
  `agent_enrollment_networks` and the login failure counter use that address. An entry may carry the client's port
  (`203.0.113.9:52786`, `[2001:db8::1]:52786`), as IIS writes it by default
  ([ADR-0155](adr/0155-a-forwarded-client-address-may-carry-a-port.md)). A trusted proxy without the header, or with an
  entry that is no address (a host name, a network, `unknown`), gives no address: such a request matches no IP identity
  and no network list.
- **What the configuration refuses** in this mode: a listener that is not literal loopback, `api_tls` or `control_tls`,
  `control_auth.allow_unauthenticated_loopback`, no `control_auth.users`, empty `trusted_proxies`, a prefix the API
  uses (`/api`, `/v1`, `/rerank`, `/info`), and an IP client identity on loopback or a trusted proxy.
- **One process.** The router takes a lock on `router.lock` in `state_dir` and refuses to start as a second instance on
  the same folder. On Windows, Ctrl+C and Ctrl+Break end it with its closing steps; a stop without notice loses at most
  the last save interval of usage and metrics.
- **What the proxy must do** (the router cannot check it): pass responses unbuffered (streaming), allow requests of at
  least `request_timeout_s` (600 s), pass WebSockets (the agent tunnel; IIS needs its *WebSocket Protocol* feature),
  close the upstream request when the client disconnects, set or append the client address header, accept bodies up
  to 64 MiB, and run exactly one router process without idle shutdown or overlapping restarts.
- `router.py --posture` reports `tls_terminated_by_proxy` with the trusted proxies, and `admin_from_any_network` until
  `admin_networks` lists the admin machines: the proxy publishes the admin part to everyone it serves.

### IIS

The router runs on IIS as a self-contained package: the router, a Windows embeddable CPython pinned by SHA-256 and its
hash-locked packages, no Python installation on the server
([ADR-0154](adr/0154-the-router-runs-on-iis-as-a-self-contained-package.md)). Build it on any machine with Python 3.11+
and pip:

```bash
python router/iis/package.py build --out dist
```

It writes `dist/skirnir-router-iis-<version>-win-amd64/` and a `.zip` of it with `MANIFEST.sha256` (every file's hash)
and `BUILD-INFO.json` (router and Python version, the locked packages, the source commit). CI builds it on Windows and
starts the packaged router (`test/smoke_iis_package.py`).

**Three ways to attach it**, all rendered by the package itself:

| Variant | IIS needs | The router |
|---|---|---|
| `ancm` | ASP.NET Core Module V2 (the .NET Hosting Bundle) | started and restarted by IIS, port in `ASPNETCORE_PORT` |
| `httpplatform` | HttpPlatformHandler | started and restarted by IIS, port in `HTTP_PLATFORM_PORT` |
| `arr` | URL Rewrite and Application Request Routing | runs as its own service on `router.hosting.listen` |

All three need the IIS feature *WebSocket Protocol* (agent tunnel).

**Install or update on the server:**

1. Folders outside the application folder: the configuration (start from `iis\config.iis.yaml` in the package), the
   state folder (`router.state_dir`) and a log folder; the application pool's account may read the configuration and
   write state and logs.
2. Unpack the package into the application folder and check it:
   `python\python.exe iis\package.py verify`.
3. Check the configuration and render `web.config` for the variant; the command refuses a configuration that does not
   run behind a proxy with the listener the variant needs:

   ```bash
   python\python.exe router\router.py --check D:\skirnir\config.yaml
   python\python.exe iis\package.py web-config --variant ancm --config D:\skirnir\config.yaml --logs D:\skirnir\logs > web.config
   ```
4. Application pool: *No Managed Code*, start mode *AlwaysRunning*, idle time-out 0, no periodic recycling, overlapped
   recycle disabled (`disallowOverlappingRotation`); the router refuses a second instance on the same state folder.
5. A site with a host name and certificate of its own (API at the host root), or an application below an existing
   site: then `router.hosting.base_path` is the application's path (e.g. `/skirnir/dev`), and clients and agents use
   URLs with it. The site's certificate and its renewal apply.
6. For an update: stop the application pool, replace the application folder, `verify`, render `web.config` again,
   start the pool. Configuration and state stay where they are.

For `arr`, the server-wide proxy settings decide buffering and timeouts:
`appcmd set config -section:system.webServer/proxy /responseBufferLimit:0 /timeout:00:15:00 /commit:apphost`; ARR adds
`X-Forwarded-For` itself (with the client's port unless `includePortInXForwardedFor` is off; the router accepts both).
The router then needs a service manager of its own, for example a scheduled task at system start that runs
`python\python.exe router\router.py <config>` with restart on failure.

## Security checklist

- `client_auth.mode: enforce` and `locked: true` (`--init` writes both).
- One token per client, no example token (`--posture` reports `clients_share_token` and `client_example_token`).
- `control_tls` set and `api_tls: true`.
- OpenSSL 3.5 or newer for a post-quantum key exchange (Debian 13, the router image); the start log reports
  `tls_key_exchange_classical` otherwise ([Post-quantum key exchange](#post-quantum-key-exchange)).
- Certificate and key in `/etc/skirnir-router/certs`, `/etc/skirnir-router/tls` or outside the router's writable
  folders; the start log reports `tls_files_changeable` otherwise.
- Audit log bounded: `client_auth.audit_log_max_mib` set (`--init` writes 64) or an external tool such as logrotate;
  `--posture` reports `audit_log_unrotated` while the router does not rotate it.
- Port 11435 firewalled to GPU nodes and admin machines.
- Ollama on every node bound to loopback.
- Fingerprint compared with `skirnir-agent identity` before approving a node.
- `router.py --posture` run before every rollout.
- Configuration and key readable for the router's account (`--check <config> --files` as that account; `router-layout.sh`
  sets group and mode, `router-layout.sh --check` reports).
- No password on a command line: `router.py --hash` without argument asks.

## Appendix: the maintainer's LXC deploy

This is the maintainer's environment-specific deploy, not a requirement. [deploy/deploy.py](../deploy/deploy.py) copies code,
configuration and units via SFTP to an LXC host, from there via file push into the container (templates `CT_EXEC`/`CT_PUSH`,
default LXD), checks the configuration before and after the push and restarts the service only if the check passes.
Everything site-specific (host, container number, production `config.yaml`, secret store access) is read from an **ops
folder outside the repo**, see [deploy/ops_env.py](../deploy/ops_env.py). That way the repo can be public without hashes, IPs
or hostnames ending up in it. If you have no LXC host, use `install.sh`, copy by hand or adapt the two templates
`CT_EXEC`/`CT_PUSH` in `deploy.env`. `deploy.py` also places signed agent releases on the router (`--agent`) and manages the
signing key (`--create-agent-key`, `--new-agent-key`, `--use-next-agent-key`, `--replace-lost-agent-key`); without it use
`deploy/agent_keys.py` ([operations.md](operations.md#agent-updates-and-rollout)).
