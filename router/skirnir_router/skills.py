"""Validation of a proposed skill (ADR-0199): one SKILL.md in the Agent Skills format, accepted only as a strict subset.

A proposal is refused with the first rule it breaks, never repaired: what a reviewer approves must be byte for byte
what readers receive (ADR-0198). The front matter is read with PyYAML (a router dependency) after its token stream was
checked, so it means the same here as in a client's YAML parser, and nesting and expansion stay bounded.
Functions return their value or a Problem (outcome.py).
"""
import hashlib
import re
import unicodedata
from dataclasses import dataclass

import yaml

from .outcome import Problem, failed, invalid

FRONT_MATTER_MAX_BYTES = 4096
NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
FIELDS = ("name", "description", "license", "compatibility", "metadata")
LIMITS = {"name": 64, "description": 1024, "license": 500, "compatibility": 500}   # characters
METADATA_MAX = 32
METADATA_KEY_MAX = 64
# Unicode categories a reviewer cannot see or that reorder text: control (LF and tab are allowed), format (zero-width,
# bidirectional overrides and isolates, tag characters, soft hyphen, BOM), surrogate, private use, unassigned, and the
# line and paragraph separators some viewers break on and others do not.
HIDDEN = frozenset(("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"))
# Code points Unicode marks Default_Ignorable_Code_Point (DerivedCoreProperties.txt) outside the categories above, so
# also invisible: combining grapheme joiner, Hangul fillers, Khmer inherent vowels, Mongolian variation selectors,
# variation selectors (they can carry arbitrary bytes behind a visible character), plus the blank Braille pattern.
INVISIBLE = ((0x034F, 0x034F), (0x115F, 0x1160), (0x17B4, 0x17B5), (0x180B, 0x180D), (0x180F, 0x180F),
             (0x2800, 0x2800), (0x3164, 0x3164), (0xFE00, 0xFE0F), (0xFFA0, 0xFFA0), (0xE0100, 0xE01EF))
# A plain (unquoted) scalar that a YAML 1.1 or 1.2 parser other than PyYAML may resolve to a boolean, null or number:
# PyYAML reads `y`, `1e3` or `0o17` as text, go-yaml v2 reads `y` as true, YAML 1.2 parsers read `1e3` as a number.
AMBIGUOUS = re.compile(r"y|n|yes|no|on|off|true|false|null|~|[-+]?(?:[0-9][0-9_]*|0o[0-7]+|0x[0-9a-f]+|0b[01]+)"
                       r"|[-+]?(?:\.[0-9]+|[0-9][0-9_]*(?:\.[0-9_]*)?)(?:e[-+]?[0-9]+)?|[-+]?\.(?:inf|nan)"
                       r"|[0-9]+(?::[0-5]?[0-9])+", re.IGNORECASE)
STRING = "tag:yaml.org,2002:str"
# Token types of the block YAML subset; anything else (anchors, aliases, tags, directives, further documents, flow
# collections, sequences) is refused before the node tree is built.
TOKENS = frozenset((yaml.StreamStartToken, yaml.StreamEndToken, yaml.BlockMappingStartToken, yaml.BlockEndToken,
                    yaml.KeyToken, yaml.ValueToken, yaml.ScalarToken))
YAML_INVALID = invalid("skill front matter is not valid YAML")
ALLOWED_TOOLS = invalid("skill front matter key allowed-tools is refused: a shared skill cannot pre-approve tools in "
                        "another client")


def too_large(limit):
    return Problem(413, f"skill exceeds skill_max_bytes ({limit} bytes of UTF-8)")


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    content: str     # the whole SKILL.md as proposed
    digest: str      # sha256 hex of its UTF-8 bytes
    size: int        # its UTF-8 bytes


def parse(content, max_bytes):
    """The Skill this SKILL.md text describes, or a Problem naming the first rule it breaks (400, 413 for size)."""
    if not isinstance(content, str) or not content:
        return invalid("skill content must be the nonempty text of one SKILL.md")
    if re.search("[\ud800-\udfff]", content):   # JSON can escape a lone surrogate; it is no UTF-8 text
        return invalid("skill must be valid Unicode text")
    data = content.encode("utf-8")
    if len(data) > max_bytes:
        return too_large(max_bytes)
    if failed(problem := characters(content)):
        return problem
    if not content.startswith("---\n"):
        return invalid("skill must start with a front matter line ---")
    end = content.find("\n---\n", 3)
    if end < 0:
        return invalid("skill front matter must end with a line --- followed by the body")
    front, body = content[4:end + 1], content[end + 5:]
    if len(front.encode("utf-8")) > FRONT_MATTER_MAX_BYTES:
        return invalid(f"skill front matter exceeds {FRONT_MATTER_MAX_BYTES} bytes")
    if not body.strip():
        return invalid("skill body is empty: Markdown instructions must follow the front matter")
    fields = front_matter(front)
    if failed(fields):
        return fields
    return Skill(fields["name"], fields["description"], content, hashlib.sha256(data).hexdigest(), len(data))


def hidden(char):
    """True for a character a reviewer cannot see or that reorders text (LF and tab are visible layout)."""
    if char in "\n\t":
        return False
    code = ord(char)
    return unicodedata.category(char) in HIDDEN or any(low <= code <= high for low, high in INVISIBLE)


def characters(content):
    """None, or a Problem for CR or a hidden character, naming its line."""
    for number, line in enumerate(content.split("\n"), 1):
        if "\r" in line:
            return invalid(f"skill line ends must be LF, not CR or CRLF (line {number})")
        for char in line:
            if hidden(char):
                return invalid(f"skill contains a control, invisible, bidirectional, private-use or unassigned character "
                               f"(line {number}, U+{ord(char):04X})")
    return None


def decoded(node, where):
    """None, or a Problem when a scalar's value as parsed breaks the character rule or is ambiguous between parsers.
    A double-quoted scalar decodes escapes (\\u202E, \\x1b, \\U000E0041), so the raw text passing says nothing about
    the value a reader's parser returns; the value is checked again here."""
    for char in node.value:
        if hidden(char) or char == "\r":
            return invalid(f"skill {where} contains a control, invisible, bidirectional, private-use or unassigned "
                           f"character after YAML escapes (U+{ord(char):04X})")
    if node.style is None and AMBIGUOUS.fullmatch(node.value):
        return invalid(f"skill {where} {node.value[:32]!r} reads as a boolean, number or null in some YAML parsers; "
                       f"write it in quotes")
    return None


def tokens(front):
    """The front matter's YAML token types, or YAML_INVALID. The scanner is iterative, so any input is bounded work."""
    try:
        return [type(token) for token in yaml.scan(front, Loader=yaml.SafeLoader)]
    except yaml.YAMLError:  # exception-ok: untrusted text is valid YAML only if it scans; there is no check beforehand
        return YAML_INVALID


def compose(front):
    """The front matter's node tree, or YAML_INVALID. Called only after tokens() allowed the stream."""
    try:
        return yaml.compose(front, Loader=yaml.SafeLoader)
    except yaml.YAMLError:  # exception-ok: as in tokens(); composing resolves what scanning alone does not (keys)
        return YAML_INVALID


def front_matter(front):
    """{field: value} of the front matter, or a Problem."""
    kinds = tokens(front)
    if failed(kinds):
        return kinds
    depth = 0
    for kind in kinds:
        if kind not in TOKENS:
            return invalid("skill front matter must be plain block YAML: no anchors, aliases, tags, directives, "
                           "further documents, lists or flow collections")
        depth += 1 if kind is yaml.BlockMappingStartToken else -1 if kind is yaml.BlockEndToken else 0
        if depth > 2:
            return invalid("skill front matter nests deeper than metadata allows")
    root = compose(front)
    if failed(root):
        return root
    if not isinstance(root, yaml.MappingNode):
        return invalid("skill front matter must be a mapping with name and description")
    pairs = mapping(root, "front matter")
    if failed(pairs):
        return pairs
    result = {}
    for key, node in pairs:
        if key == "allowed-tools":
            return ALLOWED_TOOLS
        if key not in FIELDS:
            return invalid(f"skill front matter key {key[:64]!r} is not accepted (accepted: {', '.join(FIELDS)})")
        value = metadata(node) if key == "metadata" else scalar(node, key)
        if failed(value):
            return value
        result[key] = value
    for key in ("name", "description"):
        if key not in result:
            return invalid(f"skill front matter needs {key}")
    if not NAME.fullmatch(result["name"]):
        return invalid("skill name must be 1 to 64 lowercase letters, digits and single hyphens, not at the start or end")
    if not result["description"].strip():
        return invalid("skill description must not be blank")
    return result


def mapping(node, where):
    """[(key, value node)] of a mapping node with distinct string keys, or a Problem. PyYAML would keep the last of two
    equal keys while other parsers keep the first; refusing them leaves no doubt which one a reader sees."""
    pairs, seen = [], set()
    for key_node, value_node in node.value:
        if not (isinstance(key_node, yaml.ScalarNode) and key_node.tag == STRING):
            return invalid(f"skill {where} keys must be strings")
        if failed(problem := decoded(key_node, f"{where} key")):
            return problem
        if key_node.value in seen:
            return invalid(f"skill {where} repeats the key {key_node.value[:64]!r}")
        seen.add(key_node.value)
        pairs.append((key_node.value, value_node))
    return pairs


def scalar(node, key):
    """The string value of a field within its length limit, or a Problem. YAML's own resolution decides first (yes, 12
    or a date are no strings); a plain value another parser could resolve differently must be quoted (decoded)."""
    if not (isinstance(node, yaml.ScalarNode) and node.tag == STRING):
        return invalid(f"skill {key} must be a string")
    if failed(problem := decoded(node, key)):
        return problem
    if not 1 <= len(node.value) <= LIMITS[key]:
        return invalid(f"skill {key} must have 1 to {LIMITS[key]} characters")
    return node.value


def metadata(node):
    """{key: value} of string pairs, at most METADATA_MAX, or a Problem."""
    if not isinstance(node, yaml.MappingNode):
        return invalid("skill metadata must be a mapping of strings")
    pairs = mapping(node, "metadata")
    if failed(pairs):
        return pairs
    if len(pairs) > METADATA_MAX:
        return invalid(f"skill metadata has more than {METADATA_MAX} entries")
    result = {}
    for key, value in pairs:
        if not 1 <= len(key) <= METADATA_KEY_MAX:
            return invalid(f"skill metadata keys must have 1 to {METADATA_KEY_MAX} characters")
        if not (isinstance(value, yaml.ScalarNode) and value.tag == STRING):
            return invalid("skill metadata values must be strings")
        if failed(problem := decoded(value, "metadata value")):
            return problem
        result[key] = value.value
    return result
