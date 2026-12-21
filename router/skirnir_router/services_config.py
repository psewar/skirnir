"""Configuration of the services the router offers on behalf of its nodes (router.services, ADR-0184/0185).

    services:
      tts:                       # the service's name: HA entity "<name> available", metrics label, log prefix
        kind: tts                # what it is; the router speaks Wyoming for stt and tts (ADR-0185)
        engine: zonos3           # how the router speaks to the node's engine (speech_engines.py)
        route: tts               # the tunnel route on the nodes that offers it (agent tunnel.routes[].name)
        nodes: [node-a, node-b]  # in order of preference; the first usable one serves
        busy: keep               # keep: a node with a running game still serves (a free node first); yield: it does not
        listen: 0.0.0.0:10200    # the Wyoming listener for this service
        allow: [192.0.2.10/32]   # client networks; required, an empty list refuses everyone (Wyoming has no authentication)
        tts: {voice: Voice-A, language: de, sentence: stream, hedge_after_ms: 0, max_chars: 2000, text: off}

Returns the value or a Problem (outcome.py). Strict: unknown keys, kinds and engines refuse the whole configuration, so a
typo cannot leave a speech service silently open or silently off."""
import ipaddress
import re
from dataclasses import dataclass, field, fields

from .outcome import failed, invalid
from .speech_text import PACKS as TEXT_PACKS
from .values import finite

KINDS = ("stt", "tts")
ENGINES = {"stt": ("skirnir-stt",), "tts": ("zonos3",)}   # one adapter per engine, added by ADR (ADR-0185)
BUSY = ("keep", "yield")
SENTENCE = ("stream", "hold")
NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
ROUTE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")      # agent tunnel.routes[].name
VOICE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$")
LANG_RE = re.compile(r"^[a-z]{2,3}([-_][A-Za-z0-9]{2,8})?$")


@dataclass(frozen=True)
class SttOptions:
    language: str = "de"          # sent to the engine when the client names none
    max_audio_s: float = 30.0     # an utterance longer than this closes the connection (kept in memory until answered)


@dataclass(frozen=True)
class TtsOptions:
    voice: str = ""               # the voice when the client names none; required (a TTS engine without one may go silent)
    language: str = "de"
    sentence: str = "stream"      # stream: audio as it comes; hold: a sentence's audio only once it is complete (no repeat)
    hedge_after_ms: int = 0       # 0 = off; otherwise also ask the next node when the first audio is this late
    max_chars: int = 2000         # whole text of one synthesis
    text: str = "off"             # text pack for numbers, units and amounts before synthesis (speech_text.py, ADR-0220)


@dataclass(frozen=True)
class ServiceConfig:
    name: str
    kind: str
    engine: str
    route: str
    nodes: tuple
    busy: str
    listen: str
    allow: tuple                  # ipaddress networks
    timeout_s: float = 30.0       # one request to a node: STT the whole answer, TTS one sentence
    first_audio_s: float = 3.0    # TTS: a sentence's first audio later than this counts as a failed node
    max_sessions: int = 4         # concurrent client connections of this service
    idle_s: float = 30.0          # longest pause between two client events
    max_line_bytes: int = 8192    # a Wyoming header line
    max_data_bytes: int = 65536   # a Wyoming event's JSON data
    max_payload_bytes: int = 262144   # a Wyoming event's binary payload (one audio chunk)
    stt: SttOptions = field(default_factory=SttOptions)
    tts: TtsOptions = field(default_factory=TtsOptions)


_BOUNDS = {"timeout_s": (0.5, 300.0), "first_audio_s": (0.1, 60.0), "idle_s": (1.0, 600.0)}
_INT_BOUNDS = {"max_sessions": (1, 64), "max_line_bytes": (256, 65536), "max_data_bytes": (256, 1048576),
               "max_payload_bytes": (1024, 4194304)}
_OPTIONAL = {f.name: f.default for f in fields(ServiceConfig) if f.name in _BOUNDS or f.name in _INT_BOUNDS}
_TOP = ("kind", "engine", "route", "nodes", "busy", "listen", "allow", "stt", "tts", *_OPTIONAL)
SERVICE_SCHEMA = {"*": {**dict.fromkeys(k for k in _TOP if k not in ("stt", "tts")),
                        "stt": dict.fromkeys(f.name for f in fields(SttOptions)),
                        "tts": dict.fromkeys(f.name for f in fields(TtsOptions))}}


def _listen(value, where):
    if not isinstance(value, str) or value.count(":") < 1:
        return invalid(f"{where}.listen must be host:port")
    host, _, port = value.rpartition(":")
    host = host.strip("[]")
    if not port.isdigit() or not 1 <= int(port) <= 65535:
        return invalid(f"{where}.listen: port must be 1-65535")
    if not ipaddress_or_none(host):
        return invalid(f"{where}.listen: host must be an IP address (a name could resolve elsewhere)")
    return f"{host}:{int(port)}"


def ipaddress_or_none(text):
    """The address, or None when text is not one (checked by form first, so parsing is not the test)."""
    if not text or not re.fullmatch(r"[0-9A-Fa-f:.]+", text):
        return None
    try:
        return ipaddress.ip_address(text)
    except ValueError:  # exception-ok: the form check above admits strings like "1.2.3" that only the parse rejects
        return None


def _networks(value, where):
    if not isinstance(value, list):
        return invalid(f"{where}.allow is required: a list of client networks (an empty list refuses everyone)")
    out = []
    for item in value:
        net = _network(item)
        if net is None:
            return invalid(f"{where}.allow: {item!r} is not an IP network")
        out.append(net)
    return tuple(out)


def _network(item):
    if not isinstance(item, str) or not re.fullmatch(r"[0-9A-Fa-f:.]+(/\d{1,3})?", item):
        return None
    try:
        return ipaddress.ip_network(item, strict=False)
    except ValueError:  # exception-ok: a prefix beyond the family's length passes the form check, only the parse rejects it
        return None


def _options(cls, raw, where):
    if raw is None:
        raw = {}
    known = {f.name for f in fields(cls)}
    if not isinstance(raw, dict) or set(raw) - known:
        return invalid(f"{where}: unknown keys {sorted(set(raw) - known) if isinstance(raw, dict) else raw!r}")
    defaults = cls()
    v = {k: raw.get(k, getattr(defaults, k)) for k in known}
    if "language" in v and (not isinstance(v["language"], str) or not LANG_RE.match(v["language"])):
        return invalid(f"{where}.language must be a language code like de or de-CH")
    if cls is SttOptions:
        if not finite(v["max_audio_s"]) or not 1 <= v["max_audio_s"] <= 300:
            return invalid(f"{where}.max_audio_s must be between 1 and 300")
        v["max_audio_s"] = float(v["max_audio_s"])
        return SttOptions(**v)
    if not isinstance(v["voice"], str) or not VOICE_RE.match(v["voice"]):
        return invalid(f"{where}.voice is required: the voice a request without one gets")
    if v["sentence"] not in SENTENCE:
        return invalid(f"{where}.sentence must be one of {SENTENCE}")
    if v["text"] not in TEXT_PACKS:
        return invalid(f"{where}.text must be one of {TEXT_PACKS}")
    for key, low, high in (("hedge_after_ms", 0, 60000), ("max_chars", 1, 100000)):
        if type(v[key]) is not int or not low <= v[key] <= high:
            return invalid(f"{where}.{key} must be an integer between {low} and {high}")
    return TtsOptions(**v)


def parse_service(name, raw):
    where = f"services.{name}"
    if not isinstance(name, str) or not NAME_RE.match(name):
        return invalid(f"services: name {name!r} invalid (a-z first, then a-z, 0-9, _ and -, at most 32)")
    if not isinstance(raw, dict) or set(raw) - set(_TOP):
        return invalid(f"{where}: unknown keys {sorted(set(raw) - set(_TOP)) if isinstance(raw, dict) else raw!r}")
    kind = raw.get("kind")
    if kind not in KINDS:
        return invalid(f"{where}.kind must be one of {KINDS}")
    engine = raw.get("engine")
    if engine not in ENGINES[kind]:
        return invalid(f"{where}.engine must be one of {ENGINES[kind]} for kind {kind}")
    route = raw.get("route", name)
    if not isinstance(route, str) or not ROUTE_RE.match(route):
        return invalid(f"{where}.route must be the name of the nodes' tunnel route")
    names = raw.get("nodes")
    if not isinstance(names, list) or not names or any(not isinstance(n, str) or not n.strip() for n in names):
        return invalid(f"{where}.nodes must be a nonempty list of node names")
    if len(set(names)) != len(names):
        return invalid(f"{where}.nodes must not repeat a node")
    busy = raw.get("busy", "yield")
    if busy not in BUSY:
        return invalid(f"{where}.busy must be one of {BUSY}")
    listen = _listen(raw.get("listen"), where)
    allow = _networks(raw.get("allow"), where)
    for value in (listen, allow):
        if failed(value):
            return value
    values = {}
    for key, default in _OPTIONAL.items():
        value = raw.get(key, default)
        if key in _BOUNDS:
            low, high = _BOUNDS[key]
            if not finite(value) or not low <= value <= high:
                return invalid(f"{where}.{key} must be between {low} and {high}")
            value = float(value)
        else:
            low, high = _INT_BOUNDS[key]
            if type(value) is not int or not low <= value <= high:
                return invalid(f"{where}.{key} must be an integer between {low} and {high}")
        values[key] = value
    if kind == "stt" and raw.get("tts") is not None or kind == "tts" and raw.get("stt") is not None:
        return invalid(f"{where}: options of the other kind")
    stt = _options(SttOptions, raw.get("stt"), f"{where}.stt") if kind == "stt" else SttOptions()
    tts = _options(TtsOptions, raw.get("tts"), f"{where}.tts") if kind == "tts" else TtsOptions()
    for value in (stt, tts):
        if failed(value):
            return value
    return ServiceConfig(name=name, kind=kind, engine=engine, route=route, nodes=tuple(names), busy=busy, listen=listen,
                         allow=allow, stt=stt, tts=tts, **values)


def parse_services(raw):
    """{name: ServiceConfig}; absent = no service. Two services must not share a listener."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        return invalid("services must be a mapping of service names")
    out, ports = {}, {}
    for name, spec in raw.items():
        svc = parse_service(name, spec)
        if failed(svc):
            return svc
        port = svc.listen.rpartition(":")[2]
        if port in ports:
            return invalid(f"services.{name}.listen: port {port} is already used by services.{ports[port]}")
        ports[port] = name
        out[name] = svc
    return out
