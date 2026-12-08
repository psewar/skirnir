"""Does a structured answer match the format its request asked for (ADR-0171)?

A request with `format: "json"` or a JSON Schema (`format: {...}`, from `/v1` `response_format`) asks for JSON. `verdict`
says whether the answer text certainly fails that: not JSON at all, or JSON that breaks a rule of the schema this module
knows. A rule it does not know (`pattern`, `format`, `$ref`, `not`, ...) is not judged, so a schema it cannot read never
fails an answer: only certain mismatches count. Nor is a numeric bound that is no number a float holds (an integer
beyond the float range, router 0.62.1). Where a keyword it does not judge changes what a known rule covers, the
known rule follows that: `items` beside `prefixItems` covers only the elements after the prefix, `additionalProperties`
beside `patternProperties` is not judged, and OpenAPI's `nullable: true` lets null pass. The work is bounded: nesting
depth, steps (every schema/value pair visited, rule entry read and value compared counts) and text length. Past a bound,
and for JSON the parser cannot read in full (nesting deeper than it follows, an integer longer than Python converts, a
number past the float range), the answer is not judged.
"""

import json
import sys

from . import values

JSON = "json"
MAX_DEPTH = 32         # schema and value nesting the walk follows, also inside const/enum values
MAX_STEPS = 20_000     # work per answer: schema/value pairs visited, rule entries read, values compared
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


class _Integers:
    """json.loads hook for integer literals. One with more digits than Python converts (sys.get_int_max_str_digits) is
    noted as `too_long` instead of failing the parse: it is JSON, only no value the check can hold to a rule."""

    def __init__(self):
        self.limit = sys.get_int_max_str_digits()   # 0: no limit
        self.too_long = False

    def __call__(self, text):
        if self.limit and len(text.lstrip("-")) > self.limit:
            self.too_long = True
            return 0
        return int(text)


def parse(text):
    """(True, value) for answer text that is JSON, (False, None) for text that is not, None when it is not judged: too
    long, nested deeper than the parser follows, or with an integer longer than Python converts."""
    if len(text) > MAX_TEXT:
        return None
    integers = _Integers()
    try:
        value = json.loads(text, parse_constant=_no_constant, parse_int=integers)
    except RecursionError:  # exception-ok: nesting deeper than the parser follows; the text may be JSON, so not judged
        return None
    except ValueError:  # exception-ok: the model's answer text is untrusted JSON; parsing is the check
        return False, None
    return None if integers.too_long else (True, value)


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
    return UNKNOWN if walk.unjudged else (MISMATCH if found else OK)


def _number(x):
    return values.finite(x)   # a bound beyond the float range is not judged


def _count(x):
    return isinstance(x, int) and not isinstance(x, bool) and x >= 0


class _Walk:
    """One bounded check of a value against a schema. `unjudged` once the walk reached a bound (depth, steps) or a number
    past the float range: the result is then unknown, and every loop stops."""

    def __init__(self):
        self.steps = 0
        self.unjudged = False

    def _spend(self, n, depth=0):
        """Count `n` steps of work at `depth`. False once the walk is past a bound (it is then unjudged)."""
        self.steps += n
        if self.steps > MAX_STEPS or depth > MAX_DEPTH:
            self.unjudged = True
        return not self.unjudged

    def check(self, value, schema, depth):
        """True when `value` certainly breaks `schema`. Unknown keywords and malformed rules are not judged."""
        if not self._spend(1, depth):
            return False
        if isinstance(value, float) and not values.finite(value):
            self.unjudged = True   # 1e400 is JSON, but the parser makes it infinity: no value a rule can be held to
            return False
        if schema is False:
            return True
        if not isinstance(schema, dict) or "$ref" in schema:
            return False   # true, a reference or no schema: nothing this check can hold the value to
        if value is None and schema.get("nullable") is True:
            return False   # OpenAPI 3.0: null is allowed whatever `type` and `enum` say
        return (self._type(value, schema) or self._const(value, schema, depth) or self._number(value, schema)
                or self._string(value, schema) or self._array(value, schema, depth)
                or self._object(value, schema, depth) or self._combined(value, schema, depth))

    def _fails_any(self, pairs, depth):
        """True when one (value, schema) pair certainly fails. Stops at the first failure and once the walk is unjudged."""
        for value, schema in pairs:
            if self.check(value, schema, depth):
                return True
            if self.unjudged:
                return False
        return False

    def _equal(self, a, b, depth):
        """JSON equality (1 == 1.0, but true is not 1), counted as steps and bounded in depth like the walk. Past a bound
        it says equal: the walk is then unjudged, and an equal value fails nothing."""
        if not self._spend(1, depth):
            return True
        if isinstance(a, bool) or isinstance(b, bool):
            return type(a) is type(b) and a == b
        if isinstance(a, list) and isinstance(b, list):
            return len(a) == len(b) and self._all_equal(zip(a, b, strict=True), depth + 1)
        if isinstance(a, dict) and isinstance(b, dict):
            if not self._spend(len(a)):   # the key sets are compared
                return True
            return a.keys() == b.keys() and self._all_equal(((a[k], b[k]) for k in a), depth + 1)
        return a == b

    def _all_equal(self, pairs, depth):
        for a, b in pairs:
            if not self._equal(a, b, depth):
                return False
            if self.unjudged:
                return True
        return True

    def _type(self, value, schema):
        wanted = schema.get("type")
        if isinstance(wanted, list) and not self._spend(len(wanted)):   # a list of names is read name by name
            return False
        names = [wanted] if isinstance(wanted, str) else wanted
        if not isinstance(names, list) or not names or not all(isinstance(n, str) and n in _TYPES for n in names):
            return False   # no type rule, or one with a name this check does not know (or no name at all)
        return not any(_TYPES[n](value) for n in names)

    def _const(self, value, schema, depth):
        if "const" in schema and not self._equal(value, schema["const"], depth):
            return True
        options = schema.get("enum")
        if not isinstance(options, list) or not options:
            return False
        for option in options:
            if self._equal(value, option, depth):
                return False   # a match, or the walk is past a bound
        return True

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
        if not isinstance(items, (dict, bool)):
            return False
        if "prefixItems" in schema:   # 2020-12: items covers only the elements after the prefix, which is not judged
            prefix = schema["prefixItems"]
            if not isinstance(prefix, list):
                return False
            value = value[len(prefix):]
        return self._fails_any(((v, items) for v in value), depth + 1)

    def _object(self, value, schema, depth):
        if not isinstance(value, dict):
            return False
        required = schema.get("required")
        if isinstance(required, list):
            if not self._spend(len(required)):
                return False
            if any(isinstance(k, str) and k not in value for k in required):
                return True
        props = schema.get("properties")
        props = props if isinstance(props, dict) else {}
        if not self._spend(min(len(props), len(value))):   # the keys both have, found from the smaller side
            return False
        shared = (k for k in props if k in value) if len(props) <= len(value) else (k for k in value if k in props)
        if self._fails_any(((value[k], props[k]) for k in shared), depth + 1):
            return True
        extra = schema.get("additionalProperties")
        if not isinstance(extra, (dict, bool)) or "patternProperties" in schema:
            return False   # beside patternProperties the extra keys depend on patterns this check does not match
        return self._fails_any(((v, extra) for k, v in value.items() if k not in props), depth + 1)

    def _combined(self, value, schema, depth):
        for key in ("anyOf", "oneOf"):   # oneOf is held to anyOf: more than one match is not judged
            options = schema.get(key)
            # check is false once the walk is unjudged, so the scan stops there
            if isinstance(options, list) and options and all(self.check(value, o, depth + 1) for o in options):
                return True
        parts = schema.get("allOf")
        return isinstance(parts, list) and self._fails_any(((value, p) for p in parts), depth + 1)
