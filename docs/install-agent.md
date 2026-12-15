# Installing a GPU node

**English** · [Deutsch](install-agent.de.md) · [README](../README.md)

A GPU node runs Ollama and the Skirnir agent. The agent keeps an outbound tunnel to the router: no open port on the node,
no certificate, no token and no fixed IP. Agent internals (German): [agent/README.md](../agent/README.md).

## What a node needs

| What | Details |
|---|---|
| GPU | NVIDIA with a working driver (`nvidia-smi`); without one the node runs as a CPU node ([below](#nodes-without-an-nvidia-gpu)) |
| Ollama | Installed, bound to loopback (`OLLAMA_HOST=127.0.0.1`), with the models of your roles pulled |
| Agent | Release asset `skirnir-agent-<version>-windows-amd64.exe` or `skirnir-agent-<version>-linux-amd64` from the [releases](https://github.com/psewar/skirnir/releases) |
| Network | Outbound HTTPS to `https://<name>:11435`; the router's certificate must be trusted (public, or a private CA in `router.ca_file`) |
| Update key (optional) | The operator's public Ed25519 key for self-updates ([below](#updates-and-the-update-key)) |
| Wake-on-LAN (optional) | Enabled in BIOS and network adapter ("Wake on Magic Packet"); the router learns the MAC from the agent, you allow WOL when approving |

## Prepare Ollama

1. Install Ollama and pull the models your roles use, e.g. `ollama pull qwen3:8b` for the role in `config.minimal.yaml`.
   The router routes only roles whose models a node has.
2. Bind Ollama to loopback: `OLLAMA_HOST=127.0.0.1`. The agent reaches Ollama on `127.0.0.1:11434`; listening on all
   addresses makes Ollama reachable around the router (TM-11). On Linux with the Ollama systemd service:
   `sudo systemctl edit ollama`, add `[Service]` and `Environment="OLLAMA_HOST=127.0.0.1"`, then `sudo systemctl restart ollama`.
   On Windows set it as an environment variable, or run Ollama as a child of the agent ([below](#ollama-as-a-child-of-the-agent)).
   On a Windows node that already runs, `agent\Set-OllamaLoopback.cmd` does it in one step (double-click; it asks for
   administrator rights): it detects whether Ollama is the agent's child or a user's desktop app, sets
   `OLLAMA_HOST=127.0.0.1:11434` in the right place, restarts Ollama, checks that it listens on loopback only (else it
   restores the previous state) and disables firewall rules that only opened Ollama. It refuses while other machines are
   connected to Ollama. `-Check` only reports (ADR-0072). The log goes to the agent's log folder
   (`C:\ProgramData\skirnir-agent\logs`, without an agent the TEMP folder of the elevated account), never into the
   checkout; the line `Log:` names the file (ADR-0089).
3. `OLLAMA_NUM_PARALLEL` should match the node's `max_inflight` in the router (default 2,
   [configuration.md](configuration.md#scheduler-circuit-breaker-admission)).
4. Windows: the Ollama installer creates firewall rules `ollama.exe` that allow any source. Remove them, Ollama needs no
   inbound access: `Get-NetFirewallRule -DisplayName 'ollama.exe' | Remove-NetFirewallRule` in an administrator PowerShell,
   or `Install-Service.ps1 -RemoveOpenOllamaRules` (see [Windows special cases](#windows-special-cases)).

## Windows: setup by double-click

Since agent 0.10.0: download `skirnir-agent-<version>-windows-amd64.exe`, double-click it (or run it with `setup`), confirm
the UAC prompt and answer three questions:

1. router address, e.g. `https://<name>:11435`,
2. the operator's public update key (base64; empty = add self-update later),
3. the user allowed to control the service without administrator rights.

Setup then writes `C:\ProgramData\skirnir-agent\config.yaml`, copies itself to `C:\Program Files\skirnir-agent\`, installs the
service *Skirnir Agent* (technical name `SkirnirAgent`, LocalSystem, automatic start, restart after a crash), creates the
GPU-Z relay task (at logon, without admin rights), starts the service and shows its health and fingerprint. The key is
created on first start under `…\identity\` (DPAPI-protected), logs go to `…\logs\`. The node appears in the web UI under
*Nodes* (and on the start page) for approval.

Running setup again updates in place. With an existing configuration it offers to add a missing update key and to switch an
old `NT SERVICE` account to LocalSystem (needed for the GPU guard); identity and logs stay. The Windows setup asks no CA
question: for a private CA add `ca_file` under `router:` in the configuration ([below](#trusting-the-routers-certificate)).

### When Windows blocks the file

The release binary is not Authenticode-signed ([ADR-0179](adr/0179-the-windows-agent-binary-stays-unsigned-for-now.md)).
Smart App Control blocks an unsigned file as long as Microsoft's cloud service has no verdict on it, which is likeliest
shortly after a release. It knows no exception for a single app.

- **Update of a running node:** nothing to do at first. The old agent keeps running, the node reports the update as `failed`
  with kind `app_control`, and with automatic updates the router tries again every 30 minutes. Without them, start the update
  again in the web UI.
- **First installation:** try again later. Check the file's origin in the meantime:
  `gh attestation verify skirnir-agent-<version>-windows-amd64.exe --repo psewar/skirnir`.
- **If it stays blocked:** an earlier release may already have a verdict. On managed devices an App Control policy can allow the
  file's hash. With a code-signing certificate from a CA in the Microsoft Trusted Root Program you can sign your own copy
  (`agent/sign.ps1`); sign it before the update manifest, because the manifest names the file's hash.

Turning Smart App Control off also works, but it removes the protection for every program on the machine.

### Windows special cases

`agent/Install-Service.ps1` remains for special cases only: removing old scheduled tasks that ran the agent, and the Ollama
installer's open firewall rules. It expects a configuration at `C:\ProgramData\skirnir-agent\config.yaml` and a built
`agent\dist\skirnir-agent.exe` next to it; run it as administrator, e.g.
`powershell -ExecutionPolicy Bypass -File agent\Install-Service.ps1 -RemoveOpenOllamaRules`. Further switches:
`-RemoveOllamaLanRules`, `-SkipGpuzRelay`, `-LegacyTasks <names>`.

## Linux: setup

Since agent 0.30.0 ([ADR-0070](adr/0070-linux-agent-setup-and-private-router-ca.md)):

```bash
chmod +x skirnir-agent-<version>-linux-amd64
sudo ./skirnir-agent-<version>-linux-amd64 setup --router https://<name>:11435 [--update-key <public key>] [--ca-file <pem>]
```

Without `--router` setup asks for the router address and the update key on the terminal. Before acting it checks root, an
`https://` router address, the update key format (base64, 32 bytes) and the CA file. Then it

- writes `/etc/skirnir-agent/config.yaml` (owner-only; only if none exists, an existing one stays unchanged) with the router
  URL, `router.ca_file`, `tunnel.upstream: http://127.0.0.1:11434`, `update.public_key`, `identity.dir` and `logging.dir`,
- creates `/var/lib/skirnir-agent` (the node key, mode 0600, lives in its `identity` folder) and `/var/log/skirnir-agent`,
- installs the binary as `/opt/skirnir-agent/skirnir-agent` with the link `/usr/local/bin/skirnir-agent` (an older
  installation's binary there becomes the link) and the unit `/etc/systemd/system/skirnir-agent.service`,
- validates the configuration like `check-config`, runs `systemctl daemon-reload`, `systemctl enable` and
  `systemctl restart skirnir-agent` (so running `setup` again also updates the unit of an existing node),
- prints the `identity` command for the fingerprint comparison. The last line is `STATE: installed`.

**By hand instead:**

```bash
sudo install -D -m 755 skirnir-agent-<version>-linux-amd64 /opt/skirnir-agent/skirnir-agent
sudo ln -sf /opt/skirnir-agent/skirnir-agent /usr/local/bin/skirnir-agent
sudo mkdir -p /etc/skirnir-agent /var/lib/skirnir-agent /var/log/skirnir-agent
sudo cp config.yaml /etc/skirnir-agent/config.yaml    # from agent/config.example.yaml; set identity.dir and logging.dir under /var
sudo cp agent/skirnir-agent.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now skirnir-agent
```

The unit runs `/opt/skirnir-agent/skirnir-agent run --config /etc/skirnir-agent/config.yaml` with `ProtectSystem=strict`
and `ProtectHome=read-only`; it may write only `/var/lib/skirnir-agent`, `/var/log/skirnir-agent`, `/opt/skirnir-agent`
(the self-update places the new binary next to the old one) and, for an Ollama child, `/root/.ollama`. It keeps only
`CAP_SYS_ADMIN`, which the NVIDIA driver requires to set the GPU guard's power limit, and a system call filter
(`@system-service`) that removes mount and module calls, so that capability cannot reopen the read-only system
(ADR-0084). A node set up before agent 0.32.0 gets the new layout by running `sudo skirnir-agent setup` again. Check with `skirnir-agent status --config /etc/skirnir-agent/config.yaml` and `journalctl -u skirnir-agent -f`.

## Ollama as a child of the agent

The agent can run Ollama as a child process (`children:` in its configuration) so that a node is ready after a reboot
without anyone logging in; it can supervise further services the same way. On Windows this replaces the tray app:

- User environment variables do not apply to the service account, so `OLLAMA_HOST=127.0.0.1:11434`, `OLLAMA_MODELS`,
  `OLLAMA_NUM_PARALLEL` and friends go into the child's `env`.
- The program must lie in a folder only administrators can change (ADR-0085). The agent starts it
  as LocalSystem (and a child with `run_as: system` keeps those rights), so whoever may change `ollama.exe`, its folder or a folder above it would run code as the
  system. The per-user installer puts Ollama under `%LOCALAPPDATA%\Programs\Ollama`, which that user owns.
  `agent\Move-OllamaProtected.cmd` moves it in one step (double-click; it asks for administrator rights itself):
  it copies the program folder to `C:\Program Files\Ollama` (the copy takes that folder's rights), points the
  child's `cmd` there, lets `check-config` accept it, restarts the service and checks that Ollama answers from the
  copy - otherwise it restores the configuration. `-Check` only reports; the log goes to the agent's log folder like
  that of `Set-OllamaLoopback.cmd` (ADR-0089). The
  router's Ollama updates replace the files in the copy. Otherwise the agent does not
  start the child: `check-config` and the status name the path and who could change it (`refused`), and a self-update
  that would refuse a child keeps the running version. A deliberate exception is
  `user_writable_reason: "<why>"` on the child; the reason stays in the status and the log.
- The tray app `ollama app.exe` must **not** run next to it (it keeps trying to start its own server); disable its autostart.
- Ollama updates then come through the router ([operations.md](operations.md#ollama-updates)); the tray app's own updater no
  longer applies.

**Measuring children without system rights** (ADR-0087): `skirnir-agent probe-identity` starts every enabled child once
under each candidate token - `system` (today's rights, the baseline), `restricted` (no administrator rights, medium
integrity) and `localservice` - on a probe port of its own, so the running children are not disturbed. It reports whether
the child becomes healthy, shows CUDA, gets its GPU memory attributed and ends with its job object, and whether the agent's
own functions (GPU guard power limit, GPU-Z, process paths, user hives) work under that token. Run it from an
administrator prompt with the installed binary; it runs itself once as LocalSystem and writes the report next to the
configuration (`probe\probe-identity-<time>.json`). The upstream child (a large model server) is left out unless
`--with-upstream "<reason>"`; `--child` and `--token` narrow the run. Nothing in the running service changes.

**Children run as LOCAL SERVICE** (ADR-0088): on Windows every child runs as the built-in account
`NT AUTHORITY\LOCAL SERVICE` instead of the service's LocalSystem, so a bug in Ollama, the STT service or Strata no longer
yields the system. Before every start the agent derives the folders the child needs from its `cmd`, `cwd`, `env` and
`args` (every value that is one absolute path), checks each one as LOCAL SERVICE and grants what is missing: read on
folders outside the agent's data folder, modify only on the child's own folder in the **children's data folder**
`C:\ProgramData\skirnir-agent-children\<folder>` (ADR-0091; the agent's data folder with `-children` appended). The agent
creates that folder itself before the first start, readable for nobody but the system and the administrators (LOCAL
SERVICE may only list it), and refuses children with data there if anyone else can change it - remove it then, the agent
creates it anew. To keep it on another drive, for example the models on a second NVMe, name it with the top-level key
`children_data_dir: 'G:\skirnir-agent-children'` (agent 0.42.0, ADR-0181): the agent treats it exactly like the default
(creates it protected, refuses it while others can change it), and the configuration check refuses drive roots, network
paths, system folders and any folder that overlaps the agent's data folder. Delete on a drive's root folder (data drives
grant it to `Authenticated Users`) does not count against a folder below it. To move existing data there: stop the
service, move the folders as an administrator, set the key and the paths in `env`/`args`, start the service. Keep the children's data (Ollama's models and home, caches, logs a child writes itself) there, not in
the agent's own folder: LOCAL SERVICE may not list the agent's folder, and a program that resolves its paths (Ollama,
any Go program) fails below it with "Access is denied" although it may open the files. Data still in the agent's folder
keeps working for other programs; the log and `check-config` name it with `move to <folder>` - stop the child, move the
folder, change the path in the configuration. For every path the status also reports whether the child can resolve it
(`children[].access[].resolve`: `ok`, or the folder above it the child cannot list). A drive root, a system
folder or a whole user profile is only checked, never granted - name a narrower folder. Nor is a path behind a link
(junction, symbolic link, cloud folder) - name the folder it leads to - and `write_paths` outside the data folder are
granted only where nobody besides the system and the administrators can change them. Folders the command line does not
name (models listed in a file the child reads) go into `read_paths` and `write_paths`. The result stands in the status
(`children[].run_as`, `children[].access`) and in `check-config`; a grant is logged. A child whose access cannot be
established is refused and checked again every minute, never started as the system instead. `run_as: system` keeps a
child on LocalSystem, only with `run_as_reason: "<why>"`. Grants stay when a child is removed; remove them with
`icacls <folder> /remove:g *S-1-5-19`. On Linux children run as the agent's own account and the keys do not apply.

The example `children:` entry for Ollama, including the folder rights it needs, is in
[agent/config.example.yaml](../agent/config.example.yaml). After editing the configuration run `skirnir-agent check-config`
and restart the service (`skirnir-agent restart` on Windows, `systemctl restart skirnir-agent` on Linux).

## llama-server in router mode behind the agent

llama.cpp's `llama-server`, started without a model (no `-m`), runs as a router of its own: it serves the models of its
cache, of `--models-dir <folder>` or of `--models-preset <file>`, and loads and unloads them one by one, each in a process
of its own. Since agent 0.44.0 and router 0.66.0
([ADR-0187](adr/0187-llama-server-in-router-mode-is-an-upstream-whose-models-the-router-loads-and-unloads.md)) the Skirnir
router steers such a server model by model, as it steers Ollama:

```yaml
tunnel:
  upstream: http://127.0.0.1:8080
  upstream_api: llama-server      # OpenAI-compatible; in router mode the router loads and unloads its models
  # upstream_child: llama         # optional: the child that runs it, for the standby switch and the window
```

- When a game starts, the router unloads every model except the `busy_ok` ones, one by one; the small models keep serving
  during the game, without a standby Ollama. When the card is free, it preloads the roles' rank-1 models, and a request
  loads the model it needs. A server started with one model (`-m`) is handled as with `upstream_api: openai`.
- Run the server as an agent child (`children:`, as in [reference.md](reference.md#optional-openai-compatible-node)) and
  switch the Ollama child off: both need the GPU. On Windows the GPU memory of its model processes then counts as the
  agent's own; on Linux the agent does not measure it per process, so it counts as foreign memory there (see the reference
  for what that means).
- `tunnel.upstream_child` is optional. Without it the router never stops the server; with it, the hold stays available for
  the standby switch and the upstream window.
- Put each model into the router's catalog with `weights_gib` (and `kv_gib_per_1k`): the server reports no sizes, and the
  router plans its loads with these numbers.
- Recommended start argument: `--models-memory-margin <MiB>`. With it the server keeps that much GPU memory free per device
  and unloads its least recently used models until a new one fits, so a load the router did not plan, such as another
  client's request, does not run out of memory. `--models-max` (default 4) caps how many models it keeps loaded.
- `--sleep-idle-seconds <s>` and `busy_ok` work together: the server frees models that have been idle that long and
  reloads one on its next request, the router unloads the big ones when a game starts and keeps the `busy_ok` ones. A
  sleeping model counts as not loaded, and prewarm leaves it asleep.
- Autoload (`--models-autoload`, the default) may stay on or be switched off with `--no-models-autoload`: the router loads
  a model with `POST /models/load` before it sends a request for it.

The agent forwards only `POST /models/load` and `POST /models/unload` to the server, never `/models` itself, which
downloads and deletes models; download models on the node itself.

## Trusting the router's certificate

The agent verifies the router's certificate for the tunnel and for update downloads with the operating system's trust
store. For a private CA, set

```yaml
router:
  url: https://<name>:11435
  ca_file: /etc/skirnir-agent/router-ca.pem   # trusted in addition to the system store
```

(`setup --ca-file` on Linux writes it). `check-config` refuses an unreadable file or one without a PEM certificate.

The router address must be `https://` with a host. Since agent 0.44.2 (ADR-0192) `check-config` and the start refuse
`http://`: the tunnel would then run unencrypted, and anyone on the path could read prompts and answers and pose as the
router. Both setups ask only for `https://`. For a router on loopback in a test, state the reason in the configuration;
the agent accepts it and says so at every start:

```yaml
router:
  url: http://127.0.0.1:11435
  allow_plain_http: router on loopback for a local test
```

**Breaking for configurations with `http://`:** add `allow_plain_http` with the reason, or better switch to `https://`.

## Post-quantum key exchange

The agent's TLS (Go) offers the hybrid post-quantum groups X25519MLKEM768, SecP256r1MLKEM768 and SecP384r1MLKEM1024
first and falls back to a classical group for a router or reverse proxy without them
([ADR-0207](adr/0207-tls-links-prefer-a-hybrid-post-quantum-key-exchange-with-a-classical-fallback.md)). The tunnel's
log line names the result, e.g. `tunnel: connected to wss://..., ... key exchange X25519MLKEM768`, and from agent 0.45.0
on the agent reports it to the router (`tunnel_key_exchange`, shown in the node view;
[ADR-0209](adr/0209-the-key-exchange-of-the-runtime-and-of-each-tunnel-is-reported-as-a-fact.md)). A router on
OpenSSL 3.5 or newer gets the hybrid group, one on OpenSSL 3.0 a classical one, see
[install-router.md](install-router.md#post-quantum-key-exchange).

To refuse a router without the hybrid group, require it:

```yaml
router:
  url: https://<name>:11435
  key_exchange: hybrid_required   # default: hybrid_preferred
```

The tunnel and update downloads then offer only the hybrid groups and TLS 1.3; a router or proxy without them fails the
handshake before the agent sends its login, and the agent keeps retrying as for an unreachable router
([ADR-0208](adr/0208-router-and-agent-can-require-the-hybrid-key-exchange-on-their-links.md)). `check-config` refuses an
unknown value and `hybrid_required` with an `http://` router URL. Connections to MQTT, the secret store and Ollama's
release source keep Go's default with fallback.

## Approving the node

A new agent creates its Ed25519 key on first start, logs in and waits as *pending* in the web UI under *Nodes* (a counter on
*Nodes*, a line on the start page; the Home Assistant sensor *Node awaiting approval*). Before approving:

1. On the node, as administrator or root, run `skirnir-agent identity` (Windows:
   `"C:\Program Files\skirnir-agent\skirnir-agent.exe" identity`; Linux: `sudo skirnir-agent identity`).
2. Compare the fingerprint with the one in the UI, over another channel than the network the node enrolled through (TM-07).
3. Approve, and set Wake-on-LAN, weight and the node's MQTT device.

To accept new agents only from your own networks, list them in `router.agent_enrollment_networks` (CIDR, for example
`[192.0.2.0/24, 2001:db8::/32]`). A key the router does not know yet is then refused before it appears as pending when
it connects from elsewhere; known agents reconnect from anywhere. Empty or absent means any address, as before. Behind
a proxy the router sees the proxy's address (ADR-0136, TM-07).

After approval the agent receives its configuration package through the tunnel (heartbeat interval, optional MQTT access) and
needs no secrets of its own. No token, no firewall rule, no IP by hand.

## What the agent does

- Builds the tunnel to the router (`wss://…:11435/v1/tunnel`) and keeps it up with backoff; a router restart costs 1–2 s.
- Identifies itself with the **Ed25519 key** generated on first start (Windows: DPAPI-protected); unknown keys wait in the
  router for approval.
- Reports GPU utilisation and VRAM every 2 s (NVML directly, fallback `nvidia-smi`), hostname, MAC, versions; since agent 0.6.0
  also temperature, power draw and limit, fan, throttle reasons and, if GPU-Z is running on a Windows node, memory
  temperature, hot spot, GPU voltage and 16-pin connector power and voltage (all forwarded to the router state and as Home
  Assistant sensors). It also reports Ollama's state, running games and free main memory
  ([configuration.md](configuration.md#roles-and-tiers)).
- Receives its configuration package through the tunnel after approval: the heartbeat interval (applied only within 1 to
  60 s), the node name and the MQTT broker access with the Home Assistant device. The MQTT settings that belong to the
  node stay local (agent 0.44.1, ADR-0190): `mqtt.interval_s` (1 to 3600 s, default 30), `ollama_url` (an http(s) URL with
  a host, default `http://127.0.0.1:11434`), `discovery_prefix`, `alias_model`, `stt_child`, `stt_fallback_port` and
  `entity_language` come only from the agent's own configuration or the defaults, never from the router; `check-config`
  refuses values outside these ranges, with or without a local `mqtt.host`.
- Can run Ollama and further services as children (above).
- Forwards to Ollama only what the router needs: `POST /api/chat`, `/api/generate`, `/api/embed`, `/api/embeddings`,
  `/api/show`, `GET /api/tags`, `/api/ps`, `/api/version` and, for OpenAI-compatible servers, `POST /v1/chat/completions`,
  `/v1/embeddings`, `GET /v1/models`, and for a llama-server in router mode (`upstream_api: llama-server`, agent 0.44.0)
  `POST /models/load` and `POST /models/unload`. Anything else - model management such as `/api/pull`, `/api/delete` or
  llama-server's `/models` (download, delete), blob uploads - is answered 403 `path_not_allowed_on_node` without reaching
  Ollama or the server, which run with the agent's service rights (agent 0.31.0, ADR-0073). Models are pulled on the node
  itself.
- Optionally provides a TLS proxy in front of Ollama (`ollama_proxy`, port 11443, certificate pinned by fingerprint) for
  routers that should access it directly without the tunnel. It requires the router token (`X-Router-Token`, compared in
  constant time; otherwise 401) and, since agent 0.44.1 (ADR-0190), forwards the same paths as the tunnel does for an
  Ollama upstream and nothing else: model management, blob uploads, llama-server's `/models/load` and `/models/unload`
  (ADR-0187, tunnel only) and other methods get 403 `path_not_allowed_on_node`. The tunnel's `routes:` do
  not apply to the proxy, which only fronts Ollama. Idle connections are closed after 2 minutes; a streamed answer has no
  time limit. Give each proxy node its own token (router 0.69.0, ADR-0196): on the router,
  `nodes.<name>.proxy_token_env` names an environment variable in capitals ending in `_PROXY_TOKEN`, one per node (rendered
  like the other secrets, `render-env.sh` `EXTRA_SECRET_KEYS`), and its value is the agent's `router.token`. The router then sends that
  node only its own token; without the key it sends the router-wide `router.heartbeat_token`, which every such node would
  share, and the posture report names the node (`node_proxy_token_shared`). If the variable is not set, the router does
  not reach the node over its proxy. `/admin/state` shows per node which token it gets (`proxy_token`).
- **Guards the GPU** with a power limit, on by default ([reference.md](reference.md#gpu-guard)).

## Nodes without an NVIDIA GPU

Since agent and router 0.36.0 (ADR-0102) a machine without an NVIDIA GPU can be a node: a CPU inference box, or a machine
with an AMD, Intel or Apple GPU (these run as CPU nodes until the agent can measure them). `gpu.probe` in the agent
configuration decides:

| `gpu.probe` | Behaviour |
|---|---|
| `auto` (default) | Looks for an NVIDIA GPU as before (NVML, then `nvidia-smi`). Only where the agent used to refuse to start (neither found) it runs without a GPU |
| `nvidia` | Refuses to start without an NVIDIA GPU, as up to agent 0.35 |
| `none` | Does not look; the node is a CPU node |

Without a GPU the agent reports `gpu_present: false` at registration and in every heartbeat, sends no GPU values, and the
GPU guard reports `not_applicable` (no problem). The router then sizes models by the node's main memory: available RAM
plus what Ollama holds, minus the reserve (at least `modes.memory_pressure.min_free_gib`), and a model larger than the
total RAM is `model_too_large`. There is no GPU busy detection for such a node. `skirnir-agent status` shows
`GPU: none (gpu.probe ...)`.

Game detection (Windows) can be switched off with `game.enabled: false` on a machine that never plays (ADR-0103); it is off
on Linux anyway. The names of the node's Home Assistant entities are German by default; `mqtt.entity_language: en` makes
them English without changing their entity IDs.

A child can have its own Home Assistant entity (agent 0.43.0, ADR-0183): `ha_entity: {name: 'TTS service'}` in its
`children:` entry adds the binary_sensor `<device>_child_<name>`, ON while the child runs and its health check
(`health_tcp_port`) passes. An automation can switch to a fallback service while it is OFF. `icon` is optional (default
`mdi:application-cog`). The child's name becomes part of the entity ID: lower case, other characters than a-z, 0-9 and
`_` become `_`. Removing the key later leaves the entity in Home Assistant; delete it there, or run `mqtt-clear` before
the change.

## Updates and the update key

Agents update themselves through the router: the operator places binaries with a manifest signed by an **operator key** (never
by the router) on the router; agents pull them through their outbound connection, verify signature and hash, swap themselves
and restart. Without `update.public_key` an agent refuses every update order.

Create the key once, on a machine other than the router, with only Python and `cryptography`
([ADR-0068](adr/0068-standalone-agent-key-and-release-tool.md)):

```bash
python deploy/agent_keys.py --keys <key folder> create      # first key; prints the public part for update.public_key
python deploy/agent_keys.py --keys <key folder> state       # is there a key? (public part)
```

Give the public part to `setup` (Windows question 2, Linux `--update-key`). For a node installed without it, run setup again
(Windows asks for it) or, on Windows, `agent\Set-UpdateKey.cmd -Step Add -Key "<public key>"` in an administrator prompt
(backup, `check-config` and rollback included; `-Step Check` shows the trusted keys). To publish a release:

```bash
python deploy/agent_keys.py --keys <key folder> sign-release <dist> --version <v> [--out <dir>]
```

writes `manifest.json` and the release-named binaries (default `<dist>/publish`); copy them to `/etc/skirnir-router/agent/`
on the router. Rollout, rotation (`next`, `use-next`) and a lost key (`replace-lost "<reason>"`):
[operations.md](operations.md#agent-updates-and-rollout).

**Hybrid signature (post-quantum, agent 0.46.0).** Once the operator has an ML-DSA-65 key (`agent_keys.py create
--mldsa`), a node can require that every release also carries a valid ML-DSA-65 signature
([ADR-0213](adr/0213-agent-updates-can-require-a-hybrid-ed25519-and-ml-dsa-65-signature.md)):

```yaml
update:
  public_key: <base64 Ed25519>
  mldsa_public_keys: [<base64 ML-DSA-65, the line `agent_keys.py state` prints>]
```

The node then refuses a release with the Ed25519 signature alone and keeps its binary. `check-config` refuses a key that
is no ML-DSA-65 public key (with its position) and `mldsa_public_keys` without `public_key`. Without the setting nothing
changes. `Set-UpdateKey.cmd` does not handle ML-DSA keys yet: on Windows, edit the configuration file, run
`skirnir-agent check-config`, then restart the service.

## Agent commands

| Command | What it does |
|---|---|
| `setup` | Install or update (Windows: the default without a verb, double-click; Linux: `sudo skirnir-agent setup [--router URL] [--update-key KEY] [--ca-file PEM]`) |
| `install`, `uninstall`, `apply-rules` | Create or remove the service, set ACLs, firewall rules and control right again (Windows, administrator) |
| `start`, `stop`, `restart` | Control the service (Windows; without administrator rights once `install` granted control) |
| `status` | Service state and `/health` of the running agent |
| `run` | Run in the foreground (console/systemd, Ctrl-C ends it) |
| `identity` | Fingerprint and public key, to compare with the router UI before approving |
| `check-config` | Load and check the configuration |
| `gpu` | Measurement source (NVML/nvidia-smi) and all sensors once, GPU-Z included |
| `game` | Game detection and main memory once (game folders, program names, matches) |
| `mqtt-clear` | Delete this device's retained discovery configs (clean up test devices) |
| `gpuz-relay` | Pass GPU-Z sensors from the login session to the service (Windows; task at logon) |
| `version` | Version |

Every verb takes `--config <path>` (default `C:\ProgramData\skirnir-agent\config.yaml` or `/etc/skirnir-agent/config.yaml`).

## Configuration check

The agent refuses a configuration with a top-level key it does not read (a misspelt block, or one retired in an earlier
version) and names the key. `skirnir-agent check-config` shows this before a restart; a self-update then ends as a failed order
and the old binary keeps running (agent 0.28.0, [ADR-0051](adr/0051-agent-rejects-unknown-top-level-configuration-keys.md)).

[agent/config.example.yaml](../agent/config.example.yaml) names every key the agent reads. A key the example does not
set is a commented line with its default and what it does (`# key: value   # ...`), in the block where it belongs. The
agent's tests check this (`agent/config_example_test.go`, part of `go test ./...` in CI,
[ADR-0206](adr/0206-the-agents-example-configuration-lists-every-key-checked-by-a-go-test.md)); no key is left out on
purpose. A switch (`true`/`false`) shows the value the agent uses without the key, and its comment says what the
other value does; `agent/config_example_defaults_test.go` checks that too
([ADR-0212](adr/0212-the-agents-example-configuration-shows-each-switchs-default.md)).
