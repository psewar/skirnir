# Speech services through the router (Wyoming)

> Decisions (why): [ADR-0184](../docs/adr/0184-nodes-offer-services-the-router-chooses-a-node-per-service.md) (services on
> nodes, node choice, availability), [ADR-0185](../docs/adr/0185-the-router-speaks-wyoming-and-fails-over-between-nodes.md)
> (Wyoming in the router, failover),
> [ADR-0220](../docs/adr/0220-text-packs-rewrite-numbers-units-and-amounts-before-speech-synthesis.md) (text packs)

The router can offer speech-to-text (STT) and text-to-speech (TTS) to Home Assistant over the Wyoming protocol, served by
engines that run as agent children on the nodes. The client configures one address per service; the router chooses the
node, and a node that fails during an utterance or a sentence is replaced by the next one that offers the same thing.
No node needs an inbound firewall rule: the router reaches the engines through the agent tunnel.

Off by default: without `router.services` the router opens no listener.

## Path of a request

```
Home Assistant --Wyoming/TCP--> router (listener of the service, allow list)
                                  | chooses a node: online, tunnel, route up, service declared, busy policy, compat
                                  v
                       agent tunnel (REQ / streamed RESP, DATA / CANCEL)
                                  v
                       agent: tunnel route (exact path, listed methods, loopback target only)
                                  v
                       engine (agent child), e.g. STT service or ZONOS3 server
```

## On the node

The engine runs as an agent child. The agent offers it as a tunnel route that declares its service
(`tunnel.routes[].service`, agent 0.43.0):

```yaml
tunnel:
  routes:
    - name: tts                      # the router's services.<name>.route
      path: /v2/generate             # the path the engine adapter calls (below)
      methods: [POST]
      upstream: http://127.0.0.1:8096
      health: /v2/capabilities
      service: {kind: tts, compat: zonos3-voice-a}
    - name: tts-voices               # a plain route: the voice list, no service of its own
      path: /v2/speakers
      methods: [GET]
      upstream: http://127.0.0.1:8096
      health: /v2/capabilities
```

`kind` says what the route offers; `compat` is the operator's statement that nodes with an equal value give the same
result (engine, model, voices). The agent reports both next to the route's health in every heartbeat. A route whose
engine is stopped fails its health check and is down; an agent older than 0.43.0 reports no service, and the router does
not use its route.

## Engines

The router speaks to an engine through an adapter (`router/skirnir_router/speech_engines.py`). The adapter fixes the
paths, so the node's routes must use them.

| Engine | Kind | Paths on the node | Contract |
|---|---|---|---|
| `skirnir-stt` | stt | `POST /stt` | Query `rate`, `width`, `channels`, `language`; body the raw little-endian PCM of one utterance (`application/octet-stream`); answer `200 {"text": "..."}`. A node's STT service implements it next to its Wyoming port. |
| `zonos3` | tts | `POST /v2/generate`, `GET /v2/speakers` | The engine's own API: `{"text", "language", "stream": true, "speaker_embedding_id"}` streams float32 PCM at 44.1 kHz mono, which the router converts to 16-bit; the voice list maps a voice's short name (first word, `_` as space) to its id. |

A new engine gets an adapter by ADR.

## Configuration

```yaml
router:
  services:
    tts:                             # name: log prefix, metrics label, HA entity "tts verfügbar"
      kind: tts
      engine: zonos3
      route: tts                     # default: the service's name
      nodes: [gpu-a, gpu-b]          # order of preference
      busy: keep                     # keep (a node in a game still serves, a free one first) | yield (default)
      listen: 0.0.0.0:10200
      allow: [192.0.2.10/32]         # required; an empty list refuses everyone
      tts:
        voice: Voice-A               # required: the voice a request without one gets
        language: de
        sentence: stream             # stream (default) | hold
        hedge_after_ms: 0            # 0 = off
        max_chars: 2000
        text: off                    # off (default) | de | ch-de: text pack, see "Text packs" below
    stt:
      kind: stt
      engine: skirnir-stt
      nodes: [gpu-a, gpu-b]
      listen: 0.0.0.0:10300
      allow: [192.0.2.10/32]
      stt: {language: de, max_audio_s: 30}
```

Per service, with defaults: `timeout_s` 30 (one request: STT the whole answer, TTS one sentence), `first_audio_s` 3 (TTS:
later first audio counts as a failed node), `max_sessions` 4, `idle_s` 30 (longest pause between two client events),
`max_line_bytes` 8192, `max_data_bytes` 65536, `max_payload_bytes` 262144. Unknown keys, kinds and engines refuse the
whole configuration. A reload applies everything except the listener's address and line bound, which need a restart (the
log says so).

## Choosing a node

For each STT utterance and each TTS synthesis the router takes the first node in `nodes` that has a fresh heartbeat, a
tunnel, the route up, the route's service of the right kind declared and, with `busy: yield`, no game running. With
`busy: keep` a free node comes before a busy one. A sleeping node is never woken: the client's fallback is faster.

A TTS session keeps its node for every sentence (the same voice). Failover within a session goes only to a node with the
same `compat`; a node with a different value still serves new sessions.

## STT

The router keeps the audio from `audio-start` to `audio-stop` (bounded by `stt.max_audio_s`) and sends it as one request.
A node that fails (tunnel gone, error, invalid answer, nothing within `timeout_s`) gets the same audio replayed on the next
node. The client sees one `transcript` or, when no node could answer, a closed connection without one.

## TTS

The router splits the text into sentences at `.`, `!`, `?`, `:` and `;` followed by white space, also while
`synthesize-chunk` events still arrive, and sends one request per sentence. The first audio of the session opens
`audio-start` (44.1 kHz, 16-bit, mono for `zonos3`); `audio-stop` follows the last sentence, and `synthesize-stopped` ends a
streaming round. The `synthesize` a client sends after a streaming round (its compatibility copy) is not spoken again.

Per sentence:

* a node that fails before the first audio, or whose first audio is later than `first_audio_s`: the next node speaks the
  sentence; nothing is lost;
* a node that fails during the sentence: the next node repeats it from its start, so the client hears its beginning twice;
  with `tts.sentence: hold` a sentence is sent only once complete, which avoids the repeat and delays the first audio;
* with `tts.hedge_after_ms` set: when the first audio is that late, the next node is asked as well, the first to answer
  wins and the other request is cancelled through the tunnel.

When no node with the same `compat` is left, the session ends with `audio-stop` after the last complete sentence and the
connection closes.

### Text packs

A TTS engine reads numbers by the conventions of its language, but a model writes them as it learned them. A German engine
takes a point between digits for a thousands or date separator, so "24.6 Grad" is read as a date, a unit like `kWh` after
a number becomes a guessed word, and "Fr. 0.26" is cut into two sentences after the abbreviation. `tts.text` chooses a pack
(`router/skirnir_router/speech_text.py`, ADR-0220) that the router applies before the engine:

* **Sentence ends** (the pack's splitter replaces the one above): a point after an abbreviation (`Fr.`, `ca.`, `z. B.`,
  a single lower-case letter, ...), a point followed by a lower-case word, and "<day>. <month name>" do not end a
  sentence; an end with nothing after it yet is not cut while chunks still arrive. Merging two sentences by mistake only
  makes one request longer; cutting one by mistake changes how it is read.
* **`de`**, per sentence: thousands apostrophes removed (`12'480` -> `12480`); a decimal point becomes a decimal comma
  when a unit or measure follows, or when nothing marks the number as something else: it stays for a date (`24.6.`,
  `am 24.6.`, `24.6.2026`), a time (`7.30 Uhr`, `um 12.15`), a German thousands group (`5.328`, but `0.125` is a decimal)
  and anything glued to a word or another point (versions, addresses); units after a number are written out
  (`kWh` -> `Kilowattstunden`, singular after 1), and after `pro` (`pro kWh` -> `pro Kilowattstunde`). `°C`, `%` and
  `Grad` stay: the engine reads them once the comma is right.
* **`ch-de`**: `de` plus Swiss franc amounts: `Fr. 12.50`, `CHF 12.50` and `12.50 Franken` -> `12 Franken 50`,
  `Fr. 0.26` -> `26 Rappen`, `Fr. 12.–` and `CHF 12.00` -> `12 Franken`.

`off` (the default) leaves text and splitting as above. A pack changes only what the engine is sent; `max_chars` counts
the client's text. `test/selftest_speech_text.py` holds the sentences each pack must change and must leave alone.

## describe

The router answers `describe` itself, without asking a node: the program carries the service's name, `installed` is false
when no node can serve, the STT model is named after the serving node's `compat`, and the TTS voices come from the voice
lists the router fetched from nodes with that `compat` (the configured voice while none is known yet).

## Refusals and bounds

The router closes a connection at once, without an answer, when:

* the client's address is not in `allow` (checked before any event is read);
* the service already has `max_sessions` connections;
* no node can serve at `transcribe`/`audio-start` or at the start of a synthesis (`refused_<reason>`, the reason of the
  preferred node);
* an event line, an event's data or payload exceeds its bound, an event is not valid Wyoming (also JSON nested deeper
  than the parser follows), the client is silent for `idle_s`, an utterance exceeds `stt.max_audio_s` or a text
  `tts.max_chars`;
* the client does not take an event within `idle_s` (router 0.64.2): a client that stops reading would otherwise hold
  its session and the node's stream once the socket buffer is full. The close waits `idle_s` for the client to take
  what is still buffered (the last `audio-stop`) and then drops it.

Each refusal is counted (`skirnir_speech_refused_total`) and logged with its reason, throttled since router 0.64.2 like
unauthenticated API requests (ADR-0057): one line per service, source and reason in 300 s and at most 120 lines a
minute over all, the next line naming how many were withheld, so a host looping connect/close cannot flood the
journal. A node answering JSON nested too deeply is a failed node (failover), as is a node whose tunnel dropped
between the choice and the request.

Wyoming has no authentication or TLS (TM-17): the allow list is the only access control, and audio and text cross the
network in the clear. The posture report (`router.py --posture <config>` and the start log) names a listener on a network
address (`speech_listener_on_network`, information) and an allow list wider than a /24 or /64 (`speech_allow_broad`,
medium).

## Availability

`/admin/state` lists each service with `available`, the node that would serve, the preferred node's reason and every
node's state and `compat`. Home Assistant gets a binary sensor "<name> verfügbar" (device class connectivity) on the
router's device, ON while a node can serve; an automation can switch the voice pipeline to a fallback on it.

## Metrics

| Metric | Labels | Meaning |
|---|---|---|
| `skirnir_service_available` | service | 1 while a node can serve |
| `skirnir_service_sessions` | service | open client connections |
| `skirnir_speech_requests_total` | service, outcome | utterances and syntheses, `ok` or `failed` |
| `skirnir_speech_failovers_total` | service | requests repeated on another node |
| `skirnir_speech_refused_total` | service, reason | connections closed before or instead of serving |
| `skirnir_speech_duration_seconds` | service, stage | `transcribe` (STT round trip), `synthesis` (whole TTS exchange) |
| `skirnir_speech_first_audio_seconds` | service | TTS time to first audio |

## Rollback

Remove `router.services` and reload or restart: the listeners close (after a restart) and nothing else changes. The nodes'
routes may stay; without a service in the router nobody calls them.
