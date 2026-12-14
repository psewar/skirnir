---
status: proposed
date: 2026-12-14
decision-makers: maintainer
---

# The agent refuses an Ollama update when it does not know the installed version

> Extends ADR-0073 (no Ollama downgrades from the router) and ADR-0158 (the standby Ollama gets updates); TM-14.
> Agent 0.44.2.

## Context and Problem Statement

The router chooses which Ollama release a node installs; ADR-0073 keeps it from choosing an older one, because a
compromised router could otherwise put a release with known flaws on a node where Ollama runs with the agent's service
rights. The agent compares the order with the installed version: the one the running Ollama reports, else the one last
seen, else the one its program prints, which the agent asks only when nobody but the system and the administrators can
change the program (ADR-0085). When none of these is known, the comparison had nothing to compare and let every order
pass. That is the case for a stopped standby Ollama (ADR-0158) in a folder others can write (accepted with
`user_writable_reason`) after the agent restarted. An installed pre-release (`0.14.0-rc2`) also was not a release version
and let every order pass.

## Decision Drivers

* Fail closed: when the agent cannot judge an order, it does not carry it out.
* The refusal must name the state and the next step, and carry a fixed kind instead of text to parse (ADR-0023).
* The operator's explicit switch for a deliberate rollback stays the single exception.
* No new state on disk that itself would have to be protected.

## Considered Options

1. Refuse an order when the installed version is unknown, with the kind `installed_unknown`, unless
   `ollama_update.allow_downgrade` is set; compare a pre-release by its release part.
2. Persist the last known version in the agent's data folder and compare with it after a restart.
3. Run the program to ask its version even when others can change it.

## Decision Outcome

Chosen option 1, because it closes the gap without new state and the remedy is in the operator's hands.

* An unknown installed version refuses the order before anything is downloaded; the report says `failed` with the kind
  `installed_unknown`, and the message names the remedies: start Ollama once (the version is then remembered), make its
  folder writable only by the administrators (ADR-0085), or set `ollama_update.allow_downgrade`.
* An older or non-release order is refused as before, now with the kind `downgrade` in the Ollama report too.
* An installed pre-release compares by its release part: over `0.14.0-rc2`, `0.14.0` and newer pass, `0.13.9` does not.
  Any other installed version that is not a release (a local build) keeps the rule of the agent's own updates (ADR-0054):
  it has no release order to protect.

Option 2 needs a file the agent trusts across restarts; anyone who could change Ollama's folder could often change that
file's meaning too, and after a manual install it would be stale. Option 3 is what ADR-0085 forbids: it would run a
program someone else can replace, with the agent's rights.

### Consequences

* Good, because a router can no longer downgrade an Ollama whose version the agent does not know.
* Good, because the report carries fixed kinds the router can show or act on without parsing.
* Bad, because a stopped standby in a folder others can write gets no update after an agent restart until it ran once,
  or until the operator acts; the router retries a failed update later anyway.

### Confirmation

`agent/ollamaupdate_unknown_test.go`: with Ollama stopped and its program untrusted, an order is refused before any
download or run of the program, and the report has the kind `installed_unknown`; with `allow_downgrade` it passes the
check. The rule's table covers unknown, older, equal, newer, pre-release and local-build versions with their kinds.
`agent/ollamaupdate_test.go` no longer expects an unknown version to pass. Before the change the unknown case passed.
