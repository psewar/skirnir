"""Does a structured answer match the format its request asked for (ADR-0171)?

A request with `format: "json"` or a JSON Schema (`format: {...}`, from `/v1` `response_format`) asks for JSON. `verdict`
says whether the answer text certainly fails that: not JSON at all, or JSON that breaks a rule of the schema this module
knows. A rule it does not know (`pattern`, `format`, `$ref`, `not`, ...) is not judged, so a schema it cannot read never
fails an answer: only certain mismatches count. The walk is bounded in depth and steps, so a client's schema cannot make
the check expensive; past the bounds the answer is not judged.
"""

import json
import math

JSON = "json"
MAX_DEPTH = 32         # schema and value nesting the walk follows
MAX_STEPS = 10_000     # schema/value pairs the walk visits per answer
MAX_TEXT = 4 << 20     # characters of answer text it parses

OK, MISMATCH, UNKNOWN = "ok", "mismatch", "unknown"

_TYPES = {
    "null": lambda v: v is None,
    "boolean": lambda v: isinstance(v, bool),
    "integer": lambda v: (isinstance(v, int) and not isinstance(v, bool)) or (isinstance(v, float) and v.is_integer()),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "string": lambda v: isinstance(v, str),
    "array": lambda v: isinstance(v, list),
    "object": lambda v: isinstance(v, dict),
}


def asks_for_json(fmt):
    """The request's `format` asks for JSON: "json" or a schema object."""
    return fmt == JSON or isinstance(fmt, dict)


def _no_constant(name):
    raise ValueError(name)  # exception-ok: json.loads offers NaN/Infinity only through this hook, and JSON has neither


def parse(text):
    """(True, value) for answer text that is JSON, (False, None) for text that is not, None when it is too long to judge."""
    if len(text) > MAX_TEXT:
        return None
    try:
        return True, json.loads(text, parse_constant=_no_constant)
    except (ValueError, RecursionError):  # exception-ok: the model's answer text is untrusted JSON; parsing is the check
        return False, None


def verdict(fmt, text):
    """OK, MISMATCH or UNKNOWN for answer `text` against the request's `format` (asks_for_json is true)."""
    parsed = parse(text)
    if parsed is None:
        return UNKNOWN
    is_json, value = parsed
    if not is_json:
        return MISMATCH
    if not isinstance(fmt, dict):
        return OK
    walk = _Walk()
    found = walk.check(value, fmt, 0)
    return UNKNOWN if walk.exhausted else (MISMATCH if found else OK)


def _number(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _count(x):
    return isinstance(x, int) and not isinstance(x, bool) and x >= 0


def _equal(a, b):
    """JSON equality: 1 == 1.0, but true is not 1."""
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_equal(x, y) for x, y in zip(a, b, strict=True))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_equal(a[k], b[k]) for k in a)
    return a == b


class _Walk:
    """One bounded check of a value against a schema. `exhausted` once a bound was reached: the result is then unknown."""

    def __init__(self):
        self.steps = 0
        self.exhausted = False

    def check(self, value, schema, depth):
        """True when `value` certainly breaks `schema`. Unknown keywords and malformed rules are not judged."""
        if self.exhausted:
            return False
        self.steps += 1
        if self.steps > MAX_STEPS or depth > MAX_DEPTH:
            self.exhausted = True
            return False
        if schema is False:
            return True
        if not isinstance(schema, dict) or "$ref" in schema:
            return False   # true, a reference or no schema: nothing this check can hold the value to
        return (self._type(value, schema) or self._const(value, schema) or self._number(value, schema)
                or self._string(value, schema) or self._array(value, schema, depth)
                or self._object(value, schema, depth) or self._combined(value, schema, depth))

    @staticmethod
    def _type(value, schema):
        wanted = schema.get("type")
        names = [wanted] if isinstance(wanted, str) else wanted
        if not isinstance(names, list) or not names or not all(n in _TYPES for n in names):
            return False
        return not any(_TYPES[n](value) for n in names)

    @staticmethod
    def _const(value, schema):
        if "const" in schema and not _equal(value, schema["const"]):
            return True
        options = schema.get("enum")
        return isinstance(options, list) and bool(options) and not any(_equal(value, o) for o in options)

    @staticmethod
    def _number(value, schema):
        if not _TYPES["number"](value):
            return False
        bounds = (("minimum", lambda v, b: v < b), ("maximum", lambda v, b: v > b),
                  ("exclusiveMinimum", lambda v, b: v <= b), ("exclusiveMaximum", lambda v, b: v >= b))
        return any(_number(schema.get(k)) and broken(value, schema[k]) for k, broken in bounds)

    @staticmethod
    def _string(value, schema):
        if not isinstance(value, str):
            return False
        low, high = schema.get("minLength"), schema.get("maxLength")
        return (_count(low) and len(value) < low) or (_count(high) and len(value) > high)

    def _array(self, value, schema, depth):
        if not isinstance(value, list):
            return False
        low, high = schema.get("minItems"), schema.get("maxItems")
        if (_count(low) and len(value) < low) or (_count(high) and len(value) > high):
            return True
        items = schema.get("items")
        if isinstance(items, (dict, bool)):
            return any(self.check(v, items, depth + 1) for v in value)
        return False

    def _object(self, value, schema, depth):
        if not isinstance(value, dict):
            return False
        required = schema.get("required")
        if isinstance(required, list) and any(isinstance(k, str) and k not in value for k in required):
            return True
        props = schema.get("properties")
        props = props if isinstance(props, dict) else {}
        for key, sub in props.items():
            if key in value and self.check(value[key], sub, depth + 1):
                return True
        extra = schema.get("additionalProperties")
        if isinstance(extra, (dict, bool)):
            return any(self.check(v, extra, depth + 1) for k, v in value.items() if k not in props)
        return False

    def _combined(self, value, schema, depth):
        for key in ("anyOf", "oneOf"):   # oneOf is held to anyOf: more than one match is not judged
            options = schema.get(key)
            if isinstance(options, list) and options and all(self.check(value, o, depth + 1) for o in options):
                return True
        parts = schema.get("allOf")
        return isinstance(parts, list) and any(self.check(value, p, depth + 1) for p in parts)
