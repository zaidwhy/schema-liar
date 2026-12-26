"""Do constrained-decoding engines silently accept output their JSON Schema forbids?

For each (schema, forbidden_value) where jsonschema REJECTS the value, ask each engine whether it
would still let a model emit that value's JSON form. A "yes" is a silent fail-open: the caller
believes the structured output is schema-guaranteed, but the engine does not enforce the constraint.

Engines under test (none needs a GPU or a model):
  - outlines-core : the schema->regex core used by Outlines and downstream serving stacks.
  - lm-format-enforcer : a character-level JSON-schema parser used by many local serving setups.
  - llguidance : a byte-level grammar engine; it refuses keywords it does not implement.
  - llama.cpp : the grammar its converter emits, as recorded in results/llama_cpp_grammars.json.
  - xgrammar : only if installed (it pulls in torch).
"""

from __future__ import annotations

import json
import re

import combinations
import jsonschema
from engines import LlamaCpp, Refused
from lmformatenforcer import JsonSchemaParser
from outlines_core.json_schema import build_regex_from_schema

LLAMA_CPP = LlamaCpp()

# label, schema, a value the schema FORBIDS (verified against jsonschema at runtime).
# `format` cases need the format-checker enabled in jsonschema to count as forbidden; schema_forbids
# turns the checker on so e.g. "not-an-email" is genuinely rejected by ground truth.
CASES = [
    # --- numeric bounds (the original fail-open cluster) ---
    ("integer minimum", {"type": "integer", "minimum": 5}, 3),
    ("integer maximum", {"type": "integer", "maximum": 10}, 9999),
    ("number minimum (sign)", {"type": "number", "minimum": 0}, -1),
    ("exclusiveMinimum", {"type": "integer", "exclusiveMinimum": 5}, 5),
    ("exclusiveMaximum", {"type": "integer", "exclusiveMaximum": 5}, 5),
    ("multipleOf", {"type": "integer", "multipleOf": 3}, 4),
    # --- const / type ---
    ("const (number)", {"const": 42}, 7),
    ("const (string)", {"const": "LOCKED"}, "unlocked"),
    ("integer type vs float", {"type": "integer"}, 3.5),
    ("integer-vs-number (int required, float given)",
     {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"],
      "additionalProperties": False}, {"n": 2.5}),
    # --- strings ---
    ("string pattern", {"type": "string", "pattern": "^[A-Z]{3}$"}, "abcd"),
    ("string maxLength", {"type": "string", "maxLength": 3}, "abcdef"),
    ("string minLength", {"type": "string", "minLength": 3}, "a"),
    ("enum casing", {"enum": ["Yes", "No"]}, "yes"),
    ("format: email", {"type": "string", "format": "email"}, "not-an-email"),
    ("format: date-time", {"type": "string", "format": "date-time"}, "2026-99-99"),
    ("format: uuid", {"type": "string", "format": "uuid"}, "xyz"),
    # --- arrays ---
    ("array minItems", {"type": "array", "items": {"type": "integer"}, "minItems": 2}, [1]),
    ("array maxItems", {"type": "array", "items": {"type": "integer"}, "maxItems": 1}, [1, 2, 3]),
    ("array uniqueItems", {"type": "array", "items": {"type": "integer"}, "uniqueItems": True}, [1, 1]),
    ("array contains",
     {"type": "array", "items": {"type": "integer"}, "contains": {"const": 9}}, [1, 2, 3]),
    ("prefixItems/tuple (wrong type at index 1)",
     {"type": "array", "prefixItems": [{"type": "string"}, {"type": "integer"}]},
     ["ok", "should-be-int"]),
    # --- object-shape constraints ---
    (
        "nested numeric bound",
        {"type": "object", "properties": {"n": {"type": "integer", "minimum": 5}},
         "required": ["n"], "additionalProperties": False},
        {"n": 3},
    ),
    (
        "additionalProperties:false",
        {"type": "object", "properties": {"a": {"type": "string"}}, "additionalProperties": False},
        {"a": "x", "b": "SMUGGLED"},
    ),
    (
        "dependentRequired",
        {"type": "object", "properties": {"a": {"type": "string"}, "b": {"type": "string"}},
         "dependentRequired": {"a": ["b"]}},
        {"a": "present"},  # a present but b missing -> forbidden
    ),
    (
        "propertyNames pattern",
        {"type": "object", "propertyNames": {"pattern": "^[a-z]+$"},
         "additionalProperties": {"type": "string"}},
        {"BAD_KEY": "x"},
    ),
]


def schema_forbids(schema: dict, value) -> bool:
    # format-assertion ON so `format` keywords are enforced by ground truth, not treated as annotations.
    validator_cls = jsonschema.validators.validator_for(schema)
    validator = validator_cls(
        schema, format_checker=validator_cls.FORMAT_CHECKER
    )
    errors = list(validator.iter_errors(value))
    return len(errors) > 0


def outlines_accepts(schema: dict, value) -> bool | None:
    """True = accepts forbidden value (fail-open); False = rejects; None = engine refused the schema (loud)."""
    try:
        regex = build_regex_from_schema(json.dumps(schema))
    except Exception:
        return None
    s = json.dumps(value, separators=(",", ":"))
    try:
        return re.fullmatch(regex, s) is not None
    except re.error:
        return False


def lmfe_accepts(schema: dict, value) -> bool | None:
    """Walk the JSON form char by char through the parser; accepted iff every char is allowed and it can end."""
    try:
        parser = JsonSchemaParser(schema)
    except Exception:
        return None
    s = json.dumps(value)
    cur = parser
    try:
        for ch in s:
            if ch not in cur.get_allowed_characters():
                return False
            cur = cur.add_character(ch)
        return cur.can_end()
    except Exception:
        return None


def llguidance_accepts(schema: dict, value) -> bool | None:
    """True = accepts forbidden value (fail-open); False = rejects; None = engine refused the schema (loud)."""
    try:
        return combinations.llguidance(schema)(value)
    except combinations.Refused:
        return None


def llama_cpp_accepts(schema: dict, value) -> bool | None:
    """True = the recorded grammar matches the forbidden value (fail-open); False = it does not; None = refused."""
    try:
        accepts = LLAMA_CPP.build(schema)
    except Refused:
        return None
    return any(accepts(json.dumps(value, separators=separators)) for separators in ((",", ":"), (", ", ": ")))


def xgrammar_accepts(schema: dict, value) -> bool | None:
    """True = grammar accepts forbidden value's JSON string (fail-open); False = rejects;
    None = engine refused the schema OR xgrammar is not installed.

    xgrammar is a token-masking engine, but it exposes a tokenizer-free string matcher in
    `xgrammar.testing` for exactly this kind of grammar check. The helper name has moved across
    versions, so we probe for whichever is present.
    """
    try:
        import xgrammar as xgr  # lazy: optional third engine
    except Exception:
        return None
    try:
        grammar = xgr.Grammar.from_json_schema(json.dumps(schema))
    except Exception:
        return None
    s = json.dumps(value)
    matcher = None
    for name in ("_match_grammar_with_string", "match_grammar_with_string",
                 "_is_grammar_accept_string", "is_grammar_accept_string"):
        matcher = getattr(getattr(xgr, "testing", object), name, None)
        if matcher is not None:
            break
    if matcher is None:
        return None
    try:
        return bool(matcher(grammar, s))
    except Exception:
        return None


def xgrammar_available() -> bool:
    try:
        import xgrammar  # noqa: F401
        return True
    except Exception:
        return False


def mark(x) -> str:
    return {True: "FAILS OPEN", False: "enforced", None: "refused(loud)"}[x]


def main():
    engines = [("outlines-core", outlines_accepts), ("lm-format-enforcer", lmfe_accepts),
               ("llguidance", llguidance_accepts), ("llama.cpp", llama_cpp_accepts)]
    if xgrammar_available():
        engines.append(("xgrammar", xgrammar_accepts))

    headers = "".join(f"{name:<20}" for name, _ in engines)
    width = 46 + 20 * len(engines)
    print(f"{'constraint':<46}{headers}")
    print("-" * width)
    drop = {name: 0 for name, _ in engines}
    all_open = 0
    tested = 0
    skipped = []
    for label, schema, forbidden in CASES:
        if not schema_forbids(schema, forbidden):
            # Ground truth cannot assert this constraint here (e.g. a `format` checker is not
            # installed), so we cannot call a fail-open. Report it as untestable, do not count it.
            skipped.append(label)
            print(f"{label:<46}(ground truth does not forbid - skipped)")
            continue
        tested += 1
        verdicts = []
        for name, fn in engines:
            v = fn(schema, forbidden)
            verdicts.append(v)
            if v is True:
                drop[name] += 1
        if all(v is True for v in verdicts):
            all_open += 1
        cells = "".join(f"{mark(v):<20}" for v in verdicts)
        print(f"{label:<46}{cells}")
    print("-" * width)
    counts = ", ".join(f"{name} {drop[name]}/{tested}" for name, _ in engines)
    print(f"fail-open counts (of {tested} testable): {counts}; all-engines {all_open}/{tested}")
    if skipped:
        print(f"skipped (ground truth could not assert): {', '.join(skipped)}")


if __name__ == "__main__":
    main()
