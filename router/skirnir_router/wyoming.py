"""Wyoming event framing (ADR-0185), bounded in every size because the router reads it from the LAN.

An event is a JSON header line (`type`, optional inline `data`, optional `data_length` and `payload_length`), then
`data_length` bytes of JSON merged into `data`, then `payload_length` bytes of binary payload (audio). The router writes
the form current Wyoming peers write (data after the header, `version`), and reads both forms.

Written here instead of using the `wyoming` package: the format is small, and the package's reader bounds neither the
data nor the payload length, which a listener open to the LAN must (ADR-0185, "every size is bounded")."""
import asyncio
import json
from dataclasses import dataclass, field

from .outcome import Problem

PROTOCOL_VERSION = "1.5.4"   # the Wyoming version whose events the router speaks; peers ignore it
MAX_TYPE_CHARS = 64


@dataclass(frozen=True)
class Limits:
    line: int = 8192
    data: int = 65536
    payload: int = 262144


@dataclass
class Event:
    type: str
    data: dict = field(default_factory=dict)
    payload: bytes = b""


def closed(kind):
    """Why the connection ends: eof (the client closed), idle, line_too_long, too_large, invalid. Status 0: not HTTP."""
    return Problem(0, kind, kind)


def _length(header, key, bound):
    """The header's length field: 0 when absent, the int when within bound, None otherwise."""
    value = header.get(key)
    if value is None:
        return 0
    if type(value) is not int or not 0 <= value <= bound:
        return None
    return value


async def read_event(reader, limits, idle_s):
    """The next event, or a Problem saying why the connection ends. The reader must be created with limit=limits.line
    (asyncio.start_server(limit=...)), so an overlong line is refused before it is buffered whole."""
    try:
        line = await asyncio.wait_for(reader.readuntil(b"\n"), idle_s)
    except asyncio.IncompleteReadError as e:  # exception-ok: network boundary, the peer closed mid-line or between events
        return closed("eof" if not e.partial else "invalid")
    except asyncio.LimitOverrunError:  # exception-ok: the stream reader's own bound on a line; only it knows the length
        return closed("line_too_long")
    except TimeoutError:  # exception-ok: network boundary, no event within the idle time
        return closed("idle")
    except ConnectionError:  # exception-ok: network boundary, the peer reset the connection
        return closed("eof")
    try:
        header = json.loads(line)
    except (ValueError, RecursionError):  # exception-ok: parsing untrusted JSON; validity (and a nesting deeper than the parser follows) shows only the parse
        return closed("invalid")
    if not isinstance(header, dict) or not isinstance(header.get("type"), str) \
            or not 0 < len(header["type"]) <= MAX_TYPE_CHARS:
        return closed("invalid")
    data = header.get("data")
    if data is None:
        data = {}
    if not isinstance(data, dict):
        return closed("invalid")
    data_length, payload_length = _length(header, "data_length", limits.data), _length(header, "payload_length", limits.payload)
    if data_length is None or payload_length is None:
        return closed("too_large")
    extra, payload = b"", b""
    try:
        if data_length:
            extra = await asyncio.wait_for(reader.readexactly(data_length), idle_s)
        if payload_length:
            payload = await asyncio.wait_for(reader.readexactly(payload_length), idle_s)
    except asyncio.IncompleteReadError:  # exception-ok: network boundary, the peer closed inside an event
        return closed("invalid")
    except TimeoutError:  # exception-ok: network boundary, the announced bytes did not come within the idle time
        return closed("idle")
    except ConnectionError:  # exception-ok: network boundary, the peer reset the connection
        return closed("eof")
    if extra:
        try:
            more = json.loads(extra)
        except (ValueError, RecursionError):  # exception-ok: parsing untrusted JSON; validity (and a nesting deeper than the parser follows) shows only the parse
            return closed("invalid")
        if not isinstance(more, dict):
            return closed("invalid")
        data = {**data, **more}
    return Event(header["type"], data, payload)


def encode(event_type, data=None, payload=b""):
    """The bytes of one event in the current form: header line, data, payload."""
    header = {"type": event_type, "version": PROTOCOL_VERSION}
    body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode() if data else b""
    if body:
        header["data_length"] = len(body)
    if payload:
        header["payload_length"] = len(payload)
    return json.dumps(header, separators=(",", ":")).encode() + b"\n" + body + payload


async def write_event(writer, timeout_s, event_type, data=None, payload=b""):
    """Send one event; False when the peer is gone or has not taken it within timeout_s (the caller ends the session).
    The bound matters for a client that stops reading: once the socket buffer is full, drain() would wait forever and
    hold the session slot and the node's stream (the idle bound covers reads only)."""
    if writer.is_closing():
        return False
    try:
        writer.write(encode(event_type, data, payload))
        await asyncio.wait_for(writer.drain(), timeout_s)
    except TimeoutError:  # exception-ok: network boundary, the peer did not take the bytes within the bound
        return False
    except OSError:  # exception-ok: network boundary, the peer reset or the connection timed out while writing
        return False
    return True
