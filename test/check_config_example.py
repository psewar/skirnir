#!/usr/bin/env python3
"""Every key of the configuration schema appears in the example configuration (ADR-0203).

AGENTS.md requires a new configuration key in `SCHEMA` (router/skirnir_router/config.py) and in
router/config.example.yaml, because the example is where operators discover keys. This check walks `SCHEMA` and requires
every leaf key path to appear in the example, either as a real key or as a commented line (`# key: value`) at the right
nesting.

How the schema is read: a dict lists the allowed subkeys, `None` is a leaf, `"*"` stands for any name (named entries
such as nodes, roles, providers, clients) and a one-element list describes the items of a list (`roles.*.tiers`, shown
as `tiers[]`). A path through `"*"` is covered when ANY entry of the example has the key, so a section that is empty in
the example (`nodes: {}`) needs one commented sample entry.

How the example is read, deliberately in two ways:
  * Real keys come from YAML (`yaml.safe_load`), so their nesting is exact. List items count under their list (`[]`).
  * Commented keys come from a tolerant line scanner. It "uncomments" each comment line the way an editor does (the
    `#` and one following space removed, repeated for a comment inside a comment) and reads `key: value` or
    `- key: value` from the result. The key's nesting follows its indentation after uncommenting: its parent is the
    nearest line above with a smaller indentation, a real or commented key (a real key's parent is always a real key,
    as YAML ignores comments). A value in flow style (`{a: 1, b: {c: 2}}`) contributes its keys as children. Prose
    lines are not keys unless they start with a single word followed by `: `; such a stray match only adds a path
    nobody looks for, it cannot hide a missing key elsewhere. Keys named only inside prose or a trailing comment
    (`... ; max_body_mib: 16`) do not count: give each key its own line.

Keys that must not be in the example are listed in EXEMPT with their reason; an exemption that no longer names a schema
path, or names a key the example shows, is a finding too, so the list stays current.

Run: python test/check_config_example.py           (check; exit 1 when a key is missing)
     python test/check_config_example.py --list    (every schema path and where the example has it)
"""
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE = ROOT / "router" / "config.example.yaml"
ITEM = "[]"   # path segment for the items of a list

# schema path -> why the example does not show it
EXEMPT = {
    "router.cloud.providers.*.budget_month_chf": "old name of budget_month (ADR-0105, cost_keys.PROVIDER_ALIASES); the example "
                                                 "shows the current name only",
    "models.*.price_chf_per_m": "old name of price_per_m (ADR-0105, cost_keys.MODEL_ALIASES); the example shows the current "
                                "name only",
}

_PLAIN_KEY = r"[A-Za-z0-9_][\w.:/+-]*?"
LINE_KEY = re.compile(rf"""(?P<key>"[^"\n]*"|'[^'\n]*'|{_PLAIN_KEY})\s*:(?=\s|$)(?P<rest>.*)""")
FLOW_TOKEN = re.compile(rf"""(?P<qkey>"[^"]*"|'[^']*')\s*:(?=[\s{{\[]|$)
                            |(?P<quoted>"[^"]*"|'[^']*')
                            |(?P<key>{_PLAIN_KEY})\s*:(?=[\s{{\[]|$)
                            |(?P<bracket>[{{}}\[\],])""", re.X)


def display(path):
    """('roles', '*', 'tiers', '[]', 'model') -> 'roles.*.tiers[].model'."""
    return ".".join(path).replace("." + ITEM, ITEM)


def schema_paths(schema, prefix=()):
    """Leaf paths of a schema as tuples, in schema order."""
    out = []
    for key, sub in schema.items():
        path = prefix + (key,)
        if isinstance(sub, dict) and sub:
            out += schema_paths(sub, path)
        elif isinstance(sub, list) and sub:
            out += schema_paths(sub[0], path + (ITEM,))
        else:
            out.append(path)
    return out


def real_paths(tree, prefix=()):
    """Every key path (inner and leaf) of the parsed YAML, list items under ITEM."""
    out = set()
    if isinstance(tree, dict):
        for key, value in tree.items():
            path = prefix + (str(key),)
            out.add(path)
            out |= real_paths(value, path)
    elif isinstance(tree, list):
        for item in tree:
            if isinstance(item, (dict, list)):
                out |= real_paths(item, prefix + (ITEM,))
    return out


def _unquote(key):
    return key[1:-1] if key[:1] in "\"'" and key[-1:] == key[:1] else key


def flow_keys(text):
    """Relative key paths of the flow collection at the start of `text` (`{a: 1, b: {c: [x]}, d: [{e: 2}]}` -> a, b, b.c,
    d, d.[].e). Tolerant: quoted strings are skipped whole, a key only counts right after `{` or `,`, and scanning ends
    where the outermost bracket closes (a trailing comment is not read)."""
    paths, stack, expect_key = set(), [], False
    for m in FLOW_TOKEN.finditer(text):
        bracket = m.group("bracket")
        top = stack[-1] if stack else None
        if bracket in ("{", "["):
            into = () if top is None else top["into"] + ((top["last"],) if top["kind"] == "{" and top["last"] else (ITEM,))
            stack.append({"kind": bracket, "into": into, "last": None})
            expect_key = bracket == "{"
        elif bracket in ("}", "]"):
            if stack:
                stack.pop()
            if not stack:
                break
            expect_key = False
        elif bracket == ",":
            expect_key = top is not None and top["kind"] == "{"
        elif m.group("quoted") or top is None:
            expect_key = False
        elif expect_key and top["kind"] == "{":
            key = _unquote(m.group("qkey") or m.group("key"))
            paths.add(top["into"] + (key,))
            top["last"], expect_key = key, False
    return paths


def uncomment(line):
    """(line as an editor's uncomment leaves it, True if it was a comment): '#' and one following space removed,
    repeated while the line still starts with '#'."""
    commented = False
    while line.lstrip().startswith("#"):
        h = line.index("#")
        rest = line[h + 1:]
        line = line[:h] + (rest[1:] if rest.startswith(" ") else rest)
        commented = True
    return line, commented


def commented_paths(text):
    """Key paths of the commented keys of the example, by indentation (see the module docstring)."""
    out = set()
    stack = []   # open keys above the current line: (column, path, commented)
    for raw in text.splitlines():
        line, commented = uncomment(raw.rstrip())
        content = line.lstrip()
        if not content:
            continue
        column = len(line) - len(content)
        if not commented:
            stack = [entry for entry in stack if not entry[2]]   # YAML ignores comments: a real key nests under real keys
        item = False
        while content.startswith("- ") or content == "-":
            stack = [entry for entry in stack if entry[0] <= column]
            parent = stack[-1][1] if stack else ()
            stack.append((column + 1, parent + (ITEM,), commented))
            column += 2
            content = content[2:].lstrip()
            item = True
        m = LINE_KEY.match(content)
        if not m:
            if item and commented and content[:1] in "{[":
                out |= {stack[-1][1] + p for p in flow_keys(content)}
            continue
        stack = [entry for entry in stack if entry[0] < column]
        path = (stack[-1][1] if stack else ()) + (_unquote(m.group("key")),)
        stack.append((column, path, commented))
        if commented:
            out.add(path)
            rest = m.group("rest").strip()
            if rest[:1] in "{[":
                out |= {path + p for p in flow_keys(rest)}
    return out


def covers(pattern, path):
    return len(pattern) == len(path) and all(p in ("*", q) for p, q in zip(pattern, path, strict=True))


def check(schema, text, exempt):
    """(rows, missing, stale) for a schema, the example's text and the exemptions.
    rows: (display path, status, reason) for every schema leaf; status 'real', 'commented', 'exempt' or 'missing', the
    reason only for 'exempt'. missing: the display paths with status 'missing'. stale: one line per exemption that no
    longer names a schema path or names a key the example shows."""
    real = real_paths(yaml.safe_load(text) or {})
    commented = commented_paths(text) - real
    rows, leaves = [], schema_paths(schema)
    for path in leaves:
        name = display(path)
        if any(covers(path, p) for p in real):
            rows.append((name, "real", ""))
        elif any(covers(path, p) for p in commented):
            rows.append((name, "commented", ""))
        elif name in exempt:
            rows.append((name, "exempt", exempt[name]))
        else:
            rows.append((name, "missing", ""))
    shown = {name for name, status, _ in rows if status in ("real", "commented")}
    known = {display(path) for path in leaves}
    stale = []
    for name in sorted(exempt):
        if name not in known:
            stale.append(f"EXEMPT names {name}, which the schema no longer has - remove the exemption")
        elif name in shown:
            stale.append(f"EXEMPT names {name}, but the example shows it - remove the exemption")
    return rows, [name for name, status, _ in rows if status == "missing"], stale


def load_schema():
    sys.path.insert(0, str(ROOT / "router"))
    from skirnir_router.config import SCHEMA
    return SCHEMA


def main(argv):
    rows, missing, stale = check(load_schema(), EXAMPLE.read_text(encoding="utf-8"), EXEMPT)
    if "--list" in argv:
        for name, status, reason in rows:
            print(f"{status:9s} {name}" + (f"  ({reason})" if reason else ""))
    if missing:
        print(f"{EXAMPLE.relative_to(ROOT).as_posix()} lacks {len(missing)} key(s) of SCHEMA (router/skirnir_router/config.py):")
        for name in missing:
            print(f"  {name}")
        print("Next step: add each key to router/config.example.yaml in its section, commented with its default "
              "(`# key: value   # what it does`), or, if it must not appear there, to EXEMPT in test/check_config_example.py "
              "with the reason.")
    for line in stale:
        print(line)
    if not missing and not stale:
        counts = {s: sum(1 for _, status, _ in rows if status == s) for s in ("real", "commented", "exempt")}
        print(f"Config example ok: {len(rows)} schema keys ({counts['real']} real, {counts['commented']} commented, "
              f"{counts['exempt']} exempt)")
    return 1 if missing or stale else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
