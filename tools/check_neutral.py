#!/usr/bin/env python3
r"""Keeps the repository free of personal and site information (ADR-0182, ADR-0215).

    python tools/check_neutral.py [--by ACCOUNT]  every tracked or new (not ignored) file, and this branch's commits
                                                 (origin/main..HEAD) when origin/main exists
    python tools/check_neutral.py --text FILE...  any text, e.g. a commit message or a pull request description
    python tools/check_neutral.py --commits REV [--by ACCOUNT] [--push]
                                                 all commits in REV (e.g. origin/main..HEAD)

A commit is checked by its message; the maintainer's also by its author and committer: their addresses must be GitHub
no-reply addresses (<id>+<account>@users.noreply.github.com, a bot's, or GitHub's own for merges), their names hold no
site term. --by names the GitHub account that brought the commits (the author of the pull request, the account that
pushed): they are the maintainer's when it is the publishing account, and all are without --by, as in a local run
before a push. Someone else's commits keep the identity their author chose, also where the message repeats its address
(Signed-off-by:); any other address in the message is still a hit. --push takes REV as what a push brought: the
branch's own line (git log --first-parent) without the commits GitHub committed itself (merge, squash or rebase of a
pull request, an edit on the web); a merged pull request's commits were checked in it, under its author.

Two kinds of rules:
- Generic rules, here in the code: private and carrier-grade NAT addresses and global IPv6 addresses (examples use
  192.0.2.0/24, 198.51.100.0/24, 203.0.113.0/24, 2001:db8::/32 or 3fff::/20), host names in URLs that are neither
  placeholders (*.example, *.invalid, *.test, example.org) nor a public site in PUBLIC, e-mail addresses other than
  GitHub's, placeholders and loopback (a version pin such as name@v1.2.3 is no address), paths outside the repository
  (/mnt/<drive>/, /home/<user>/, a Windows user profile, \\wsl$\), the wording of an operations log ("first real", "at
  home") and the date of a run or an observation ("on 2026-11-16 the node ..."). Dates of a proposal, acceptance,
  decision or of reading a source stay allowed.
- Site terms: names of people, host names, domains, devices and paths of one installation. They stay outside the
  repository, because a list in here would give them away. Every *.txt file in $NEUTRAL_SITE_TERMS (files or
  directories, separated by the platform's path separator), else in ~/.config/neutral/. One term per line, matched as
  a whole word without regard to case; "re:<regex>" for a regular expression; "person:<name>" for a person (no
  exception anywhere: decisions name a role such as "maintainer"). "#" starts a comment line; " # " after a term starts
  a hint printed with each hit. Without a list the check refuses (exit 2) and says how to go on, or runs the generic
  rules only with NEUTRAL_SITE_TERMS="none: <reason>"; the reason is printed with every run.

Not matched, each with its reason in the code: the publishing account (from the Go module path in agent/go.mod) as
"@account", as "account/" (URLs, merge commits), as the whole name of a commit's author or committer and in the
copyright line of LICENSE; this project's own name;
the words in ALLOWED_TERMS. SYNTHETIC files hold made-up user text, so the operations-log and date rules skip them.
This file and its self-test are checked against site terms only. Exit 0 clean, 1 hits (file:line and what matched),
2 no site list, git cannot read the checkout or the commits, options that do not parse (an empty account among them),
or --by without a publishing account.
"""

import glob
import ipaddress
import os
import re
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SELF = os.path.abspath(__file__)
SELF_TEST = os.path.join(ROOT, "test", "selftest_check_neutral.py")  # its cases are what the rules look for
GO_MOD = os.path.join(ROOT, "agent", "go.mod")

PUBLIC = (
    "adr.github.io",
    "anthropic.com",
    "api.eu.mistral.ai",
    "api.openai.com",
    "astral.sh",
    "azure.microsoft.com",
    "cabforum.org",
    "ccadb.my.salesforce-sites.com",
    "certum.eu",
    "certum.pl",
    "claude.com",
    "docs.signpath.io",
    "download.pytorch.org",
    "github.com",
    "github.io",
    "hindsight.vectorize.io",
    "json-schema.org",
    "learn.microsoft.com",
    "msrc.microsoft.com",
    "pypi.org",
    "python.org",
    "semver.org",
    "signpath.org",
    "support.microsoft.com",
    "token.actions.githubusercontent.com",  # GitHub Actions' OIDC issuer, which cosign checks (ADR-0197)
)
PLACEHOLDER_SUFFIXES = (".example", ".invalid", ".test", ".localhost", "example.org", "example.com", "example.net")
# Site terms that are not site information in this repository. A word here is allowed wherever it appears; the reason
# says why. The words are ordinary vocabulary or public products, so naming them reveals nothing about a site.
ALLOWED_TERMS = {
    "hermes": "public product: Hermes Agent and its Hindsight plugin are a supported client",
    "wohnzimmer": "ordinary German room word in the synthetic training templates and privacy corpus",
    "büro": "ordinary German room word in the synthetic training templates and privacy corpus",
    "kinderzimmer": "ordinary German room word in the synthetic training templates and privacy corpus",
}
# Files of made-up user text (decision training data, privacy test corpus): a prompt such as "Wann ist Lea zu Hause?"
# is test input, not an operations log. Every other rule still applies to them.
SYNTHETIC = ("decision-eval/data/", "decision-embed/privacy/data/", "test/privacy_default_corpus.json")

EXAMPLE_NETS_V4 = [ipaddress.ip_network(n) for n in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24")]
# Unique local, link local and global unicast; not the documentation prefixes 2001:db8::/32 and 3fff::/20 (RFC 9637).
SITE_V6 = re.compile(
    r"^(?:f[cd][0-9a-f]{0,2}|fe[89ab][0-9a-f]?|(?!2001:0?db8:|3fff:0?[0-9a-f]{0,2}:)[23][0-9a-f]{3}):", re.IGNORECASE
)

IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w]|\.\d)")
IPV6 = re.compile(r"(?<![\w:.])[0-9a-fA-F]{1,4}:[0-9a-fA-F]{0,4}:[0-9a-fA-F:]*(?:/\d{1,3})?(?![\w:])")
URL_HOST = re.compile(r"\b(?:https?|wss?|ssh|mqtts?|tcp)://(?:[^@/\s\"'`<>]+@)?([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")
EMAIL_ALLOWED = ("users.noreply.github.com", "noreply.github.com", "github.com", "anthropic.com", *PLACEHOLDER_SUFFIXES)
VERSION_PIN = re.compile(r"v?\d+(?:\.\d+)+")  # go install tool@v1.9.0, module@v0.31.0: a version, not a mail domain
OUTSIDE_PATHS = re.compile(
    r"/mnt/[a-z]/|/home/(?!assistant\b|runner\b)[a-z_][\w.-]*/|[A-Za-z]:\\+Users\\+|[\\/]{2}wsl(?:\.localhost|\$)[\\/]",
    re.IGNORECASE,
)
OPERATIONS = re.compile(
    r"\bfirst real\b|\breal test\b|\blive[- ]probe\b|\bin the pilot\b|\bhome network\b|\bin the house\b"
    r"|\bat home\b(?!\s+assistant)|\bour (?:house|kids|children|family|satellites?)\b"
    r"|\bmy (?:house|kids|children|family)\b"
    r"|\bim Haus\b|\bzu Hause\b|\bdaheim\b|\bunsere[nrm]? (?:Kinder|Familie|Satelliten)\b",
    re.IGNORECASE,
)
# An ISO date after on/since/until/as of, or a German day and month ("am 9.12.", "seit 9.12.2026"). A version such as
# "seit 0.9.1" is no date: the day is never 0, and a year has four digits.
DATED = re.compile(
    r"\b(?:on|since|until|as of)\s+20\d\d-[01]\d-[0-3]\d\b"
    r"|\b(?:am|seit|bis|vom)\s+(?:0?[1-9]|[12]\d|3[01])\.(?:0?[1-9]|1[0-2])\.(?:(?:19|20)\d\d\b|(?!\d))",
    re.IGNORECASE,
)
DATE_ALLOWED = re.compile(r"^(?:date|decision-makers):|^## \d", re.IGNORECASE)
# The date of a proposal, acceptance or decision, or when a source was read, is part of the record, not an operations log.
DATE_OF_RECORD = re.compile(
    r"\b(?:proposed|accepted|approved|decided|revised|read|backfilled|vorgeschlagen|angenommen|entschieden)\b[^.;:]{0,60}$",
    re.IGNORECASE,
)
QUOTED = re.compile(r"\"[^\"]*\"|`[^`]*`")


def generic(line: str, synthetic: bool = False) -> list[str]:
    """What the generic rules find in one line; synthetic text skips the operations-log and date rules."""
    found = []
    for m in IPV4.finditer(line):
        parts = m.group().split(".")
        if any(len(p) > 1 and p[0] == "0" or int(p) > 255 for p in parts):
            continue  # a version string, no address
        if _site_v4(ipaddress.ip_address(m.group())):
            found.append(f"site address {m.group()}")
    for m in IPV6.finditer(line):
        if m.group().count(":") >= 2 and SITE_V6.match(m.group()):
            found.append(f"address {m.group()}")
    for m in URL_HOST.finditer(line):
        host = m.group(1).lower().rstrip(".")
        if re.fullmatch(r"[\d.]+", host):
            continue  # an IPv4 literal: the address rule decides
        if host.endswith(PLACEHOLDER_SUFFIXES) or any(host == p or host.endswith("." + p) for p in PUBLIC):
            continue
        found.append(f"host name {host} (use a placeholder like host-a.example.org, or add a public site to PUBLIC)")
    for m in EMAIL.finditer(line):
        domain = m.group(1).lower()
        kind = _loopback_or_address(domain)
        if kind == "loopback" or (not kind and VERSION_PIN.fullmatch(domain)) or domain.endswith(EMAIL_ALLOWED):
            continue
        found.append(f"e-mail address {m.group()}")
    m = OUTSIDE_PATHS.search(line)
    if m:
        found.append(f"path outside the repository {m.group()!r}")
    if synthetic:
        return found
    plain = QUOTED.sub("", line)
    m = OPERATIONS.search(plain)
    if m:
        found.append(f"operations log {m.group()!r} (state the design, not what happened at one installation)")
    if not DATE_ALLOWED.search(line):
        for m in DATED.finditer(plain):
            if not DATE_OF_RECORD.search(plain[: m.start()]):
                found.append(f"dated observation {m.group()!r} (state what holds, not when it was seen)")
                break
    return found


def _site_v4(address) -> bool:
    """Private and carrier-grade NAT ranges: not global, and none of loopback, link local, multicast, reserved,
    unspecified or the documentation ranges, which reveal nothing about a site."""
    plain = address.is_loopback or address.is_link_local or address.is_multicast or address.is_reserved
    return not (address.is_global or plain or address.is_unspecified or any(address in n for n in EXAMPLE_NETS_V4))


def _loopback_or_address(domain: str) -> str:
    """'loopback' for 127.0.0.0/8, 'address' for any other IPv4 literal, '' for a name or version."""
    if not re.fullmatch(r"(?:\d{1,3}\.){3}\d{1,3}", domain) or any(int(p) > 255 for p in domain.split(".")):
        return ""
    return "loopback" if ipaddress.ip_address(domain).is_loopback else "address"


def load_terms() -> tuple[list | None, str | None, str | None]:
    """(site terms as (pattern, hint), reason for the generic rules only, place where no list was found)."""
    setting = os.environ.get("NEUTRAL_SITE_TERMS", "")
    if setting.lower().startswith("none:") and setting[5:].strip():
        return None, setting[5:].strip(), None
    places = [os.path.expanduser(p) for p in (setting.split(os.pathsep) if setting else ["~/.config/neutral"]) if p]
    files = []
    for place in places:
        if os.path.isdir(place):
            files += sorted(glob.glob(os.path.join(place, "*.txt")))
        elif os.path.isfile(place):
            files.append(place)
    if not files:
        return None, None, os.pathsep.join(places)
    terms = []
    for path in files:
        with open(path, encoding="utf-8") as f:
            for raw in f:
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                t, _, hint = line.partition(" # ")
                t, hint = t.strip(), hint.strip()
                if t.startswith("person:"):
                    t = t[len("person:") :].strip()
                if t.startswith("re:"):
                    terms.append((re.compile(t[3:], re.IGNORECASE), hint))
                elif t:
                    terms.append(
                        (re.compile(r"(?<![A-Za-z0-9])" + re.escape(t) + r"(?![A-Za-z0-9])", re.IGNORECASE), hint)
                    )
    return terms, None, None


def publishing_location() -> tuple[str | None, str | None]:
    """(account, project) of the publishing location, from the Go module path github.com/<account>/<project>/agent."""
    if not os.path.isfile(GO_MOD):
        return None, None
    with open(GO_MOD, encoding="utf-8") as f:
        m = re.search(r"^module\s+github\.com/([^/\s]+)/([^/\s]+)", f.read(), re.MULTILINE)
    return (m.group(1), m.group(2)) if m else (None, None)


def run_git(*args: str, **kwargs) -> subprocess.CompletedProcess | None:
    """git with args in ROOT, or None when git is not on PATH (the router image has none). Every git call goes through
    here, so a missing git is a state the caller sees, not a TypeError from subprocess."""
    git = shutil.which("git")
    if git is None:
        return None
    return subprocess.run([git, "-C", ROOT, *args], capture_output=True, **kwargs)


def repo_files() -> list[str] | None:
    """Tracked and untracked, not ignored files of the checkout, or None when git is missing or cannot read it."""
    done = run_git("ls-files", "-z", "--cached", "--others", "--exclude-standard")
    if done is None or done.returncode != 0:
        return None
    names = [p for p in done.stdout.decode("utf-8").split("\0") if p]
    return sorted(p for p in names if os.path.isfile(os.path.join(ROOT, p)))


def check_text(text: str, rel: str, terms, location, own: bool = False) -> list[str]:
    account, project = location
    own_names = {n.lower() for n in (project,) if n} | set(ALLOWED_TERMS)
    synthetic = rel.replace(os.sep, "/").startswith(SYNTHETIC)
    hits = []
    for no, line in enumerate(text.splitlines(), 1):
        found = [] if own else generic(line, synthetic)
        plain = line
        if account:
            plain = re.sub(rf"github\.com/{re.escape(account)}/", "github.com/", plain, flags=re.IGNORECASE)
            plain = plain.replace("@" + account, "@")
            plain = re.sub(rf"(?<![\w-])(?:\d+\+)?{re.escape(account)}@users\.noreply\.github\.com", "", plain, flags=re.I)
            plain = re.sub(rf"(?<![\w-]){re.escape(account)}/", "/", plain)  # "account/branch" in merge commits
            if rel == "LICENSE" and line.startswith("Copyright"):
                plain = plain.replace(account, "")
        for pattern, hint in terms or []:
            m = next((m for m in pattern.finditer(plain) if m.group().lower() not in own_names), None)
            if m:
                found.append(f"site term {m.group()!r}" + (f": {hint}" if hint else ""))
        hits += [f"{rel}:{no}: {what}" for what in found]
    return hits


def check_file(path: str, rel: str, terms, location) -> list[str]:
    with open(path, "rb") as f:
        raw = f.read()
    if b"\0" in raw[:8192]:
        return []  # binary
    own = os.path.abspath(path) in (SELF, SELF_TEST)
    return check_text(raw.decode("utf-8", errors="replace"), rel, terms, location, own)


def commit_messages(rev: str, first_parent: bool = False) -> list[tuple[str, tuple[str, ...], str]] | None:
    """The commits in rev as (name, (author, committer) as "Name <address>", message), or None when git is missing or
    cannot list them. first_parent: only the branch's own line, not what its merges brought."""
    if not rev or rev.startswith("-"):
        return None  # an option-looking revision would reach git log as an option (e.g. --output=<file>)
    line = ["--first-parent"] if first_parent else []
    done = run_git(
        "log", *line, "--format=%h%x00%an <%ae>%x00%cn <%ce>%x00%B%x01", rev, "--", text=True, encoding="utf-8"
    )
    if done is None or done.returncode != 0:
        return None
    commits = []
    for entry in (e.strip("\n") for e in done.stdout.split("\x01") if e.strip()):
        short, author, committer, message = entry.split("\0", 3)
        commits.append((f"commit {short}", (author, committer), message))
    return commits


# A published commit names its author and committer. Only GitHub's no-reply addresses keep the maintainer's own
# address (work, private domain) out of the history: the account's no-reply address, a bot's, and GitHub's own for
# merges. Someone else's commits keep the identity their author chose (ADR-0215).
IDENTITY = re.compile(r"^(?P<name>.*) <(?P<address>[^<>]*)>$")
# GitHub as the committer of a merge, squash, rebase or edit on the web. In pieces: test/check_public_changes.py
# reports whole addresses.
GITHUB_NOREPLY = "noreply" + "@github.com"


def address_of(person: str) -> str:
    """The address of "Name <address>", lower case, or '' when the identity has no such form."""
    m = IDENTITY.match(person)
    return m.group("address").lower() if m else ""


def check_identities(people: tuple[str, str], name: str, terms, location) -> list[str]:
    """Author and committer of one commit: the address must be a GitHub no-reply one, the name holds no site term.
    The publishing account as the whole name is no hit: it is the one that publishes."""
    account = (location[0] or "").lower()
    hits = []
    for role, person in zip(("author", "committer"), people, strict=True):
        m = IDENTITY.match(person)
        address = address_of(person)
        if not (address.endswith("@users.noreply.github.com") or address == GITHUB_NOREPLY):
            hits.append(
                f"{name}: {role} address {address!r} is no GitHub no-reply address (set user.email to the account's"
                " <id>+<account>@users.noreply.github.com and rewrite the commit before it is pushed)"
            )
        shown = m.group("name") if m else person
        if not (account and shown.strip().lower() == account):
            hits += check_text(shown, f"{name} {role}", terms, location)
    return hits


def check_commit(name: str, people: tuple[str, str], message: str, terms, location, own: bool) -> list[str]:
    """One commit. The message is always checked; author and committer only when the commit is the maintainer's own
    (ADR-0215). Someone else's commit keeps the identity its author chose, also where the message repeats its address
    (Signed-off-by:, Co-authored-by:); any other address in the message is still a hit."""
    if own:
        return check_identities(people, name, terms, location) + check_text(message, name, terms, location)
    addresses = {address_of(p) for p in people} - {""}
    message = EMAIL.sub(lambda m: "" if m.group().lower() in addresses else m.group(), message)
    return check_text(message, name, terms, location)


def check_commits(commits, terms, location, own: bool = True) -> list[str]:
    """Every commit; own: they are the maintainer's, so their identities are checked too."""
    return [h for name, people, text in commits for h in check_commit(name, people, text, terms, location, own)]


def commit_options(args: list[str]) -> tuple[str | None, bool] | None:
    """(by, push) from the options --by ACCOUNT and --push, or None when they do not parse. An empty or option-looking
    account is refused: it would make the maintainer's commits someone else's."""
    by, push = None, False
    while args:
        if args[0] == "--by" and by is None and len(args) >= 2 and args[1] and not args[1].startswith("-"):
            by, args = args[1], args[2:]
        elif args[0] == "--push" and not push:
            push, args = True, args[1:]
        else:
            return None
    return by, push


def maintainers(by: str | None, location) -> bool | None:
    """Whether the commits brought by the account `by` are the maintainer's: True without --by (a local run before a
    push) or for the publishing account in any case, False for anyone else, None when --by names an account but no
    publishing account is known, so no commit can be told to be the maintainer's."""
    if by is None:
        return True
    if not location[0]:
        return None
    return by.lower() == location[0].lower()


def theirs(by: str | None, own: bool) -> str:
    """What the summary line adds for someone else's commits."""
    return "" if own else f" by {by}, whose author and committer are theirs (ADR-0215)"


NO_ACCOUNT = (
    "check_neutral: --by needs the publishing account, <account> in the module path github.com/<account>/... of"
    " agent/go.mod; without it no commit can be told to be the maintainer's"
)


def has_ref(ref: str) -> bool:
    done = run_git("rev-parse", "--verify", "--quiet", ref)
    return done is not None and done.returncode == 0


def main(argv: list[str]) -> int:
    if not shutil.which("git"):
        print("check_neutral: git not found on PATH; install it to list the repository's files", file=sys.stderr)
        return 2
    terms, why_generic_only, missing = load_terms()
    if missing is not None:
        sys.stderr.write(
            f"check_neutral: no site term list at {missing}.\n"
            "  Next step: write the names of people, host names, domains and paths of your installation into a .txt\n"
            "  file there, one per line (an empty file is fine), or set NEUTRAL_SITE_TERMS to files or directories,\n"
            '  or to "none: <reason>" for the generic rules only.\n'
        )
        return 2
    location = publishing_location()
    notes = []
    if argv[:1] == ["--text"] and len(argv) > 1:
        hits = [h for p in argv[1:] for h in check_file(p, p, terms, location)]
        what = f"{len(argv) - 1} text(s)"
    elif argv[:1] == ["--commits"] and len(argv) >= 2 and (options := commit_options(argv[2:])) is not None:
        by, push = options
        own = maintainers(by, location)
        if own is None:
            print(NO_ACCOUNT, file=sys.stderr)
            return 2
        msgs = commit_messages(argv[1], first_parent=push)
        if msgs is None:
            print(f"check_neutral: git cannot list the commits {argv[1]!r}; name a revision range", file=sys.stderr)
            return 2
        if push:  # GitHub's own commits: a merged pull request (checked in it, under its author) or an edit on the web
            msgs = [c for c in msgs if address_of(c[1][1]) != GITHUB_NOREPLY]
        hits = check_commits(msgs, terms, location, own)
        what = f"{len(msgs)} commit(s)" + theirs(by, own)
    elif (options := commit_options(argv)) is not None and not options[1]:  # --push names a push, so it needs --commits
        by = options[0]
        own = maintainers(by, location)
        if own is None:
            print(NO_ACCOUNT, file=sys.stderr)
            return 2
        files = repo_files()
        if files is None:
            print(
                f"check_neutral: git cannot list the files of {ROOT}; run it in a git checkout, or name the files"
                " with --text",
                file=sys.stderr,
            )
            return 2
        hits = [h for r in files for h in check_file(os.path.join(ROOT, r), r, terms, location)]
        what = f"{len(files)} files"
        if has_ref("origin/main"):
            msgs = commit_messages("origin/main..HEAD") or []
            hits += check_commits(msgs, terms, location, own)
            what += f" and {len(msgs)} commit(s) of this branch" + theirs(by, own)
        else:
            notes.append("no origin/main in this checkout, commits not checked")
    else:
        print(__doc__, file=sys.stderr)
        return 2
    if why_generic_only:
        print(f"check_neutral: generic rules only, no site terms: {why_generic_only}")
    for note in notes:
        print(f"check_neutral: {note}")
    if hits:
        print("check_neutral: no personal or site information in the repository (ADR-0182):", file=sys.stderr)
        print("\n".join("  " + h for h in hits), file=sys.stderr)
        return 1
    print(f"check_neutral: {what} checked, clean")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
