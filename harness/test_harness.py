"""The harness has to name the right dropped half, so it is tested on engines with planted faults."""
import dataclasses
from pathlib import Path

import jsonschema
import pytest

import combinations as c
import schema_liar

PAIR = c.PAIRS[0]
README = Path(__file__).parent.parent / "README.md"


def engine_ignoring(*ignored):
    """Enforces every keyword alone, but forgets `ignored` when keywords are combined."""
    def build(schema):
        combined = PAIR.first in schema and PAIR.second in schema
        kept = {k: v for k, v in schema.items() if not (combined and k in ignored)}
        return jsonschema.Draft202012Validator(kept).is_valid
    return build


@pytest.mark.parametrize("ignored, expected", [
    ((), "enforces both"),
    (("pattern",), "drops pattern"),
    (("maxLength",), "drops maxLength"),
    (("pattern", "maxLength"), "drops pattern and maxLength"),
])
def test_the_dropped_half_is_named(ignored, expected):
    assert c.verdict(engine_ignoring(*ignored), PAIR) == expected


def test_a_keyword_that_never_works_is_not_blamed_on_combining():
    def no_lengths(schema):
        return jsonschema.Draft202012Validator({k: v for k, v in schema.items() if k != "maxLength"}).is_valid
    assert c.verdict(no_lengths, PAIR) == "n/a (maxLength not enforced alone)"


def test_refusing_only_the_combination_is_reported_as_a_refusal():
    def build(schema):
        if len(schema) > 2:
            raise c.Refused("both")
        return jsonschema.Draft202012Validator(schema).is_valid
    assert c.verdict(build, PAIR) == "refuses the schema"


def test_an_unexpected_crash_is_not_swallowed():
    def build(schema):
        raise RuntimeError("engine bug")
    with pytest.raises(RuntimeError):
        c.verdict(build, PAIR)


@pytest.mark.parametrize("pair", c.PAIRS, ids=lambda p: f"{p.first}+{p.second}")
def test_each_forbidden_value_breaks_one_half_only(pair):
    c.check_probes(pair)


def test_a_probe_that_breaks_both_halves_is_rejected():
    with pytest.raises(ValueError, match="breaks_second"):
        c.check_probes(dataclasses.replace(PAIR, breaks_second="TOO LONG"))


# One allowed value per single-keyword case: an engine that rejects everything must not look strict.
ALLOWED = {
    "integer minimum": 7, "integer maximum": 3, "number minimum (sign)": 1, "exclusiveMinimum": 6,
    "exclusiveMaximum": 4, "multipleOf": 6, "const (number)": 42, "const (string)": "LOCKED",
    "integer type vs float": 3, "integer-vs-number (int required, float given)": {"n": 2},
    "string pattern": "ABC", "string maxLength": "ab", "string minLength": "abc", "enum casing": "Yes",
    "format: email": "a@example.com", "format: date-time": "2026-12-24T00:00:00Z",
    "format: uuid": "123e4567-e89b-12d3-a456-426614174000", "array minItems": [1, 2], "array maxItems": [1],
    "array uniqueItems": [1, 2], "array contains": [9], "prefixItems/tuple (wrong type at index 1)": ["ok", 1],
    "nested numeric bound": {"n": 6}, "additionalProperties:false": {"a": "x"},
    "dependentRequired": {"a": "x", "b": "y"}, "propertyNames pattern": {"good": "x"},
}


@pytest.mark.parametrize("label, schema, _forbidden", schema_liar.CASES, ids=[case[0] for case in schema_liar.CASES])
def test_llguidance_accepts_an_allowed_value_or_refuses_the_schema(label, schema, _forbidden):
    assert not schema_liar.schema_forbids(schema, ALLOWED[label])
    assert schema_liar.llguidance_accepts(schema, ALLOWED[label]) in (True, None)


@pytest.mark.parametrize("label, schema, _forbidden", schema_liar.CASES, ids=[case[0] for case in schema_liar.CASES])
def test_llama_cpp_accepts_an_allowed_value(label, schema, _forbidden):
    assert schema_liar.llama_cpp_accepts(schema, ALLOWED[label]) is True


@pytest.mark.parametrize("column, accepts, published", [
    ("outlines-core", schema_liar.outlines_accepts, 11), ("lm-format-enforcer", schema_liar.lmfe_accepts, 15),
    ("llguidance", schema_liar.llguidance_accepts, 0), ("llama.cpp", schema_liar.llama_cpp_accepts, 7)])
def test_the_totals_in_the_readme_are_what_the_engines_do(column, accepts, published):
    lines = README.read_text(encoding="utf-8").splitlines()
    head = next(line for line in lines if line.startswith("| constraint class |"))
    total = next(line for line in lines if line.startswith("| **fail-open total (of 26)**"))
    shown = dict(zip(head.split(" | "), total.replace("**", "").split(" | ")))
    assert int(shown[column]) == published
    assert sum(accepts(schema, value) is True for _, schema, value in schema_liar.CASES) == published
