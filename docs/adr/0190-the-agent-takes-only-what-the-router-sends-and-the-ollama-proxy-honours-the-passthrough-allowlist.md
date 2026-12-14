---
status: proposed
date: 2026-12-13
decision-makers: maintainer
---

# The agent takes only what the router sends, and the Ollama proxy honours the passthrough allowlist

> Extends ADR-0073 (the passthrough allowlist) and TM-14 (what a compromised router reaches on a node). Agent 0.44.1.

## Context and Problem Statement

A compromised or hostile router (TM-07, TM-14, trust boundary B3) should reach on a node only what ADR-0073 allows: the
inference, listing and version paths of the local Ollama, signed agent updates and refused Ollama downgrades. A review of
the agent found three ways past that line and one loose end:

1. **The configuration bundle.** The agent decoded the bundle's `mqtt` block into its whole MQTT configuration type, so
   the router could set every local MQTT key, although it only ever sends broker access and the Home Assistant device
   (`host`, `port`, `tls`, `username`, `password`, `device_id`, `device_name`, `manufacturer`, `model`). A tiny or huge
   `interval_s` made `time.NewTicker` panic, an unparsable `ollama_url` dereferenced a nil request. The MQTT module ran
   outside the recover wrapper of the other modules, so the panic killed the process and its children; the bundle was saved
   to `provisioned.json`, so the agent died again after every restart. `heartbeat_interval_s` was taken unbounded.
2. **The node's Ollama poller.** Through `ollama_url` and `stt_fallback_port` the router could aim the MQTT poller at any
   URL (POST `/api/show` and GET `/api/ps` every interval, redirects followed, answers decoded without a size limit) and
   probe local ports: a request forgery from the node.
3. **The TLS proxy.** `ollama_proxy`, the alternative to the tunnel, forwarded every method and path to Ollama, including
   `/api/pull`, `/api/delete`, `/api/create`, `/api/push` and blobs, compared the router token with `!=` and kept idle
   connections open without a limit. The documentation said the agent forwards only allowlisted paths.
4. **Revocation mid-session** ended the session without cancelling its streams or marking the tunnel disconnected.

## Decision Drivers

* The router stays untrusted for what the agent executes or where it sends requests (ADR-0073); the check sits on the node.
* No change for normal operation: the router sends nothing the agent now ignores.
* A `provisioned.json` of an older agent must keep loading; an existing local configuration keeps working unless it holds
  values that were already broken.
* Prefer removing a capability over range-checking it: what the router cannot set needs no range.

## Considered Options

1. Decode the bundle into a type with exactly the fields the router sends; node-local settings only from the local file;
   ranges for the rest; the proxy applies the tunnel's allowlist.
2. Keep the fields and only range-check them (interval bounds, `ollama_url` restricted to loopback).
3. Sign the bundle with an operator key, like agent updates (ADR-0020).
4. Deprecate and remove the proxy instead of fixing it.

## Decision Outcome

Chosen option 1, because it removes the capability instead of narrowing it, needs no new key handling, and keeps the proxy
for the routers that use it.

* **Bundle.** The bundle decodes into `Provision{heartbeat_interval_s, node, mqtt}` with `mqtt` of its own type holding the
  nine fields above; unknown fields, in a bundle or a stored `provisioned.json`, are ignored. `heartbeat_interval_s` applies
  only within 1 to 60 s (0 or absent keeps the current interval); another value is dropped with one warning, on receipt
  and when the stored bundle loads. An `mqtt` block without a host or with a port outside 1 to 65535 is dropped with a
  warning. A bundle of the wrong JSON types is refused as a whole, as before.
* **Node-local settings.** `mqtt.interval_s`, `ollama_url`, `discovery_prefix`, `alias_model`, `stt_child`,
  `stt_fallback_port` and `entity_language` come only from the local configuration or the defaults. Since the router can
  no longer set them, the local check is their only gate: `check-config` refuses `interval_s` outside 1 to 3600 (0 = the
  default 30 s) and an `ollama_url` that is not an http(s) URL with a host, with or without a local broker. A negative
  `interval_s` is refused instead of silently becoming 30.
* **MQTT module.** The poller checks the request it builds, does not follow redirects, reads at most 8 MiB of an answer,
  and the ticker falls back to 30 s for any interval outside 1 to 3600 s. The module runs through the same recover path as
  every other module: a panic stops the service in order and `Run` returns an error for the service manager to restart.
* **Proxy.** After the token check the proxy answers 403 `path_not_allowed_on_node` to any method and path the tunnel's
  allowlist refuses for an Ollama upstream (`passthroughAllows` with `upstreamOllama`, the method and the escaped path that
  would be forwarded, as the tunnel calls it with the frame's path). llama-server's `/models/load` and `/models/unload`
  (ADR-0187) pass only the tunnel of a node whose `tunnel.upstream_api` is `llama-server`, never the proxy. The
  tunnel's `routes:` do not apply: they lead to other local services, and the proxy only fronts Ollama. The token is
  compared with `crypto/subtle.ConstantTimeCompare`. The server gets an `IdleTimeout`; no `ReadTimeout` or `WriteTimeout`,
  because both run for the whole request from its head on and would cut streamed answers (model loading alone can take
  minutes; net/http also cancels the request when the read deadline passes while the answer streams).
* **Tunnel.** One cleanup ends every connected session, however it ends: not connected, every carried stream cancelled.

Option 2 keeps a router-controlled URL on the node; even restricted to loopback, the router could still pick ports and
paths of local services, and every new MQTT key would need its own range. Option 3 protects the bundle in transit and at
rest, but the threat is a router that holds or replaces the operator's key material, or one that is simply compromised
while running: it would sign what it sends. It also adds key distribution for MQTT credentials the router owns anyway.
Option 4 would break routers that reach a node directly without the tunnel, for a problem the allowlist solves.

### Consequences

* Good, because a hostile bundle can no longer crash the agent, loop it through restarts, aim its poller or set its
  intervals; the router keeps exactly the control it uses.
* Good, because both ways into Ollama (tunnel and proxy) enforce the same allowlist, checked against each other in tests.
* Bad, because anyone who used the proxy for model management (`/api/pull`, `/api/delete`, `/api/create`, `/api/push`,
  blobs, other methods) now gets 403: models are pulled on the node itself, as with the tunnel. Breaking for that use.
* Bad, because a local configuration with `mqtt.interval_s` outside 1 to 3600 (negative values used to become 30, values
  below 1 s used to apply) or an unusable `mqtt.ollama_url` no longer loads until it is corrected.
* Bad, because a router configured with `router.heartbeat_interval_s` outside 1 to 60 (the web UI's range; the
  configuration file allows more, ADR-0177) no longer changes the agents' interval; the agent logs a warning.
* Neutral, because the router changes nothing: it already sends only these fields.

### Confirmation

* `agent/provision_test.go`: tiny, huge, negative and NaN heartbeat intervals are ignored; a bundle's node-local mqtt keys
  (tiny or huge `interval_s`, an unparsable `ollama_url`, `stt_fallback_port` and the others) never reach the MQTT
  configuration, local values do; an mqtt block without host or with a bad port is dropped; a `provisioned.json` of an
  older agent with extra fields loads.
* `agent/mqtt_hardening_test.go`: the ticker interval is never 0 or less; an unparsable URL is an error, a redirect is not
  followed, an answer beyond the limit does not decode; a panic in the MQTT module stops the service instead of the process.
* `agent/proxy_test.go`: every allowlisted path passes; `/api/pull`, `/api/delete`, `DELETE` and the other refused requests
  get 403 without reaching Ollama; a wrong or missing token gets 401, and the token is compared in constant time; the
  server has an idle timeout and no read or write timeout.
* `agent/tunnel_session_test.go`: a revocation mid-session leaves the tunnel disconnected with its stream cancelled.
* `agent/config_test.go`: the local checks of `mqtt.interval_s` and `mqtt.ollama_url`.
* `agent/protocol_conformance_test.go`: the bundle types have exactly the fields of `docs/protocol/config-bundle.schema.json`.
