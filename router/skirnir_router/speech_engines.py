"""How the router speaks to a node's speech engine through its tunnel route (ADR-0185). One adapter per engine.

Every call returns a value or a Problem whose kind says why (timeout, upstream_error, upstream_invalid, voice_missing);
the speech session decides from the kind whether another node may try. Network faults become a Problem here, at the
boundary, and nowhere else.

skirnir-stt  The Skirnir STT contract, for a node's STT service to implement next to its Wyoming port:
             POST /stt?rate=<hz>&width=<bytes>&channels=<n>&language=<code>, body the raw little-endian PCM of one
             utterance (Content-Type application/octet-stream) -> 200 {"text": "..."}. Health: the route's own path.
zonos3       The engine's own HTTP API: POST /v2/generate {"text", "language", "stream": true, "speaker_embedding_id"}
             streams float32 little-endian PCM at 44.1 kHz mono; GET /v2/speakers lists the voices. A node offers both
             paths as tunnel routes (the service route on /v2/generate, a plain route on /v2/speakers)."""
import asyncio
import json
import sys
import time
from array import array
from urllib.parse import urlencode

from aiohttp import ClientError, ClientTimeout

from . import nodes
from .outcome import Problem

STT_PATH = "/stt"
STT_MAX_TEXT = 20000
ZONOS_GENERATE = "/v2/generate"
ZONOS_SPEAKERS = "/v2/speakers"
ZONOS_FORMAT = (44100, 2, 1)          # what the router sends the client after conversion: rate, width, channels
VOICES_TTL_S = 60.0
VOICES_MAX = 512
# The most float32 audio one sentence may bring (120 s): beyond it the node's answer is invalid. Bounds what the router
# holds for a sentence (tts.sentence: hold) and sends on, whatever a faulty or compromised node streams.
MAX_SENTENCE_BYTES = 120 * ZONOS_FORMAT[0] * 4
BIG_ENDIAN = sys.byteorder != "little"


def failure(kind):
    return Problem(502, kind, kind)


def f32le_to_i16le(raw):
    """float32-LE PCM -> int16-LE PCM, clamped to [-1, 1]; NaN becomes +1 (min() keeps the bound) instead of undefined."""
    f = array("f", raw)
    if BIG_ENDIAN:
        f.byteswap()
    out = array("h", [int(max(-1.0, min(1.0, x)) * 32767) for x in f])
    if BIG_ENDIAN:
        out.byteswap()
    return out.tobytes()


def voice_key(name):
    """A voice's short name, as clients see it: "Voice_xx_F_1" and "Voice xx F 1" -> "Voice"."""
    return str(name).replace("_", " ").split()[0] if str(name).strip() else ""


async def transcribe(node, pcm, rate, width, channels, language, timeout_s):
    """skirnir-stt: the text of one utterance, or a Problem."""
    path = STT_PATH + "?" + urlencode({"rate": rate, "width": width, "channels": channels, "language": language})
    try:
        async with asyncio.timeout(timeout_s + 0.25):
            async with nodes.nreq(node, "POST", path, data=pcm, headers={"Content-Type": "application/octet-stream"},
                                  timeout=ClientTimeout(total=timeout_s)) as resp:
                status, raw = resp.status, await resp.read()
    except TimeoutError:  # exception-ok: network boundary, the tunnel deadline or the overall bound expired
        return failure("timeout")
    except (ClientError, ConnectionError):  # exception-ok: network boundary, tunnel broke or the agent sent an error frame
        return failure("upstream_error")
    if status != 200:
        return failure("upstream_error")
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):  # exception-ok: parsing the node's answer; validity (and a nesting deeper than the parser follows) shows only the parse
        return failure("upstream_invalid")
    text = body.get("text") if isinstance(body, dict) else None
    if not isinstance(text, str) or len(text) > STT_MAX_TEXT:
        return failure("upstream_invalid")
    return text


class Voices:
    """Per node: the engine's voices {short name: speaker id}, fetched through the tunnel and kept VOICES_TTL_S. The cache
    also answers `describe` while every node sleeps (ADR-0185)."""

    def __init__(self):
        self.by_node = {}             # node name -> (fetched at, {name: id})

    def cached(self, node_name):
        entry = self.by_node.get(node_name)
        return entry[1] if entry else {}

    async def get(self, node, timeout_s=2.0):
        entry = self.by_node.get(node.name)
        if entry and time.time() - entry[0] < VOICES_TTL_S:
            return entry[1]
        found = await self._fetch(node, timeout_s)
        if isinstance(found, Problem):
            return found
        self.by_node[node.name] = (time.time(), found)
        return found

    @staticmethod
    async def _fetch(node, timeout_s):
        try:
            async with asyncio.timeout(timeout_s + 0.25):
                async with nodes.nreq(node, "GET", ZONOS_SPEAKERS, timeout=ClientTimeout(total=timeout_s)) as resp:
                    status, raw = resp.status, await resp.read()
        except TimeoutError:  # exception-ok: network boundary
            return failure("timeout")
        except (ClientError, ConnectionError):  # exception-ok: network boundary
            return failure("upstream_error")
        if status != 200:
            return failure("upstream_error")    # also a node without the /v2/speakers route (the agent answers 403)
        try:
            body = json.loads(raw)
        except (ValueError, RecursionError):  # exception-ok: parsing the node's answer; validity (and a nesting deeper than the parser follows) shows only the parse
            return failure("upstream_invalid")
        speakers = body.get("speakers") if isinstance(body, dict) else None
        if not isinstance(speakers, list):
            return failure("upstream_invalid")
        out = {}
        for s in speakers[:VOICES_MAX]:
            if not isinstance(s, dict) or not isinstance(s.get("id"), str):
                continue
            key = voice_key(s.get("name") or s.get("label") or s["id"])
            if key and len(key) <= 64:
                out.setdefault(key, s["id"])
        return out


class ZonosSentence:
    """One sentence on one node: open(), then chunk() until None (end) or a Problem; close() cancels if unfinished.
    Converts float32 to int16 and keeps a remainder that is not a whole sample across reads."""

    def __init__(self, node, text, speaker_id, language, timeout_s):
        self.node, self.text, self.speaker_id, self.language = node, text, speaker_id, language
        self.deadline = time.monotonic() + timeout_s
        self.timeout_s = timeout_s
        self.req = self.resp = self.it = None
        self.rest = b""
        self.received = 0
        self.done = False

    def _left(self):
        return max(0.001, self.deadline - time.monotonic())

    async def open(self):
        body = {"text": self.text, "language": self.language, "stream": True, "speaker_embedding_id": self.speaker_id}
        try:
            # inside the boundary: nreq itself raises NodeNotReady (a ClientError) when the tunnel dropped meanwhile
            self.req = nodes.nreq(self.node, "POST", ZONOS_GENERATE, json=body, timeout=ClientTimeout(total=self.timeout_s))
            async with asyncio.timeout(self._left()):
                self.resp = await self.req.__aenter__()
        except TimeoutError:  # exception-ok: network boundary
            return failure("timeout")
        except (ClientError, ConnectionError):  # exception-ok: network boundary
            return failure("upstream_error")
        if self.resp.status != 200:
            await self.close()
            return failure("upstream_error")
        self.it = self.resp.content.iter_any().__aiter__()
        return None

    async def chunk(self):
        """The next int16 audio (nonempty bytes), None at the end, or a Problem. A caller that waits less long (first
        audio, hedging) waits on a task running this, so the stream itself is not cut by the shorter wait."""
        if self.done:
            return None
        while True:
            try:
                async with asyncio.timeout(self._left()):
                    data = await anext(self.it, None)
            except TimeoutError:  # exception-ok: network boundary, no audio within the bound
                return failure("timeout")
            except (ClientError, ConnectionError):  # exception-ok: network boundary, the stream broke
                self.done = True
                return failure("upstream_error")
            if data is None:
                self.done = True
                return None
            self.received += len(data)
            if self.received > MAX_SENTENCE_BYTES:
                self.done = True
                return failure("upstream_invalid")
            data, self.rest = self.rest + data, b""
            whole = len(data) // 4 * 4
            data, self.rest = data[:whole], data[whole:]
            if data:
                return f32le_to_i16le(data)

    async def close(self):
        """Ends the request; an unfinished stream is cancelled through the tunnel (CANCEL)."""
        if self.req is not None and self.resp is not None:
            await self.req.__aexit__(None, None, None)
        self.req = None
