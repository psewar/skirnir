#!/usr/bin/env python3
"""Self-test of the speech services (ADR-0184/0185): router.services configuration, the route's declared service in the
heartbeat, node choice and availability, the bounded Wyoming framing, and the Wyoming sessions with failover.

Runs without network, agent or engine: nodes carry a tunnel stub with scripted engine answers, and a real Wyoming client
talks to the router's listener on a loopback port."""
import asyncio
import copy
import json
import os
import socket
import struct
import sys
import time

from aiohttp import ClientError

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "router"))
from skirnir_router import config, ha, metrics, nodes, poll, services, speech, state, tunnel, wyoming   # noqa: E402
from skirnir_router import speech_engines as engines   # noqa: E402
from skirnir_router.outcome import failed   # noqa: E402
from skirnir_router.services_config import parse_service, parse_services   # noqa: E402

FAILS = []
EXAMPLE = os.path.join(HERE, "..", "router", "config.example.yaml")


def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{info}]" if info else ""))
    if not cond:
        FAILS.append(name)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


TTS = {"kind": "tts", "engine": "zonos3", "route": "tts", "nodes": ["gpu-a", "gpu-b"], "busy": "keep",
       "listen": "127.0.0.1:10200", "allow": ["127.0.0.1/32"], "tts": {"voice": "Voice-A"}}
STT = {"kind": "stt", "engine": "skirnir-stt", "route": "stt", "nodes": ["gpu-a", "gpu-b"], "listen": "127.0.0.1:10300",
       "allow": ["127.0.0.0/8"], "stt": {"max_audio_s": 2}}

# --- configuration
s = parse_service("tts", TTS)
check("tts service: defaults", not failed(s) and s.busy == "keep" and s.tts.sentence == "stream" and s.tts.hedge_after_ms == 0
      and s.max_sessions == 4 and s.route == "tts" and s.nodes == ("gpu-a", "gpu-b"), str(s))
s = parse_service("stt", STT)
check("stt service: busy defaults to yield, max_audio_s read", not failed(s) and s.busy == "yield" and s.stt.max_audio_s == 2.0)
check("route defaults to the service name", parse_service("tts", {k: v for k, v in TTS.items() if k != "route"}).route == "tts")
for what, change in (
        ("unknown key", {"retries": 2}), ("unknown kind", {"kind": "rerank"}), ("engine of another kind", {"engine": "skirnir-stt"}),
        ("no nodes", {"nodes": []}), ("repeated node", {"nodes": ["a", "a"]}), ("busy unknown", {"busy": "maybe"}),
        ("allow missing", {"allow": None}), ("allow not a network", {"allow": ["lan"]}), ("allow prefix too long", {"allow": ["192.0.2.0/33"]}),
        ("listen by name", {"listen": "localhost:10200"}), ("listen port 0", {"listen": "127.0.0.1:0"}),
        ("listen without port", {"listen": "127.0.0.1"}), ("timeout zero", {"timeout_s": 0}), ("timeout NaN", {"timeout_s": float("nan")}),
        ("max_sessions bool", {"max_sessions": True}), ("payload bound too big", {"max_payload_bytes": 1 << 30}),
        ("voice missing", {"tts": {}}), ("voice with slash", {"tts": {"voice": "a/b"}}), ("sentence unknown", {"tts": {"voice": "v", "sentence": "x"}}),
        ("hedge negative", {"tts": {"voice": "v", "hedge_after_ms": -1}}), ("tts unknown key", {"tts": {"voice": "v", "speed": 2}}),
        ("options of the other kind", {"stt": {"max_audio_s": 3}}), ("language invalid", {"tts": {"voice": "v", "language": "Deutsch"}})):
    check(f"refused: {what}", failed(parse_service("tts", {**TTS, **change})))
check("refused: service name with upper case", failed(parse_service("TTS", TTS)))
check("refused: two services on one port", failed(parse_services({"tts": TTS, "tts2": {**TTS, "listen": "0.0.0.0:10200"}})))
check("no services section: empty", parse_services(None) == {})
check("an empty allow list is valid (refuses everyone)", not failed(parse_service("tts", {**TTS, "allow": []})))


def load(services_raw):
    raw = copy.deepcopy(config.load_yaml(EXAMPLE))
    if services_raw is not None:
        raw["router"]["services"] = services_raw
    cfg = config.Config(EXAMPLE, use_overrides=False)
    problem = cfg.parse(raw)
    return problem if failed(problem) else cfg


check("Config without services loads with none", not failed(load(None)) and load(None).services == {})
check("Config with services loads them", set(load({"tts": TTS, "stt": STT}).services) == {"tts", "stt"})
check("Config does not load: typo in a service key", failed(load({"tts": {**TTS, "alow": ["127.0.0.1/32"]}})))
check("Config does not load: typo in tts options", failed(load({"tts": {**TTS, "tts": {"voice": "v", "sentense": "hold"}}})))

# --- heartbeat field routes with service
check("route with service adopted",
      poll.route_health({"tts": {"up": True, "reason": "", "service": {"kind": "tts", "compat": "c1"}}})
      == {"tts": {"up": True, "reason": "", "service": {"kind": "tts", "compat": "c1"}}})
check("route without service: as before", poll.route_health({"rerank": {"up": True, "reason": ""}}) == {"rerank": {"up": True, "reason": ""}})
for bad in ({"kind": "TTS", "compat": "c"}, {"kind": "tts"}, {"kind": "tts", "compat": "a b"}, {"kind": "tts", "compat": 3}, "tts"):
    check(f"service outside the schema dropped: {bad}",
          "service" not in poll.route_health({"tts": {"up": True, "reason": "", "service": bad}})["tts"])


# --- engine stubs
def f32(*values):
    return struct.pack(f"<{len(values)}f", *values)


class FakeStream:
    """A scripted engine answer: status, then chunks (bytes, ("sleep", s), or ("error",))."""

    def __init__(self, status, script):
        self.status, self.script = status, script
        self.content = self

    async def iter_any(self):
        for step in self.script:
            if isinstance(step, tuple) and step[0] == "sleep":
                await asyncio.sleep(step[1])
            elif isinstance(step, tuple) and step[0] == "error":
                raise ClientError("tunnel gone")
            else:
                yield step

    async def read(self):
        out = b""
        async for c in self.iter_any():
            out += c
        return out


class FakeCall:
    def __init__(self, tun, method, path, kw):
        self.tun, self.method, self.path, self.kw = tun, method, path, kw
        self.closed = False

    async def __aenter__(self):
        self.tun.calls.append(self)
        answer = self.tun.answer(self)
        if answer == "error":
            raise ClientError("tunnel gone")
        if isinstance(answer, tuple) and answer[0] == "hang":
            await asyncio.sleep(answer[1])
            answer = answer[2]
        return answer

    async def __aexit__(self, *exc):
        self.closed = True
        return False


class FakeTunnel:
    def __init__(self, name):
        self.name, self.calls = name, []
        self.stt = lambda call: FakeStream(200, [json.dumps({"text": f"text from {name}"}).encode()])
        self.speakers = lambda call: FakeStream(200, [json.dumps({"speakers": [{"id": "sid-a", "name": "Voice-A_de_F_1"},
                                                                             {"id": "sid-b", "name": "Voice B"}]}).encode()])
        self.generate = lambda call: FakeStream(200, [f32(0.5, -0.5), f32(1.0)])

    def answer(self, call):
        if call.path.startswith("/stt"):
            return self.stt(call)
        if call.path == "/v2/speakers":
            return self.speakers(call)
        return self.generate(call)

    def request(self, method, path, **kw):
        return FakeCall(self, method, path, kw)

    def paths(self, prefix):
        return [c for c in self.calls if c.path.startswith(prefix)]


def node(name, kind="tts", compat="c1", up=True, busy=False, hb=True, tun=True, declared=True):
    n = nodes.Node(name, {})
    n.hb_ts = time.time() if hb else 0.0
    n.tunnel = FakeTunnel(name) if tun else None
    route = {"up": up, "reason": "" if up else "unhealthy"}
    if declared:
        route["service"] = {"kind": kind, "compat": compat}
    n.routes = {kind: route}
    n.state = "busy" if busy else "free"
    return n


# --- node choice
state.CFG = load({"tts": TTS, "stt": STT})
svc = state.CFG.services["tts"]
now = time.time()
for what, n, want in (("usable", node("x"), ""), ("not configured", None, "disabled_node"), ("asleep", node("x", hb=False), "node_offline"),
                      ("no tunnel", node("x", tun=False), "tunnel_down"), ("route down", node("x", up=False), "route_down"),
                      ("older agent, no service", node("x", declared=False), "service_undeclared"),
                      ("other kind", node("x", kind="stt"), "route_down"), ("busy with keep", node("x", busy=True), "")):
    check(f"node_block: {what}", services.node_block(n, svc, now) == want, services.node_block(n, svc, now))
wrong_kind = node("x")
wrong_kind.routes["tts"]["service"]["kind"] = "stt"
check("node_block: route declares another kind", services.node_block(wrong_kind, svc, now) == "kind_mismatch")
check("node_block: compat differs", services.node_block(node("x", compat="c2"), svc, now, compat="c1") == "compat_differs")
yield_svc = parse_service("tts", {**TTS, "busy": "yield"})
check("node_block: busy with yield", services.node_block(node("x", busy=True), yield_svc, now) == "gpu_busy")
state.NODES = {"gpu-a": node("gpu-a", busy=True), "gpu-b": node("gpu-b")}
check("keep: a free node before a busy one", [n.name for n in services.candidates(svc, now)] == ["gpu-b", "gpu-a"])
check("yield: the busy node is passed over", [n.name for n in services.candidates(yield_svc, now)] == ["gpu-b"])
state.NODES = {"gpu-a": node("gpu-a", hb=False)}
check("reason names the preferred node's state", services.reason(svc, now) == "node_offline" and not services.available(svc, now))
view = services.view(now)
check("view: unavailable with reason and per-node rows",
      view["tts"]["available"] is False and view["tts"]["reason"] == "node_offline"
      and view["tts"]["nodes"][1] == {"node": "gpu-b", "usable": False, "reason": "disabled_node", "compat": ""}, str(view["tts"]))
state.NODES = {"gpu-a": node("gpu-a")}
check("view: available, serving node, compat shown",
      services.view(now)["tts"]["available"] and services.view(now)["tts"]["serving"] == "gpu-a"
      and services.view(now)["tts"]["nodes"][0]["compat"] == "c1")
snap = ha.ha_snapshot()
check("HA snapshot carries the service's availability", snap["services"]["tts"]["available"] is True
      and snap["services"]["stt"]["available"] is False, str(snap.get("services")))
state.METRICS = {"counters": {}, "hist": {}}
text = metrics.render()
check("metrics: availability gauge per service", 'skirnir_service_available{service="tts"} 1' in text
      and 'skirnir_service_available{service="stt"} 0' in text)

# --- engine conversion
check("float32 -> int16, clamped, NaN to +1", engines.f32le_to_i16le(f32(0.5, -2.0, 2.0, float("nan"))) == struct.pack("<4h", 16383, -32767, 32767, 32767))
check("voice key: first word without underscores", engines.voice_key("Voice-A_de_F_1") == "Voice-A" and engines.voice_key("Voice B") == "Voice")


# --- Wyoming framing
class Reader:
    """A StreamReader fed with fixed bytes."""

    @staticmethod
    def of(data, limit=8192):
        r = asyncio.StreamReader(limit=limit)
        r.feed_data(data)
        r.feed_eof()
        return r


async def framing():
    lim = wyoming.Limits(line=256, data=64, payload=16)
    ev = await wyoming.read_event(Reader.of(wyoming.encode("audio-chunk", {"rate": 16000}, b"abcd")), lim, 1)
    check("round trip: type, data after the header, payload", ev.type == "audio-chunk" and ev.data == {"rate": 16000} and ev.payload == b"abcd")
    ev = await wyoming.read_event(Reader.of(b'{"type":"transcribe","data":{"language":"de"}}\n'), lim, 1)
    check("inline data (older peers)", ev.type == "transcribe" and ev.data == {"language": "de"})
    ev = await wyoming.read_event(Reader.of(b""), lim, 1)
    check("clean end: eof", failed(ev) and ev.kind == "eof")
    for what, raw, want in (("line too long", b'{"type":"' + b"x" * 400 + b'"}\n', "line_too_long"),
                            ("not JSON", b"hello\n", "invalid"), ("no type", b'{"data":{}}\n', "invalid"),
                            ("data too large", b'{"type":"x","data_length":65}\n', "too_large"),
                            ("payload too large", b'{"type":"x","payload_length":17}\n', "too_large"),
                            ("negative length", b'{"type":"x","payload_length":-1}\n', "too_large"),
                            ("bool length", b'{"type":"x","payload_length":true}\n', "too_large"),
                            ("data not an object", b'{"type":"x","data_length":2}\n[]', "invalid"),
                            ("payload cut short", b'{"type":"x","payload_length":8}\nabc', "invalid"),
                            ("mid-line end", b'{"type":', "invalid")):
        ev = await wyoming.read_event(Reader.of(raw, limit=lim.line), lim, 1)
        check(f"framing refuses: {what}", failed(ev) and ev.kind == want, str(ev))
    r = asyncio.StreamReader(limit=256)
    ev = await wyoming.read_event(r, lim, 0.05)
    check("idle: no event within idle_s", failed(ev) and ev.kind == "idle")


asyncio.run(framing())


# --- Wyoming sessions through a real listener
class Client:
    def __init__(self, reader, writer):
        self.r, self.w = reader, writer

    @classmethod
    async def connect(cls, port):
        r, w = await asyncio.open_connection("127.0.0.1", port)
        return cls(r, w)

    async def send(self, t, data=None, payload=b""):
        self.w.write(wyoming.encode(t, data, payload))
        await self.w.drain()

    async def events(self, until=None, timeout=3.0):
        """Events until one of type `until` (inclusive) or the end of the connection."""
        out = []
        lim = wyoming.Limits(line=65536, data=1 << 20, payload=1 << 22)
        while True:
            ev = await wyoming.read_event(self.r, lim, timeout)
            if failed(ev):
                out.append(ev.kind)
                return out
            out.append(ev)
            if until and ev.type == until:
                return out

    async def close(self):
        self.w.close()


def audio_of(events):
    return b"".join(e.payload for e in events if not isinstance(e, str) and e.type == "audio-chunk")


def types_of(events):
    return [e if isinstance(e, str) else e.type for e in events]


PCM = b"\x01\x00" * 1600     # 0.1 s at 16 kHz


async def stt_round(port, pcm=PCM, chunks=2):
    c = await Client.connect(port)
    await c.send("transcribe", {"language": "de"})
    await c.send("audio-start", {"rate": 16000, "width": 2, "channels": 1})
    step = len(pcm) // chunks
    for i in range(chunks):
        await c.send("audio-chunk", {"rate": 16000, "width": 2, "channels": 1}, pcm[i * step:(i + 1) * step])
    await c.send("audio-stop", {})
    ev = await c.events(until="transcript")
    await c.close()
    return ev


async def tts_round(port, text, voice=None):
    c = await Client.connect(port)
    await c.send("synthesize", {"text": text, **({"voice": {"name": voice}} if voice else {})})
    ev = await c.events(until="audio-stop")
    await c.close()
    return ev


ONE = engines.f32le_to_i16le(f32(0.5, -0.5)) + engines.f32le_to_i16le(f32(1.0))   # one sentence of the default stub


async def sessions():
    tts_port, stt_port = free_port(), free_port()
    state.CFG = load({"tts": {**TTS, "listen": f"127.0.0.1:{tts_port}", "timeout_s": 2, "first_audio_s": 0.5},
                      "stt": {**STT, "listen": f"127.0.0.1:{stt_port}", "timeout_s": 0.5}})
    state.METRICS = {"counters": {}, "hist": {}}
    check("listeners start", await speech.start(state.CFG) is None)
    try:
        await stt_cases(stt_port)
        await tts_cases(tts_port)
        await limit_cases(tts_port, stt_port)
    finally:
        await speech.stop()
    blocked = socket.socket()
    blocked.bind(("127.0.0.1", 0))
    blocked.listen()
    taken = blocked.getsockname()[1]
    state.CFG = load({"tts": {**TTS, "listen": f"127.0.0.1:{taken}"}})
    problem = await speech.start(state.CFG)
    check("a port in use: a Problem naming the service, not an exception", failed(problem) and "services.tts.listen" in problem.message,
          str(problem))
    blocked.close()


async def stt_cases(port):
    a, b = node("gpu-a", "stt"), node("gpu-b", "stt")
    state.NODES = {"gpu-a": a, "gpu-b": b}
    ev = await stt_round(port)
    check("STT: transcript from the preferred node", types_of(ev) == ["transcript"] and ev[0].data["text"] == "text from gpu-a", str(ev))
    call = a.tunnel.paths("/stt")[0]
    check("STT: one request with the whole utterance, format and language in the query",
          call.kw["data"] == PCM and "rate=16000" in call.path and "language=de" in call.path
          and call.kw["headers"]["Content-Type"] == "application/octet-stream" and not b.tunnel.calls)
    for what, answer in (("tunnel error", lambda c: "error"), ("HTTP 500", lambda c: FakeStream(500, [b"{}"])),
                         ("no answer in time", lambda c: ("hang", 5, None)), ("not JSON", lambda c: FakeStream(200, [b"<html>"])),
                         ("text missing", lambda c: FakeStream(200, [b'{"txt": "x"}']))):
        a, b = node("gpu-a", "stt"), node("gpu-b", "stt")
        a.tunnel.stt = answer
        state.NODES = {"gpu-a": a, "gpu-b": b}
        ev = await stt_round(port)
        check(f"STT: {what} on the first node -> the same audio on the next one",
              types_of(ev) == ["transcript"] and ev[0].data["text"] == "text from gpu-b"
              and b.tunnel.paths("/stt")[0].kw["data"] == PCM, str(ev))
    a, b = node("gpu-a", "stt"), node("gpu-b", "stt", compat="c2")
    a.tunnel.stt = lambda c: "error"
    state.NODES = {"gpu-a": a, "gpu-b": b}
    ev = await stt_round(port)
    check("STT: no failover to another compat: closed without transcript", types_of(ev) == ["eof"] and not b.tunnel.calls, str(ev))
    state.NODES = {"gpu-a": node("gpu-a", "stt", hb=False)}
    t0 = time.monotonic()
    c = await Client.connect(port)
    await c.send("transcribe", {})
    ev = await c.events()
    check("STT: no node can serve -> closed at once", types_of(ev) == ["eof"] and time.monotonic() - t0 < 1, str(ev))
    c = await Client.connect(port)
    await c.send("describe")
    ev = await c.events(until="info")
    asr = ev[0].data["asr"][0]
    check("describe without a usable node: installed false, language from the config",
          asr["installed"] is False and asr["models"][0]["languages"] == ["de"], str(asr))
    await c.close()
    state.NODES = {"gpu-a": node("gpu-a", "stt")}
    c = await Client.connect(port)
    await c.send("describe")
    ev = await c.events(until="info")
    check("describe: installed true, model named by compat", ev[0].data["asr"][0]["installed"] is True
          and ev[0].data["asr"][0]["models"][0]["name"] == "c1")
    await c.send("ping")
    ev = await c.events(until="pong")
    check("ping -> pong", types_of(ev) == ["pong"])
    await c.close()
    ev = await stt_round(port, pcm=b"\x00\x00" * 16000 * 3, chunks=6)   # 3 s > max_audio_s 2
    check("STT: utterance over max_audio_s closes the connection", types_of(ev) == ["eof"], str(ev))


async def tts_cases(port):
    a, b = node("gpu-a"), node("gpu-b")
    state.NODES = {"gpu-a": a, "gpu-b": b}
    ev = await tts_round(port, "Satz eins. Satz zwei!")
    gens = a.tunnel.paths("/v2/generate")
    check("TTS: audio-start, int16 audio, audio-stop", types_of(ev)[0] == "audio-start" and types_of(ev)[-1] == "audio-stop"
          and ev[0].data == {"rate": 44100, "width": 2, "channels": 1} and audio_of(ev) == ONE * 2, str(types_of(ev)))
    check("TTS: one request per sentence, in order, with the voice's speaker id",
          [c.kw["json"]["text"] for c in gens] == ["Satz eins.", "Satz zwei!"]
          and all(c.kw["json"]["speaker_embedding_id"] == "sid-a" and c.kw["json"]["stream"] is True for c in gens))
    check("TTS: voices fetched once per node (cache)", len(a.tunnel.paths("/v2/speakers")) == 1 and not b.tunnel.calls)

    ev = await tts_round(port, "Hallo.", voice="Voice")
    check("TTS: a client's voice is used when the node has it",
          a.tunnel.paths("/v2/generate")[-1].kw["json"]["speaker_embedding_id"] == "sid-b")

    speech.VOICES.by_node.clear()
    a, b = node("gpu-a"), node("gpu-b")
    a.tunnel.generate = lambda c: "error"
    state.NODES = {"gpu-a": a, "gpu-b": b}
    ev = await tts_round(port, "Eins. Zwei.")
    check("TTS: node fails before the first audio -> the next node speaks, nothing lost",
          audio_of(ev) == ONE * 2 and len(b.tunnel.paths("/v2/generate")) == 2, str(types_of(ev)))

    for mode, want in (("stream", engines.f32le_to_i16le(f32(0.5, -0.5)) + ONE), ("hold", ONE)):
        speech.VOICES.by_node.clear()
        state.CFG.services["tts"] = parse_service("tts", {**TTS, "listen": f"127.0.0.1:{port}", "timeout_s": 2,
                                                          "first_audio_s": 0.5, "tts": {"voice": "Voice-A", "sentence": mode}})
        a, b = node("gpu-a"), node("gpu-b")
        a.tunnel.generate = lambda c: FakeStream(200, [f32(0.5, -0.5), ("error",)])
        state.NODES = {"gpu-a": a, "gpu-b": b}
        ev = await tts_round(port, "Eins.")
        check(f"TTS {mode}: node fails during a sentence -> the next node repeats it"
              + (" (the beginning is heard twice)" if mode == "stream" else " (nothing repeated)"),
              audio_of(ev) == want, f"{len(audio_of(ev))} vs {len(want)}")

    speech.VOICES.by_node.clear()
    state.CFG.services["tts"] = parse_service("tts", {**TTS, "listen": f"127.0.0.1:{port}", "timeout_s": 2, "first_audio_s": 1.5,
                                                      "tts": {"voice": "Voice-A", "hedge_after_ms": 100}})
    a, b = node("gpu-a"), node("gpu-b")
    a.tunnel.generate = lambda c: FakeStream(200, [("sleep", 1.0), f32(0.25)])
    state.NODES = {"gpu-a": a, "gpu-b": b}
    t0 = time.monotonic()
    ev = await tts_round(port, "Eins.")
    took = time.monotonic() - t0
    check("TTS hedging: a late node -> the next is asked too, the first answer wins, the other is cancelled",
          audio_of(ev) == ONE and took < 0.9 and a.tunnel.paths("/v2/generate")[0].closed, f"{took:.2f} s")

    speech.VOICES.by_node.clear()
    state.CFG.services["tts"] = parse_service("tts", {**TTS, "listen": f"127.0.0.1:{port}", "timeout_s": 2, "first_audio_s": 0.3})
    a, b = node("gpu-a"), node("gpu-b")
    a.tunnel.generate = lambda c: FakeStream(200, [("sleep", 1.0), f32(0.25)])
    state.NODES = {"gpu-a": a, "gpu-b": b}
    ev = await tts_round(port, "Eins.")
    check("TTS: no first audio within first_audio_s counts as a failed node", audio_of(ev) == ONE and b.tunnel.paths("/v2/generate"))

    speech.VOICES.by_node.clear()
    a, b = node("gpu-a"), node("gpu-b", compat="c2")
    calls = []

    def fail_second(call):
        calls.append(call)
        return FakeStream(200, [f32(0.5, -0.5), f32(1.0)]) if len(calls) == 1 else "error"
    a.tunnel.generate = fail_second
    state.NODES = {"gpu-a": a, "gpu-b": b}
    ev = await tts_round(port, "Eins. Zwei. Drei.")
    check("TTS: no node with the same compat left -> audio-stop after the last complete sentence, then closed",
          types_of(ev)[-1] == "audio-stop" and audio_of(ev) == ONE and not b.tunnel.paths("/v2/generate"), str(types_of(ev)))

    speech.VOICES.by_node.clear()
    state.CFG.services["tts"] = parse_service("tts", {**TTS, "listen": f"127.0.0.1:{port}", "timeout_s": 2, "first_audio_s": 0.5,
                                                      "tts": {"voice": "Voice-A", "sentence": "hold"}})
    bound, engines.MAX_SENTENCE_BYTES = engines.MAX_SENTENCE_BYTES, 64
    a, b = node("gpu-a"), node("gpu-b")
    a.tunnel.generate = lambda c: FakeStream(200, [f32(*[0.1] * 12)] * 3)    # 144 bytes > 64
    state.NODES = {"gpu-a": a, "gpu-b": b}
    ev = await tts_round(port, "Eins.")
    engines.MAX_SENTENCE_BYTES = bound
    check("TTS: a node streaming more audio than a sentence may bring is a failed node (hold buffers no more)",
          audio_of(ev) == ONE and b.tunnel.paths("/v2/generate"), f"{len(audio_of(ev))}")
    state.CFG.services["tts"] = parse_service("tts", {**TTS, "listen": f"127.0.0.1:{port}", "timeout_s": 2, "first_audio_s": 0.5})

    speech.VOICES.by_node.clear()
    a, b = node("gpu-a"), node("gpu-b")
    a.tunnel.speakers = lambda c: FakeStream(200, [b'{"speakers": [{"id": "x", "name": "Other"}]}'])
    state.NODES = {"gpu-a": a, "gpu-b": b}
    ev = await tts_round(port, "Eins.")
    check("TTS: the voice is missing on a node -> the next node", audio_of(ev) == ONE and b.tunnel.paths("/v2/generate"))

    speech.VOICES.by_node.clear()
    a = node("gpu-a")
    state.NODES = {"gpu-a": a}
    c = await Client.connect(port)
    await c.send("synthesize-start", {"voice": {"name": "Voice-A"}})
    for part in ("Erster Sa", "tz. Zwei", "ter Satz! Re", "st"):
        await c.send("synthesize-chunk", {"text": part})
    await c.send("synthesize-stop", {})
    ev = await c.events(until="synthesize-stopped")
    await c.send("synthesize", {"text": "Erster Satz. Zweiter Satz! Rest"})   # the client's compat copy
    await c.send("describe")
    tail = await c.events(until="info")
    await c.close()
    check("TTS streaming: sentences as they complete, then audio-stop and synthesize-stopped",
          [x.kw["json"]["text"] for x in a.tunnel.paths("/v2/generate")] == ["Erster Satz.", "Zweiter Satz!", "Rest"]
          and types_of(ev)[-2:] == ["audio-stop", "synthesize-stopped"], str(types_of(ev)))
    check("TTS streaming: the late synthesize is not spoken again", types_of(tail) == ["info"] and len(a.tunnel.paths("/v2/generate")) == 3)
    voices = [v["name"] for v in tail[0].data["tts"][0]["voices"]]
    check("describe: voices from the node's cached list", voices == ["Voice", "Voice-A"], str(voices))

    # a text pack (ADR-0220): "Fr." does not end the sentence, the engine gets francs, a decimal comma and units in words
    before = state.CFG.services["tts"]
    state.CFG.services["tts"] = parse_service("tts", {**TTS, "listen": f"127.0.0.1:{port}",
                                                      "tts": {"voice": "Voice-A", "text": "ch-de"}})
    speech.VOICES.by_node.clear()
    a = node("gpu-a")
    state.NODES = {"gpu-a": a}
    c = await Client.connect(port)
    await c.send("synthesize-start", {"voice": {"name": "Voice-A"}})
    for part in ("Strom kostet Fr.", " 0.26 pro kWh. Es ist 24.", "6 Grad. "):
        await c.send("synthesize-chunk", {"text": part})
    await c.send("synthesize-stop", {})
    await c.events(until="synthesize-stopped")
    await c.close()
    got = [x.kw["json"]["text"] for x in a.tunnel.paths("/v2/generate")]
    check("TTS text pack ch-de: sentences cut by the pack, numbers rewritten before the engine",
          got == ["Strom kostet 26 Rappen pro Kilowattstunde.", "Es ist 24,6 Grad."], str(got))
    ev = await tts_round(port, "Es ist 24.6 Grad hier.")
    check("TTS text pack ch-de: a whole synthesize is rewritten too",
          a.tunnel.paths("/v2/generate")[-1].kw["json"]["text"] == "Es ist 24,6 Grad hier.", str(types_of(ev)))
    state.CFG.services["tts"] = before
    speech.VOICES.by_node.clear()

    state.NODES = {"gpu-a": node("gpu-a", hb=False)}
    c = await Client.connect(port)
    await c.send("synthesize", {"text": "Hallo."})
    ev = await c.events()
    check("TTS: no node can serve -> closed at once without audio-start", types_of(ev) == ["eof"], str(ev))
    rows = {k: v for k, v in state.METRICS["counters"].get("skirnir_speech_refused_total", {}).items()}
    check("metrics: refusal counted with its reason", any(dict(k).get("reason") == "refused_node_offline" for k in rows), str(rows))
    check("metrics: first audio histogram filled", "skirnir_speech_first_audio_seconds" in state.METRICS["hist"])


async def limit_cases(tts_port, stt_port):
    state.NODES = {"gpu-a": node("gpu-a")}
    c = await Client.connect(tts_port)
    await c.send("synthesize", {"text": "x" * 2001})
    check("TTS: text over max_chars closes the connection", types_of(await c.events()) == ["eof"])
    c = await Client.connect(tts_port)
    c.w.write(b'{"type":"' + b"x" * 9000 + b'"}\n')
    await c.w.drain()
    check("an overlong line closes the connection", types_of(await c.events()) == ["eof"])
    c = await Client.connect(tts_port)
    c.w.write(b'{"type":"audio-chunk","payload_length":300000}\n')
    await c.w.drain()
    check("a payload over the bound closes the connection", types_of(await c.events()) == ["eof"])
    state.CFG.services["tts"] = parse_service("tts", {**TTS, "listen": f"127.0.0.1:{tts_port}", "allow": ["192.0.2.0/24"]})
    c = await Client.connect(tts_port)
    await c.send("describe")
    check("a client outside allow is refused before any event", types_of(await c.events()) == ["eof"])
    state.CFG.services["tts"] = parse_service("tts", {**TTS, "listen": f"127.0.0.1:{tts_port}", "max_sessions": 1, "idle_s": 1})
    first = await Client.connect(tts_port)
    await first.send("describe")
    await first.events(until="info")
    second = await Client.connect(tts_port)
    await second.send("describe")
    check("too many sessions: the next connection is refused", types_of(await second.events()) == ["eof"])
    ev = await first.events(timeout=3)
    check("idle: a silent connection is closed after idle_s", types_of(ev) == ["eof"], str(ev))
    rows = state.METRICS["counters"].get("skirnir_speech_refused_total", {})
    reasons = {dict(k).get("reason") for k in rows}
    check("metrics: limits counted", {"text_too_long", "line_too_long", "too_large", "not_allowed", "too_many_sessions", "idle"} <= reasons,
          str(reasons))


async def tunnel_bytes():
    """The real tunnel carries a raw body with the caller's headers (the STT request), JSON as before otherwise."""
    seen = []

    class FakeWS:
        async def send_bytes(self, frame):
            if frame[0] != tunnel.TUN_REQ:
                return
            sid = int.from_bytes(frame[1:5], "big")
            head, _, body = frame[5:].partition(b"\n")
            seen.append((json.loads(head), body))
            loop = asyncio.get_running_loop()
            loop.call_soon(real.dispatch, tunnel.tun_frame(tunnel.TUN_RESP, sid, b'{"status": 200, "headers": {}}'))
            loop.call_soon(real.dispatch, tunnel.tun_frame(tunnel.TUN_DATA, sid, b'{"text": "ok"}'))
            loop.call_soon(real.dispatch, tunnel.tun_frame(tunnel.TUN_END, sid))

    n = node("gpu-a", "stt")
    real = tunnel.Tunnel(n, FakeWS(), "127.0.0.1")
    n.tunnel = real
    text = await engines.transcribe(n, b"\x00\x01\x02\x03", 16000, 2, 1, "de", 1.0)
    check("real tunnel: STT body is the raw PCM with its content type", text == "ok" and seen[0][1] == b"\x00\x01\x02\x03"
          and seen[0][0]["headers"] == {"Content-Type": "application/octet-stream"} and seen[0][0]["path"].startswith("/stt?"),
          str(seen))
    async with real.request("POST", "/rerank", json={"a": 1}) as resp:
        await resp.read()
    check("real tunnel: a JSON body keeps its JSON content type", seen[1][0]["headers"] == {"Content-Type": "application/json"}
          and json.loads(seen[1][1]) == {"a": 1})


asyncio.run(sessions())
asyncio.run(tunnel_bytes())
print(f"\n{len(FAILS)} failures: {FAILS}")
sys.exit(1 if FAILS else 0)
