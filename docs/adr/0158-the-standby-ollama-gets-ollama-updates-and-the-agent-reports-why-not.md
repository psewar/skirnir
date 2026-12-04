---
status: proposed
date: 2026-12-04
decision-makers: maintainer (decided 2026-12-04; drafted by Claude)
---

# The standby Ollama gets Ollama updates, and the agent reports why it does not update Ollama

> Context: [ADR-0021](0021-ollama-as-agent-child-updated-through-the-router.md) (Ollama as the agent's child, updated
> through the router), [ADR-0033](0033-standby-ollama-while-the-server-is-held.md) (standby Ollama while the server is
> held), [ADR-0036](0036-switching-to-the-standby-waits-for-a-gap.md), [ADR-0037](0037-agent-starts-the-server-held-and-checks-ram.md),
> [ADR-0073](0073-close-router-paths-to-host-privileges.md) (no Ollama downgrade), [ADR-0022](0022-components-report-state-as-facts.md)
> (report state as a fact). Threats: TM-14 (boundary B8, updates).

## Context and Problem Statement

On a node whose upstream is an OpenAI-compatible server with a standby Ollama (`tunnel.upstream_fallback`, ADR-0033), the
agent removed the standby child from the Ollama updater's children (agent 0.23.0), because an update stopped and started
its child: it would have started the standby next to the server and then checked a version at the server's URL, which has
none. The updater therefore had no child, the agent reported `ollama_managed: false`, and the router turned that boolean
into the reason "tray" ("Ollama is not a child of this agent (tray app); it updates itself"). Two faults followed:

* The standby Ollama, which serves whenever the server is held (and is the main backend where the server only runs on
  request, ADR-0034/0037), never got Ollama updates.
* The router showed a reason it had guessed from a boolean instead of a reason the agent reported, against ADR-0022.

The maintainer decided on 2026-12-04: as long as Ollama is still an option and a child of the agent, the agent offers it
for updates, also when an OpenAI-compatible server is used.

## Decision Drivers

* The standby must never share the card with the server, and a switch must never be cut by an update (ADR-0033/0036).
* The update path's checks stay: version chosen by the router, code and `sha256sum.txt` from the agent's fixed source, no
  downgrade, check of the new version and rollback (ADR-0021, ADR-0073).
* The router learns why a node gets no Ollama updates from the agent, as a fixed code, not from an error text or a guess.
* Older agents keep working.

## Considered Options

* **Standby as the updater's child, swap between switches, in the gap while stopped**: the updater manages the standby;
  after the router's swap release it takes the upstream hold's lock (the one hold and release take), so it waits for a
  running switch and no switch starts until the swap and its check are done. A serving standby is swapped like any Ollama;
  a stopped standby stays stopped, its files are swapped in place, the file in place must be the verified binary, and the
  standby's next start must report it too, else the backup goes back.
* **Start the stopped standby for the check**: rejected; it would run on the card next to the server (Ollama's GPU discovery
  takes memory even without a model), the reason it was excluded in the first place.
* **Hold the update until the standby serves**: rejected; the router has drained the node and waits for the swap (30
  minutes at most), and on a node where the server is wanted at night the standby may not serve for days.
* **Keep excluding the standby and only report the reason**: rejected by the maintainer's decision.

## Decision Outcome

Chosen option: "Standby as the updater's child, swap between switches, in the gap while stopped".

* **Which child.** With `tunnel.upstream_fallback` the updater manages the standby child and checks versions at the
  standby's URL; another Ollama child is not the updater's (one Ollama per node is the supported layout). With an
  OpenAI-compatible upstream and no standby it manages none (no Ollama serves the tunnel, and the server has no
  `/api/version`). Otherwise the first enabled Ollama child, as before.
* **States as facts.** The upstream hold reports whether the standby runs when the updater takes its lock
  (`lockStandby`); no state is inferred from an error. While waiting for a switch the update reports `swapping` with
  "waits until the switch between the server and the standby Ollama has finished".
* **Serving standby**: stop, swap, start, `/api/version` at its URL within three minutes, else rollback; the lock is held
  until then, so a release the router sends meanwhile runs afterwards.
* **Stopped standby (the gap)**: swap in place without stopping or starting anything; the file in place must have the
  SHA-256 of the extracted binary whose `--version` was checked, else immediate rollback (it is compared, not run: the
  folder may be one the operator accepted as user-writable, ADR-0085); report `applied`. The backup stays in the staging folder
  until the standby's next start (`startFallback` calls the updater), which must report the version within three minutes
  (lock held); otherwise the backup goes back and the update is reported `failed`. A new order replaces a pending proof;
  an agent restart loses it.
* **Version in the heartbeat.** For the standby the heartbeat's `ollama_version` is its version: from its URL while it
  runs, else the version last seen running or installed by a swap, and only when neither is known and nobody but the
  system and the administrators can change the binary, its `--version` (the agent never runs a binary someone else could
  change, TM-14). Without it the router cannot see that an update is pending on such a node; the same order applies to
  the downgrade check, so an order for a stopped Ollama in a user-writable folder whose version was never seen is not
  judged for a downgrade (as before for an unknown version).
* **Reason as a fact.** New fact `ollama_unmanaged_reason` with fixed codes, absent while managed: `not_a_child` (Ollama
  serves the tunnel but is no child: tray app, own service), `no_ollama` (OpenAI-compatible upstream without a standby),
  `update_disabled` (`ollama_update.enabled: false`), `unsupported_platform` (no archive the agent can install; Linux
  archives are tar.zst). The last two were checks the agent made only after an order arrived; reporting them before means
  the router no longer sends orders that fail. `ollama_managed` is true only when there is no reason.
* **Router.** It shows the reported code in the node list (`ollama_update.unmanaged_reason`), in the HA snapshot
  (`nodes.<n>.ollama_unmanaged_reason`) and in the refusal of an order, also with *force*; an unknown code is shown as
  `unknown`. Legacy, for agents before 0.38.0 only: `ollama_managed: false` without a reason is still read as `tray`, and no
  fact at all as `agent`.

### Consequences

* Good, because nodes with an OpenAI-compatible server receive Ollama updates for the Ollama that serves them, without
  the standby ever running next to the server or a switch being cut.
* Good, because the UI and HA show the agent's own reason; nodes with updates switched off or on Linux no longer collect
  failed orders.
* Bad, because a swap in the gap is proven only at the standby's next start, possibly hours later; until then the router
  shows the update as done (the binary reports the version), and a failed start then reports `failed` and rolls back. An
  agent restart before that start loses the rollback (the new files stay; the supervisor restarts a failing standby, and
  an `allow_downgrade` order brings the old release back).
* Bad, because a router release of the server can wait up to the three-minute check while a serving standby is updated or
  proven (seconds when the new Ollama answers).
* Neutral: the router still drains the node before the swap release, also when only the stopped standby is swapped.

### Confirmation

Agent tests `agent/ollamaupdate_standby_test.go` (child and reason codes, swap in the gap with proof and rollback at the
next start, swap of a serving standby with a release waiting for it, waiting for a running switch, a new order replacing
a proof, the heartbeat version) fail without the change; `agent/protocol_conformance_test.go` and
`test/selftest_protocol.py` check the fact against `docs/protocol/facts.schema.json`; `test/selftest_ollama_unmanaged_reason.py`
checks the router's reasons, legacy inference, HA and refusals; the end-to-end suite checks a reported reason with a fake
agent.
