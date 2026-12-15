"""Key exchange of the router's TLS links: hybrid post-quantum where the library has it (ADR-0207, ADR-0208, ADR-0209).

Every TLS link the router accepts (the control port, the API port with api_tls) or opens (cloud providers, Hindsight, the
session store, a node's TLS proxy, MQTT) runs on Python's ssl module and so on the OpenSSL it is linked against. OpenSSL
3.5 added ML-KEM and put the hybrid group X25519MLKEM768 first in its default group list, with a key share for it and one
for X25519: a peer that offers a hybrid group gets a post-quantum key exchange, every other peer the classical one it had
before. The router keeps that default (`hybrid_preferred`) and writes no group list of its own, so a later OpenSSL's
default reaches it without a router release.

`hybrid_required` (router.control_tls.key_exchange, opt-in) restricts the router's listeners to the hybrid groups, so a
client without one is refused in the handshake instead of being served with a key exchange a future quantum computer
could break. Only Python 3.15 and later can set the groups (ssl.SSLContext.set_groups); `refusal` names the state and the
next step on an older Python or an OpenSSL without ML-KEM, and the router does not start rather than run with a setting it
cannot honour. Outgoing links always prefer the hybrid groups and fall back to classical ones: their peers (cloud
providers, a PostgreSQL server) are outside the router's control.

`support` reports what this runtime can do as a fact; posture.py turns a runtime without ML-KEM into the finding
`tls_key_exchange_classical`, and the key exchange an agent reports for its tunnel (facts.tunnel_key_exchange, agent
0.45.0) becomes the node finding `tunnel_key_exchange_classical`.
"""
import re
import ssl
import sys
from dataclasses import dataclass

# TLS 1.3 NamedGroup names as OpenSSL and Go spell them. HYBRID_GROUPS: a classical ECDH share combined with ML-KEM, so
# the key stays secret as long as either part holds (RFC 10024).
HYBRID_GROUPS = ("X25519MLKEM768", "SecP256r1MLKEM768", "SecP384r1MLKEM1024")
POST_QUANTUM_GROUPS = frozenset((*HYBRID_GROUPS, "MLKEM512", "MLKEM768", "MLKEM1024"))
MODES = ("hybrid_preferred", "hybrid_required")
DEFAULT_MODE = "hybrid_preferred"
# OpenSSL 3.5.0 (April 2025) is the first release with ML-KEM in its default provider and X25519MLKEM768 in its default
# group list; 3.0 to 3.4 offer only classical groups without a third-party provider.
OPENSSL_WITH_MLKEM = (3, 5, 0)
# A group name an agent reports: Go's tls.CurveID.String() (X25519MLKEM768, CurveP256, ...), "none" for a plain ws://
# tunnel, "rsa" for a legacy RSA key exchange. Anything else is dropped as implausible, never shown.
GROUP_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,31}")
NO_TLS, RSA_KEY_TRANSPORT = "none", "rsa"


@dataclass(frozen=True)
class Support:
    """What this Python and its TLS library can do for the key exchange."""
    python: str          # e.g. 3.15.2
    library: str         # ssl.OPENSSL_VERSION, e.g. "OpenSSL 3.5.9 29 Sep 2026"
    hybrid: bool         # the library offers X25519MLKEM768 by default
    settable: bool       # this Python can restrict the groups (ssl.SSLContext.set_groups, Python 3.15)
    observable: bool     # this Python can name a connection's group (ssl.SSLSocket.group, Python 3.15)

    def runtime(self):
        return f"Python {self.python} with {self.library}"


def support(ssl_module=ssl, python=None):
    """The key exchange this runtime offers, as a fact. OpenSSL from OPENSSL_WITH_MLKEM on offers the hybrid group by
    default; where this Python can list the library's groups (3.15), the list must name X25519MLKEM768 as well. Another
    library (LibreSSL, BoringSSL) is not claimed: the router supports OpenSSL only."""
    library = str(ssl_module.OPENSSL_VERSION)
    settable = hasattr(ssl_module.SSLContext, "set_groups") and hasattr(ssl_module.SSLContext, "get_groups")
    hybrid = library.startswith("OpenSSL ") and tuple(ssl_module.OPENSSL_VERSION_INFO[:3]) >= OPENSSL_WITH_MLKEM
    if hybrid and settable:
        hybrid = HYBRID_GROUPS[0] in ssl_module.SSLContext(ssl_module.PROTOCOL_TLS_CLIENT).get_groups()
    return Support(python or sys.version.split()[0], library, hybrid, settable,
                   hasattr(ssl_module.SSLSocket, "group"))


def refusal(mode, sup):
    """Why this runtime cannot run router.control_tls.key_exchange `mode`, or None. Checked before the listeners start."""
    if mode != "hybrid_required":
        return None
    if not sup.hybrid:
        return (f"router.control_tls.key_exchange hybrid_required needs OpenSSL 3.5 or newer with ML-KEM and Python 3.15; "
                f"this router runs {sup.runtime()}, whose TLS library has no ML-KEM. Use the router image, or set "
                "hybrid_preferred (ADR-0208)")
    if not sup.settable:
        return (f"router.control_tls.key_exchange hybrid_required needs Python 3.15 or newer (ssl.SSLContext.set_groups); "
                f"this router runs {sup.runtime()}, which offers the hybrid group but cannot refuse a client without it. "
                "Use the router image, or set hybrid_preferred (ADR-0208)")
    return None


def server_context(cert, key, mode=DEFAULT_MODE):
    """SSLContext for the router's listeners. hybrid_preferred keeps the library's group list (hybrid first where it has
    ML-KEM, classical fallback); hybrid_required allows the hybrid groups only and therefore TLS 1.3 only, the version
    they exist in. Call `refusal` first: hybrid_required on a runtime without set_groups is a programming error here."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    if mode == "hybrid_required":
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx.set_groups(":".join(HYBRID_GROUPS))
    ctx.load_cert_chain(cert, key)
    return ctx


def is_post_quantum(group):
    """Whether a reported key exchange group includes ML-KEM."""
    return group in POST_QUANTUM_GROUPS


def reported_group(value):
    """An agent's facts.tunnel_key_exchange as a group name, or None when it is absent (agent before 0.45.0) or not a
    plausible name."""
    return value if isinstance(value, str) and GROUP_NAME.fullmatch(value) else None


def describe(sup):
    """One start-log line: what the router's TLS links offer for the key exchange."""
    if not sup.hybrid:
        return f"TLS key exchange: classical only ({sup.runtime()} has no ML-KEM)"
    detail = "" if sup.settable else "; this Python cannot require it or name a connection's group"
    return f"TLS key exchange: hybrid post-quantum {HYBRID_GROUPS[0]} preferred, classical fallback ({sup.runtime()}{detail})"
