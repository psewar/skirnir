"""Agent signing keys and signed agent releases (ADR-0058, ADR-0066, ADR-0068, ADR-0213). Standalone: needs only Python
and the `cryptography` package, no SSH and no deploy environment. The key folder is --keys <dir> (or $SKIRNIR_OPS); keep
it off the router.

    python agent_keys.py --keys <dir> state                       is there a signing key? (public parts)
    python agent_keys.py --keys <dir> create                      first key of a new installation; refuses if one exists
    python agent_keys.py --keys <dir> next                        rotation step 1: next key, public part for update.public_keys
    python agent_keys.py --keys <dir> use-next                    rotation step 2: sign with it, keep the old key as retired
    python agent_keys.py --keys <dir> replace-lost "<reason>"     the signing key is lost: new key, reason on record
    python agent_keys.py --keys <dir> sign-release <dist> --version <v> [--out <dir>]
                                                                  sign agent binaries: manifest.json + renamed files in <out>
                                                                  (default <dist>/publish), to copy to the router's
                                                                  /etc/skirnir-router/agent/

With --mldsa, create, next, use-next and replace-lost act on the ML-DSA-65 key of the hybrid update signature instead
(ADR-0213): a second, post-quantum signature over the same manifest, which nodes with update.mldsa_public_keys require
in addition to the Ed25519 one. sign-release signs with both keys once the ML-DSA key exists; it needs `cryptography` 48
or newer with OpenSSL 3.5 (its wheels bundle it).

The same steps exist as deploy.py options (--create-agent-key, --new-agent-key, --use-next-agent-key,
--replace-lost-agent-key, --agent) for the maintainer's deploy. deploy.py --agent never creates a key.

deploy.py --agent never creates a key: a missing key is either a new installation or a lost key, and only the operator
knows which (before ADR-0066 a lost key silently became a new one, and every node refused the next release).
"""
import base64
import hashlib
import json
import os
import re
import shutil
import sys
import time
from dataclasses import dataclass

# (file in a dist folder, os, arch); a release asset may also be named skirnir-agent-<version>-<os>-<arch>[.exe]
AGENT_BINARIES = (("skirnir-agent.exe", "windows", "amd64"), ("skirnir-agent-linux-amd64", "linux", "amd64"))
VERSION_RX = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")

ED25519, MLDSA65 = "ed25519", "mldsa65"


@dataclass(frozen=True)
class KeyKind:
    """One kind of signing key: its files in the key folder and the node setting that trusts its public part."""
    label: str           # shown to the operator
    key: str             # the current signing key (base64 seed)
    next: str            # the prepared next key during a rotation
    prefix: str          # retired and recovery files: <prefix>.retired-<time>.key, <prefix>.recovery-<time>.txt
    node_setting: str    # where nodes list its public part
    manifest_field: str  # its signature in manifest.json


KINDS = {
    ED25519: KeyKind("Ed25519", "agent-update.key", "agent-update.next.key", "agent-update", "update.public_key / update.public_keys",
                     "signature"),
    # ADR-0213: ML-DSA-65 (FIPS 204, NIST category 3), the post-quantum half of the hybrid update signature
    MLDSA65: KeyKind("ML-DSA-65", "agent-update.mldsa65.key", "agent-update.mldsa65.next.key", "agent-update.mldsa65",
                     "update.mldsa_public_keys", "signature_mldsa65"),
}
KEY, NEXT = KINDS[ED25519].key, KINDS[ED25519].next


def mldsa_supported():
    """Whether the installed `cryptography` can create and use ML-DSA keys: the mldsa module exists from 47.0.0, but works
    with the OpenSSL its wheels bundle only from 48.0.0 (OpenSSL 3.5); the backend says so as a fact."""
    from cryptography.hazmat.backends.openssl.backend import backend
    probe = getattr(backend, "mldsa_supported", None)
    return bool(callable(probe) and probe())


MLDSA_MISSING = ("this `cryptography` cannot create or use ML-DSA keys; install cryptography 48 or newer "
                 "(pip install 'cryptography>=48', its wheels bundle OpenSSL 3.5)")


def _private_of(seed_b64, kind=ED25519):
    seed = base64.b64decode(seed_b64)
    if kind == MLDSA65:
        from cryptography.hazmat.primitives.asymmetric.mldsa import MLDSA65PrivateKey
        return MLDSA65PrivateKey.from_seed_bytes(seed)
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    return Ed25519PrivateKey.from_private_bytes(seed)


def _public_of(seed_b64, kind=ED25519):
    key = _private_of(seed_b64, kind)
    if kind == MLDSA65:
        return base64.b64encode(key.public_key().public_bytes_raw()).decode()
    from cryptography.hazmat.primitives import serialization
    return base64.b64encode(key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()


def _new_seed(kind=ED25519):
    """A fresh private seed: 32 bytes for both kinds (Ed25519 seed, FIPS 204 ML-DSA key-generation seed)."""
    if kind == MLDSA65:
        from cryptography.hazmat.primitives.asymmetric.mldsa import MLDSA65PrivateKey
        return MLDSA65PrivateKey.generate().private_bytes_raw()
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    return Ed25519PrivateKey.generate().private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                                                      serialization.NoEncryption())


def _write_new_key(path, kind=ED25519):
    """Create a seed of `kind` at path, owner-only from the start (O_EXCL, 0600); returns its public key (base64)."""
    seed = base64.b64encode(_new_seed(kind)).decode()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(seed)
    return _public_of(seed, kind)


def _read_seed(path):
    with open(path, encoding="utf-8") as f:
        return f.read().strip()


def _mldsa_refusal(kind):
    """Why the ML-DSA steps cannot run with this `cryptography`, or None."""
    return MLDSA_MISSING if kind == MLDSA65 and not mldsa_supported() else None


def mldsa_key_state(ops):
    """("absent", None), ("present", public key) or ("unusable", reason) of the optional ML-DSA-65 key (ADR-0213)."""
    path = os.path.join(ops, KINDS[MLDSA65].key)
    if not os.path.exists(path):
        return "absent", None
    if not mldsa_supported():
        return "unusable", f"{path} exists, but {MLDSA_MISSING}. Signing without it would make every node that requires it refuse the release."
    return "present", _public_of(_read_seed(path), MLDSA65)


def signing_key_state(ops):
    """("present", Ed25519 public key), ("missing", what to do) or ("unusable", why) - for deploy.py --agent and
    sign-release, checked before any connection or file is written. "unusable": the ML-DSA key exists, but this
    `cryptography` cannot sign with it (ADR-0213)."""
    current = os.path.join(ops, KEY)
    if not os.path.exists(current):
        return "missing", (f"No signing key {current}. New installation: agent_keys.py create (or deploy.py --create-agent-key). "
                           'Lost key: agent_keys.py replace-lost "<reason>" (or deploy.py --replace-lost-agent-key; ADR-0066). '
                           "Signing never creates a key.")
    state, detail = mldsa_key_state(ops)
    if state == "unusable":
        return "unusable", detail
    return "present", _public_of(_read_seed(current))


def create_agent_key(ops, kind=ED25519):
    """First key of a new installation (Ed25519), or the first ML-DSA key next to it. Refuses if a signing or prepared key
    of that kind exists; the ML-DSA key also needs the Ed25519 key, since the update signature is hybrid. Returns the
    exit code."""
    k = KINDS[kind]
    refused = _mldsa_refusal(kind)
    if refused:
        print(f"No {k.label} key created: {refused}.")
        return 2
    current, nxt = os.path.join(ops, k.key), os.path.join(ops, k.next)
    for path in (current, nxt):
        if os.path.exists(path):
            print(f"{path} exists: this is not a new installation (rotation: --new-agent-key; lost key: --replace-lost-agent-key)."
                  if kind == ED25519 else f"{path} exists: there is already an ML-DSA key (rotation: next --mldsa; lost key: "
                  "replace-lost --mldsa).")
            return 2
    if kind == MLDSA65 and not os.path.exists(os.path.join(ops, KEY)):
        print(f"No Ed25519 signing key {os.path.join(ops, KEY)}: the ML-DSA key is the second half of a hybrid signature. "
              "Create the Ed25519 key first (create).")
        return 2
    pub = _write_new_key(current, kind)
    print(f"Signing key: {current}")
    if kind == ED25519:
        print(f"Put this public key into update.public_key on every node: {pub}")
    else:
        print("Releases signed from now on carry an ML-DSA-65 signature too. A node requires it once its update.mldsa_public_keys "
              f"lists this public key (ADR-0213); nodes without that setting ignore it:\n{pub}")
    return 0


def replace_lost_agent_key(ops, reason, kind=ED25519):
    """The signing key is lost (deleted, unreadable, leaked and destroyed). Refuses without a reason or while the key
    still exists. Writes the new key and <prefix>.recovery-<time>.txt (reason and public key, no secret) and prints
    the node steps: until every node trusts the new key, it refuses new releases and keeps its binary."""
    k = KINDS[kind]
    current, nxt = os.path.join(ops, k.key), os.path.join(ops, k.next)
    if not isinstance(reason, str) or len(reason.strip()) < 8:
        print('A reason is required (at least 8 characters): --replace-lost-agent-key "<what happened>".')
        return 2
    refused = _mldsa_refusal(kind)
    if refused:
        print(f"No {k.label} key created: {refused}.")
        return 2
    if os.path.exists(current):
        print(f"{current} still exists: it is not lost. Rotate with --new-agent-key / --use-next-agent-key instead.")
        return 2
    if os.path.exists(nxt):
        print(f"A prepared key {nxt} exists (public {_public_of(_read_seed(nxt), kind)}); if the nodes "
              "already trust it, --use-next-agent-key makes it the signing key without a recovery. Otherwise remove it deliberately.")
        return 2
    pub = _write_new_key(current, kind)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    record = os.path.join(ops, f"{k.prefix}.recovery-{stamp}.txt")
    with open(record, "w", encoding="utf-8") as f:
        f.write(f"time: {time.strftime('%Y-%m-%dT%H:%M:%S')}\nkind: {k.label}\nreason: {reason.strip()}\nnew public key: {pub}\n")
    print(f"New signing key: {current} (record: {record})")
    print("Every node still trusts only the lost key and refuses new releases until its configuration is changed.")
    if kind == ED25519:
        print(f"On every node set update.public_key to {pub} and remove the lost key from update.public_keys")
        print(f"(Windows, as administrator: agent\\Set-UpdateKey.cmd -Step Replace -Key {pub}).")
    else:
        print(f"On every node that lists the lost key, replace it in update.mldsa_public_keys with:\n{pub}")
    return 0


def load_signing_key(ops):
    """(Ed25519 private key, public base64) of the current signing key; call signing_key_state first."""
    seed = _read_seed(os.path.join(ops, KEY))
    return _private_of(seed), _public_of(seed)


def load_mldsa_signing_key(ops):
    """The ML-DSA-65 private key, or None when the installation has none; call signing_key_state first, which refuses an
    ML-DSA key this `cryptography` cannot use."""
    path = os.path.join(ops, KINDS[MLDSA65].key)
    return _private_of(_read_seed(path), MLDSA65) if os.path.exists(path) else None


def release_files(dist, version):
    """[(path, os, arch, published name)] found in dist: the release-asset name for this version, else the build name."""
    found = []
    for build_name, os_name, arch in AGENT_BINARIES:
        published = f"skirnir-agent-{version}-{os_name}-{arch}" + (".exe" if os_name == "windows" else "")
        for candidate in (published, build_name):
            path = os.path.join(dist, candidate)
            if os.path.isfile(path):
                found.append((path, os_name, arch, published))
                break
    return found


def canonical(manifest):
    """The signed bytes: compact JSON with sorted keys, UTF-8 (the router sends exactly these, the agent verifies them)."""
    return json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def signed_manifest(key, version, files, mldsa_key=None):
    """{"manifest": ..., "signature": ...} over the canonical JSON the agent verifies. With an ML-DSA-65 key also
    "signature_mldsa65" over the same bytes (pure ML-DSA, empty context; ADR-0213)."""
    manifest = {"version": version, "generated": time.strftime("%Y-%m-%dT%H:%M:%S"), "files": files}
    data = canonical(manifest)
    out = {"manifest": manifest, "signature": base64.b64encode(key.sign(data)).decode()}
    if mldsa_key is not None:
        out[KINDS[MLDSA65].manifest_field] = base64.b64encode(mldsa_key.sign(data)).decode()
    return out


def sign_release(ops, dist, version, out=None):
    """Sign the agent binaries in dist for version: writes manifest.json and the binaries under their release names into
    out (default dist/publish). Refuses without a signing key, with an ML-DSA key it cannot use, with a malformed
    version, without binaries or when out already holds a manifest. Returns the exit code."""
    state, detail = signing_key_state(ops)
    if state != "present":
        print(detail)
        return 2
    if not isinstance(version, str) or not VERSION_RX.fullmatch(version):
        print("--version must look like 0.29.1 (the version the binaries report with `skirnir-agent version`).")
        return 2
    files = release_files(dist, version)
    if not files:
        print(f"No agent binaries in {dist}: expected {', '.join(n for n, _, _ in AGENT_BINARIES)} or their release names.")
        return 2
    out = out or os.path.join(dist, "publish")
    if os.path.exists(os.path.join(out, "manifest.json")):
        print(f"{out} already holds a manifest.json; choose an empty --out folder.")
        return 2
    os.makedirs(out, exist_ok=True)
    entries = []
    for path, os_name, arch, published in files:
        data = open(path, "rb").read()
        entries.append({"name": published, "os": os_name, "arch": arch, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)})
        if os.path.abspath(path) != os.path.abspath(os.path.join(out, published)):
            shutil.copyfile(path, os.path.join(out, published))
    key, pub = load_signing_key(ops)
    mldsa = load_mldsa_signing_key(ops)
    with open(os.path.join(out, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(signed_manifest(key, version, entries, mldsa), f, indent=1, ensure_ascii=False)
    print(f"Signed agent {version}: {', '.join(e['name'] for e in entries)} and manifest.json in {out}"
          + (" (Ed25519 and ML-DSA-65)" if mldsa is not None else " (Ed25519)"))
    print("Copy these files to /etc/skirnir-router/agent/ on the router (readable by the router); the web UI then offers")
    print(f"the update. Nodes need this public key in update.public_key or update.public_keys: {pub}")
    return 0


def _state_lines(keys):
    state, detail = signing_key_state(keys)
    lines = [f"signing key: {state}" + (f", public {detail}" if state == "present" else f" - {detail}")]
    pq, pq_detail = mldsa_key_state(keys)
    if pq == "present":
        lines.append(f"ML-DSA-65 key (hybrid signature, ADR-0213): present, public {pq_detail}")
    elif pq == "absent":
        lines.append("ML-DSA-65 key (hybrid signature, ADR-0213): absent - releases carry the Ed25519 signature only "
                     "(create --mldsa adds it)")
    return lines


def main(argv=None):
    """Command line; see the module docstring. Exit codes: 0 done, 2 refused (reason printed)."""
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    keys = os.environ.get("SKIRNIR_OPS")
    if argv[0] == "--keys":
        if len(argv) < 2:
            print("--keys needs a folder")
            return 2
        keys, argv = argv[1], argv[2:]
    if not keys:
        print("Name the key folder: --keys <dir> (or set SKIRNIR_OPS).")
        return 2
    if not os.path.isdir(keys):
        print(f"Key folder {keys} does not exist (create it, readable only by you, off the router).")
        return 2
    command, rest = (argv[0], argv[1:]) if argv else ("", [])
    kind = MLDSA65 if "--mldsa" in rest else ED25519
    rest = [a for a in rest if a != "--mldsa"]
    if kind == MLDSA65 and command not in ("create", "next", "use-next", "replace-lost"):
        print("--mldsa applies to create, next, use-next and replace-lost; sign-release uses every key the folder holds.")
        return 2
    if command == "state":
        for line in _state_lines(keys):
            print(line)
        return 0
    if command == "create":
        return create_agent_key(keys, kind)
    if command == "next":
        return new_agent_key(keys, kind)
    if command == "use-next":
        return use_next_agent_key(keys, kind)
    if command == "replace-lost":
        return replace_lost_agent_key(keys, rest[0] if rest else "", kind)
    if command == "sign-release":
        if not rest or rest[0].startswith("--"):
            print("sign-release needs the folder with the built binaries")
            return 2
        version = rest[rest.index("--version") + 1] if "--version" in rest and rest.index("--version") + 1 < len(rest) else None
        out = rest[rest.index("--out") + 1] if "--out" in rest and rest.index("--out") + 1 < len(rest) else None
        return sign_release(keys, rest[0], version, out)
    print(f"unknown command {command!r}; see --help")
    return 2


def new_agent_key(ops, kind=ED25519):
    """Rotation step 1 (ADR-0058): the next key of `kind` next to the current one. Refuses if one is already prepared or
    no current key exists (then there is nothing to rotate; create makes the first one). Returns the exit code."""
    k = KINDS[kind]
    refused = _mldsa_refusal(kind)
    if refused:
        print(f"No {k.label} key created: {refused}.")
        return 2
    current, nxt = os.path.join(ops, k.key), os.path.join(ops, k.next)
    if not os.path.exists(current):
        print(f"No current key {current}: nothing to rotate (deploy.py --agent creates the first one)." if kind == ED25519
              else f"No current ML-DSA key {current}: nothing to rotate (create --mldsa makes the first one).")
        return 2
    if os.path.exists(nxt):
        print(f"{nxt} already exists, public key {_public_of(_read_seed(nxt), kind)}. "
              "Finish the rotation with --use-next-agent-key or remove the file deliberately.")
        return 2
    pub = _write_new_key(nxt, kind)
    print(f"Next signing key: {nxt}")
    if kind == ED25519:
        print(f"Add this public key to update.public_keys on every node (keep the current one): {pub}")
    else:
        print(f"Add this public key to update.mldsa_public_keys on every node that requires ML-DSA (keep the current one):\n{pub}")
    print("Then run --use-next-agent-key; afterwards remove the old public key from the nodes.")
    return 0


def use_next_agent_key(ops, kind=ED25519):
    """Rotation step 2: the prepared next key becomes the signing key; the old one is kept as <prefix>.retired-<date>.key
    so manifests can still be checked or re-signed during the switch. Refuses without a prepared key."""
    k = KINDS[kind]
    current, nxt = os.path.join(ops, k.key), os.path.join(ops, k.next)
    if not os.path.exists(nxt):
        print(f"No prepared key {nxt}: run --new-agent-key first and add its public key to every node.")
        return 2
    refused = _mldsa_refusal(kind)
    if refused:
        print(f"The prepared {k.label} key stays prepared: {refused}.")
        return 2
    retired = os.path.join(ops, f"{k.prefix}.retired-{time.strftime('%Y%m%d-%H%M%S')}.key")
    if os.path.exists(current):
        os.replace(current, retired)
    os.replace(nxt, current)
    print(f"Signing key is now the former next key (public {_public_of(_read_seed(current), kind)}).")
    if os.path.exists(retired):
        print(f"Old key kept as {retired}. Remove its public key from {k.node_setting} on the nodes once all "
              "run a release signed with the new key" + ("; set modes.agent_update.public_key on the router if you use it."
                                                         if kind == ED25519 else "."))
    return 0


if __name__ == "__main__":
    sys.exit(main())
