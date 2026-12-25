"""Measure many schemas of each shape, to know which verdicts carry over to a value that was not measured.

    python harness/shape_coverage.py        # rewrites results/coverage.json

An interrupted run goes on where it stopped when the same command is given again: every finished batch is in
results/coverage.parts.jsonl, which is removed at the end.

matrix.py measures one or a few arguments per keyword. An engine can hold for one bound and fail for the next:
llama.cpp stops everything above `maximum: -115` and lets -10 through for `maximum: -100`. So the linter
calls a rule enforced for an unmeasured value only if several schemas of the same shape were measured here and
all of them held (`COVERED` and `Shapes` in src/schema_liar_lint/lint.py say what a shape is).

This file picks the members of each shape and the values offered to them. Members include the awkward ones:
the ends of each range, round numbers, zeros between digits, words that start with other members. Values are
judged by `jsonschema` and written in the spellings of matrix.py. llama.cpp's column needs the built converter
and xgrammar's an interpreter that has it (--xgrammar-python); without those, the recorded column is kept.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import random
import re
import string
import subprocess
import sys
from itertools import islice, product
from pathlib import Path

import engines
from cases import CLEF, FORMAT_VALUES, PAIR_CASES, SINGLE_CASES
from engines import Refused
from matrix import broken_keywords, odd_name_renderings, renderings

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))
from schema_liar_lint.lint import COUNTS, NUMERIC, TEXT, Shapes, json_type  # noqa: E402

COVERAGE = Path(__file__).parent.parent / "results" / "coverage.json"
SEED = 20261225
PARTS = COVERAGE.with_name("coverage.parts.jsonl")
BATCH = 100                     # schemas measured between two writes, and per xgrammar process
XGRAMMAR_SECONDS = 300          # after this a batch is asked again in halves
ENGINES = ["outlines-core", "lm-format-enforcer", "llguidance", "llama.cpp", "xgrammar"]
STRING, INTEGER, NUMBER, BOOLEAN = ({"type": kind} for kind in ("string", "integer", "number", "boolean"))
ARRAY, OBJECT = {"type": "array"}, {"type": "object"}

# Ways to write a subschema of each type. What an outer rule does must not depend on them. Four of the five differ in
# more than an annotation or a reference, because only those count as separate measurements (`Shapes.plain`).
INNER = {
    "string": [STRING, STRING | {"description": "text", "enum": ["x", "yz", "New"]}, {"$ref": "#/$defs/text"},
               STRING | {"enum": ["x", "yz"]}, STRING | {"enum": ["x", "yz", "a-b", ""]}],
    "integer": [INTEGER, INTEGER | {"title": "n", "enum": [1, 2, 3, 10]}, {"$ref": "#/$defs/whole"},
                INTEGER | {"enum": [1, 2, 3]}, INTEGER | {"enum": [0, 1, 2]}],
    "number": [NUMBER, NUMBER | {"title": "n", "enum": [1, 2, 3, 10]}, {"$ref": "#/$defs/amount"},
               NUMBER | {"enum": [1, 2, 3]}, NUMBER | {"enum": [0, 1, 2]}],
    "boolean": [BOOLEAN, BOOLEAN | {"description": "flag"}, {"$ref": "#/$defs/flag"}],
    "object": [OBJECT | {"properties": {"n": INTEGER}, "required": ["n"], "additionalProperties": False},
               OBJECT | {"properties": {"n": INTEGER, "s": STRING}, "required": ["n"], "additionalProperties": False},
               {"$ref": "#/$defs/thing"},
               OBJECT | {"properties": {"n": INTEGER}, "additionalProperties": False},
               OBJECT | {"properties": {"n": NUMBER}, "required": ["n"], "additionalProperties": False}],
    "array": [ARRAY | {"items": INTEGER}, ARRAY | {"items": STRING}, {"$ref": "#/$defs/list"},
              ARRAY | {"items": NUMBER, "title": "l"}, ARRAY],
}
DEFINITIONS = {"text": STRING, "whole": INTEGER, "amount": NUMBER, "flag": BOOLEAN, "list": ARRAY | {"items": INTEGER},
               "thing": OBJECT | {"properties": {"n": INTEGER}, "required": ["n"], "additionalProperties": False}}
# The first of each is what a rule about something else is tried with.
SAMPLES = {"string": ["x", "yz", "", 'a"b', "/"], "integer": [1, 2, 0, -3, 10], "number": [1, 2, 0, -3, 2.5],
           "boolean": [True, False], "null": [None], "object": [{"n": 1}, {"n": 2}, {"n": 0}], "array": [[1], ["x"], [], [1, 2]]}
# Every JSON type, and both forms of those that have two. An engine may count or stop on one and not on another:
# lm-format-enforcer takes [true,true] for three items and refuses [1,1].
ANYTHING = [1, "x", True, False, None, 2.5, [], {}, [1], {"n": 1}]
# -0.25 is what lm-format-enforcer lets through as an integer. It is tried where the integer itself is judged.
WRONG = {"string": [1, None, ["x"]], "integer": ["1", 1.5, -0.25, None, True], "number": ["1", None, True],
         "boolean": ["true", 1, None], "null": [0, "null", False], "object": [[], "{}", None], "array": [{}, "[]", None]}

PLAIN_NAMES = ["id", "name", "city", "user_id", "status", "count", "a", "minimum", "type", "x-1", "Page2", "to"]
TEXT_NAMES = ["first name", "$type", "caf\u00e9", "a.b", "x/y", "(n)", "@id", "50%", "a+b", "to: who?"]
PLAIN_WORDS = ["low", "medium", "high", "lower", "USD", "EUR", "in_stock", "b-2", "a", "ab", "10", "null", "true"]
TEXT_WORDS = ["New York", "\u00e9t\u00e9", "C++", "a.b", "50%", "https://a.co/x?y=1", "(n/a)", "a|b", "[x]", "$5", "^", "{}", " "]

# Patterns, formats, names and members that could end their string early or were never measured on their own.
AWKWARD_PATTERNS = ["^[^@]+$", "^.*$", "^.+$", "^\\S+$", "^\\D+$", "^\\W+$", "^https?://.+$", "^[^a-z]*$", "^[^/]+/[^/]+$",
                    "^(.|x)+$", "^[\\s\\S]*$", "^[!-~]+$", "^.{1,20}$", "^[^,]+(,[^,]+)*$", ".", "^x", "[^0-9]$"]
AWKWARD_WORDS = ['a"b', "a\\b", '"', "a\nb", '","b":"', "\\", "\u2028", "x\ty"]
OTHER_FORMATS = ["uri", "hostname", "duration", "iri", "json-pointer", "regex", "uri-reference", "idn-email"]


def words_near(words: list[str]) -> list[str]:
    near = [w for word in words for w in (word, word + "x", word[:-1], word.swapcase(), " " + word)]
    return near + ["", "zz", CLEF, 'a"b', "a\\b", "/", *(["".join(words[:2])])]


def lengths_near(schema: dict) -> list[str]:
    low, high = int(schema.get("minLength", 0)), int(schema.get("maxLength", schema.get("minLength", 0) + 1))
    sizes = {size for size in (0, 1, low - 1, low, high, high + 1, high + 9, 4) if size >= 0}
    # A character outside the first plane may be written as two escapes, and an engine may count both.
    astral = {size for size in (low // 2, (low + 1) // 2, low - 1, low, high, high + 1) if 0 < size <= 130}
    return ["a" * n for n in sorted(sizes)] + [CLEF * n for n in sorted(astral)] + [
        char * n for char in ("\u00e9", '"', "\n", "\\", "/") for n in sorted({low - 1, low, high, high + 1} - {0, -1}) if n <= 40]


def pattern_near(pattern: str) -> list[str]:
    """Strings one edit away from a match, for the simple patterns `Shapes` has a shape for."""
    rng = random.Random(pattern)
    parts = Shapes.atoms(pattern)
    alphabet = "abzABZ059_-"
    made = []
    for _ in range(12):
        text = ""
        for atom, low, high in parts:
            allowed = [c for c in alphabet + string.ascii_letters + string.digits if re.fullmatch(atom, c)]
            text += "".join(rng.choice(allowed) for _ in range(rng.choice([low, high if high is not None else low + 3])))
        made.append(text)
        at = rng.randint(0, len(text))
        made += [text[:at] + rng.choice(alphabet + " \u00e9") + text[at:], text[:at] + text[at + 1:], text.swapcase()]
    return [*made, "", 'a"', "\u0130", "a" * 30, "5" * 30]


def numbers_near(schema: dict) -> list:
    whole = schema["type"] == "integer"
    near: list = [0, 1, -1, 7, 10, 99, 100, -10, -100, 5000, 10**7, -(10**7)]
    bounds = [v for k, v in schema.items() if k in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum")]
    for bound in bounds:
        near += [bound - 1, bound, bound + 1, bound * 10, -bound, bound + 7, bound - 7]
        digits = str(abs(int(bound)))
        # Numbers with a digit missing are what a digit-by-digit grammar gets wrong.
        shorter = [digits[:n] for n in range(1, len(digits))] + [digits[:n] + digits[n + 1:] for n in range(len(digits))]
        near += [int(text) * (-1 if bound < 0 else 1) for text in shorter if text]
        if not whole:
            near += [round(bound + step, 6) for step in (0.5, -0.5, 0.01, -0.01, 0.001, -0.001)]
    if len(bounds) == 2:
        near += [round(sum(bounds) / 2)] + ([sum(bounds) / 2] if not whole else [])
    if step := schema.get("multipleOf"):
        near += [step, step * 2, step * 3, step * 10, step + 1, step * 7, 2, 3, 11, 101, -step, *([step * 1.5] if not whole else [])]
        near += [bound // step * step + extra for bound in bounds for extra in (0, step, 1)]
    return near if not whole else [int(n) for n in near]


def lists_near(schema: dict, root: dict) -> list:
    kind = Shapes(root).kind(schema["items"]) if isinstance(schema.get("items"), dict) else None
    good = SAMPLES[kind] if isinstance(kind, str) else ANYTHING
    low, high = int(schema.get("minItems", 0)), int(schema.get("maxItems", schema.get("minItems", 0) + 1))
    sizes = sorted({n for n in (0, 1, 2, low - 1, low, high, high + 1, high + 3) if n >= 0})
    lists = [[element] * n for n in sizes for element in good]
    # The element an engine counts wrongly may be the first or the last, so every kind takes every place.
    lists += [[good[(i + first) % len(good)] for i in range(n)] for n in sizes for first in range(len(good))]
    lists += [[good[0]] * (n - 1) + [last] for n in sizes if n > 1 for last in good[1:]]
    if kind == "integer":
        lists += [list(range(1, n + 1)) for n in sizes]
    if schema.get("uniqueItems"):       # equal by value, though not as text
        lists += [[1, 1.0], [{"n": 1, "m": 2}, {"m": 2, "n": 1}], [0, False], [1, True], ["a", "A"]]
    wrong = [bad for bad in WRONG.get(kind, []) if bad != -0.25] if isinstance(kind, str) else []
    return lists + [[good[0]] * max(low - 1, 0) + [bad] for bad in wrong] + [[good[0], bad] for bad in wrong]


def objects_near(schema: dict, root: dict) -> list:
    shapes, listed = Shapes(root), schema.get("properties", {})
    good = {name: samples(shapes.kind(inner)) for name, inner in listed.items()}
    whole = {name: values[0] for name, values in good.items()}
    rest = schema.get("additionalProperties")
    rest_kind = shapes.kind(rest) if isinstance(rest, dict) else None
    extra = samples(rest_kind)
    made = [whole, {name: values[-1] for name, values in good.items()}, {}]
    for name, inner in listed.items():
        made.append({k: v for k, v in whole.items() if k != name})
        made.append({name: whole[name]})
        # The type of `additionalProperties` is the wrong value an engine lets through for a name it does not recognise.
        kind = shapes.kind(inner)
        wrong = [bad for bad in WRONG[kind] if bad != -0.25] + extra if isinstance(kind, str) else extra
        made += [whole | {name: bad} for bad in wrong]
        # Names an engine may take for the listed one, or stop reading too early.
        made += [whole | {near: extra[0]} for near in (name[:-1], name + "x", name.swapcase()) if near not in listed]
    made += [whole | {"zz": value} for value in extra] + [whole | {"": extra[0]}]
    names = [*schema.get("required", []), "zz", "zy", "zx", "zw", "zv"]
    for count in range(1, int(max(schema.get("minProperties", 0), schema.get("maxProperties", 0), 1)) + 2):
        for value in extra:
            made.append({name: value for name in names[:count]})
            made.append(whole | {name: value for name in names[-count:]})
        made.append({name: extra[i % len(extra)] for i, name in enumerate(names[:count])})
    if isinstance(rest_kind, str):
        made += [whole | {"zz": bad} for bad in WRONG[rest_kind] if bad != -0.25]
    return [value for value in made if len(value) < 13]


def samples(kind) -> list:
    return SAMPLES[kind] if isinstance(kind, str) else ANYTHING


def values_near(schema: dict, root: dict | None = None) -> list:
    """Values on, just inside and just outside every rule of the schema, and values of other types."""
    root = root or schema
    if "$ref" in schema:
        name = schema["$ref"].removeprefix("#/$defs/")
        return [value for value in values_near(root["$defs"][name], root) if value != -0.25]
    if "anyOf" in schema:
        return [value for branch in schema["anyOf"] for value in values_near(branch, root) if value != -0.25]
    kind = schema.get("type")
    kinds = kind if isinstance(kind, list) else [kind] if kind else []
    near = [] if "integer" in kinds else [1.5]
    for name in kinds:
        near += SAMPLES[name] + WRONG[name]
    members = schema.get("enum", [schema["const"]] if "const" in schema else [])
    if members:
        near += words_near([m for m in members if isinstance(m, str)]) + members
        near += [x for m in members if json_type(m) == "integer" for x in (m * 10, m // 10, -m, m + 1, str(m))]
        near += [None, True, False, 0, 1, 1.5, "null", "true", "", [], {}, [members[0]], {"n": members[0]}]
    if kinds == ["string"]:
        near += lengths_near(schema) if schema.keys() & {"minLength", "maxLength"} else ["ab", "A b", "\u00e9", CLEF, "a\\b", "\n", "\u2028", "\x7f"]
        if Shapes.atoms(schema.get("pattern", "")):
            near += pattern_near(schema["pattern"])
        near += FORMAT_VALUES.get(schema.get("format"), [])
    if kinds in (["integer"], ["number"]):
        near += numbers_near(schema)
    if kinds == ["array"]:
        near += lists_near(schema, root)
    if kinds == ["object"]:
        near += objects_near(schema, root)
    return near


def number_schemas(rng: random.Random):
    """Bounds by sign, number of digits and whether a zero sits between other digits."""
    whole = {1: list(range(1, 10)), 2: [10, 11, 18, 20, 25, 42, 50, 64, 90, 99], 3: [110, 115, 120, 150, 255, 365, 512, 999],
             30: [100, 101, 200, 305, 500, 900], 4: [1110, 1922, 2512, 4320, 9999], 40: [1000, 1010, 1024, 2026, 5000, 8080],
             5: [11111, 16384, 32768, 65535], 50: [10000, 20000, 50505, 90001], 6: [111111, 234567, 999999, 123450],
             60: [100000, 200000, 500000, 604800]}
    parts = {"0.1": [0.1, 0.5, 0.7, 0.9], "0.01": [0.01, 0.05, 0.25, 0.75, 0.99], "1.1": [1.5, 2.5, 7.5, 9.9],
             "1.01": [1.25, 2.75, 9.99, 4.05, 1.55], "2.1": [10.5, 37.5, 99.9, 12.5, 36.6]}
    single = ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum")
    for keyword, sign, group in product(single, (1, -1), whole.values()):
        yield from (INTEGER | {keyword: sign * n} for n in group)
        yield from (NUMBER | {keyword: sign * n} for n in group[:6])
    for keyword, sign, group in product(single, (1, -1), parts.values()):
        yield from (NUMBER | {keyword: sign * n} for n in group)
    for kind, keyword in product((INTEGER, NUMBER), single):
        yield kind | {keyword: 0}
    for size in (1, 2, 3, 30):
        yield from (INTEGER | {"multipleOf": n} for n in whole[size][:8])
        yield from (NUMBER | {"multipleOf": n} for n in whole[size][:8])
    for group in parts.values():
        yield from (NUMBER | {"multipleOf": n} for n in group)

    ends = {"0": [0], **{str(k): v for k, v in whole.items()}, **{f"-{k}": [-n for n in v] for k, v in whole.items()}}
    lows = ["0", "1", "2", "3", "30", "4", "40", "-1", "-2", "-3", "-30"]
    for kind, (low, high) in product((INTEGER, NUMBER), product(lows, ends)):
        pairs = [(a, b) for a in ends[low] for b in ends[high] if a < b]
        usual = kind is INTEGER or low in ("0", "1", "-1", "-2", "-30") and not high.startswith("6")
        if usual:
            for a, b in rng.sample(pairs, min(5, len(pairs))):
                yield kind | {"minimum": a, "maximum": b}
        if low in ("0", "1", "2") and high in ("1", "2", "3", "30", "40"):
            for words in (("exclusiveMinimum", "maximum"), ("minimum", "exclusiveMaximum"), ("exclusiveMinimum", "exclusiveMaximum")):
                yield from (kind | {words[0]: a, words[1]: b} for a, b in rng.sample(pairs, min(5, len(pairs))) if b - a > 2)
            for a, b in rng.sample(pairs, min(5, len(pairs))):
                yield from (kind | {"minimum": a, "maximum": b, "multipleOf": n} for n in (2, 5) if b - a > n)
    for low, high in product(([0], *parts.values()), (whole[1], whole[2], whole[30], *parts.values())):
        pairs = [(a, b) for a in low for b in high if a < b]
        yield from (NUMBER | {"minimum": a, "maximum": b} for a, b in rng.sample(pairs, min(5, len(pairs))))


def float_bound_schemas():
    """Bounds written 2.0. JSON Schema reads that as 2; outlines-core 0.2.14 drops such a length and llama.cpp refuses it.

    2.00 and 2e0 parse to the same number, so the linter cannot tell them from 2.0 and gives them the same answer.
    """
    small, long = (2.0, 3.0, 4.0, 5.0, 8.0), (10.0, 12.0, 20.0, 64.0)
    for keyword, bounds in product(("minLength", "maxLength"), ((0.0,), (1.0,), small, long)):
        yield from (STRING | {keyword: bound} for bound in bounds)
    for keyword, items, bound in product(("minItems", "maxItems"), ("string", "integer", "object"), (1.0, 2.0, 3.0, 5.0)):
        yield from (ARRAY | {"items": inner, keyword: bound} for inner in (INNER[items][0], INNER[items][3]))
    for keyword, items, bound in product(("minProperties", "maxProperties"), ("string", "integer"), (1.0, 2.0, 3.0)):
        yield from (OBJECT | {"additionalProperties": inner, keyword: bound} for inner in (INNER[items][0], INNER[items][3]))
    for kind, keyword in product((INTEGER, NUMBER), ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf")):
        yield from (kind | {keyword: bound} for bound in (*small[:4], 1.0, *long, 100.0, 200.0, 500.0, 900.0, 120.0, 150.0, 255.0, 365.0))
        if keyword != "multipleOf":
            yield from (kind | {keyword: bound} for bound in (0.0, *(-n for n in small[:4])))
    for kind, high in product((INTEGER, NUMBER), (1.0, 2.0, 5.0, 9.0, 10.0, 50.0, 99.0, 20.0, 100.0, 200.0, 500.0, 900.0)):
        yield kind | {"minimum": 0.0, "maximum": high}


def string_schemas(rng: random.Random):
    sizes = {"0": [0], "1": [1], "2": list(range(2, 10)), "12": [10, 11, 12, 16, 20, 32, 64, 99], "100": [100, 128, 200, 255, 256, 500]}
    for group in sizes.values():
        for size in group:
            yield STRING | {"minLength": size}
            yield STRING | {"maxLength": size}
    spans = []
    for low, high in product(("0", "1", "2", "12"), sizes):
        pairs = [(a, b) for a in sizes[low] for b in sizes[high] if a < b]
        spans += rng.sample(pairs, min(6, len(pairs)))
    spans += [(n, n) for n in (1, 2, 3, 5, 8, 10, 12, 20, 32)]
    yield from (STRING | {"minLength": a, "maxLength": b} for a, b in spans)

    classes, literals = ["[a-z]", "[A-Z]", "[0-9]", "[a-zA-Z0-9]", "[a-z0-9_-]", "[abc]", "[A-Za-z_]"], ["a", "x", "-", "_", "7", "B"]
    counts = {"+": ["+"], "*": ["*"], "?": ["?"], "{n}": ["{2}", "{3}", "{4}", "{8}"], "{n,}": ["{1,}", "{2,}", "{4,}"],
              "{n,n}": ["{1,4}", "{2,5}", "{0,3}", "{3,8}"], "{nn}": ["{10}", "{12}", "{20}"], "{n,nn}": ["{1,10}", "{3,20}", "{1,64}"]}
    simple = {}
    kinds = [(), *((kind,) for kind in counts), ("+", "{n}"), ("+", "?"), ("+", "*"), ("{n}", "{n,n}"), ("+", "{n,n}")]
    for many, atoms, quantifiers in product((False, True), ("class", "literal", "both"), kinds):
        if (atoms == "both" or len(quantifiers) > 1) and not many:
            continue
        for _ in range(6):
            length = rng.randint(max(2, len(quantifiers)), 4) if many else 1
            pool = [[rng.choice(classes if atoms == "class" else literals)] if atoms != "both"
                    else [rng.choice([classes, literals][i % 2])] for i in range(length)]
            marks = [rng.choice(counts[kind]) for kind in quantifiers] + [""] * (length - len(quantifiers))
            rng.shuffle(marks)
            simple["^" + "".join(atom + mark for [atom], mark in zip(pool, marks)) + "$"] = None
    simple |= dict.fromkeys(f"^{c}{{{size}}}$" for c, size in product(classes[:4], ("1,4", "4,")))
    yield from (STRING | {"pattern": pattern} for pattern in simple)
    for pattern, (low, high) in product([f"^{c}+$" for c in classes[:6]], ((1, None), (3, None), (None, 5), (None, 40), (2, 6), (1, 30))):
        yield STRING | {"pattern": pattern} | ({"minLength": low} if low else {}) | ({"maxLength": high} if high else {})

    for words in (PLAIN_WORDS, TEXT_WORDS):
        groups = [words[:1], words[1:2], words[2:3], words[4:5], words[5:6], words[:3], words[3:5], words[8:10], words, words[4:8]]
        for head, group in product((STRING, {}), groups):
            yield head | {"enum": group}
            yield head | {"const": group[0]}
            yield head | {"enum": [*group, None]} if not head else head | {"enum": group, "description": "one of these"}
        for group, rule in product(groups[5:], ({"maxLength": 3}, {"minLength": 3}, {"maxLength": 12}, {"minLength": 1})):
            yield STRING | {"enum": group} | rule
    for name in FORMAT_VALUES:
        yield STRING | {"format": name}


def other_members():
    whole = [[1, 10], [1, 2, 3], [-1, 1], [10, 100, 1000], [404, 500], [0, 1], [5], [42], [0], [100], [-7]]
    for head, group in product((INTEGER, NUMBER, {}), whole):
        yield head | {"enum": group}
        yield head | {"const": group[0]}
    for group in ([True], [False], [True, False], [False, True], [None], ["a", 1], ["1", 1], [1, "x", 2], ["b", 10],
                  ["a", None, 1], [None, "x", 2], ["b", None, 5], ["1", 1, None], [True, None], [False, None], [1, None], [2, 3, None],
                  [10, None], [5, 7, None]):
        yield {"enum": group}
    yield from ({"const": value} for value in (True, False, None))
    yield from (BOOLEAN | {"enum": group} for group in ([True], [False], [True, False]))


def array_schemas():
    sizes = [(None, None), (1, None), (2, None), (3, None), (5, None), (9, None), (10, None), (15, None), (None, 1), (None, 2), (None, 3), (None, 5),
             (None, 9), (None, 10), (None, 20), (1, 1), (1, 2), (1, 3), (1, 5), (1, 10), (1, 20), (2, 2), (3, 3), (2, 3), (3, 5), (2, 10), (3, 12), (0, 5), (0, 3),
             (4, 4), (5, 5), (2, 4), (4, 15), (8, 10), (1, 15), (1, 30), (0, 8), (0, 4), (12, None), (20, None), (None, 15), (None, 30)]
    for (low, high), unique in product(sizes, (False, True)):
        head = ARRAY | ({"minItems": low} if low is not None else {}) | ({"maxItems": high} if high else {}) | ({"uniqueItems": True} if unique else {})
        if not unique or (high or 0) < 6:
            yield head
        for kind, variants in INNER.items():
            usual = kind in ("string", "integer", "object", "number") or (low or 0) < 2 and (high or 0) in (0, 1, 3, 5)
            if usual and (not unique or kind in ("string", "integer") and (high or 0) < 6 and (low or 0) < 6):
                yield from (head | {"items": inner} for inner in variants)


def object_schemas(rng: random.Random):
    scalars = [variant for kind in ("string", "integer", "number", "boolean") for variant in INNER[kind]]
    inner = scalars + INNER["object"] + INNER["array"]
    for names, repeat in product((PLAIN_NAMES, TEXT_NAMES), range(8)):
        # The first members are small, because an engine treats one property or none required as a case of its own.
        chosen = rng.sample(names, [1, 1, 1, 2, 2, 3, 4, 6][repeat])
        head = OBJECT | {"properties": {name: rng.choice(scalars if repeat < 6 else inner) for name in chosen}}
        needed = [{}, {"required": sorted(rng.sample(chosen, rng.randint(1, len(chosen))), key=chosen.index)}]
        closing = [{}, {"additionalProperties": False}, {"additionalProperties": True},
                   *({"additionalProperties": INNER[kind][repeat % 5]} for kind in ("string", "integer", "number", "object"))]
        for required, closed in product(needed, closing):
            yield head | required | closed
        for closed, size, required in product(closing[:2], (1, 2, 3), needed):
            yield head | closed | required | {"minProperties": size}
            yield head | closed | required | {"maxProperties": size}
        if len(chosen) > 1:
            for closed, required in product(closing[:2], ({}, {"required": chosen[:1]})):
                yield head | closed | required | {"dependentRequired": {chosen[0]: [chosen[1]]}}
    for kind, variants in INNER.items():
        for value in variants:
            yield OBJECT | {"additionalProperties": value}
            for name in (["id"], ["a", "count"]):
                yield OBJECT | {"additionalProperties": value, "required": name}
            for size in (1, 2, 3):
                yield OBJECT | {"additionalProperties": value, "minProperties": size}
                yield OBJECT | {"additionalProperties": value, "maxProperties": size}
    yield OBJECT | {"additionalProperties": False}
    yield OBJECT | {"additionalProperties": True}


def composed_schemas():
    for kind, variants in INNER.items():
        plain = [variant for variant in variants if "$ref" not in variant]
        for name, target in product(("p", "line-item"), plain):
            yield {"$defs": {name: target}, "$ref": f"#/$defs/{name}"}
        for value in variants:
            yield {"anyOf": [value, {"type": "null"}]}
            yield {"anyOf": [{"type": "null"}, value]}
            for other in ("string", "integer", "array", "object"):
                if other != kind:
                    yield {"anyOf": [value, INNER[other][0]]}
        yield {"type": [kind, "null"]}
        yield {"type": ["null", kind]}
    for name, closed, extra in product(("next", "child"), ({}, {"additionalProperties": False}), ({}, {"n": INTEGER})):
        yield {"$defs": {"node": OBJECT | {"properties": extra | {name: {"$ref": "#/$defs/node"}}} | closed}, "$ref": "#/$defs/node"}
    yield from ({"type": kind} for kind in (*INNER, "null"))


def with_definitions(schema: dict) -> dict:
    used = {name: DEFINITIONS[name] for name in DEFINITIONS if f'"#/$defs/{name}"' in json.dumps(schema) and name not in schema.get("$defs", {})}
    return {"$defs": used} | schema if used else schema


def closed(inner: dict) -> dict:
    return OBJECT | {"properties": {"a": inner}, "additionalProperties": False}


def split_texts(samples: list[str]) -> list[str]:
    """An allowed string cut in two at every place, with the rest written as a second property."""
    return [f'{{"a":"{text[:i]}"{comma}"b"{colon}"{text[i:]}"}}' for text in samples for i in range(len(text) + 1)
            for comma, colon in ((",", ":"), (", ", ": "))]


def awkward_schemas():
    """(what is odd, its argument, schema, texts that only a value which left its string can produce)

    Every pattern, format and name rule of the matrix is here too. The matrix tries most of them on a lone string,
    where a value that runs past its closing quote is only an invalid text and nothing around it can be broken.
    """
    outside = ['{"a":"x","b":"y"}', '{"a":"http://x","b":"y"}', '{"a":"x/y","b":"y"}', '{"a":"#","b":"#"}', '{"a":"x", "b": "y"}',
               '{"a":"!","b":"!"}']
    copied = {keyword: [case.schema[keyword] for case in SINGLE_CASES + PAIR_CASES if keyword in case.schema]
              for keyword in ("pattern", "format", "patternProperties", "propertyNames")}
    strings = sorted({value for case in SINGLE_CASES + PAIR_CASES for value in case.values if isinstance(value, str) and TEXT.fullmatch(value)})
    strings += ["http://x", "x/y", "#", "!", "a.co", "P1D", "/a"]

    def once(arguments: list) -> list:
        return list({json.dumps(argument, sort_keys=True): argument for argument in arguments}.values())

    for keyword, more in (("pattern", AWKWARD_PATTERNS), ("format", OTHER_FORMATS)):
        for argument in once([*more, *copied[keyword]]):
            rule = STRING | {keyword: argument}
            fits = [text for text in strings if not broken_keywords(rule, text)]
            yield keyword, argument, closed(rule), outside + split_texts(sorted(fits, key=len)[:4] + fits[-2:])
    names = ['{"x":"y","x":1}', '{"x":"y","b":1}', '{"/":"/","/":1}', '{"a":"y","b":1}', '{"a":1,"b":"y"}']
    for argument in once([*({pattern: INTEGER} for pattern in AWKWARD_PATTERNS), *copied["patternProperties"]]):
        yield "patternProperties", argument, OBJECT | {"patternProperties": argument, "additionalProperties": False}, names
    for argument in once([*({"pattern": pattern} for pattern in AWKWARD_PATTERNS), *copied["propertyNames"]]):
        yield "propertyNames", argument, OBJECT | {"propertyNames": argument, "additionalProperties": INTEGER}, names
    for word in AWKWARD_WORDS:
        texts = [f'{{"a":{json.dumps(word)},"b":"y"}}', f'{{"a":"{word}"}}', f'{{"a":"{word}","b":"y"}}', '{"a":"a","b":"b"}']
        yield "enum", [word, "x"], closed({"type": "string", "enum": [word, "x"]}), texts
        yield "const", word, closed({"const": word}), texts


def has_rules_inside(schema: dict) -> bool:
    """Whether a rule on an inner value could be what an engine drops, and the outer keyword get the blame."""
    inner = [*schema.get("properties", {}).values(), schema.get("items"), schema.get("additionalProperties")]
    if len(schema.keys() - {"$defs"}) == 1:
        inner += [*schema.get("anyOf", []), *schema.get("$defs", {}).values()]
    return any(isinstance(node, dict) and node.keys() & (NUMERIC | COUNTS | {"pattern", "format"}) for node in inner)


def members() -> list[dict]:
    rng = random.Random(SEED)
    made = [case.schema for case in SINGLE_CASES + PAIR_CASES if not has_rules_inside(case.schema)]
    for schema in (*number_schemas(rng), *float_bound_schemas(), *string_schemas(rng), *other_members(), *array_schemas(), *object_schemas(rng),
                   *composed_schemas()):
        made.append(with_definitions(schema))
    return list({json.dumps(schema, sort_keys=True): schema for schema in made}.values())


def pools():
    """Every member with its pool. One at a time, to save memory."""
    known: dict[str, list] = {}
    for case in SINGLE_CASES + PAIR_CASES:
        known.setdefault(json.dumps(case.schema, sort_keys=True), []).extend(case.values)
    for schema in members():
        yield schema, pool(schema, known.get(json.dumps(schema, sort_keys=True), []))


def pool(schema: dict, values: list) -> list[tuple]:
    """(value, broken keywords, usual texts, odd texts) for the given values and those near the schema."""
    # The generator does not know these; the values of cases.py were chosen for them.
    if not schema.keys() & {"allOf", "oneOf", "not", "if", "prefixItems", "contains", "patternProperties", "propertyNames",
                            "dependentSchemas", "unevaluatedProperties"}:
        values = values + values_near(schema)
    elif isinstance(schema.get("type"), str):
        values = values + WRONG[schema["type"]]
    if "pattern" in schema:         # Python lets $ match before a final newline, which JSON Schema's regex dialect does not
        values = [value for value in values if not (isinstance(value, str) and value.endswith("\n"))]
    judged = [(value, sorted(broken_keywords(schema, value))) for value in {json.dumps(value): value for value in values}.values()]
    # What a second copy of a name overwrites: valid objects, one for each set of names.
    harmless = {frozenset(value): value for value, breaks in judged if not breaks and isinstance(value, dict)}
    first = list(harmless.values())[:8]
    return [(value, breaks, usual := texts(value), [text for text in odd_name_renderings(value, first) if text not in usual])
            for value, breaks in judged]


def texts(value) -> list[str]:
    if isinstance(value, dict) and len(value) > 3:      # all orders would be too many
        usual = [json.dumps(value), json.dumps(value, separators=(",", ":"), ensure_ascii=False),
                 json.dumps(dict(reversed(value.items())))]
    else:
        usual = renderings(value)
    return list(dict.fromkeys([*usual, written_out(value, " ", json.dumps), written_out(value, "", unusual)]))


def written_out(value, space: str, scalar) -> str:
    """The value with `space` around every bracket, comma and colon, and each scalar and name written by `scalar`."""
    if isinstance(value, list):
        inside, ends = [written_out(item, space, scalar) for item in value], "[]"
    elif isinstance(value, dict):
        inside, ends = [f"{scalar(k)}{space}:{space}{written_out(v, space, scalar)}" for k, v in value.items()], "{}"
    else:
        return scalar(value)
    return ends[0] + space + f"{space},{space}".join(inside) + (space if inside else "") + ends[1]


def unusual(value) -> str:
    """A scalar in a form JSON allows and few writers use: 12E0, -0, \\/ and escapes with capital digits."""
    if isinstance(value, str):
        pieces = ("\\/" if char == "/" else json.dumps(char)[1:-1] for char in value)
        return '"' + "".join(piece if len(piece) < 6 else re.sub("[a-f]", lambda digit: digit[0].upper(), piece) for piece in pieces) + '"'
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return "-0" if value == 0 else json.dumps(value) if "e" in json.dumps(value) else f"{json.dumps(value)}E0"
    return json.dumps(value)


def not_json(schema: dict) -> list[str]:
    """Members as Python prints them. An engine that copies those writes text no JSON parser reads."""
    members = schema.get("enum", [schema["const"]] if "const" in schema else [])
    return [text for text in dict.fromkeys(map(repr, members)) if not engines.is_json(text)]


def ask(engine, schema: dict, asked: list[str]) -> dict:
    """{"refused": why}, or the texts the engine accepts and those it breaks on."""
    try:
        accepts = engine.build(schema)
        found = {"accept": set(), "broke": set()}
        for text in asked:
            try:
                if accepts(text):
                    found["accept"].add(text)
            except Refused:
                raise
            except Exception:       # any fault of the engine is a result here
                found["broke"].add(text)
    except Refused as error:
        return {"refused": str(error)}
    return found | ({"note": note} if (note := getattr(accepts, "note", None)) else {})


class LlamaCpp:
    name = "llama.cpp"
    version = engines.llama_converter.COMMIT[:9]

    def build(self, schema: dict):
        emitted = engines.llama_converter.grammar(schema)
        if emitted == "refused":
            raise Refused("the converter reported an error")
        grammar, _, warning = emitted.partition("WARNING: ")
        matches = engines.Grammar(grammar).matches
        return engines.Noted(matches, "logs a warning") if warning else matches


def summary(schema: dict, pool: list, found: dict) -> dict:
    """What one engine did with one schema.

    through   per broken keyword: how many values got through, the shortest, and its text if all of them need an odd name
    lost      how many valid values cannot be written in any of the offered texts, and the shortest
    broke     how many values make the engine fail, and the shortest
    not_json  a text the engine completes that is not JSON
    """
    if "accept" not in found:
        return {"timeout": True} if "timeout" in found else {"refused": True}
    cell: dict = {"note": found["note"]} if "note" in found else {}
    through: dict[str, list] = {}
    lost = []
    for value, breaks, usual, odd in pool:
        accepted = [text for text in usual + odd if text in found["accept"]]
        for keyword in breaks if accepted else ():
            through.setdefault(keyword, []).append([value, accepted[0] if accepted[0] in odd else None])
        if not breaks and not accepted:
            lost.append(value)
    if through:
        cell["through"] = {}
        for keyword, leaks in sorted(through.items()):
            value, written = min(leaks, key=lambda leak: (leak[1] is not None, len(json.dumps(leak[0]))))
            cell["through"][keyword] = [len(leaks), value] + ([written] if written else [])
    if lost:
        cell["lost"] = [len(lost), shortest(lost)]
    if broke := [value for value, _, usual, odd in pool if found["broke"] & {*usual, *odd}]:
        cell["broke"] = [len(broke), shortest(broke)]
    if written := [text for text in not_json(schema) if text in found["accept"] | found["broke"]]:
        cell["not_json"] = written[0]
    return cell


def shortest(values: list):
    return min(values, key=lambda value: len(json.dumps(value)))


def offered(pool: list) -> dict[str, list[int]]:
    """Per keyword, how many values break it and nothing else, and how many break it at all.

    A value of the wrong type usually breaks other rules too. Stopping it is all that `type` asks for.
    """
    counts: dict[str, list[int]] = {}
    for _, breaks, *_ in pool:
        for keyword in breaks:
            count = counts.setdefault(keyword, [0, 0])
            count[0] += breaks == [keyword] or keyword == "type"
            count[1] += 1
    return dict(sorted(counts.items()))


class Batched:
    """xgrammar under its own interpreter, one process per batch."""
    name = "xgrammar"

    def __init__(self, python: str, seconds: float = XGRAMMAR_SECONDS):
        self.python, self.seconds = python, seconds
        self.version = subprocess.run([python, "-c", "from importlib.metadata import version; print(version('xgrammar'))"],
                                      capture_output=True, text=True, timeout=60, check=True).stdout.strip()

    def ask_all(self, requests: list[tuple[dict, list[str]]]) -> list[dict]:
        try:
            recorded = engines.run_xgrammar(self.python, requests, self.seconds)
        except subprocess.TimeoutExpired:
            if len(requests) == 1:
                return [{"timeout": True}]
            half = len(requests) // 2
            return self.ask_all(requests[:half]) + self.ask_all(requests[half:])
        answers = (recorded["schemas"][json.dumps(schema)] for schema, _ in requests)
        return [found if "refused" in found else {"accept": set(found["accept"]), "broke": set()}
                | ({"note": "logs a warning"} if "warnings" in found else {}) for found in answers]


def ask_all(engine, requests: list[tuple[dict, list[str]]]) -> list[dict]:
    if isinstance(engine, Batched):
        return engine.ask_all(requests)
    return [ask(engine, schema, asked) for schema, asked in requests]


class Parts:
    """Finished batches on disk, each under a digest of everything its answers depend on.

    A batch is one line, written whole. What an interruption cut short fails to parse and is measured again.
    """

    def __init__(self, path: Path):
        self.path = path
        self.code = hashlib.sha256()
        for name in ("shape_coverage.py", "engines.py", "matrix.py", "gbnf.py", "regex_sets.py", "xgrammar_worker.py"):
            self.code.update(Path(__file__).with_name(name).read_bytes())
        self.done: dict[str, object] = {}
        complete = 0
        for line in path.read_bytes().splitlines(keepends=True) if path.exists() else ():
            try:
                key, answer = json.loads(line)
            except ValueError:
                break
            if not line.endswith(b"\n"):
                break
            self.done[key] = answer
            complete += len(line)
        if path.exists():
            with path.open("r+b") as file:
                file.truncate(complete)

    def get(self, engine, requests: list[tuple[dict, list[str]]], measure):
        """The answer for this batch, from disk if it is there."""
        digest = self.code.copy()
        digest.update(json.dumps([engine.name, engine.version, requests]).encode())
        key = digest.hexdigest()
        if key not in self.done:
            self.done[key] = json.loads(json.dumps(measure()))
            with self.path.open("ab") as file:
                file.write(json.dumps([key, self.done[key]]).encode() + b"\n")
        return self.done[key]


def run(measured: list, pooled, awkward: list, parts: Parts) -> tuple[list[dict], dict[str, dict]]:
    """Every row, and per engine its cells, its spills and its version."""
    rows, columns = [], {engine.name: {"schemas": [], "version": engine.version} for engine in measured}
    pooled = iter(pooled)
    while batch := list(islice(pooled, BATCH)):
        rows += [{"schema": schema, "values": len(values), "valid": sum(not breaks for _, breaks, *_ in values), "tests": offered(values)}
                 for schema, values in batch]
        requests = [(schema, wanted(schema, values)) for schema, values in batch]
        for engine in measured:
            columns[engine.name]["schemas"] += parts.get(engine, requests, lambda: [
                summary(schema, values, found) for (schema, values), found in zip(batch, ask_all(engine, requests), strict=True)])
        print(f"{len(rows)} schemas", file=sys.stderr, flush=True)
    requests = [(schema, asked) for *_, schema, asked in awkward]
    for engine in measured:
        columns[engine.name]["spills"] = parts.get(engine, requests, lambda: spills(awkward, ask_all(engine, requests)))
    return rows, columns


def main() -> None:
    options = argparse.ArgumentParser()
    options.add_argument("--xgrammar-python", help="interpreter with xgrammar, to measure its column again")
    xgrammar_python = options.parse_args().xgrammar_python
    logging.disable(logging.CRITICAL)
    odd = "".join([CLEF, *TEXT_NAMES, *TEXT_WORDS, *AWKWARD_WORDS, "\u00e9\u0130\x7f"])
    measured = [engines.OutlinesCore(), engines.LMFormatEnforcer(string.printable + odd + odd.swapcase()), engines.LLGuidance()]
    if engines.llama_converter.CONVERTER.exists():
        measured.append(LlamaCpp())
    if xgrammar_python:
        measured.append(Batched(xgrammar_python))
    rows, columns = run(measured, pools(), list(awkward_schemas()), Parts(PARTS))
    for name in ("llama.cpp", "xgrammar"):
        if name not in columns:
            columns[name] = recorded_column(name, rows)
    COVERAGE.write_text(as_json(rows, {name: columns[name] for name in ENGINES}), encoding="utf-8", newline="\n")
    PARTS.unlink()
    print(f"{len(rows)} schemas, {sum(row['values'] for row in rows)} values; " + ", ".join(columns))


def wanted(schema: dict, values: list) -> list[str]:
    return list(dict.fromkeys([*(text for _, _, usual, odd in values for text in usual + odd), *not_json(schema)]))


def spills(awkward: list, all_found: list[dict]) -> dict:
    """Per keyword: the arguments that stayed inside their string, and one that let the output leave it."""
    found: dict[str, dict] = {}
    for (keyword, argument, schema, asked), answer in zip(awkward, all_found, strict=True):
        cell = found.setdefault(keyword, {"built": 0, "left": 0, "kept": []})
        if "accept" not in answer:
            continue
        cell["built"] += 1
        invalid = [text for text in asked if text in answer["accept"] and is_wrong(schema, text)]
        if not invalid:
            cell["kept"].append(argument)
            continue
        cell["left"] += 1
        cell.setdefault("example", [schema, invalid[0]])
    return found


def is_wrong(schema: dict, text: str) -> bool:
    try:
        value = json.loads(text)
    except ValueError:
        return True
    return bool(broken_keywords(schema, value) - {"properties", "propertyNames"})


def recorded_column(name: str, rows: list[dict]) -> dict:
    recorded = json.loads(COVERAGE.read_text(encoding="utf-8"))
    kept = [{key: row[key] for key in ("schema", "values", "valid", "tests")} for row in recorded["schemas"]]
    if kept != rows:
        raise SystemExit(f"the schemas or values changed, so {name} has to be measured again")
    return recorded["engines"][name] | {"schemas": [row["engines"][name] for row in recorded["schemas"]]}


def as_json(rows: list[dict], columns: dict[str, dict]) -> str:
    lines = [json.dumps(row | {"engines": {name: column["schemas"][i] for name, column in columns.items()}}) for i, row in enumerate(rows)]
    head = {name: {key: column[key] for key in ("version", "spills")} for name, column in columns.items()}
    return '{\n"engines": ' + json.dumps(head) + ',\n"schemas": [\n' + ",\n".join(lines) + "\n]\n}\n"


if __name__ == "__main__":
    main()
