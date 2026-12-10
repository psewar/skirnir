---
status: proposed
date: 2026-12-10
decision-makers: maintainer (proposed by Claude)
---

# A child can have its own Home Assistant service entity

> Extends the agent's MQTT device (Home Assistant discovery). Keeps the fixed STT entity (`mqtt.stt_child`) unchanged.

## Context and Problem Statement

The agent supervises child processes (`children:`): Ollama, an STT server, an OpenAI-compatible upstream. Home
Assistant learns about one of them only: the child named by `mqtt.stt_child` gets the binary_sensor `<device>_stt`, and
a voice pipeline automation falls back to a cloud STT service while it is OFF.

A second local voice service, a text-to-speech server with a small Wyoming bridge, is to run the same way: as two
children of the agent, so the agent starts them before anyone logs in, restarts them, runs them without system rights
and counts their GPU memory as its children's. The pipeline needs the same fallback as for STT, so Home Assistant needs
a fact per child: is this service up? Without it, Home Assistant would have to guess from failed requests.

## Decision Drivers

* State is reported as a fact, not inferred from errors (a failed TTS request is no status).
* One mechanism for any child, not one config key per service type.
* Existing entities keep their unique_id and history.
* A node without such children publishes nothing new.

## Considered Options

1. A `tts_child` key next to `stt_child`, copied for each new service type.
2. A generic, optional `ha_entity` per child entry.
3. An entity for every child automatically.

## Decision Outcome

Chosen option 2: a child entry can carry `ha_entity: {name, icon}`. The agent then publishes the binary_sensor
`<device>_child_<name>` (object ID `child_` plus the child's name in lower case, other characters than a-z, 0-9 and `_`
replaced by `_`), ON while the supervisor reports the child running and healthy (its `health_tcp_port` answers), OFF
otherwise, including while it starts, is refused, stopped or held. The display name is the configured one in either
entity language. `check-config` refuses an entry without a name and two children that map to the same object ID.

Option 1 grows a key per service type and keeps the special case. Option 3 would put entities for Ollama and upstream
children into Home Assistant that duplicate existing ones (`ollama`) and change every node's device on update.

The fixed `stt` entity stays as it is: it has history and automations, and it keeps its port fallback for an STT server
started outside the supervisor.

### Consequences

* Good: any supervised service can get a fallback automation in Home Assistant without agent code.
* Good: the state comes from the supervisor that starts the process, not from a second probe.
* Bad: removing `ha_entity` (or the child) does not delete the entity in Home Assistant: after a restart the agent no
  longer knows the old object ID. The operator deletes it in Home Assistant or runs `mqtt-clear` before the change
  (documented).
* Neutral: the child's name becomes part of the entity ID; renaming the child creates a new entity.

### Confirmation

* `agent/childentity_test.go`: object IDs, discovery payload (name, unique_id, entity ID, icon, default icon), no entity
  for a child without the key, state ON only for running and healthy, OFF without a supervisor, and the configuration
  check for a missing name and colliding names.
* On a node: the entity appears after the agent restarts with the key, and goes OFF when the child is stopped.
