"""Hindsight adapter for the memory backend interface (memory_backend.py, ADR-0115).

HindsightClient is the bounded official Hindsight REST transport (no redirects or ambient credentials) and speaks
Hindsight's wire format. HindsightBackend maps that format onto the router's typed values (Fact, FactList, MemoryPage,
OpState): all knowledge of Hindsight's answer shapes (`results`, `scores.reranker`, `source_fact_ids`, `fact_type`, ...)
lives in this file. Every call returns its result or a Problem (outcome.py) whose `kind` is one of KINDS. Network
faults are caught at the HTTP boundary in `_exchange` and nowhere else.
"""
import asyncio
import os
import re
import time
from datetime import datetime, timezone
from urllib.parse import urlencode
from uuid import UUID

from aiohttp import ClientError, ClientSession, ClientTimeout, DummyCookieJar, TCPConnector

from . import metrics
from .memory_backend import NOT_FOUND, POLICY_CHANGED, UNKNOWN, Fact, FactList, MemoryPage, OpState, unavailable_as
from .outcome import Problem, failed, invalid
from .session_api import parse_json_value

RETRY_STATUSES = (429, 500, 502, 503, 504)
RECALL_RESULTS = 100   # recall results read per answer, in Hindsight's ranking
LIST_SOURCES = 32      # source ids read per listed unit
# Set by this client (never by Hindsight) on the empty result for a bank that does not exist (HTTP 404), so the adapter
# can report it as a state instead of reading it as "nothing matched".
BANK_MISSING = "skirnir_bank_missing"
BANK_TEXT = re.compile(r"skirnir-[0-9a-f]{64}")
# Host names, IPv4 or the IPv6 loopback literal; an optional path prefix of plain URL characters.
URL_TEXT = re.compile(r"(?P<scheme>https?)://(?P<host>[A-Za-z0-9.-]+|\[::1\])(?::(?P<port>[0-9]{1,5}))?(?:/[A-Za-z0-9._~!$&'()*+,;=:@%/-]*)?")
LOOPBACK_V4 = re.compile(r"127(?:\.[0-9]{1,3}){3}")


def is_loopback(host):
    return host in ("localhost", "[::1]") or bool(LOOPBACK_V4.fullmatch(host))


def endpoint_from_env(cfg):
    """Validated Hindsight base URL from the environment, or a Problem. The whole URL is matched against
    URL_TEXT (scheme, host, port, path; no credentials, query or fragment by construction)."""
    value = os.environ.get(cfg.endpoint_env, "").rstrip("/")
    match = URL_TEXT.fullmatch(value)
    host = match["host"].lower() if match else ""
    port_ok = match is not None and (match["port"] is None or 1 <= int(match["port"]) <= 65535)
    valid_scheme = match is not None and (match["scheme"] == "https" or (cfg.allow_http_loopback and is_loopback(host)))
    if not port_ok or not valid_scheme:
        return invalid("Hindsight endpoint must be HTTPS without credentials/query/fragment; HTTP is opt-in for loopback only")
    return value


class HindsightClient:
    def __init__(self, endpoint, token, cfg):
        self.endpoint, self.cfg = endpoint, cfg
        headers = {"Authorization": "Bearer " + token} if token else {}
        self.http = ClientSession(timeout=ClientTimeout(total=cfg.timeout_s), headers=headers, trust_env=False,
                                  cookie_jar=DummyCookieJar(), connector=TCPConnector(limit=cfg.max_inflight))
        self.slots = asyncio.Semaphore(cfg.max_inflight)
        self.healthy = None

    async def close(self):
        await self.http.close()

    async def _exchange(self, method, url, payload, authorize, read_statuses):
        """One bounded HTTP exchange: (status, parsed JSON object or None), or a Problem. `authorize` is checked
        inside the concurrency slot, right before sending; False means the policy changed while waiting."""
        try:
            async with asyncio.timeout(self.cfg.timeout_s), self.slots:
                if authorize is not None and not authorize():
                    return POLICY_CHANGED
                async with self.http.request(method, url, json=payload, allow_redirects=False) as response:
                    if response.status not in read_statuses:
                        return response.status, None
                    data = bytearray()
                    async for chunk in response.content.iter_chunked(8192):
                        data.extend(chunk)
                        if len(data) > self.cfg.response_limit:
                            return unavailable_as("protocol")
                    status = response.status
        except TimeoutError:   # exception-ok: network faults cannot be checked beforehand; this is their only catch
            return unavailable_as("timeout")
        except (ClientError, OSError):   # exception-ok: same network boundary (connection, TLS, reset)
            return unavailable_as("transport")
        value = parse_json_value(bytes(data))
        if failed(value) or not isinstance(value, dict):
            return unavailable_as("protocol")
        return status, value

    async def health(self):
        """Ask Hindsight's own /health (no bank, no content) and record the answer in `healthy`. Without this probe
        the status stayed "unknown" after a router start until a client happened to use the memory (2026-10-23:
        five hours). Returns the recorded value."""
        reply = await self._exchange("GET", self.endpoint + "/health", None, None, (200,))
        self.healthy = not isinstance(reply, Problem) and reply[0] == 200 and reply[1].get("status") == "healthy"
        return self.healthy

    async def post(self, bank, suffix, payload, *, missing_empty=False, authorize=None):
        started, outcome = time.monotonic(), "error"
        result = unavailable_as("unavailable")
        if BANK_TEXT.fullmatch(bank):
            for attempt in range(self.cfg.retries + 1):
                reply = await self._exchange("POST", self.endpoint + "/v1/default/banks/" + bank + "/memories" + suffix,
                                             payload, authorize, (200, 201, 202))
                if isinstance(reply, Problem):
                    result = reply
                    # Only connection faults and timeouts are retried; never a policy change or a protocol violation.
                    if reply.kind not in ("timeout", "transport") or attempt == self.cfg.retries:
                        break
                    await asyncio.sleep(0.05)
                    continue
                status, value = reply
                if status == 404 and missing_empty:
                    outcome, result = "empty", {"results": [], BANK_MISSING: True}
                    break
                if status in RETRY_STATUSES:
                    result = unavailable_as("unavailable")
                    if attempt == self.cfg.retries:
                        break
                    await asyncio.sleep(0.05)
                    continue
                if value is None:
                    result = unavailable_as("upstream_auth" if status in (401, 403) else "upstream_rejected")
                    break
                outcome, result = "success", value
                break
        self.healthy = outcome in ("success", "empty")
        operation = "recall" if suffix else "retain"
        metrics._counter("skirnir_memory_http_total", {"operation": operation, "outcome": outcome})
        metrics._hist("skirnir_memory_http_seconds", {"operation": operation}, metrics.DURATION_BUCKETS, time.monotonic() - started)
        return result

    async def recall(self, bank, query, *, types=None, authorize=None):
        # Entities are on by default upstream but never passed on by Skirnir (measured: ~14 % of a 85 KB answer).
        # Hindsight documents null as "skip the entity JOIN". The fact count, set by the token budget, drives the size.
        # Source facts with a zero budget: each observation lists the ids of the facts it was derived from, without their
        # text (+2.6 % measured), so an observation repeating a single fact is recognised as its duplicate (memory.py).
        payload = {"query": query, "budget": "low", "max_tokens": self.cfg.recall_tokens,
                   "include": {"entities": None, "source_facts": {"max_tokens": 0}}}
        if types is not None:
            payload["types"] = types
        return await self.post(bank, "/recall", payload, missing_empty=True, authorize=authorize)

    async def retain(self, bank, content, operation_id, *, document_id=None, confirmed, provenance=None, shared_observations=False,
                     context=None, timestamp=None, authorize=None):
        """None once Hindsight acknowledged the operation, or a Problem. The document id defaults to the operation id;
        a resubmission sends a new operation id for the same document. A client `context` is appended to the fixed
        notice, never in its place; `timestamp` (ISO 8601, checked by the caller) is the event time Hindsight dates
        the facts by, otherwise Hindsight uses the time of extraction."""
        document_id = document_id or operation_id
        origin = {"kind": "confirmed_information" if confirmed else "assistant_derivation",
                  "origin_client": "unspecified", "observed_at": datetime.now(timezone.utc).isoformat(), "version": document_id}
        origin.update(provenance or {})
        notice = "Client-confirmed knowledge" if confirmed else "Unverified assistant response; not confirmed facts"
        result = await self.post(bank, "", {"async": True, "operation_id": operation_id, "items": [{
            "content": content, "document_id": document_id,
            **({"observation_scopes": "shared"} if shared_observations else {}),
            **({"timestamp": timestamp} if timestamp is not None else {}),
            "context": notice + ("; client context: " + context if context else ""),
            "metadata": {**origin, "source": "client" if confirmed else "assistant", "confirmed": str(confirmed).lower()}}]}, authorize=authorize)
        if failed(result):
            return result
        return None if result.get("operation_id") == operation_id else unavailable_as("protocol")

    async def control(self, bank, path, method="GET", authorize=None):
        self.healthy = False
        if not BANK_TEXT.fullmatch(bank):
            return unavailable_as("unavailable")
        reply = await self._exchange(method, self.endpoint + "/v1/default/banks/" + bank + path, None, authorize, (200,))
        if isinstance(reply, Problem):
            return reply
        status, value = reply
        if status == 404:
            self.healthy = True
            return {"status": NOT_FOUND} if method == "GET" else {"deleted": True}
        if value is None:
            return unavailable_as("upstream_auth" if status in (401, 403) else "upstream_rejected")
        self.healthy = True
        return value

    async def operation(self, bank, operation_id, *, authorize=None):
        return await self.control(bank, "/operations/" + str(UUID(operation_id)), authorize=authorize)

    async def delete_document(self, bank, document_id, *, authorize=None):
        return await self.control(bank, "/documents/" + str(UUID(document_id)), "DELETE", authorize=authorize)

    async def list_memories(self, bank, *, kind=None, query=None, limit=20, offset=0, authorize=None):
        """One page of memory units (GET memories/list) for a curator; a bank that does not exist yet is an empty page."""
        params = {"limit": limit, "offset": offset, **({"type": kind} if kind else {}), **({"q": query} if query else {})}
        page = await self.control(bank, "/memories/list?" + urlencode(params), authorize=authorize)
        if failed(page):
            return page
        return {"items": [], "total": 0} if page.get("status") == NOT_FOUND else page


def _text(value):
    return value if isinstance(value, str) else None


def recalled_fact(raw):
    """A Fact from one recall result (Hindsight's RecallResult), or None for a result without a text id and text. The
    score is Hindsight's reranker score where it is a number; source ids count only when every one is text (a malformed
    list names no source). The dates count where they are text and proof_count where it is an integer, not a bool.
    A recall result has no created_at or updated_at in the Hindsight releases checked, 0.4.0 to 1.3.2 (ADR-0202)."""
    if not isinstance(raw, dict) or not isinstance(raw.get("id"), str) or not isinstance(raw.get("text"), str):
        return None
    scores = raw.get("scores")
    score = scores.get("reranker") if isinstance(scores, dict) else None
    sources = raw.get("source_fact_ids")
    proof = raw.get("proof_count")
    return Fact(raw["id"], raw["text"], type=_text(raw.get("type")), score=score if type(score) in (int, float) else None,
                sources=tuple(sources) if isinstance(sources, list) and all(isinstance(s, str) for s in sources) else (),
                metadata=raw["metadata"] if isinstance(raw.get("metadata"), dict) else None,
                mentioned_at=_text(raw.get("mentioned_at")), occurred_start=_text(raw.get("occurred_start")),
                occurred_end=_text(raw.get("occurred_end")), proof_count=proof if type(proof) is int else None)


def listed_fact(raw):
    """A Fact from one memories/list unit, or None for a unit without a text id. The text of a unit without one is empty."""
    if not isinstance(raw, dict) or not isinstance(raw.get("id"), str):
        return None
    sources = raw.get("source_memory_ids") if isinstance(raw.get("source_memory_ids"), list) else []
    return Fact(raw["id"], raw["text"] if isinstance(raw.get("text"), str) else "", type=_text(raw.get("fact_type")),
                sources=tuple(s for s in sources[:LIST_SOURCES] if isinstance(s, str)), document_id=_text(raw.get("document_id")),
                metadata=raw["metadata"] if isinstance(raw.get("metadata"), dict) else None,
                date=_text(raw.get("date")), updated_at=_text(raw.get("updated_at")))


class HindsightBackend:
    """MemoryBackend for Hindsight: HindsightClient's answers normalised to the router's typed values."""

    def __init__(self, client):
        self.client = client

    async def health(self):
        return await self.client.health()

    async def recall(self, bank, query, *, types=None, authorize=None):
        result = await self.client.recall(bank, query, types=types, authorize=authorize)
        if failed(result):
            return result
        if result.get(BANK_MISSING) is True:
            return FactList((), bank_missing=True)
        values = result.get("results")
        if not isinstance(values, list):
            return unavailable_as("protocol")
        return FactList(tuple(fact for fact in map(recalled_fact, values[:RECALL_RESULTS]) if fact is not None))

    async def retain(self, bank, content, operation_id, *, document_id=None, confirmed, provenance=None, shared_observations=False,
                     context=None, timestamp=None, authorize=None):
        return await self.client.retain(bank, content, operation_id, document_id=document_id, confirmed=confirmed, provenance=provenance,
                                        shared_observations=shared_observations, context=context, timestamp=timestamp, authorize=authorize)

    async def operation(self, bank, operation_id, *, authorize=None):
        """Hindsight names its states as OPERATION_STATUSES does; "not_found" is the client's reading of HTTP 404."""
        value = await self.client.operation(bank, operation_id, authorize=authorize)
        if failed(value):
            return value
        status = value.get("status", UNKNOWN)
        return OpState(status if isinstance(status, str) else UNKNOWN)

    async def delete_document(self, bank, document_id, *, authorize=None):
        result = await self.client.delete_document(bank, document_id, authorize=authorize)
        return result if failed(result) else None

    async def list(self, bank, *, kind=None, query=None, limit=20, offset=0, authorize=None):
        page = await self.client.list_memories(bank, kind=kind, query=query, limit=limit, offset=offset, authorize=authorize)
        if failed(page):
            return page
        units = page.get("items")
        facts = tuple(fact for fact in map(listed_fact, units if isinstance(units, list) else []) if fact is not None)
        return MemoryPage(facts, page["total"] if type(page.get("total")) is int else None)

    async def close(self):
        await self.client.close()


def open_backend(cfg, token):
    """HindsightBackend for the endpoint in the environment, or a Problem for an invalid endpoint."""
    endpoint = endpoint_from_env(cfg)
    if failed(endpoint):
        return endpoint
    return HindsightBackend(HindsightClient(endpoint, token, cfg))
