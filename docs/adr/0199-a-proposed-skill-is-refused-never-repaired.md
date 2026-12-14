---
status: proposed
date: 2026-12-14
decision-makers: maintainer
---

# A proposed skill is refused, never repaired

> Threat: TM-10. Part of the skills scope of [ADR-0198](0198-agents-share-reviewed-skills-through-a-skills-scope.md).
> Format: the Agent Skills specification (agentskills.io/specification). Router 0.70.0.

## Context and Problem Statement

A reviewer approves a skill by reading it; every reader's agent then follows it. That only works if the reviewer sees
what the agents will see. Several things break this for text from an untrusted writer:

* Invisible and direction-changing characters (zero-width characters, bidirectional overrides and isolates, Unicode
  tag characters) hide or reorder instructions: a reviewer reads one text, a model reads another.
* YAML is rich: anchors and aliases can expand without bound, tags construct other types, and duplicate keys are
  resolved differently by different parsers (one shows the first value, another uses the last).
* The format lets a skill pre-approve tools (`allowed-tools`, experimental in the specification) and bundle executable
  files (`scripts/`).
* Silent repair (dropping characters, normalising line ends, ignoring unknown keys) means a reviewer approves something
  the proposer did not send, and the proposer never learns what changed.

## Decision Drivers

* What a reviewer approves is byte for byte what readers receive.
* Refuse with a fixed reason the proposer can act on; never sanitise silently (AGENTS.md).
* The front matter means the same in the router as in a client's YAML parser.
* A shared skill grants no permission in another client.
* Bounded work for any input; no parser recursion or expansion an attacker controls.
* Follow the published format where it is clear; be stricter only with a stated reason.

## Considered Options

1. **Sanitise:** strip invisible characters, convert CRLF, drop unknown keys and `allowed-tools`. Rejected: the stored
   text differs from the proposal, and a reviewer cannot see what was removed.
2. **Accept any valid Agent Skills document**, including bundles and `allowed-tools`. Rejected: executable payloads and
   tool pre-approval would travel from one agent to every other.
3. **Chosen: accept a strict, documented subset and refuse everything else** with a reason.
4. **Own front matter parser for a YAML subset.** Rejected: a parser that reads values differently from the clients'
   YAML parsers is exactly the ambiguity this decision removes. The router uses PyYAML (a router dependency already)
   on a token stream it checked first.

## Decision Outcome

Chosen option 3. A proposal is the text of one `SKILL.md`. It is accepted only if all of this holds, else refused with
the first rule it breaks (400; 413 for size; 403 for the content filter):

**Size and characters**

* UTF-8 text of at most `skill_max_bytes` (scope setting, default 16384, at most 65536); the specification recommends
  a body below 5000 tokens.
* Line ends are LF. CR is refused, also as CRLF.
* No character of the Unicode categories control (except LF and tab), format (`Cf`: zero-width, bidirectional, tag
  characters, soft hyphen, BOM), surrogate, private use or unassigned, and no line or paragraph separator (`Zl`, `Zp`).
  Also none of the default-ignorable code points outside these categories (combining grapheme joiner, Hangul fillers,
  Khmer inherent vowels, Mongolian and other variation selectors, which can carry arbitrary bytes behind a visible
  character) and no blank Braille pattern. The reason names the line.
* The memory content filter: no secrets, e-mail addresses, private network addresses (unless the proposer's grant has
  `allow_private_addresses`) or configured `deny_terms` (403, as for facts).

**Structure**

* The text starts with a line `---`, the front matter ends at the next line `---`, and a nonempty Markdown body
  follows. The front matter is at most 4096 bytes.

**Front matter**

* Plain block YAML only: no anchors, aliases, tags, directives, further documents, flow collections or sequences.
  This is checked on PyYAML's token stream before the node tree is built, so nesting and expansion stay bounded.
* A mapping of the keys below, each at most once; values are strings in YAML's own sense (`yes`, `12` or a date are not
  strings and are refused). A plain (unquoted) value that another YAML 1.1 or 1.2 parser may read as a boolean, null or
  number although PyYAML reads text (`y`, `n`, `1e3`, `0o17`) is refused too; quoted, it is accepted.
* Every key and value is checked again as parsed: a double-quoted scalar decodes escapes (`‮`, `\x1b`,
  `\U000E0041`), so the character rules above apply to the decoded value as well as to the raw text.
  * `name` (required): 1 to 64 characters, lowercase letters, digits and single hyphens, not at the start or end
    (specification). It is the skill's identity in the scope.
  * `description` (required): 1 to 1024 characters (specification).
  * `license`, `compatibility` (optional): 1 to 500 characters.
  * `metadata` (optional): a mapping of at most 32 string keys (1 to 64 characters) to string values.
* `allowed-tools` is refused: a shared skill cannot pre-approve tools in another client; each client keeps its own
  confirmation.
* Any other key is refused, so a field a later version of the format adds is accepted only after a decision here.

**One file**

* Only `SKILL.md` itself. The format's optional `scripts/` (executable code), `references/` and `assets/` are not
  accepted: a reviewer would have to review executables, and agents would run them. A skill may describe commands in
  its text; running them stays with each client's own tool confirmation.

### Consequences

* Good, because the reviewer's text, the stored text and the served text are identical, and the digest proves it.
* Good, because the common hiding techniques for instructions (invisible and bidirectional characters, tag-character
  smuggling, duplicate keys, YAML expansion) are refused before a reviewer sees anything.
* Good, because a refusal says which rule failed; an agent can correct and propose again.
* Bad, because valid skills from elsewhere may be refused: CRLF files, emoji sequences with a zero-width joiner or a
  variation selector (many emoji carry U+FE0F), characters newer than the router's Unicode tables, folded descriptions
  with tags, unquoted values such as `n` or `1e3`, `allowed-tools`, bundled files.
* Bad, because visible text can still instruct harm; only the reviewer stands between it and the readers.
* Bad, because look-alike letters from other scripts (a Cyrillic `а` for a Latin `a`) are visible characters and pass;
  a reviewer can be misled by a command or domain that only looks familiar.
* Neutral, because a later change of the format (a new key) needs a new decision before the router accepts it.

### Confirmation

`test/selftest_memory_skills.py` checks the accepted minimal and full skills and each refusal above: missing or
unterminated front matter, CR, each character class and default-ignorable range, the same characters behind YAML
escapes in values and keys, size limits, every key rule (duplicates, types, ambiguous plain values, lengths, unknown
keys, `allowed-tools`), YAML anchors, aliases, tags and flow collections, an empty body, and the content filter through
the HTTP API. `tools/memory_review.py` shows any such character as `<U+XXXX>` instead of sending it to the terminal.
