"""How a relayed stream ended (ADR-0201).

A streamed answer is complete only when its upstream's final chunk arrived: Ollama's line with `"done": true`, or for the
translated backends (cloud providers, OpenAI-compatible nodes) the end the provider marks itself (`data: [DONE]` or a
`finish_reason`; Anthropic's `message_stop` or a `stop_reason`). A body that ends earlier, or a connection that fails
while the answer is read, is a cut: a `StreamCut` value. The read boundary (`guarded`) is the only place that turns a
network exception into one; above it nobody sees the exception. The relay (proxy._Relay._stream_cut) makes the cut an
error for the client, the journal, the metrics and the node's breaker.
"""

import asyncio
from dataclasses import dataclass

from aiohttp import ClientError

from .outcome import Problem

NETWORK_ERRORS = (ClientError, asyncio.TimeoutError, OSError)   # what reading from a node, tunnel or provider raises

INCOMPLETE = "incomplete"   # the body ended before the final chunk (a node or provider that stops sending)
DROPPED = "dropped"         # the connection failed while the answer was read
TIMEOUT = "timeout"         # the request's time ran out while the answer was read
KINDS = (INCOMPLETE, DROPPED, TIMEOUT)


@dataclass(frozen=True, slots=True)
class StreamCut(Problem):
    """An upstream stream that ended before its final chunk. `kind` is one of KINDS, `message` a fixed text for the
    client; `fault` the class name of the network error for the log (never its text, which may carry an address)."""
    fault: str = ""


def incomplete():
    """The body ended without the final chunk: the backend's fact, reported where the end of the body is seen."""
    return StreamCut(502, "ended the stream before its final chunk", INCOMPLETE)


def network(exc):
    """The cut for a network fault `exc` caught at the read boundary."""
    if isinstance(exc, asyncio.TimeoutError):
        return StreamCut(502, "timed out before the final chunk", TIMEOUT, type(exc).__name__)
    return StreamCut(502, "connection lost before the final chunk", DROPPED, type(exc).__name__)


async def guarded(source):
    """The items of `source` (an upstream body's lines, or a backend's chunk generator) as they come. A network fault
    while reading ends the iteration with a StreamCut as its last item instead of an exception. Faults of the consumer
    (a write to a client that went away) do not pass through here and stay the caller's."""
    try:
        async for item in source:
            yield item
    except NETWORK_ERRORS as exc:  # exception-ok: network/tunnel fault while the upstream body is read; a value from here on
        yield network(exc)
