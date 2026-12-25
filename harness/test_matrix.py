"""The matrix must label engines that are wrong in known ways correctly.

Each planted engine is `jsonschema` with one deliberate fault, so the right label is known before
the harness runs.
"""
import json
import re

import jsonschema
import pytest

import engines
import matrix
from cases import INTEGER, INTEGER_KEYWORDS, INTEGER_VALUES, STRING, STRING_KEYWORDS, STRING_VALUES, Case
from gbnf import Grammar

MIN_LENGTH = Case("minLength", STRING, {"minLength": STRING_KEYWORDS["minLength"]}, STRING_VALUES)
LENGTH_AND_PATTERN = Case("pattern + maxLength", STRING,
                          {k: STRING_KEYWORDS[k] for k in ("pattern", "maxLength")}, STRING_VALUES)


class Planted:
    """Obeys `rewrite(schema)` instead of the schema it was given."""
    name = "planted"

    def __init__(self, rewrite=lambda schema: schema, also_rejects=(), also_accepts=()):
        self.rewrite, self.also_rejects, self.also_accepts = rewrite, also_rejects, also_accepts

    def build(self, schema):
        validator = jsonschema.Draft202012Validator(self.rewrite(schema))
        return lambda text: text in self.also_accepts or (
            text not in self.also_rejects and validator.is_valid(json.loads(text)))


def without(schema, keyword):
    return {name: value for name, value in schema.items() if name != keyword}


def cell(case, engine):
    return matrix.run_case(case, [engine])["engines"]["planted"]


def test_a_correct_engine_is_enforced_everywhere():
    assert cell(MIN_LENGTH, Planted())["label"] == "enforced"
    pair = cell(LENGTH_AND_PATTERN, Planted())
    assert (pair["label"], pair["combination"], pair["keywords_leaked"]) == ("enforced", [], [])


def test_an_ignored_keyword_is_not_enforced():
    found = cell(MIN_LENGTH, Planted(lambda schema: without(schema, "minLength")))
    too_short = sum(len(value) < 3 for value in STRING_VALUES)
    assert (found["label"], found["invalid_accepted"]) == ("not_enforced", too_short)


def test_a_keyword_that_never_works_is_not_a_combination_effect():
    pair = cell(LENGTH_AND_PATTERN, Planted(lambda schema: without(schema, "maxLength")))
    assert pair["label"] == "not_enforced"
    assert pair["keywords_leaked"] == ["maxLength"]
    assert pair["alone"] == {"pattern": "enforced", "maxLength": "not_enforced"}
    assert pair["combination"] == []


@pytest.mark.parametrize("dropped", ["pattern", "maxLength"])
def test_a_keyword_lost_only_in_the_pair_is_named(dropped):
    engine = Planted(lambda schema: without(schema, dropped) if {"pattern", "maxLength"} <= set(schema) else schema)
    pair = cell(LENGTH_AND_PATTERN, engine)
    assert pair["alone"] == {"pattern": "enforced", "maxLength": "enforced"}
    assert (pair["keywords_leaked"], pair["combination"]) == ([dropped], [f"drops {dropped}"])


def test_one_leaked_boundary_value_is_enough():
    found = cell(MIN_LENGTH, Planted(also_accepts=['"ab"']))
    assert (found["label"], found["invalid_accepted"]) == ("not_enforced", 1)


def test_a_leak_through_one_spelling_counts():
    case = Case("maximum", INTEGER, {"maximum": INTEGER_KEYWORDS["maximum"]}, INTEGER_VALUES)
    assert cell(case, Planted(also_accepts=["1.0e+03"]))["invalid_accepted"] == 1


def test_overstrictness_is_reported_and_traced_to_the_base_schema():
    strict = {text for text in matrix.renderings("abcde")}
    always = cell(MIN_LENGTH, Planted(also_rejects=strict))
    assert (always["label"], always["valid_rejected"], always["valid_rejected_without_keywords"]) == (
        "rejects_valid", 1, 1)
    tighter = Planted(lambda schema: schema | {"minLength": 4} if "minLength" in schema else schema)
    with_keyword = cell(MIN_LENGTH, tighter)
    assert with_keyword["label"] == "rejects_valid"
    assert with_keyword["valid_rejected_without_keywords"] == 0


def test_overstrictness_that_needs_both_keywords_is_a_combination_effect():
    engine = Planted(lambda schema: schema | {"maxLength": 1} if {"pattern", "maxLength"} <= set(schema) else schema)
    assert cell(LENGTH_AND_PATTERN, engine)["combination"] == ["rejects valid values"]


def test_leaking_does_not_hide_overstrictness():
    found = cell(MIN_LENGTH, Planted(lambda schema: {"type": "string", "maxLength": 3}))
    assert found["label"] == "not_enforced"
    assert found["valid_rejected"] > 0
    row = matrix.run_case(MIN_LENGTH, [Planted(lambda schema: {"type": "string", "maxLength": 3})])
    assert "rejects valid" in matrix.describe(row["engines"]["planted"], row)


def test_enforcement_the_base_schema_already_had_is_marked():
    closed = Planted(lambda schema: schema | {"minLength": 3})
    assert cell(MIN_LENGTH, closed)["same_without_keywords"] is True
    assert cell(MIN_LENGTH, Planted())["same_without_keywords"] is False


class Declining(Planted):
    def __init__(self, declines):
        super().__init__()
        self.declines = declines

    def build(self, schema):
        if self.declines(schema):
            raise engines.Refused("unsupported")
        return super().build(schema)


def test_refusals():
    assert cell(MIN_LENGTH, Declining(lambda schema: True))["label"] == "refused"
    pair = cell(LENGTH_AND_PATTERN, Declining(lambda schema: {"pattern", "maxLength"} <= set(schema)))
    assert (pair["label"], pair["combination"]) == ("refused", ["refuses the pair"])
    alone_too = cell(LENGTH_AND_PATTERN, Declining(lambda schema: "pattern" in schema))
    assert (alone_too["label"], alone_too["combination"]) == ("refused", [])


@pytest.mark.parametrize("fails_in_build", [True, False])
def test_a_crash_is_an_error_not_a_refusal(fails_in_build):
    class Broken(Planted):
        def build(self, schema):
            def crash(text):
                raise KeyError("bug")
            return crash("") if fails_in_build else crash
    assert cell(MIN_LENGTH, Broken())["label"] == "error"


class NamesAsText(Planted):
    """Applies the rules of a property only when its name is written the usual way, like an engine that compares text."""

    def build(self, schema):
        def accepts(text):
            seen = {}
            for name, value in re.findall(r'"([^"]+)":("[^"]*"|[^,}]+)', text):
                seen.setdefault(name, []).append(json.loads(value))
            rules = schema.get("properties", {})
            return all(jsonschema.Draft202012Validator(rules.get(name, {})).is_valid(value)
                       for name, values in seen.items() for value in values) and set(schema.get("required", ())) <= set(seen)
        return accepts


def test_a_leak_that_needs_an_escaped_name_is_found_and_labelled():
    case = Case("open object", {"type": "object", "required": ["a"]},
                {"properties": {"properties": {"a": {"type": "integer", "minimum": 3}}}}, [{"a": 5}, {"a": 0}, {"a": "x"}])
    row = matrix.run_case(case, [NamesAsText()])
    found = row["engines"]["planted"]
    assert (found["label"], found["invalid_accepted"], found["only_with_odd_name"]) == ("not_enforced", 2, 2)
    assert row["probes"][1]["only_as"]["planted"] == '{"a":5,"\\u0061":0}'
    assert matrix.describe(found, row) == "**not enforced** 2/2 (2 only with an odd name)"


def test_every_odd_spelling_parses_back_to_the_value():
    pool = [{"a": 5}, {"b": 1}, {}, {"a": 5, "b": 2, "c": 3}]
    for value in ({"a": 0}, {"a": 1, "b": {"c": [1, {"d": "x"}]}}, [{"n": 1}], {"\u00e9\U0001d11e": 1}):
        texts = matrix.odd_name_renderings(value, pool)
        assert texts and all(json.loads(text) == value for text in texts)
    assert matrix.odd_name_renderings("a", pool) == []
    assert '{"a":0,"a":0}' in matrix.odd_name_renderings({"a": 0}, pool)


def test_every_rendering_parses_back_to_the_value():
    for value in (12, 2.5, "a\"b\u00e9", {"a": 1, "b": [1, "x"]}, None, True):
        texts = matrix.renderings(value)
        assert len(set(texts)) == len(texts)
        assert all(json.loads(text) == value for text in texts)


@pytest.mark.parametrize("grammar, accepted, rejected", [
    ('root ::= "a" | "b"+ [0-9]?', ["a", "b", "bbb7"], ["", "ab", "b77"]),
    ('root ::= "x"{2,3} item{0,1}\nitem ::= ("," [^a-c]){2}', ["xx", "xxx,d,e"], ["x", "xxxx", "xx,d", "xx,a,d"]),
    ('root ::= | " " | "\\n"{1,2} [ \\t]{0,20}', ["", " ", "\n\n\t "], ["  ", "\n\n\n"]),
    ('root ::= "\\"" ([^"\\\\\\x7F\\x00-\\x1F] | [\\\\] "n")* "\\""', ['"ab"', '"\\n"'], ['"a', '"\n"', '"\\t"']),
    ('root ::= "[" (root ("," root)*)? "]"', ["[]", "[[],[[]]]"], ["[", "[,]"]),
    ('root ::= [a\\-z] [-x] # note', ["a-", "-x"], ["b-", "az"]),
])
def test_gbnf(grammar, accepted, rejected):
    matches = Grammar(grammar).matches
    assert [text for text in accepted if not matches(text)] == []
    assert [text for text in rejected if matches(text)] == []


def test_outlines_is_driven_through_its_index():
    """0.2.14's Index loses decimals its own regex allows (outlines-core #310); the matrix must see that."""
    engine = engines.OutlinesCore()
    accepts = engine.build({"type": "number"})
    assert accepts("15") and not accepts("1.5")


def test_lm_format_enforcer_ending_early_is_an_error():
    """0.11.3 thinks the string is over at a non-ASCII character that `minLength` still needs."""
    accepts = engines.LMFormatEnforcer("abc\u00e9\"").build({"type": "string", "minLength": 2})
    assert accepts('"ab\u00e9"')
    with pytest.raises(RuntimeError, match="before the JSON was complete"):
        accepts('"\u00e9ab"')


def test_a_schema_llguidance_cannot_compile_is_a_refusal():
    with pytest.raises(engines.Refused, match="uniqueItems"):
        engines.LLGuidance().build({"type": "array", "uniqueItems": True})


def test_xgrammar_answers_come_from_the_record_only():
    """The matrix environment has no xgrammar, so a text nobody asked it about must not count as rejected."""
    accepts = engines.XGrammar().build({"type": "integer", "minimum": 100})
    assert accepts("100") and not accepts("99")
    with pytest.raises(KeyError):
        accepts("123456789")
    with pytest.raises(LookupError, match="--xgrammar-python"):
        engines.XGrammar().build({"type": "integer", "minimum": 123456789})


def test_a_schema_xgrammar_cannot_convert_is_a_refusal():
    with pytest.raises(engines.Refused, match="minItems is greater"):
        engines.XGrammar().build({"type": "array", "minItems": 2})
