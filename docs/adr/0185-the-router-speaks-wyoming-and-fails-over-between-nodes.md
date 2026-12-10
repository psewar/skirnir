---
status: accepted
date: 2026-12-10
decision-makers: maintainer (proposed by Claude)
---

# The router speaks Wyoming and fails over between nodes

> Uses the service routes of [ADR-0184](0184-nodes-offer-services-the-router-chooses-a-node-per-service.md) for the
> service kinds `stt` and `tts`.

## Context and Problem Statement

Home Assistant reaches local speech services with the Wyoming protocol: a TCP connection carrying JSON event lines, some
followed by binary audio. Speech-to-text (STT): the client sends `transcribe`, `audio-start`, `audio-chunk`...,
`audio-stop`; the server answers `transcript`. Text-to-speech (TTS): the client sends `synthesize`, or the streaming
form `synthesize-start`, `synthesize-chunk`..., `synthesize-stop` while a language model is still writing; the server
answers `audio-start`, `audio-chunk`..., `audio-stop` (and `synthesize-stopped`). `describe` asks for the server's
programs, models and voices.

Today each speech service runs on a node as a Wyoming server behind an inbound firewall rule, or would need a bridge
process next to its engine. With ADR-0184 the node offers the engine as a service route instead. Something has to
speak Wyoming to the client, and it should do more than relay bytes: a node that fails in the middle of an utterance
should not lose it when another node can take over.

Observed facts that shape the design:

* The tunnel's request streams already carry a request of up to 64 MiB, a streamed response and a cancel
  (`docs/protocol.md`).
* The STT engine in use transcribes once the whole utterance is there (after `audio-stop`); it does not stream partial
  text. An utterance is small: 16 kHz, 16-bit mono is 32 KB per second.
* The TTS engine in use is an HTTP server that streams PCM for one text; its first audio comes within about a tenth of a
  second, so a sentence is a short request.

## Decision Drivers

* No audio or text lost when a node fails and another one offers the same service.
* No added latency for the normal case: first audio of TTS and the STT result as fast as with a direct connection,
  plus the LAN and tunnel hop.
* The client sees one stable Wyoming server per service, and an immediate refusal when nothing can serve, so its own
  fallback starts at once.
* Wyoming has no authentication: the router's listener must not open the speech services to the whole network.
* The router parses input from the LAN: every size is bounded.

## Considered Options

1. **The router speaks Wyoming** to the client and plain HTTP requests to the nodes' service routes; it buffers what it
   needs to repeat a request on another node.
2. **Byte relay**: the router accepts the connection and relays it unchanged to a Wyoming server on one node through a
   new bidirectional tunnel stream (ADR-0184, option 2).
3. **A Wyoming bridge on every node** behind a firewall rule, as before.

## Decision Outcome

Chosen option 1. The router runs one Wyoming listener per service of kind `stt` or `tts` (ADR-0184), and turns each
client exchange into requests to a chosen node:

**`describe`** is answered by the router from what the nodes report (programs, models, voices of nodes with the
service's preferred `compat`), so it works while every node sleeps. `installed` is false when no node can serve, which
tells the client the state instead of letting it time out.

**STT.** The router keeps the utterance's audio from `audio-start` to `audio-stop` (bounded, below) and sends it as one
request to the chosen node: PCM plus format and language, answer `{text}`. If the node fails (tunnel gone, error, no
answer within the service's deadline), the router sends the same audio to the next node. The client notices only the
delay. Nothing is lost while any node can serve.

**TTS.** The router splits the text into sentences itself (also while `synthesize-chunk` events still arrive) and sends
one request per sentence, in order, to one node for the whole session (same voice), streaming the PCM to the client as
it comes. Failover works per sentence:

* a node that fails before a sentence's first audio: the sentence goes to the next node; nothing is lost;
* a node that fails during a sentence: the next node repeats that sentence from its start, then continues. The client
  hears the beginning of that sentence twice. The service option `tts.sentence: hold` instead sends a sentence's audio
  only once it is complete, which avoids the repeat at the cost of a later first audio; the default is `stream`;
* a node that hangs instead of failing: when a sentence's first audio has not arrived within `tts.hedge_after_ms`, the
  router sends the same sentence to the next node as well, takes whichever answers first and cancels the other (the
  tunnel's CANCEL). Off by default; it costs GPU time on a second node.

Failover only goes to a node with the same `compat` (ADR-0184) and the same audio format, so the voice stays the same
within a session; without one, the session ends with `audio-stop` after the last complete sentence and the router
reports why.

**Refusal.** When no node can serve, the router closes the connection at once (STT: no `transcript`; TTS: no
`audio-start`), never holds it open. The availability entity of ADR-0184 is OFF at the same time, so the client's
fallback can be chosen before the next request.

**Engines.** The router speaks to an engine through a small adapter per engine: for STT a Skirnir contract
(`POST` PCM with rate, width, channels and language, answer JSON `{text}`) that the node's STT service implements next
to its Wyoming port; for TTS the engine's own HTTP API (the first adapter for the engine in use, which streams float
PCM). A new engine gets an adapter by ADR. No bridge process runs on the node.

**Limits and access.** Each listener accepts connections only from the addresses listed for it (`allow`, required; an
empty list refuses everyone). Bounded per connection: event line size, payload size, utterance length
(`stt.max_audio_s`), text length (`tts.max_chars`), idle time between events, and concurrent sessions per service.
Exceeding a limit closes the connection with a logged reason.

**Busy.** A node in a game serves according to the service's `busy` policy (ADR-0184); a free node is preferred.

### Why not option 2 or 3

Option 2 cannot fail over within a session: the router does not know where an utterance or a sentence begins, so a
node failure ends the session. It also needs a new tunnel stream type. Option 3 needs a firewall rule per node and
service, a bridge process per node, and gives the client no failover at all.

### Consequences

* Good: STT survives a node failure without loss; TTS loses at most the repeat of one sentence (or nothing with
  `sentence: hold`).
* Good: no inbound rule and no bridge process on the nodes; the client has one address per service.
* Good: one log line per request (node, retries, time to first audio) makes speech latency visible.
* Bad: the router parses Wyoming from the LAN. It does so with its own small framing code that bounds the header line,
  the data and the payload; the `wyoming` Python package was considered and not taken, because its reader bounds neither
  the data nor the payload length (amended before acceptance).
* Bad: the router splits sentences itself; a text whose sentence ends it misreads costs a slightly later first audio,
  not lost text.
* Bad: STT keeps the whole utterance in memory until it is answered (bounded by `stt.max_audio_s` and the number of
  sessions).
* Neutral: a future streaming STT engine would need a streaming request through the tunnel; the request form chosen here
  does not prevent adding one.

### Confirmation

* Router tests with fake nodes: STT replayed to the next node after a failure at every point (before, during, after the
  request); TTS failover before first audio, during a sentence (repeat), with `hold` (no repeat), hedging (first answer
  wins, other cancelled); no failover to a different `compat`; immediate close when no node serves; `describe` from
  cache with `installed` false when none can serve.
* Rejected cases: a client address not in `allow`, oversized event lines and payloads, an utterance over
  `stt.max_audio_s`, a text over `tts.max_chars`, idle timeout, too many sessions.
* Measured on nodes, compared with a direct connection: time to first audio for TTS and STT round trip through the
  router, and the audible result of a node stopped in the middle of a sentence.
