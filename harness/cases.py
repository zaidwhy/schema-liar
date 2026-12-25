"""What the matrix tests: a base schema, keyword fragments to add to it, and a pool of values.

Nothing here says which values are valid. matrix.py asks `jsonschema` that for every schema, so a
wrong expectation cannot be written down. Pools hold values on, just inside and just outside each
bound, plus values that break one keyword while satisfying its partner.
"""
from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations

CLEF = "\U0001d11e"             # one character, four UTF-8 bytes, two UTF-16 units
STRING, INTEGER, NUMBER = {"type": "string"}, {"type": "integer"}, {"type": "number"}
ARRAY, OBJECT = {"type": "array"}, {"type": "object"}
FIELDS = OBJECT | {"properties": {"a": STRING, "b": INTEGER}}


@dataclass(frozen=True)
class Case:
    name: str
    base: dict
    fragments: dict[str, dict]      # keyword -> the schema members that add it
    values: list

    @property
    def schema(self) -> dict:
        merged = dict(self.base)
        for fragment in self.fragments.values():
            merged |= fragment
        return merged

    def control(self, keyword: str) -> dict:
        """The base schema with only this one of the case's keywords."""
        return self.base | self.fragments[keyword]


def fragment(keyword: str, value, **extra) -> dict[str, dict]:
    return {keyword: {keyword: value, **extra}}


STRING_VALUES = [
    "", "a", "ab", "abc", "abcd", "abcde", "abcdef", "abcdefgh", "A", "AB", "ABC", "ABCD", "ABCDEF",
    "ab1", "a b", "12345", "\u00e9t\u00e9", CLEF, CLEF * 2, CLEF * 4, CLEF * 5, CLEF * 6, 'a"b', "a\nb", "\n\n\n\n\n",
]
STRING_KEYWORDS = (
    fragment("pattern", "^[a-z]+$")
    | fragment("minLength", 3)
    | fragment("maxLength", 5)
    | fragment("enum", ["ab", "abcd", "ABCD", "abcdefgh"])
    | fragment("anyOf", [{"type": "string", "maxLength": 2}, {"type": "string", "pattern": "^[A-Z]+$"}])
    | fragment("allOf", [{"type": "string", "minLength": 4}])
    | fragment("not", {"enum": ["abc", "abcd"]})
    | fragment("$ref", "#/$defs/short", **{"$defs": {"short": {"type": "string", "maxLength": 4}}})
)

INTEGER_VALUES = [-20, -3, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 15, 100, 1000]
INTEGER_KEYWORDS = (
    fragment("minimum", 3)
    | fragment("maximum", 12)
    | fragment("exclusiveMinimum", 5)
    | fragment("exclusiveMaximum", 10)
    | fragment("multipleOf", 3)
    | fragment("enum", [2, 6, 9, 12, 15])
)

# A grammar spells a bound out digit by digit, so bounds with several digits are a separate risk.
LONG_BOUNDS = [
    fragment(keyword, bound) for keyword, bound in (
        ("minimum", 100), ("minimum", 115), ("minimum", 1010), ("minimum", -115),
        ("maximum", 115), ("maximum", 1010), ("maximum", -115))
]
LONG_INTEGERS = sorted({sign * (base + step) for sign in (1, -1) for base in (0, 10, 90, 100, 110, 115, 200, 990, 1000,
                                                                              1010, 1100, 2000, 10000)
                        for step in (-1, 0, 1, 5)})

NUMBER_VALUES = [-7.5, -1, 0, 2.25, 2.5, 2.75, 3, 4, 4.01, 4.5, 5, 7.5, 7.99, 8, 9, 10.25, 10.3, 10.5, 12.5, 1000]
NUMBER_KEYWORDS = (
    fragment("minimum", 2.5)
    | fragment("maximum", 10.25)
    | fragment("exclusiveMinimum", 4)
    | fragment("exclusiveMaximum", 8)
    | fragment("multipleOf", 0.5)
)

ARRAY_VALUES = [
    [], [5], [1], ["a"], [1, 2], [5, 6], [5, 5], [1, 1], ["a", 1], ["a", 5], ["a", "b"], [1, "a"],
    [1, 2, 3], [1, 2, 5], [5, 5, 5], ["a", 1, 5], ["a", 1, 1], ["a", 1, "z"], ["a", 5, "z"],
    [1, 2, 3, 4], [1, 2, 3, 5], [1, 2, 3, 4, 5], [1, 2, 3, 4, 6], ["a", 1, 2, 3, 5], ["a", 1, 2, 3, 4],
    # Elements of every other type, because an engine may count them differently: too few, enough and too many.
    [True], [None], [2.5], [[]], [{}], [True, True], [None, None], [[], []], [{}, {}], [2.5, 2.5], [True, None], [True, 5],
    [True] * 3, [None] * 3, [[]] * 3, [{}] * 3, [True] * 5, [None] * 5, [[]] * 5, [{}] * 5, [True, None, [], {}, 2.5],
]
ARRAY_KEYWORDS = (
    fragment("items", INTEGER)
    | fragment("prefixItems", [STRING, INTEGER])
    | fragment("minItems", 2)
    | fragment("maxItems", 4)
    | fragment("uniqueItems", True)
    | fragment("contains", {"const": 5})
)

OBJECT_VALUES = [
    {}, {"a": "s"}, {"b": 1}, {"a": "s", "b": 1}, {"c": 1}, {"a": "s", "c": 1}, {"b": 1, "c": True},
    {"a": "s", "b": 1, "c": 1}, {"b": 1, "c": 1, "d": 1}, {"x": 1}, {"x": "s"}, {"b": 1, "x": 1},
    {"b": 1, "x": "s"}, {"a": "s", "b": 1, "x": "s"}, {"long": 1}, {"b": 1, "long": 1},
    {"a": "s", "long": 1}, {"a": "s", "b": 1, "long": 1},
    {"c": True}, {"c": None}, {"c": []}, {"c": True, "d": True}, {"c": None, "d": None}, {"c": [], "d": {}},
    {"a": "s", "c": True, "d": None}, {"c": True, "d": True, "e": True}, {"c": None, "d": None, "e": None},
]
OBJECT_KEYWORDS = (
    fragment("required", ["a"])
    | fragment("additionalProperties", False)
    | fragment("minProperties", 2)
    | fragment("maxProperties", 2)
    | fragment("propertyNames", {"pattern": "^[a-z]$"})
    | fragment("patternProperties", {"^x": INTEGER})
    | fragment("dependentRequired", {"a": ["b"]})
)

# Several engines treat "properties" as closed, which hides whether they read the keywords above.
# An object used as a map, with no listed property, lets those keywords decide.
MAP = OBJECT | {"additionalProperties": INTEGER}
MAP_VALUES = [
    {}, {"a": 1}, {"b": 1}, {"a": 1, "b": 2}, {"a": 1, "c": 3}, {"b": 1, "c": 2}, {"a": 1, "b": 2, "c": 3},
    {"b": 1, "c": 2, "d": 3}, {"long": 1}, {"a": 1, "long": 2}, {"b": 1, "long": 2}, {"a": 1, "b": 2, "long": 3},
    {"b": 1, "c": 2, "long": 3},
]
MAP_KEYWORDS = {keyword: OBJECT_KEYWORDS[keyword] for keyword in (
    "required", "minProperties", "maxProperties", "propertyNames", "dependentRequired")}

EMAIL_VALUES = ["a@b.co", "bob@mail.com", "eve@mail.org", "alice@example.com", "x@y.zz", "bobmail", "abcdefghij",
                "abcdefghijklmnop", "bob.mail.com", "abc"]
EMAIL_KEYWORDS = (
    fragment("format", "email")
    | fragment("pattern", "^[a-z.@]+com$")
    | fragment("minLength", 8)
    | fragment("maxLength", 12)
    | fragment("enum", ["bob@mail.com", "bobmail", "a@b.co"])
)
MOMENT_VALUES = [
    "2026-12-24T10:00:00Z", "2024-02-29T23:59:59Z", "2026-12-24T10:00:00.123Z", "2026-12-24T10:00:00+05:30",
    "2027-01-01T00:00:00Z", "2026-99-99T10:00:00Z", "2026-12-24", "2026-12-24 at ten o'clock Z", "tomorrow",
]
MOMENT_KEYWORDS = (
    fragment("format", "date-time")
    | fragment("pattern", "^2026-.*Z$")
    | fragment("minLength", 21)
    | fragment("maxLength", 20)
)

FORMAT_VALUES = {
    "date": ["2026-12-24", "2024-02-29", "2000-01-31", "2026-02-30", "2025-02-29", "2026-13-01", "24-12-2026", "today"],
    "time": ["10:00:00Z", "23:59:59.125Z", "00:00:00+05:30", "24:00:00Z", "10:60:00Z", "10:00:00", "noon"],
    "date-time": MOMENT_VALUES,
    "email": EMAIL_VALUES + ["first.last+tag@sub.example.org"],
    "uuid": ["123e4567-e89b-12d3-a456-426614174000", "00000000-0000-0000-0000-000000000000",
             "123E4567-E89B-12D3-A456-426614174000", "123e4567e89b12d3a456426614174000",
             "123e4567-e89b-12d3-a456-42661417400", "g23e4567-e89b-12d3-a456-426614174000", "xyz"],
    "ipv4": ["127.0.0.1", "255.255.255.255", "0.0.0.0", "256.1.1.1", "1.2.3", "1.2.3.4.5", "localhost"],
    "ipv6": ["::1", "2001:db8::1", "::ffff:1.2.3.4", "fe80::", ":::", "12345::", "1.2.3.4", "localhost"],
}

LINKED = {"$defs": {"node": OBJECT | {"properties": {"next": {"$ref": "#/$defs/node"}}, "additionalProperties": False}}}

# Rows for the plain types, whose pools reach past the sizes the keyword pools use.
TYPE_CASES = [
    Case("type: string", {}, fragment("type", "string"),
         ["", "plain", "\u00e9t\u00e9", CLEF, 'a"b\\c', "a\nb\tc", "\u0001", "\u007f", "x" * 300, 1, None, ["a"]]),
    Case("type: integer", {}, fragment("type", "integer"),
         [0, -1, 7, 10**6, 10**15, 10**17, 1.5, -0.25, "1", True, None]),
    Case("type: number", {}, fragment("type", "number"),
         [0, -1, 2.5, 1e-7, 1e25, 0.12345678901234567, 10**17, "1", False, None]),
    Case("type: boolean", {}, fragment("type", "boolean"), [True, False, 0, 1, "true", None]),
    Case("type: null", {}, fragment("type", "null"), [None, 0, "null", False, []]),
    Case("type: array", {}, fragment("type", "array"),
         [[], [1], ["a", None, 2.5], [[1], [2, [3]]], [{"k": [1]}], list(range(30)), {}, "[]", 1]),
    Case("type: object", {}, fragment("type", "object"),
         [{}, {"k": 1}, {"k": [1, {"n": None}]}, {"": "empty key"}, {"\u00e9": 1}, [], "{}", None]),
    Case("type: [integer, null]", {}, fragment("type", ["integer", "null"]), [None, 0, 12, 1.5, "a", [], False]),
]

SINGLE_CASES = [
    *TYPE_CASES,
    *(Case(f"string {k}", STRING, {k: f}, STRING_VALUES) for k, f in STRING_KEYWORDS.items()),
    Case("string minLength, characters JSON may write as two escapes", STRING, fragment("minLength", 3),
         [CLEF, CLEF * 2, CLEF * 3, CLEF * 4]),
    Case("string pattern, not anchored", STRING, fragment("pattern", "[a-z][0-9]"),
         ["a1", "xa1", "a1x", "--b2--", "a", "1", "1a", "A1", ""]),
    Case("string pattern, \\d and \\w", STRING, fragment("pattern", "^\\w+-\\d{2}$"),
         ["ab-12", "A_1-00", "x-99", "ab-1", "ab-123", "-12", "ab_12"]),
    Case("string const", STRING, fragment("const", "abc"), STRING_VALUES[:8] + ["ABC"]),
    Case("string oneOf", STRING,
         fragment("oneOf", [{"type": "string", "maxLength": 4}, {"type": "string", "minLength": 3}]), STRING_VALUES),
    Case("string if/then", STRING, fragment("if", {"pattern": "^a"}, then={"minLength": 3}), STRING_VALUES),
    *(Case(f"format {name}", STRING, fragment("format", name), values) for name, values in FORMAT_VALUES.items()),
    *(Case(f"integer {k}", INTEGER, {k: f}, INTEGER_VALUES) for k, f in INTEGER_KEYWORDS.items()),
    *(Case(f"integer {k} {f[k]}", INTEGER, {k: f}, LONG_INTEGERS) for bound in LONG_BOUNDS for k, f in bound.items()),
    Case("integer const", INTEGER, fragment("const", 42), [42, 4, 2, 420, -42]),
    *(Case(f"number {k}", NUMBER, {k: f}, NUMBER_VALUES) for k, f in NUMBER_KEYWORDS.items()),
    Case("const without type", {}, fragment("const", 42), [42, 7, "42", None]),
    Case("enum of mixed types", {}, fragment("enum", ["a", 1, None, True]),
         ["a", 1, None, True, "b", 2, False, "1", "true", "null", 1.5, [], {}, ["a"]]),
    Case("enum of one boolean", {}, fragment("enum", [True]), [True, False, None, 1, "true"]),
    *(Case(f"array {k}", ARRAY, {k: f}, ARRAY_VALUES) for k, f in ARRAY_KEYWORDS.items()),
    # An engine that starts counting late still stops one element where two are asked for.
    Case("array minItems 3", ARRAY, fragment("minItems", 3), ARRAY_VALUES),
    Case("object properties", OBJECT, fragment("properties", FIELDS["properties"]),
         [{}, {"a": "s"}, {"b": 2}, {"a": "s", "b": 2}, {"a": "s", "c": 1}, {"a": 1}, {"b": "x"}, {"a": "s", "b": 1.5}]),
    *(Case(f"object {k}", FIELDS, {k: f}, OBJECT_VALUES) for k, f in OBJECT_KEYWORDS.items()),
    *(Case(f"map {k}", MAP, {k: f}, MAP_VALUES) for k, f in MAP_KEYWORDS.items()),
    Case("map patternProperties", MAP, fragment("patternProperties", {"^x": STRING}),
         [{}, {"a": 1}, {"x": "s"}, {"xy": "s", "a": 1}, {"x": 1}, {"a": 1, "xy": 2}]),
    Case("object additionalProperties, a schema", FIELDS, fragment("additionalProperties", INTEGER), OBJECT_VALUES),
    Case("object dependentSchemas", FIELDS, fragment("dependentSchemas", {"a": {"required": ["c"]}}), OBJECT_VALUES),
    Case("object unevaluatedProperties", FIELDS, fragment("unevaluatedProperties", False), OBJECT_VALUES),
    Case("anyOf across types", {}, fragment("anyOf", [INTEGER | {"minimum": 5}, STRING | {"maxLength": 2}]),
         [5, 50, "ab", "", 4, -1, "abc", None, 5.5]),
    Case("$ref without a sibling type", {"$defs": {"short": STRING | {"maxLength": 4}}},
         fragment("$ref", "#/$defs/short"), ["", "ab", "abcd", "abcde", "abcdefgh", 1, None]),
    Case("array items, an object schema", ARRAY,
         fragment("items", OBJECT | {"properties": {"n": INTEGER}, "required": ["n"], "additionalProperties": False}),
         [[], [{"n": 1}], [{"n": 1}, {"n": 2}], [{}], [{"n": "x"}], [{"n": 1}, {}], [{"n": 1, "m": 2}], [1]]),
    Case("$ref, recursive", LINKED, fragment("$ref", "#/$defs/node"),
         [{}, {"next": {}}, {"next": {"next": {}}}, {"next": 1}, {"next": {"other": 1}}, {"other": {}}, 1]),
    # A rule on a property holds only if the name cannot be written in a way the engine does not recognise.
    Case("minimum on a property, object left open", OBJECT | {"required": ["n"]},
         fragment("properties", {"n": INTEGER | {"minimum": 3}}), [{"n": 3}, {"n": 5}, {"n": 0}, {"n": "x"}]),
    Case("object properties, additionalProperties true", OBJECT | {"additionalProperties": True},
         fragment("properties", {"a": INTEGER}), [{}, {"a": 1}, {"a": 1, "c": "x"}, {"a": "x"}, {"a": None}]),
    Case("object properties, additionalProperties a schema", OBJECT | {"additionalProperties": INTEGER},
         fragment("properties", {"a": INTEGER | {"minimum": 3}}), [{}, {"a": 5}, {"a": 5, "c": 1}, {"a": 0}, {"a": 1}]),
    # A pattern that can match a quote may run past the end of its string and write more of the object.
    *(Case(f"closed object, property with pattern {pattern}",
           OBJECT | {"properties": {"a": STRING | {"pattern": pattern}}}, fragment("additionalProperties", False),
           [{}, {"a": "x"}, {"a": "x", "b": "y"}, {"b": "y"}, {"a": "x", "b": 1}])
      for pattern in ("^[^@]+$", "^.*$", "^\\S+$")),
    Case("minimum on a nested property", OBJECT | {"required": ["n"], "additionalProperties": False},
         fragment("properties", {"n": INTEGER | {"minimum": 5}}),
         [{"n": 5}, {"n": 6}, {"n": 100}, {"n": 4}, {"n": 0}, {"n": -5}]),
]


def all_pairs(kind: str, base: dict, keywords: dict[str, dict], values: list, must_have: str | None = None):
    for pair in combinations(keywords, 2):
        if must_have is None or must_have in pair:
            yield Case(f"{kind} {' + '.join(pair)}", base, {k: keywords[k] for k in pair}, values)


PAIR_CASES = [
    *all_pairs("string", STRING, STRING_KEYWORDS, STRING_VALUES),
    *all_pairs("email", STRING, EMAIL_KEYWORDS, EMAIL_VALUES, must_have="format"),
    *all_pairs("date-time", STRING, MOMENT_KEYWORDS, MOMENT_VALUES, must_have="format"),
    *all_pairs("integer", INTEGER, INTEGER_KEYWORDS, INTEGER_VALUES),
    Case("integer minimum 95, maximum 1010", INTEGER, {"minimum": {"minimum": 95}, "maximum": {"maximum": 1010}},
         LONG_INTEGERS),
    *all_pairs("number", NUMBER, NUMBER_KEYWORDS, NUMBER_VALUES),
    *all_pairs("array", ARRAY, ARRAY_KEYWORDS, ARRAY_VALUES),
    Case("array contains + minContains", ARRAY,
         fragment("contains", {"const": 5}) | fragment("minContains", 2), ARRAY_VALUES),
    Case("array contains + maxContains", ARRAY,
         fragment("contains", {"const": 5}) | fragment("maxContains", 1), ARRAY_VALUES),
    *all_pairs("object", FIELDS, OBJECT_KEYWORDS, OBJECT_VALUES),
    *all_pairs("map", MAP, MAP_KEYWORDS, MAP_VALUES),
]
