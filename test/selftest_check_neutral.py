#!/usr/bin/env python3
"""Self-test: tools/check_neutral.py keeps personal and site information out of the repository (ADR-0182).

The cases name what the rules look for, so the tool checks this file against site terms only. Sample addresses, paths
and e-mail addresses are split into pieces so that test/check_public_changes.py does not report the cases themselves. Runs without router and
network; the site terms are made up here."""
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile

# The commit cases below make commits in a scratch repository. Without git that is a missing precondition, said as
# such; test/smoke_container.sh lists this test as repository tooling and leaves it out of the router image.
if shutil.which("git") is None:
    print("selftest_check_neutral: git is not on PATH; this self-test of repository tooling needs it")
    sys.exit(2)

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("check_neutral", os.path.join(HERE, "..", "tools", "check_neutral.py"))
cn = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cn)

FAILS = []
# GIT_DIR or GIT_WORK_TREE would point the git calls below at the real repository (and send the test commits into
# it); they are restored at the end.
git_env = {v: os.environ.pop(v) for v in [v for v in os.environ if v.startswith("GIT_")]}


def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{info}]" if info else ""))
    if not cond:
        FAILS.append(name)


def terms(*words):
    return [(re.compile(r"(?<![A-Za-z0-9])" + re.escape(w) + r"(?![A-Za-z0-9])", re.IGNORECASE), "") for w in words]


# --- generic rules: what they find
for line in (
    "server at 192.168" + ".1.20",
    "global address 2001:db9::1",
    "see http://nas" + ".lan" + ".internal/status",
    "mail me: someone" + "@private-domain.ch",
    "mail to x" + "@10.0" + ".0.5",
    "stored in /ho" + "me/alice/models",
    "copy to C:" + r"\Users\alice\Desktop",
    "data on /mnt/g/training",
    "In the first real test it failed",
    "our kids shout it",
    "works since 2026-12-09",
    "on 2026-11-16 a 20.7 GiB tier was loaded",
    "Proposed on 2026-11-06; on 2026-11-16 it failed",
    "seit 9.12. aktiv",
    "seit 9.12.2026 aktiv",
):
    check(f"generic rules find: {line}", cn.generic(line), str(cn.generic(line)))

# --- generic rules: what they allow
for line in (
    "example at 192.0.2.10 and 2001:db8::5 and 3fff::1",
    "version 1.10" + ".2.3",
    "see https://github.com/ollama/ollama and https://json-schema.org/draft/2020-12/schema",
    "host-a.example.org",
    "Co-Authored-By: Claude <noreply" + "@anthropic.com>",
    "author <someone" + "@users.noreply.github.com>",
    "contact support" + "@github.com",
    "go install golang.org/x/vuln/cmd/govulncheck@v1.9.0",
    "github.com/gorilla/websocket@v1.5.3 and gopkg.in/yaml.v3@v3.0.1",
    "ws://test-only@127.0.0.1:1/ and nutzer@127.0.0.1",
    "Home Assistant at home assistant level",
    "date: 2026-12-09",
    "## 0.1.0 (2026-12-09)",
    "Proposed on 2026-11-06, accepted by the operator on 2026-11-08 with router 0.18.2",
    "Chosen option, decided by the maintainer on 2026-12-08.",
    "Sources, read on 2026-12-08:",
    "> Backfilled on 2026-10-30, decided on 2026-10-01.",
    "seit 0.9.1 der einzige Weg, bis 0.5.x nicht",
    "the path `/ho" + "me/assistant/config` in quotes is a placeholder",
    "runner path /home/runner/work",
):
    check(f"generic rules allow: {line}", not cn.generic(line), str(cn.generic(line)))

# --- synthetic files: made-up user text skips the operations-log and date rules, nothing else
check("synthetic text: 'zu Hause' in a prompt is test input", not cn.generic("Wann ist Lea zu Hause?", synthetic=True))
check("synthetic text: addresses still count", cn.generic("call 192.168" + ".1.20 zu Hause", synthetic=True))
check(
    "synthetic paths are recognized",
    not cn.check_text("Wann ist Lea zu Hause?", "test/privacy_default_corpus.json", None, (None, None))
    and cn.check_text("Wann ist Lea zu Hause?", "docs/x.md", None, (None, None)),
)

# --- site terms
site = terms("alice", "hostx")
check("site term in decision-makers", cn.check_text("decision-makers: Alice", "docs/adr/0001-x.md", site, (None, None)))
check("site term anywhere, any case", cn.check_text("runs on HOSTX", "README.md", site, (None, None)))
check("site term only as a whole word", not cn.check_text("malice and hostxy", "README.md", site, (None, None)))

# --- the project's own name and the allowed terms
loc = ("acct", "proj")
check("own project name allowed", not cn.check_text("Proj router", "README.md", terms("proj"), loc))
check(
    "allowed terms skip only themselves",
    not cn.check_text("Hermes Agent im Wohnzimmer", "README.md", terms("hermes", "wohnzimmer"), loc)
    and cn.check_text("Hermes on hostx", "README.md", terms("hermes", "hostx"), loc),
)
check("every allowed term has a reason", all(r.strip() for r in cn.ALLOWED_TERMS.values()))

# --- the publishing account
acct = terms("acct")
for line, rel in (
    ("https://github.com/acct/proj", "README.md"),
    ("module github.com/acct/proj/agent", "agent/go.mod"),
    ("Copyright (c) 2026 acct", "LICENSE"),
    ("Merge pull request #1 from acct/branch", "commit abc"),
    ("author <acct" + "@users.noreply.github.com>", "commit abc"),
):
    check(f"account allowed where it publishes: {line}", not cn.check_text(line, rel, acct, loc))
check("account elsewhere is a hit", cn.check_text("runs on acct", "README.md", acct, loc))
check("publishing location read from agent/go.mod", cn.publishing_location()[1] == "skirnir", str(cn.publishing_location()))

# --- loading the list
saved = os.environ.get("NEUTRAL_SITE_TERMS")
with tempfile.TemporaryDirectory() as tmp:
    os.environ["NEUTRAL_SITE_TERMS"] = os.path.join(tmp, "missing")
    t, reason, missing = cn.load_terms()
    check("missing list is reported as a state", t is None and reason is None and missing.endswith("missing"))
    check("missing list: main refuses with 2", cn.main([]) == 2)
    os.environ["NEUTRAL_SITE_TERMS"] = "none: CI has no list"
    check("generic rules only need a reason", cn.load_terms() == (None, "CI has no list", None))
    os.environ["NEUTRAL_SITE_TERMS"] = "none:"
    check("'none:' without a reason is no reason", cn.load_terms()[1] is None)
    a, b = os.path.join(tmp, "a"), os.path.join(tmp, "b.txt")
    os.mkdir(a)
    with open(os.path.join(a, "x.txt"), "w", encoding="utf-8") as f:
        f.write("# comment\nperson:alice # use a role\n")
    with open(b, "w", encoding="utf-8") as f:
        f.write("re:\\bhost-\\d+\\b\n")
    os.environ["NEUTRAL_SITE_TERMS"] = a + os.pathsep + b
    t, reason, missing = cn.load_terms()
    hits = cn.check_text("Alice on host-7", "README.md", t, (None, None))
    check("a directory and a file, separated by the path separator", len(hits) == 2 and missing is None, str(hits))
    check("the hint is printed with the hit", "use a role" in hits[0])
    os.environ["NEUTRAL_SITE_TERMS"] = "none: self-test"
    check("unreadable revision range refuses with 2", cn.main(["--commits", "no-such-ref..HEAD"]) == 2)
    check("unknown arguments refuse with 2", cn.main(["--bogus"]) == 2)
    out = os.path.join(tmp, "written-by-git")
    check(
        "an option-looking revision is refused, never passed to git",
        cn.commit_messages(f"--output={out}") is None and cn.main(["--commits", f"--output={out}"]) == 2
        and not os.path.exists(out),
    )
    root, cn.ROOT = cn.ROOT, os.path.join(tmp, "a")  # a folder that is no git checkout
    check("a folder git cannot read is reported, not a traceback", cn.repo_files() is None and cn.main([]) == 2)
    cn.ROOT = root
    # No git on PATH (the router image has none): every git call reports it instead of handing None to subprocess.
    which, cn.shutil.which = cn.shutil.which, lambda name: None
    check(
        "no git on PATH is reported, not a traceback",
        cn.repo_files() is None and cn.commit_messages("HEAD") is None and not cn.has_ref("HEAD") and cn.main([]) == 2,
    )
    cn.shutil.which = which

# --- commit identities: only GitHub no-reply addresses, no site term in the name
NOREPLY = "users.noreply." + "github.com"
OWN = "dev@" + "example" + ".org"  # a placeholder: allowed in text, still no no-reply address
GOOD = f"acct <123+acct@{NOREPLY}>"
for person in (GOOD, "GitHub <noreply@" + "github.com>", f"bot[bot] <456+bot[bot]@{NOREPLY}>"):
    check(f"no-reply identity is accepted: {person}", not cn.check_identities((person, person), "commit x", None, (None, None)))
for person, why in ((f"Some One <{OWN}>", "own address"), ("acct <acct@" + "github.com>", "GitHub but no no-reply")):
    hits = cn.check_identities((person, GOOD), "commit x", None, (None, None))
    check(f"identity with {why} is a hit", len(hits) == 1 and "author address" in hits[0], str(hits))
hits = cn.check_identities((f"Alice Doe <1+acct@{NOREPLY}>", GOOD), "commit x", terms("alice"), (None, None))
check("a site term in the author's name is a hit", len(hits) == 1 and "commit x author" in hits[0], str(hits))
hits = cn.check_identities((GOOD, GOOD), "commit x", terms("acct"), ("acct", "proj"))
check("the publishing account as author name is no hit, even when it is a site term", not hits, str(hits))
hits = cn.check_identities((f"acct Doe <1+acct@{NOREPLY}>", GOOD), "commit x", terms("acct"), ("acct", "proj"))
check("the account inside a longer name is still a hit", len(hits) == 1, str(hits))

with tempfile.TemporaryDirectory() as tmp:
    git = ["git", "-C", tmp, "-c", "commit.gpgsign=false"]
    ok = subprocess.run(["git", "init", "-q", tmp], capture_output=True).returncode == 0
    for who, mail in (("acct", f"1+acct@{NOREPLY}"), ("Some One", OWN)):
        ok = ok and subprocess.run(
            [*git, "-c", f"user.name={who}", "-c", f"user.email={mail}", "commit", "-q", "--allow-empty", "-m", "x"],
            capture_output=True,
        ).returncode == 0
    root, cn.ROOT = cn.ROOT, tmp
    commits = cn.commit_messages("HEAD") or []
    hits = cn.check_commits(commits, None, (None, None))
    cn.ROOT = root
    check(
        "commits carry author and committer; only the one with an own address is a hit",
        ok and len(commits) == 2 and all(len(p) == 2 for _, p, _ in commits) and len(hits) == 2
        and all("Some One" not in h and "address" in h for h in hits),
        str(hits),
    )
if saved is None:
    os.environ.pop("NEUTRAL_SITE_TERMS", None)
else:
    os.environ["NEUTRAL_SITE_TERMS"] = saved
os.environ.update(git_env)

print(f"\n{'FAILED: ' + ', '.join(FAILS) if FAILS else 'all passed'}")
sys.exit(1 if FAILS else 0)
