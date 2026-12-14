"""Self-test for test/check_config_example.py (ADR-0203): which schema keys the example covers, on synthetic snippets.

Real and commented keys, wrong nesting, wildcards (also below an empty section), list items, flow mappings in comments,
a comment inside a commented block, keys named only in prose, exemptions and stale exemptions; then the repository's
own schema and example. Runs without router and network."""
import contextlib
import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check_config_example as cce  # noqa: E402

failures = []


def expect(label, got, wanted):
    ok = got == wanted
    print(("PASS " if ok else "FAIL ") + label + ("" if ok else f"  got {got!r}, wanted {wanted!r}"))
    if not ok:
        failures.append(label)


def statuses(schema, text, exempt=None):
    rows, _, _ = cce.check(schema, text, exempt or {})
    return {name: status for name, status, _ in rows}


SCHEMA = {"a": {"x": None, "y": None, "deep": {"z": None}}, "b": None}
expect("a real key at every path is covered",
       statuses(SCHEMA, "a:\n  x: 1\n  y: 2\n  deep:\n    z: 3\nb: 4\n"),
       {"a.x": "real", "a.y": "real", "a.deep.z": "real", "b": "real"})
expect("commented keys count at the nesting their uncommented indentation gives",
       statuses(SCHEMA, "a:\n  x: 1\n  # y: 2\n  # deep:\n  #   z: 3\n# b: 4\n"),
       {"a.x": "real", "a.y": "commented", "a.deep.z": "commented", "b": "commented"})
expect("a commented key at the wrong nesting does not count",
       statuses(SCHEMA, "a:\n  x: 1\n  deep:\n    z: 3\n    # y: 2\nb: 4\n")["a.y"], "missing")
rows, missing, stale = cce.check(SCHEMA, "a:\n  x: 1\nb: 4\n", {})
expect("missing keys are reported in schema order", missing, ["a.y", "a.deep.z"])
expect("no stale exemption without exemptions", stale, [])
expect("a real key after a commented block nests under the real parent",
       statuses({"a": {"b": {"c": None}, "d": None}}, "a:\n  # b:\n  #   c: 1\n  d: 2\n"),
       {"a.b.c": "commented", "a.d": "real"})
expect("a real key ends the commented keys above it as parents",
       statuses({"a": {"b": {"c": None}, "c": None, "d": None}}, "a:\n  # b:\n    d: 1\n    # c: 2\n"),
       {"a.b.c": "missing", "a.c": "commented", "a.d": "real"})

WILD = {"nodes": {"*": {"ollama": None, "weight": None}}}
expect("a wildcard path is covered by any entry that has the key",
       statuses(WILD, "nodes:\n  node-a: {ollama: http://127.0.0.1:11434}\n  node-b:\n    # weight: 1\n"),
       {"nodes.*.ollama": "real", "nodes.*.weight": "commented"})
expect("an empty section is covered by a commented sample entry below it",
       statuses(WILD, "nodes: {}   # entries like these:\n#   node-a:\n#     ollama: http://127.0.0.1:11434\n#     weight: 1\n"),
       {"nodes.*.ollama": "commented", "nodes.*.weight": "commented"})
expect("an empty section without a sample leaves its keys missing",
       statuses(WILD, "nodes: {}\n"), {"nodes.*.ollama": "missing", "nodes.*.weight": "missing"})

LIST = {"roles": {"*": {"tiers": [{"model": None, "num_ctx": None, "busy_ok": None}]}}}
expect("list items count under their list, real and commented",
       statuses(LIST, "roles:\n  r:\n    tiers:\n      - {model: m, num_ctx: 8192}\n  # s:\n  #   tiers:\n"
                      "  #     - model: m\n  #       busy_ok: true\n"),
       {"roles.*.tiers[].model": "real", "roles.*.tiers[].num_ctx": "real", "roles.*.tiers[].busy_ok": "commented"})

FLOW = {"r": {"options": {"temperature": None, "top_k": None}, "canary": {"model": None, "percent": None}}}
expect("a flow mapping in a comment contributes its keys",
       statuses(FLOW, "r:\n  # options: { temperature: 0, top_k: 40 }   # trailing: percent: 5\n"
                      "  # canary: {model: \"m: x\", percent: 5}\n"),
       {"r.options.temperature": "commented", "r.options.top_k": "commented", "r.canary.model": "commented",
        "r.canary.percent": "commented"})
expect("text inside quotes in a flow mapping is no key", cce.flow_keys('{a: "b: c", d: [{e: 1}]} # f: 2'),
       {("a",), ("d",), ("d", cce.ITEM, "e")})

NESTED = {"s": {"*": {"timeout_s": None, "first_audio_s": None}}}
expect("a comment inside a commented block keeps its nesting",
       statuses(NESTED, "# s:\n#   tts:\n#     # timeout_s: 30   # one request; first_audio_s: 3\n"),
       {"s.*.timeout_s": "commented", "s.*.first_audio_s": "missing"})
expect("a key named only in prose does not count",
       statuses({"a": {"x": None}}, "a: {}\n  # Set x: 1 for more.\n"), {"a.x": "missing"})

EXEMPT = {"a.y": "old name of a.x (synthetic)", "a.gone": "removed key (synthetic)", "a.x": "shown anyway (synthetic)"}
rows, missing, stale = cce.check({"a": {"x": None, "y": None}}, "a:\n  x: 1\n", EXEMPT)
expect("an exempted key is not missing", (missing, {n: (s, r) for n, s, r in rows}["a.y"]),
       ([], ("exempt", "old name of a.x (synthetic)")))
expect("an exemption the schema lacks and one the example shows are stale",
       stale, ["EXEMPT names a.gone, which the schema no longer has - remove the exemption",
               "EXEMPT names a.x, but the example shows it - remove the exemption"])

rows, missing, stale = cce.check(cce.load_schema(), cce.EXAMPLE.read_text(encoding="utf-8"), cce.EXEMPT)
expect("the repository's example covers every schema key", missing, [])
expect("the repository's exemptions are current", stale, [])
expect("every exemption has a reason", all(reason.strip() for reason in cce.EXEMPT.values()), True)
with contextlib.redirect_stdout(io.StringIO()) as out:
    code = cce.main(["--list"])
expect("main exits 0 for the repository and lists every key", (code, out.getvalue().count("\n") - 1), (0, len(rows)))

print(f"{len(failures)} failure(s)")
sys.exit(1 if failures else 0)
