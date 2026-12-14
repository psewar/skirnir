#!/usr/bin/env python3
"""Self-test of the speech services' hardening (TM-17): what a client or a node sends that the first version did not bound.

- Deeply nested JSON from a Wyoming client or from a node's engine is a refusal or a failed node, not an exception
  (json.loads raises RecursionError, not ValueError, for it).
- A write to a client that stopped reading ends within the idle bound, and so does the close.
- A node whose tunnel dropped between the choice and the request is a failed node (failover runs), not an exception.
- Refusals of the unauthenticated listener are logged throttled per service, source and reason and globally.

Runs without network, agent or engine."""
import asyncio
import json
import os
import sys
import time
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "router"))
from skirnir_router import speech, wyoming   # noqa: E402
from skirnir_router import speech_engines as engines   # noqa: E402
from skirnir_router.outcome import failed   # noqa: E402

FAILS = []
DEEP = 60000      # far deeper than the json module follows on any supported Python


def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{info}]" if info else ""))
    if not cond:
        FAILS.append(name)


def deep_json():
    return ("[" * DEEP).encode()


class Answer:
    def __init__(self, status, body):
        self.status, self.body = status, body

    async def read(self):
        return self.body


class Call:
    def __init__(self, answer):
        self.answer = answer

    async def __aenter__(self):
        return self.answer

    async def __aexit__(self, *exc):
        return False


class Tunnel:
    def __init__(self, body):
        self.body = body

    def request(self, method, path, **kw):
        return Call(Answer(200, self.body))


def node_with(body=None, tunnel=True):
    return SimpleNamespace(name="gpu-a", tunnel=Tunnel(body) if tunnel else None, url="", tls=False, ssl=None)


async def framing():
    lim = wyoming.Limits(line=1 << 17, data=1 << 17, payload=1024)
    reader = asyncio.StreamReader(limit=1 << 17)
    reader.feed_data(deep_json() + b"\n")
    reader.feed_eof()
    ev = await wyoming.read_event(reader, lim, 1.0)
    check("a deeply nested header line is refused as invalid", failed(ev) and ev.kind == "invalid", getattr(ev, "kind", ev))

    body = deep_json()
    reader = asyncio.StreamReader(limit=1 << 17)
    reader.feed_data(json.dumps({"type": "transcribe", "data_length": len(body)}).encode() + b"\n" + body)
    reader.feed_eof()
    ev = await wyoming.read_event(reader, lim, 1.0)
    check("deeply nested event data is refused as invalid", failed(ev) and ev.kind == "invalid", getattr(ev, "kind", ev))


async def engine_answers():
    got = await engines.transcribe(node_with(deep_json()), b"\x00\x00", 16000, 2, 1, "de", 1.0)
    check("STT: a node answering deeply nested JSON is a failed node", failed(got) and got.kind == "upstream_invalid",
          getattr(got, "kind", got))
    got = await engines.Voices().get(node_with(deep_json()))
    check("TTS voices: a node answering deeply nested JSON is a failed node", failed(got) and got.kind == "upstream_invalid",
          getattr(got, "kind", got))
    stream = engines.ZonosSentence(node_with(tunnel=False), "Eins.", "sid-a", "de", 1.0)
    got = await stream.open()    # before the fix NodeNotReady escaped here, which ends this test with a traceback
    check("TTS: a node whose tunnel dropped before the request is a failed node, not an exception",
          failed(got) and got.kind == "upstream_error", repr(got))


class StalledWriter:
    """A client that stopped reading: drain() never finishes, nor does the close."""

    def __init__(self, drain_error=None):
        self.written, self.drain_error, self.aborted, self.closed = [], drain_error, False, False
        self.transport = SimpleNamespace(abort=self.abort)

    def abort(self):
        self.aborted = True

    def is_closing(self):
        return self.closed

    def write(self, data):
        self.written.append(data)

    async def drain(self):
        if self.drain_error is not None:
            raise self.drain_error
        await asyncio.Event().wait()

    def close(self):
        self.closed = True

    async def wait_closed(self):
        await asyncio.Event().wait()


class ReadingWriter(StalledWriter):
    async def drain(self):
        return None

    async def wait_closed(self):
        return None


async def writes():
    w = StalledWriter()
    t0 = time.monotonic()
    ok = await wyoming.write_event(w, 0.2, "audio-chunk", {"rate": 16000}, b"\x00" * 64)
    took = time.monotonic() - t0
    check("a write to a client that stopped reading gives up within the bound", ok is False and took < 1.0, f"{took:.2f} s")
    w = StalledWriter(drain_error=TimeoutError(110, "Connection timed out"))
    check("a connection that timed out while writing ends the session", await wyoming.write_event(w, 1.0, "pong") is False)
    w = StalledWriter(drain_error=ConnectionResetError())
    check("a reset while writing ends the session", await wyoming.write_event(w, 1.0, "pong") is False)
    w = ReadingWriter()
    check("a reading client gets the event", await wyoming.write_event(w, 1.0, "pong") is True and len(w.written) == 1)

    w = StalledWriter()
    t0 = time.monotonic()
    await speech._close(w, 0.2)
    took = time.monotonic() - t0
    check("the close of a client that takes nothing drops the rest within the bound", w.closed and w.aborted and took < 1.0,
          f"{took:.2f} s")
    w = ReadingWriter()
    await speech._close(w, 0.2)
    check("the close of a reading client flushes instead of dropping", w.closed and not w.aborted)


def throttle():
    lines = []

    def emit(fmt, *args):
        lines.append(fmt % args)

    speech._LOG_LAST.clear()
    speech._LOG_TIMES.clear()
    speech._LOG_WITHHELD[0] = 0
    t = 1000.0
    first = speech.log_throttled(emit, "tts", "192.0.2.66", "not_allowed", "refused", now=t)
    again = [speech.log_throttled(emit, "tts", "192.0.2.66", "not_allowed", "refused", now=t + i) for i in range(1, 50)]
    check("one line per service, source and reason, the repeats withheld", first and not any(again) and len(lines) == 1,
          str(lines))
    other = speech.log_throttled(emit, "tts", "192.0.2.66", "too_many_sessions", "refused", now=t + 51)
    check("another reason of the same source gets its own line", other and len(lines) == 2)
    later = speech.log_throttled(emit, "tts", "192.0.2.66", "not_allowed", "refused", now=t + speech.LOG_EVERY_S + 1)
    check("after the interval the next line says how many were withheld", later and "49 more from this source" in lines[-1],
          lines[-1])

    speech._LOG_LAST.clear()
    speech._LOG_TIMES.clear()
    lines.clear()
    t = 5000.0
    written = [speech.log_throttled(emit, "tts", f"198.51.100.{i % 250}:{i}", "not_allowed", "refused", now=t)
               for i in range(speech.LOG_PER_MIN + 30)]
    check("at most LOG_PER_MIN lines a minute over all sources", sum(written) == speech.LOG_PER_MIN
          and speech._LOG_WITHHELD[0] == 30, f"{sum(written)} written, {speech._LOG_WITHHELD[0]} withheld")
    speech.log_throttled(emit, "tts", "203.0.113.9", "not_allowed", "refused", now=t + 61)
    check("the next line names the lines the global budget withheld", "30 withheld overall" in lines[-1], lines[-1])

    speech._LOG_LAST.clear()
    for i in range(speech.MAX_LOG_SOURCES + 200):
        speech.log_throttled(emit, "tts", f"src-{i}", "not_allowed", "refused", now=9000.0 + i)
    check("an address spray cannot grow the throttle's memory", len(speech._LOG_LAST) == speech.MAX_LOG_SOURCES,
          str(len(speech._LOG_LAST)))


asyncio.run(framing())
asyncio.run(engine_answers())
asyncio.run(writes())
throttle()
print(f"\n{len(FAILS)} failures: {FAILS}")
sys.exit(1 if FAILS else 0)
