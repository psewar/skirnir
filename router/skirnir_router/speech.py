"""The router speaks Wyoming for its speech services and fails over between nodes (ADR-0185).

One listener per service of kind stt or tts (router.services, ADR-0184). Each client exchange becomes requests to a chosen
node's engine (speech_engines.py):

STT  The utterance's audio is kept from audio-start to audio-stop and sent as one request. A node that fails (tunnel gone,
     error, no answer within timeout_s) gets the same audio replayed on the next node with the same compat; the client
     only notices the delay.
TTS  The text is split into sentences (also while synthesize-chunk events still arrive); each sentence is one request to
     the session's node, its audio streamed to the client as it comes. A node that fails before a sentence's first audio:
     the sentence goes to the next node, nothing is lost. During a sentence: the next node repeats it from its start
     (tts.sentence: hold sends a sentence only once complete, so nothing repeats). A node whose first audio is later than
     tts.hedge_after_ms: the next node is asked as well, the first to answer wins, the other is cancelled.
     With tts.text set to a pack (speech_text.py, ADR-0220), the pack decides where a sentence ends and rewrites each
     sentence's numbers, units and amounts before it goes to the engine.

Refusal: when no node can serve, the connection is closed at once (STT: no transcript, TTS: no audio-start), so the
client's fallback starts at once; the availability entity is OFF at the same time (services.view)."""
import asyncio
import time
from collections import deque

from . import metrics, services, speech_text, state, wyoming
from . import speech_engines as engines
from .common import VERSION, log
from .outcome import Problem, failed
from .services_config import LANG_RE, VOICE_RE, ipaddress_or_none

ATTRIBUTION = {"name": "Skirnir", "url": "https://github.com/psewar/skirnir"}
STT_RATES = (8000, 48000)
ACTIVE = {}                     # service name -> open client connections (admin state, max_sessions)
VOICES = engines.Voices()
LISTENERS = {}                  # service name -> asyncio.Server
# F1 of the review of ADR-0184: refusals of the unauthenticated listener are logged like auth._audit_unauth throttles
# unauthenticated API requests (ADR-0057, TM-08): one line per service, source and reason per LOG_EVERY_S, at most
# LOG_PER_MIN lines a minute over all, the withheld ones counted into the next line. The metric counts every refusal.
CLOSE_REFUSED_S = 5.0           # a refused connection got no bytes; its close waits at most this long
LOG_EVERY_S = 300
LOG_PER_MIN = 120
MAX_LOG_SOURCES = 1024          # tracked (service, source, reason) keys, least recently seen dropped first
_LOG_LAST = {}                  # (service, source, reason) -> [time of the last line, lines withheld since]
_LOG_TIMES = deque()            # times of the lines written in the last minute
_LOG_WITHHELD = [0]             # lines withheld by the global budget since the last written one


def client_gone():
    return Problem(0, "client_gone", "client_gone")


# ---------------------------------------------------------------- access

def peer_address(peer):
    """The client's address from the socket's peername (an IPv4-mapped IPv6 address as IPv4), or None."""
    if not isinstance(peer, tuple) or not peer:
        return None
    addr = ipaddress_or_none(str(peer[0]).split("%")[0])   # without an IPv6 zone
    if addr is not None and addr.version == 6 and addr.ipv4_mapped is not None:
        return addr.ipv4_mapped
    return addr


def allowed(addr, networks):
    return addr is not None and any(addr.version == n.version and addr in n for n in networks)


# ---------------------------------------------------------------- describe

def info(svc, now=None):
    """The Wyoming `info` for describe, from what the router knows (no node is asked): `installed` is false when no
    node can serve, which tells the client the state instead of letting it time out."""
    now = time.time() if now is None else now
    usable = services.candidates(svc, now)
    ready = bool(usable)
    compat = services.compat_of(usable[0], svc) if usable else next(
        (c for c in (services.compat_of(n, svc) for n in map(state.NODES.get, svc.nodes) if n is not None) if c), "")
    if svc.kind == "stt":
        model = {"name": compat or svc.engine, "description": f"{svc.engine} {compat}".strip(), "attribution": ATTRIBUTION,
                 "installed": ready, "version": None, "languages": [svc.stt.language]}
        return {"asr": [{"name": svc.name, "description": f"Skirnir {svc.name}", "attribution": ATTRIBUTION,
                         "installed": ready, "version": VERSION, "models": [model],
                         "supports_transcript_streaming": False}]}
    names = set()
    for node_name in svc.nodes:
        node = state.NODES.get(node_name)
        if node is not None and (not compat or services.compat_of(node, svc) == compat):
            names |= set(VOICES.cached(node_name))
    voices = [{"name": v, "description": v, "attribution": ATTRIBUTION, "installed": ready, "version": None,
               "languages": [svc.tts.language], "speakers": None} for v in sorted(names or {svc.tts.voice})]
    return {"tts": [{"name": svc.name, "description": f"Skirnir {svc.name} ({compat or svc.engine})",
                     "attribution": ATTRIBUTION, "installed": ready, "version": VERSION, "voices": voices,
                     "supports_synthesize_streaming": True}]}


# ---------------------------------------------------------------- STT

def audio_format(data):
    """(rate, width, channels) of an audio event, or None outside what the router accepts (16-bit PCM, 1-2 channels)."""
    rate, width, channels = data.get("rate"), data.get("width"), data.get("channels")
    if type(rate) is not int or not STT_RATES[0] <= rate <= STT_RATES[1] or width != 2 or channels not in (1, 2):
        return None
    return rate, width, channels


class SttSession:
    def __init__(self, svc, writer):
        self.svc, self.writer = svc, writer
        self.language = svc.stt.language
        self.fmt = None
        self.audio = bytearray()
        self.limit = 0
        self.why = ""

    def _start(self, fmt):
        self.fmt, self.audio = fmt, bytearray()
        self.limit = int(self.svc.stt.max_audio_s * fmt[0] * fmt[1] * fmt[2])

    async def handle(self, ev):
        """False ends the connection; self.why says why."""
        if ev.type == "transcribe":
            lang = ev.data.get("language")
            if isinstance(lang, str) and LANG_RE.match(lang):
                self.language = lang
            return self._can_serve()
        if ev.type == "audio-start":
            fmt = audio_format(ev.data)
            if fmt is None:
                self.why = "invalid"
                return False
            self._start(fmt)
            return self._can_serve()
        if ev.type == "audio-chunk":
            fmt = audio_format(ev.data)
            if fmt is None or (self.fmt is not None and fmt != self.fmt):
                self.why = "invalid"
                return False
            if self.fmt is None:            # a chunk without audio-start: its own format starts the utterance
                self._start(fmt)
            if len(self.audio) + len(ev.payload) > self.limit:
                self.why = "utterance_too_long"
                return False
            self.audio += ev.payload
            return True
        if ev.type == "audio-stop":
            if self.fmt is None:
                return True                 # nothing was said
            text = await self.transcribe()
            self.fmt, self.audio = None, bytearray()
            if failed(text):
                self.why = text.kind
                return False                # no transcript: the client's fallback takes over at once
            if not await wyoming.write_event(self.writer, self.svc.idle_s, "transcript", {"text": text, "language": self.language}):
                self.why = "client_gone"
                return False
            return True
        return True                         # other events are not for an STT service

    def _can_serve(self):
        if services.available(self.svc, time.time()):
            return True
        self.why = "refused_" + (services.reason(self.svc, time.time()) or "no_node")
        return False

    async def transcribe(self):
        """The text, from the first node that answers; the same audio goes to the next node with the same compat."""
        svc, t0, tried, compat, last = self.svc, time.monotonic(), [], None, None
        pcm = bytes(self.audio)
        while True:
            usable = services.candidates(svc, time.time(), compat, exclude=tried)
            if not usable:
                outcome = last.kind if last else (services.reason(svc, time.time()) or "no_node")
                metrics.observe_speech(svc.name, "failed", time.monotonic() - t0, len(tried) - 1 if tried else 0)
                log.warning("speech %s: no transcript after %s (%s)", svc.name, ",".join(tried) or "no node", outcome)
                return Problem(0, outcome, outcome)
            node = usable[0]
            compat = compat or services.compat_of(node, svc)
            tried.append(node.name)
            text = await engines.transcribe(node, pcm, *self.fmt, self.language, svc.timeout_s)
            if not failed(text):
                took = time.monotonic() - t0
                metrics.observe_speech(svc.name, "ok", took, len(tried) - 1, stage="transcribe")
                log.info("speech %s: transcript from %s in %.3f s (%d bytes audio, %d retries)", svc.name, node.name, took,
                         len(pcm), len(tried) - 1)
                return text
            last = text
            log.warning("speech %s: node %s failed (%s), audio goes to the next node", svc.name, node.name, text.kind)


# ---------------------------------------------------------------- TTS

class TtsSession:
    def __init__(self, svc, writer):
        self.svc, self.writer = svc, writer
        self.node = None                # the session's node: the same voice for every sentence
        self.compat = None
        self.voice = svc.tts.voice
        self.text_pack = speech_text.pack(svc.tts.text)   # None = text and sentence splitting as before (ADR-0220)
        self.audio_open = False
        self.stream_text = None         # None = no streaming synthesis open, otherwise the text not yet spoken
        self.streamed = False           # a streaming round happened: the late synthesize is the client's compat copy
        self.chars = 0
        self.why = ""
        self.t0 = None
        self.first_audio_s = None
        self.failovers = 0

    async def handle(self, ev):
        if ev.type == "synthesize":
            if self.streamed:
                self.streamed = False
                return True                 # already spoken through the streaming events
            text = ev.data.get("text")
            if not isinstance(text, str) or len(text) > self.svc.tts.max_chars:
                self.why = "text_too_long" if isinstance(text, str) else "invalid"
                return False
            if not self._begin(ev.data.get("voice")):
                return False
            ok = await self._speak_all(text)
            return await self._end(ok, streaming=False)
        if ev.type == "synthesize-start":
            if not self._begin(ev.data.get("voice")):
                return False
            self.stream_text, self.streamed, self.chars = "", True, 0
            return True
        if ev.type == "synthesize-chunk" and self.stream_text is not None:
            text = ev.data.get("text")
            if not isinstance(text, str):
                self.why = "invalid"
                return False
            self.chars += len(text)
            if self.chars > self.svc.tts.max_chars:
                self.why = "text_too_long"
                return False
            self.stream_text += text
            parts = speech_text.split(self.stream_text, self.text_pack)
            self.stream_text = parts[-1]
            for sentence in parts[:-1]:
                if not await self._speak(sentence):
                    return await self._end(False, streaming=True)
            return True
        if ev.type == "synthesize-stop" and self.stream_text is not None:
            rest, self.stream_text = self.stream_text, None
            ok = await self._speak(rest)
            return await self._end(ok, streaming=True)
        return True

    def _begin(self, voice):
        name = voice.get("name") if isinstance(voice, dict) else None
        self.voice = name if isinstance(name, str) and VOICE_RE.match(name) else self.svc.tts.voice
        self.t0, self.first_audio_s, self.failovers = time.monotonic(), None, 0
        if services.available(self.svc, time.time()):
            return True
        self.why = "refused_" + (services.reason(self.svc, time.time()) or "no_node")
        return False

    async def _speak_all(self, text):
        for sentence in speech_text.split(text, self.text_pack):
            if not await self._speak(sentence):
                return False
        return True

    async def _end(self, ok, streaming):
        """audio-stop after the last complete sentence (and synthesize-stopped for a streaming round); False ends the
        connection when no node could go on."""
        if self.audio_open:
            self.audio_open = False
            if not await wyoming.write_event(self.writer, self.svc.idle_s, "audio-stop", {}):
                self.why = "client_gone"
                return False
        if streaming and not await wyoming.write_event(self.writer, self.svc.idle_s, "synthesize-stopped", {}):
            self.why = "client_gone"
            return False
        took = time.monotonic() - self.t0 if self.t0 is not None else 0.0
        metrics.observe_speech(self.svc.name, "ok" if ok else "failed", took, self.failovers, stage="synthesis",
                               first_audio_s=self.first_audio_s)
        log.info("speech %s: %s via %s, first audio %s, %.3f s, %d failovers%s", self.svc.name, "spoken" if ok else "ended early",
                 self.node.name if self.node else "-", f"{self.first_audio_s:.3f} s" if self.first_audio_s is not None else "-",
                 took, self.failovers, "" if ok else f" ({self.why})")
        return ok

    def _next_node(self, tried):
        usable = services.candidates(self.svc, time.time(), self.compat, exclude=tried)
        if not usable:
            return None
        node = self.node if self.node in usable else usable[0]
        if self.compat is None:
            self.compat = services.compat_of(node, self.svc)
        return node

    async def _speak(self, sentence):
        """One sentence, with failover. False when no node could speak it (self.why says why) or the client is gone."""
        sentence = speech_text.prepare(sentence.strip(), self.text_pack)
        if not sentence:
            return True
        tried, last = [], None
        while True:
            node = self._next_node(tried)
            if node is None:
                self.why = last.kind if last else (services.reason(self.svc, time.time()) or "no_node")
                return False
            tried.append(node.name)
            result = await self._sentence_on(node, sentence, tried)
            if not failed(result):
                self.node = result
                return True
            if result.kind == "client_gone":
                self.why = "client_gone"
                return False
            last = result
            self.failovers += 1
            log.warning("speech %s: node %s failed on a sentence (%s), the next node speaks it", self.svc.name,
                        node.name, result.kind)

    async def _open(self, node, sentence):
        voices = await VOICES.get(node)
        if failed(voices):
            return voices
        speaker = voices.get(self.voice) or voices.get(self.svc.tts.voice)
        if speaker is None:
            return engines.failure("voice_missing")
        stream = engines.ZonosSentence(node, sentence, speaker, self.svc.tts.language, self.svc.timeout_s)
        problem = await stream.open()
        return problem if failed(problem) else stream

    async def _sentence_on(self, node, sentence, tried):
        """Speak sentence on node (and, with hedging, on a second node): the node that spoke it, or a Problem."""
        svc = self.svc
        opened = await self._open(node, sentence)
        if failed(opened):
            return opened
        racing = {asyncio.ensure_future(opened.chunk()): (node, opened)}
        start = time.monotonic()
        first_by = start + svc.first_audio_s
        hedge_at = start + svc.tts.hedge_after_ms / 1000 if svc.tts.hedge_after_ms else None
        winner, first, last = None, b"", None
        try:
            winner, first, last = await self._race(node, sentence, tried, racing, first_by, hedge_at)
        finally:
            for task, (_n, stream) in racing.items():       # the losers, or everyone when nobody answered in time
                task.cancel()
                await stream.close()
        if winner is None:
            return last or engines.failure("timeout")
        node, stream = winner
        result = await self._stream_rest(node, stream, first)
        await stream.close()
        return result

    async def _race(self, node, sentence, tried, racing, first_by, hedge_at):
        """Wait for the first audio of the racing streams, asking a second node once after hedge_at; (winner, first
        bytes, last Problem). The winner is taken out of racing; the caller closes what is left."""
        svc = self.svc
        winner, first, last = None, b"", None
        while racing and winner is None:
            now = time.monotonic()
            until = min(first_by, hedge_at) if hedge_at is not None else first_by
            done, _ = await asyncio.wait(racing, timeout=max(0.0, until - now), return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                n, stream = racing.pop(task)
                got = task.result()
                if isinstance(got, bytes) or got is None:   # audio, or a sentence that is complete without audio
                    winner, first = (n, stream), got or b""
                    break
                last = got
                await stream.close()
            if winner is not None or time.monotonic() >= first_by:
                break
            if hedge_at is not None and time.monotonic() >= hedge_at:
                hedge_at = None                             # once per sentence
                other = self._next_node(tried)
                if other is not None:
                    tried.append(other.name)
                    opened2 = await self._open(other, sentence)
                    if failed(opened2):
                        last = opened2
                    else:
                        racing[asyncio.ensure_future(opened2.chunk())] = (other, opened2)
                        log.info("speech %s: first audio from %s late, %s asked as well", svc.name, node.name, other.name)
        return winner, first, last

    async def _stream_rest(self, node, stream, first):
        hold = self.svc.tts.sentence == "hold"
        held = [first] if hold else []
        if not hold and first and not await self._send(first):
            return client_gone()
        while True:
            chunk = await stream.chunk()
            if chunk is None:
                break
            if failed(chunk):
                return chunk                # mid-sentence: the next node repeats the sentence (hold: nothing was sent)
            if hold:
                held.append(chunk)
            elif not await self._send(chunk):
                return client_gone()
        for chunk in held:
            if chunk and not await self._send(chunk):
                return client_gone()
        return node

    async def _send(self, audio):
        rate, width, channels = engines.ZONOS_FORMAT
        fmt = {"rate": rate, "width": width, "channels": channels}
        if not self.audio_open:
            if not await wyoming.write_event(self.writer, self.svc.idle_s, "audio-start", fmt):
                return False
            self.audio_open = True
        if self.first_audio_s is None and self.t0 is not None:
            self.first_audio_s = time.monotonic() - self.t0
        return await wyoming.write_event(self.writer, self.svc.idle_s, "audio-chunk", fmt, audio)


# ---------------------------------------------------------------- listener

async def handle_client(name, reader, writer):
    svc = (state.CFG.services or {}).get(name)
    addr = peer_address(writer.get_extra_info("peername"))
    why = ""
    if svc is None:
        why = "service_removed"
    elif not allowed(addr, svc.allow):
        why = "not_allowed"
    elif ACTIVE.get(name, 0) >= svc.max_sessions:
        why = "too_many_sessions"
    if why:
        log_throttled(log.warning, name, addr, why, "refused")
        metrics.count_speech_refused(name, why)
        await _close(writer, CLOSE_REFUSED_S)
        return
    ACTIVE[name] = ACTIVE.get(name, 0) + 1
    try:
        why = await run_session(svc, reader, writer)
    finally:
        ACTIVE[name] -= 1
        await _close(writer, svc.idle_s)
    if why not in ("eof", "client_gone"):
        log_throttled(log.info, name, addr, why, "closed")
        if why.startswith("refused_") or why in ("not_allowed", "line_too_long", "too_large", "invalid", "idle",
                                                  "utterance_too_long", "text_too_long"):
            metrics.count_speech_refused(name, why)


async def run_session(svc, reader, writer):
    """Read events until the connection ends; the reason it ended."""
    limits = wyoming.Limits(svc.max_line_bytes, svc.max_data_bytes, svc.max_payload_bytes)
    session = SttSession(svc, writer) if svc.kind == "stt" else TtsSession(svc, writer)
    while True:
        ev = await wyoming.read_event(reader, limits, svc.idle_s)
        if failed(ev):
            return ev.kind
        if ev.type == "describe":
            if not await wyoming.write_event(writer, svc.idle_s, "info", info(svc)):
                return "client_gone"
            continue
        if ev.type == "ping":
            if not await wyoming.write_event(writer, svc.idle_s, "pong", {}):
                return "client_gone"
            continue
        if not await session.handle(ev):
            return session.why or "ended"


def log_throttled(emit, name, addr, why, verb, now=None):
    """Log that a connection was refused or closed, throttled per (service, source, reason) and globally; True when
    the line was written. A client looping connect/close must not flood the journal (and with it the AUDIT lines)."""
    now = time.monotonic() if now is None else now
    key = (name, addr, why)
    entry = _LOG_LAST.pop(key, None) or [None, 0]
    _LOG_LAST[key] = entry                      # most recently seen last
    while len(_LOG_LAST) > MAX_LOG_SOURCES:
        _LOG_LAST.pop(next(iter(_LOG_LAST)))
    if entry[0] is not None and now - entry[0] < LOG_EVERY_S:
        entry[1] += 1
        return False
    while _LOG_TIMES and _LOG_TIMES[0] <= now - 60:
        _LOG_TIMES.popleft()
    if len(_LOG_TIMES) >= LOG_PER_MIN:
        entry[1] += 1
        _LOG_WITHHELD[0] += 1
        return False
    _LOG_TIMES.append(now)
    more = ""
    if entry[1] or _LOG_WITHHELD[0]:
        more = f" ({entry[1]} more from this source since its last line, {_LOG_WITHHELD[0]} withheld overall)"
    emit("speech %s: connection from %s %s (%s)%s", name, addr, verb, why, more)
    entry[0], entry[1], _LOG_WITHHELD[0] = now, 0, 0
    return True


async def _close(writer, timeout_s):
    """Close the connection; what the peer has not taken within timeout_s is dropped. close() first flushes the bytes
    still buffered, which a reading client wants (the last audio-stop) and a client that stopped reading never takes."""
    writer.close()
    try:
        await asyncio.wait_for(writer.wait_closed(), timeout_s)
    except TimeoutError:  # exception-ok: network boundary, whether the peer takes the rest shows only the wait
        writer.transport.abort()
    except ConnectionError:  # exception-ok: network boundary, the peer had already reset the connection
        pass


async def start(cfg):
    """A listener per configured service; a Problem naming the service when its address cannot be bound."""
    for name, svc in (cfg.services or {}).items():
        host, _, port = svc.listen.rpartition(":")
        try:
            LISTENERS[name] = await asyncio.start_server(lambda r, w, n=name: handle_client(n, r, w), host, int(port),
                                                         limit=svc.max_line_bytes)
        except OSError as e:  # exception-ok: OS boundary, whether a port is free shows only the bind (a check would race)
            await stop()
            return Problem(0, f"services.{name}.listen {svc.listen} cannot be bound ({e.strerror})", "bind")
        log.info("speech %s (%s, %s): Wyoming on %s, nodes %s", name, svc.kind, svc.engine, svc.listen, ", ".join(svc.nodes))
    return None


def reload_check(old, new):
    """After a reload: a changed listen address or a new service needs a restart (the listener stays as started)."""
    for name, svc in (new or {}).items():
        before = (old or {}).get(name)
        if before is None or before.listen != svc.listen or before.max_line_bytes != svc.max_line_bytes:
            log.warning("speech %s: listener changes apply after a router restart", name)


async def stop():
    """Stop accepting; open sessions end with the process (wait_closed would wait for every client to hang up)."""
    for server in LISTENERS.values():
        server.close()
    LISTENERS.clear()
