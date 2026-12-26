"""What a user sees from `schema-liar lint`: findings, pointers, exit codes and errors."""
import json
from pathlib import Path

import pytest

from schema_liar_lint import cli
from schema_liar_lint.lint import MAX_BYTES, MAX_DEPTH, lint, load_support, parse_schema

ROOT = Path(__file__).resolve().parents[1]
OUTLINES, LMFE, LLAMA = "outlines-core", "lm-format-enforcer", "llama.cpp"


def run(capsys, tmp_path, schema, *args, engine=OUTLINES):
    path = tmp_path / "schema.json"
    path.write_bytes(schema if isinstance(schema, bytes) else json.dumps(schema).encode())
    code = cli.main(["lint", str(path), "--engine", engine, *args])
    out, err = capsys.readouterr()
    return code, " ".join(out.split()), err      # the text is wrapped, so compare it unwrapped


def report(schema, engine=OUTLINES):
    return lint(parse_schema(json.dumps(schema).encode()), engine)


def found(schema, engine=OUTLINES):
    return {(f.pointer, f.verdict) for f in report(schema, engine).findings}


def at(verdict, schema, engine=OUTLINES):
    return {pointer for pointer, kind in found(schema, engine) if kind == verdict}


def held(schema, engine=OUTLINES):
    return {e.pointer: e for e in report(schema, engine).enforced}


BOUND = {"type": "integer", "minimum": 5}


def test_text_names_the_place_the_count_the_evidence_and_the_fix(capsys, tmp_path):
    code, out, _ = run(capsys, tmp_path, {"type": "object", "properties": {"age": {"type": "integer", "minimum": 3}}})
    assert code == 1
    assert "NOT ENFORCED #/properties/age/minimum outlines-core 0.2.14 does not enforce minimum: " \
           "5 of 5 invalid probe values got through, for example 0. evidence results/matrix.json (integer minimum)" in out
    assert "instead No schema change recovers this." in out


def test_a_verdict_from_another_value_says_so_and_names_that_value(capsys, tmp_path):
    [leak] = [f for f in report({"type": "integer", "minimum": 1010}, LLAMA).findings if f.verdict == "not_enforced"]
    assert "7 of 84 invalid probe values got through, for example 110" in leak.message
    assert "other values than yours" not in leak.message
    _, out, _ = run(capsys, tmp_path, {"type": "integer", "multipleOf": 7})
    assert "against multipleOf 3. Measured with other values than yours" in out


def test_enforced_is_reported_as_a_number_of_probes(capsys, tmp_path):
    code, out, _ = run(capsys, tmp_path, {"type": "integer", "minimum": 3}, engine="llguidance")
    assert code == 0
    assert "minimum: no counterexample in 5 invalid probe values at #/minimum" in out
    _, out, _ = run(capsys, tmp_path, {"type": "string", "maxLength": 9}, engine="llguidance")
    assert "invalid probe values, measured with other values than yours at #/maxLength" in out


def test_json_output_is_one_document_with_the_same_findings(tmp_path, capsys):
    path = tmp_path / "s.json"
    path.write_text(json.dumps({"type": "integer", "minimum": 3}))
    assert cli.main(["lint", str(path), "--engine", OUTLINES, "--format", "json"]) == 1
    doc = json.loads(capsys.readouterr().out)
    assert (doc["engine"], doc["engine_version"]) == (OUTLINES, "0.2.14")
    assert [(f["pointer"], f["verdict"]) for f in doc["findings"]] == [("/minimum", "not_enforced")]
    assert [(e["pointer"], e["probes"], e["same_value"]) for e in doc["enforced"]] == [("/type", 45, False)]


def test_a_verdict_that_depends_on_the_value_is_not_generalised():
    assert at("not_enforced", {"type": "integer", "minimum": 100}, LLAMA) == {"/minimum"}
    assert "/minimum" in held({"type": "integer", "minimum": 3}, LLAMA)
    [unknown] = [f for f in report({"type": "integer", "minimum": 12345678}, LLAMA).findings
                 if f.verdict == "unknown" and f.pointer == "/minimum"]
    assert "held for" in unknown.message and "let invalid values through for 100, 1010" in unknown.message
    bounded = {"type": "integer", "minimum": 12345678, "maximum": 87654321}
    assert "/minimum" in at("unknown", bounded, LLAMA) and not held(bounded, LLAMA)


def test_a_minimum_of_one_is_not_blamed_for_what_longer_minimums_do():
    assert at("not_enforced", {"type": "string", "minLength": 3}, LLAMA) == {"/minLength"}
    assert at("not_enforced", {"type": "string", "minLength": 1}, LLAMA) == set()
    assert "/minLength" in held({"type": "string", "minLength": 1}, LLAMA)


def test_engine_that_cannot_write_valid_values_gets_a_warning_that_does_not_fail(capsys, tmp_path):
    code, out, _ = run(capsys, tmp_path, {"type": "number"})
    assert code == 0
    assert 'WARNING #/type outlines-core 0.2.14 cannot produce some valid values under type "number"' in out
    assert "for example 2.5" in out


def test_a_warning_goes_away_with_the_keyword_that_removes_the_mismatch():
    open_object = {"type": "object", "properties": {"a": {"type": "integer"}}}
    [warning] = report(open_object).findings
    assert (warning.pointer, warning.verdict) == ("/properties", "rejects_valid")
    assert warning.advice.startswith('Add "additionalProperties": false')
    assert found(open_object | {"additionalProperties": False}) == set()


def test_loss_the_engine_already_had_is_not_blamed_on_the_keyword():
    schema = {"type": "object", "properties": {"a": {"type": "integer"}}, "required": ["a"]}
    assert at("rejects_valid", schema) == {"/properties"}
    assert "/minimum" not in at("rejects_valid", {"type": "number", "minimum": 2.5})


def test_enforcement_the_engine_has_without_the_keyword_is_marked(capsys, tmp_path):
    closed = {"type": "object", "properties": {"a": {"type": "integer"}}, "additionalProperties": False}
    assert held(closed)["/additionalProperties"].same_without
    assert not held(closed, "llguidance")["/additionalProperties"].same_without
    assert "the engine does this without the keyword too" in run(capsys, tmp_path, closed)[1]


def test_limits_of_a_measurement_are_shown(capsys, tmp_path):
    _, out, _ = run(capsys, tmp_path, {"type": "array", "maxItems": 4})
    assert "maxItems: no counterexample in 9 invalid probe values; checked on the engine's regex" in out
    _, out, _ = run(capsys, tmp_path, {"type": "string", "pattern": "[a-z][0-9]"}, engine=LLAMA)
    assert "the engine logs a warning about it" in out


def test_build_that_fails_later_is_its_own_verdict(capsys, tmp_path):
    code, out, _ = run(capsys, tmp_path, {"type": "integer", "const": 42}, engine=LMFE)
    assert code == 1
    assert "BUILDS, THEN FAILS #/const" in out
    assert "fails at generation time, on 5 of 5 probe values" in out
    assert "/const" not in held({"type": "integer", "const": 42}, LMFE)


def test_refused_schema_fails(capsys, tmp_path):
    code, out, _ = run(capsys, tmp_path, {"type": "array", "uniqueItems": True}, engine="llguidance")
    assert code == 1
    assert "REFUSED #/uniqueItems" in out


def test_required_is_judged_by_whether_its_names_are_listed():
    listed = {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"]}
    assert "/required" in held(listed)
    unlisted = {"type": "object", "additionalProperties": {"type": "integer"}, "required": ["a"]}
    assert at("not_enforced", unlisted) == {"/required"}
    assert "/required" in at("unknown", listed | {"required": ["z"]})


def test_unmeasured_keyword_is_shown_and_fails_unless_allowed(capsys, tmp_path):
    schema = {"type": "integer", "not": {"const": 3}}
    code, out, _ = run(capsys, tmp_path, schema)
    assert code == 3
    assert "UNKNOWN" in out and "#/not" in out
    assert run(capsys, tmp_path, schema, "--allow-unknown")[0] == 0
    assert run(capsys, tmp_path, {"properties": {"a": schema, "b": BOUND}}, "--allow-unknown")[0] == 1


@pytest.mark.parametrize("schema, pointer", [
    ({"properties": {"a": {"properties": {"b": BOUND}}}}, "/properties/a/properties/b/minimum"),
    ({"items": BOUND}, "/items/minimum"),
    ({"prefixItems": [{"type": "string"}, BOUND]}, "/prefixItems/1/minimum"),
    ({"anyOf": [{"type": "null"}, BOUND]}, "/anyOf/1/minimum"),
    ({"oneOf": [BOUND]}, "/oneOf/0/minimum"),
    ({"allOf": [BOUND]}, "/allOf/0/minimum"),
    ({"additionalProperties": BOUND}, "/additionalProperties/minimum"),
    ({"$ref": "#/$defs/n", "$defs": {"n": BOUND}}, "/$defs/n/minimum"),
    ({"properties": {"a/b~c": BOUND}}, "/properties/a~1b~0c/minimum"),
    ({"$ref": "#/$defs/a~1b%25", "$defs": {"a/b%": BOUND}}, "/$defs/a~1b%/minimum"),
])
def test_finds_a_dropped_bound_wherever_it_sits(schema, pointer):
    assert at("not_enforced", schema) == {pointer}


def test_recursive_reference_terminates_and_reports_once():
    tree = {"$ref": "#/$defs/node", "$defs": {"node": {
        "type": "object", "properties": {"size": BOUND, "next": {"$ref": "#/$defs/node"}}}}}
    leaks = [f.pointer for f in report(tree).findings if f.verdict == "not_enforced"]
    assert leaks == ["/$defs/node/properties/size/minimum"]
    assert at("not_enforced", {"properties": {"n": BOUND, "self": {"$ref": "#"}}}) == {"/properties/n/minimum"}


def test_property_names_and_annotations_are_not_mistaken_for_keywords():
    schema = {"properties": {"minimum": {"type": "integer"}}, "default": BOUND, "$defs": {"u": BOUND}}
    assert at("not_enforced", schema) == set()


def test_reference_that_is_not_followed_is_unknown():
    assert "/$ref" in at("unknown", {"$ref": "https://example.com/s.json"})
    nested = {"$defs": {"n": BOUND}, "properties": {
        "a": {"$id": "https://example.com/a", "properties": {"b": {"$ref": "#/$defs/n"}}}}}
    assert at("not_enforced", nested) == set()
    assert "/properties/a/properties/b/$ref" in at("unknown", nested)


def test_combination_blames_the_half_each_engine_drops(capsys, tmp_path):
    both = {"type": "string", "pattern": "^[a-z]+$", "maxLength": 4}
    assert at("not_enforced", both, OUTLINES) == {"/pattern"}
    assert at("not_enforced", both, LLAMA) == {"/maxLength"}
    assert at("refused", both, LMFE) == {""}
    assert found(both, "llguidance") == set()
    assert "drops pattern when maxLength is on the same value" in run(capsys, tmp_path, both)[1]


def test_unmeasured_combination_of_enforced_keywords_is_unknown():
    schema = {"type": "string", "format": "uuid", "maxLength": 4}
    assert at("unknown", schema, "llguidance") == {""}


def test_enum_that_already_fits_the_dropped_keyword_is_not_a_false_alarm():
    assert at("not_enforced", {"type": "string", "enum": ["abc"], "maxLength": 4}) == set()
    assert at("not_enforced", {"type": "string", "enum": ["ab", "abcdef"], "maxLength": 4}) == {"/maxLength"}


STRING = {"type": "string", "pattern": "^[a-z]+$"}


@pytest.mark.parametrize("engine", load_support()["engines"])
@pytest.mark.parametrize("schema", [
    {"$defs": {"p": STRING}, "type": "string", "$ref": "#/$defs/p", "maxLength": 5},
    {"$defs": {"p": {"type": "string", "enum": ["ab", "abcdefgh"]}}, "type": "string", "$ref": "#/$defs/p",
     "maxLength": 5},
    {"type": "integer", "exclusiveMinimum": 12345678}, {"type": "array", "maxItems": 0},
    {"type": "string", "pattern": "^(?=.*x)[a-z]+$"}, {"type": "string", "pattern": r"^\ba+$"},
    {"type": "string", "pattern": r"^(a|b)\1$"}, {"type": "string", "pattern": "^.*$"},
    {"type": "string", "pattern": r"^\p{L}+$"}, {"type": "string", "pattern": "("},
    {"type": "object", "properties": {"n": {"$ref": "#"}}, "additionalProperties": False},
    {"$defs": {"a/b": {"type": "integer"}}, "$ref": "#/$defs/a~1b"},
    {"type": "object", "properties": {"a": {"type": "integer"}, "b": {"$ref": "#/properties/a"}},
     "additionalProperties": False},
    {"type": "object", "properties": {"a": {"type": "string"}}, "minProperties": 2},
    {"type": "string", "format": "uuid", "minLength": 0},
    {"type": "string", "minLength": 3, "maxLength": 2}, {"type": "string", "enum": ["a"], "pattern": "^[A-Z]+$"},
    {"type": "object", "properties": {"a": {"type": "string"}}, "additionalProperties": False, "minProperties": 2}, {"type": "string", "enum": ['a"b']},
], ids=lambda s: json.dumps(s)[:60])
def test_a_shape_that_was_not_measured_never_gets_an_all_clear(schema, engine):
    assert {f.verdict for f in report(schema, engine).findings} & {"unknown", "not_enforced", "refused", "error"}


@pytest.mark.parametrize("schema, pointer", [
    ({"type": ["integer", "string"], "maximum": 5}, "/maximum"),
    ({"type": "string", "format": "hostname"}, "/format"),
    ({"type": "string", "pattern": "^a"}, "/pattern"),
    ({"type": "array", "contains": {"type": "integer"}}, "/contains"),
    ({"anyOf": [{"$ref": "#/$defs/a"}, {"type": "null"}], "$defs": {"a": {}}}, "/anyOf"),
    ({"minItems": 2}, "/minItems"),
    ({"minimun": 5}, "/minimun"),
    ({"properties": {"a": False}}, "/properties/a"),
])
def test_outside_the_measured_shapes_is_unknown(schema, pointer):
    assert pointer in at("unknown", schema)


def test_annotations_are_silent_but_a_rule_that_allows_everything_is_not_an_all_clear():
    assert {verdict for _, verdict in found({"uniqueItems": False, "minItems": 0})} == {"unknown"}
    assert found({"title": "t", "description": "d", "default": 1}) == set()


def test_enforced_behind_a_keyword_that_does_not_hold_is_marked():
    schema = {"type": "string", "oneOf": [{"type": "string", "maxLength": 4}, {"type": "string", "minLength": 3}]}
    assert at("not_enforced", schema) == {"/oneOf"}
    assert held(schema)["/oneOf/0/maxLength"].inside_problem
    assert not held(schema)["/type"].inside_problem


def nest(levels):
    schema = {}
    for _ in range(levels - 1):
        schema = {"not": schema}
    return schema


@pytest.mark.parametrize("raw, message", [
    (b" " * (MAX_BYTES + 1), f"{MAX_BYTES} bytes (MAX_BYTES)"),
    (json.dumps(nest(MAX_DEPTH + 1)).encode(), f"{MAX_DEPTH} levels (MAX_DEPTH)"),
    (b"[" * 200_000, f"{MAX_DEPTH} levels (MAX_DEPTH)"),
    (b"{", "not valid JSON"),
    (b"\xff\xfe", "not valid JSON"),
    (b"[]", "not array"),
    (b'{"minimum": NaN}', "NaN"),
    (b'{"type": "integer", "type": "string"}', "same key twice"),
    (b'{"properties": {"a": {"type": "intger"}}}', "/properties/a/type"),
    (b'{"$ref": "#/$defs/gone"}', "points at nothing"),
    (b'{"$schema": "http://json-schema.org/draft-04/schema#", "minimum": 5, "exclusiveMinimum": true}', "only draft 2020-12"),
    (b'{"type": "array", "contains": {"$schema": "http://json-schema.org/draft-07/schema#"}}', "only draft 2020-12"),
], ids=["size", "depth", "parser-depth", "truncated", "encoding", "array", "nan", "duplicate-key",
        "bad-type", "dangling-ref", "draft-04", "nested-draft-07"])
def test_bad_input_exits_2_and_says_why(capsys, tmp_path, raw, message):
    code, out, err = run(capsys, tmp_path, raw)
    assert (code, out) == (2, "")
    assert message in err


def test_schema_at_the_depth_limit_is_linted():
    assert found(nest(MAX_DEPTH)) == {("/not", "unknown")}


def test_missing_file_exits_2(tmp_path):
    assert cli.main(["lint", str(tmp_path / "none.json"), "--engine", OUTLINES]) == 2


def test_warns_when_the_installed_engine_is_not_the_measured_one(capsys, tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "_installed_version", lambda package: "9.9.9")
    _, _, err = run(capsys, tmp_path, BOUND)
    assert "9.9.9 is installed here, but these verdicts were measured on 0.2.14" in err


@pytest.mark.parametrize("engine", load_support()["engines"])
@pytest.mark.parametrize("path", sorted((ROOT / "examples").glob("*.json")), ids=lambda p: p.stem)
def test_every_constraint_of_the_examples_gets_exactly_one_answer(path, engine):
    """Each `type`, `properties`, ... is enforced, held unless a name is odd, failing or unknown, and never two of those."""
    result = lint(parse_schema(path.read_bytes()), engine)
    failing = {f.pointer for f in result.findings if f.verdict in ("not_enforced", "error")}
    unknown = {p for f in result.findings if f.verdict == "unknown"
               for p in (f.pointer, *(f"{f.pointer}/{k}" for k in f.keywords))}
    holding, usual = {e.pointer for e in result.enforced}, {e.pointer for e in result.unless_odd_name}
    assert not holding & usual
    assert not (holding | usual) & (failing | unknown)
    refused = {f"{f.pointer}/{k}" for f in result.findings if f.verdict == "refused" for k in f.keywords}
    types = {f"{pointer}/type" for pointer in type_places(json.loads(path.read_text(encoding="utf-8")))}
    assert types <= holding | usual | failing | unknown | refused


def type_places(node, pointer=""):
    if "type" in node:
        yield pointer
    for key, value in node.items():
        if key in ("properties", "$defs"):
            for name, child in value.items():
                yield from type_places(child, f"{pointer}/{key}/{name}")
        elif key == "items":
            yield from type_places(value, f"{pointer}/items")
        elif key == "anyOf":
            for i, child in enumerate(value):
                yield from type_places(child, f"{pointer}/anyOf/{i}")


OPEN = {"type": "object", "properties": {"a": {"type": "integer", "minimum": 3}}, "required": ["a"]}
CLOSED = OPEN | {"additionalProperties": False}


def usual(schema, engine):
    """What holds only while property names are written as usual."""
    return {e.pointer for e in report(schema, engine).unless_odd_name}


def test_a_leak_that_needs_an_odd_name_is_its_own_level(capsys, tmp_path):
    assert found(OPEN, "llguidance") == {("/properties", "odd_name")}
    assert not {"/properties", "/properties/a/minimum", "/properties/a/type"} & set(held(OPEN, "llguidance"))
    assert {"/properties/a/minimum", "/properties/a/type"} <= usual(OPEN, "llguidance")
    code, out, _ = run(capsys, tmp_path, OPEN, engine="llguidance")
    assert code == 0
    assert "LEAKS ONLY WITH AN ODD NAME #/properties" in out and "\\u0061" in out
    assert 'instead Add "additionalProperties": false' in out
    assert "1 leaking only with an odd name" in out
    assert run(capsys, tmp_path, OPEN, "--strict-names", engine="llguidance")[0] == 1


def test_json_output_keeps_odd_names_apart(capsys, tmp_path):
    path = tmp_path / "s.json"
    path.write_text(json.dumps(OPEN))
    cli.main(["lint", str(path), "--engine", "llguidance", "--format", "json"])
    doc = json.loads(capsys.readouterr().out)
    assert [f["verdict"] for f in doc["findings"]] == ["odd_name"]
    assert {e["pointer"] for e in doc["enforced"]} == {"/type", "/required"}
    assert {e["pointer"] for e in doc["unless_odd_name"]} == {"/properties/a/type", "/properties/a/minimum"}


def test_a_closed_object_does_not_have_that_problem(capsys, tmp_path):
    assert found(CLOSED, "llguidance") == set()
    assert "/properties/a/minimum" in held(CLOSED, "llguidance") and not usual(CLOSED, "llguidance")
    assert run(capsys, tmp_path, CLOSED, "--strict-names", engine="llguidance")[0] == 0


def test_a_definition_also_reached_through_an_open_object_is_not_enforced():
    """Whichever path is walked first, the definition is judged once and must keep the worse answer."""
    point = {"$ref": "#/$defs/n"}
    safe = {"type": "object", "properties": {"x": point}, "additionalProperties": False}
    loose = {"type": "object", "properties": {"x": point}}
    for first, second in ((safe, loose), (loose, safe)):
        schema = {"$defs": {"n": {"type": "integer", "minimum": 3}}, "type": "object",
                  "properties": {"p": first, "q": second}, "additionalProperties": False}
        assert "/$defs/n/minimum" in usual(schema, "llguidance")
        assert "/$defs/n/minimum" not in held(schema, "llguidance")


def test_a_choice_is_no_better_than_its_branches():
    leaky = {"anyOf": [{"type": "integer", "multipleOf": 12}, {"type": "null"}]}
    assert held(leaky, LMFE)["/anyOf"].inside_problem
    assert not held({"anyOf": [{"type": "string"}, {"type": "null"}]}, LMFE)["/anyOf"].inside_problem


@pytest.mark.parametrize("schema", [{"type": "array", "minItems": 3}, {"type": "array", "items": {"type": "boolean"}, "minItems": 3}])
def test_a_count_that_depends_on_the_type_of_the_elements_is_not_enforced(schema):
    """lm-format-enforcer 0.11.3 takes [true,true] for three items and stops [1,1]."""
    assert "/minItems" not in held(schema, LMFE)


@pytest.mark.parametrize("rule", [{"minLength": 2.0}, {"maxLength": 5.0}])
def test_a_count_written_as_a_float_is_judged_as_written(rule):
    [keyword] = rule
    schema = {"type": "string", **rule}
    assert at("not_enforced", schema, OUTLINES) == {f"/{keyword}"}
    assert at("refused", schema, LLAMA)
    assert f"/{keyword}" in held(schema, "llguidance")
    whole = {"type": "string", keyword: int(rule[keyword])}
    assert f"/{keyword}" in held(whole, OUTLINES)


@pytest.mark.parametrize("text", ["1e999", "-1e999"])
def test_a_number_no_float_can_hold_is_refused_by_name(capsys, tmp_path, text):
    code, _, err = run(capsys, tmp_path, f'{{"type": "number", "minimum": {text}}}'.encode())
    assert code == 2 and text in err


def test_python_spelling_of_a_boolean_is_not_enforced(capsys, tmp_path):
    code, out, _ = run(capsys, tmp_path, {"type": "boolean", "enum": [True]}, engine=LMFE)
    assert code == 1
    assert "writes True, which is not JSON" in out
    assert not {"/enum", "/type"} & {p for p, claim in held({"type": "boolean", "enum": [True]}, LMFE).items() if not claim.inside_problem}


def test_llama_cpp_loses_the_zeros_between_the_digits_of_a_lone_bound():
    leaks = {("maximum", -100), ("maximum", -109), ("maximum", -205), ("minimum", 1024)}
    holds = {("maximum", -115), ("maximum", -110), ("minimum", 1922), ("minimum", 110)}
    schemas = {(keyword, bound): {"type": "integer", keyword: bound} for keyword, bound in leaks | holds}
    assert {key for key, schema in schemas.items() if at("not_enforced", schema, LLAMA) == {f"/{key[0]}"}} == leaks
    assert {key for key, schema in schemas.items() if f"/{key[0]}" in held(schema, LLAMA)} == holds


@pytest.mark.parametrize("low, high", [(1024, 16384), (1922, 9999)])
def test_a_bound_from_a_real_tool_is_not_blamed_for_what_a_lone_bound_does(low, high):
    schema = {"type": "integer", "minimum": low, "maximum": high}
    assert at("not_enforced", schema, LLAMA) == set()
    assert {"/minimum", "/maximum"} <= set(held(schema, LLAMA))


def test_a_leak_of_one_rule_is_not_hidden_by_a_second_rule_beside_it():
    schema = {"type": "string", "minLength": 2, "maxLength": 5}
    assert at("not_enforced", schema, LLAMA) == {"/minLength"}
    assert "/maxLength" in held(schema, LLAMA)


def test_a_multiple_that_happens_to_allow_every_integer_says_nothing_about_others():
    assert "/multipleOf" not in held({"type": "number", "multipleOf": 1.5})
    assert "/multipleOf" not in held({"type": "number", "multipleOf": 2.5})


@pytest.mark.parametrize("pattern", ["^[^@]+$", "^.*$", "^.+$", "^https?://.+$"])
@pytest.mark.parametrize("engine", [OUTLINES, LLAMA])
def test_a_pattern_that_can_leave_its_string_makes_every_verdict_unreliable(pattern, engine):
    schema = {"type": "object", "properties": {"a": {"type": "string", "pattern": pattern}, "b": {"type": "integer"}},
              "required": ["a"], "additionalProperties": False}
    assert [pointer for pointer, claim in held(schema, engine).items() if not claim.inside_problem] == []
    assert at("unknown", schema, engine)
    schema["properties"]["a"]["pattern"] = "^[a-z]+$"       # cannot match a quote
    assert not held(schema, engine)["/additionalProperties"].inside_problem


@pytest.mark.parametrize("engine", [OUTLINES, LLAMA])
def test_a_measured_row_of_a_lone_string_does_not_vouch_for_what_surrounds_it(engine):
    """The matrix has this pattern beside this format, but only as a whole document."""
    stamp = {"type": "string", "pattern": "^2026-.*Z$", "format": "date-time"}
    schema = {"type": "object", "properties": {"a": stamp}, "additionalProperties": False}
    assert [pointer for pointer, claim in held(schema, engine).items() if not claim.inside_problem] == []


@pytest.mark.parametrize("engine", load_support()["engines"])
@pytest.mark.parametrize("pattern", ["^[a-z]{1,4}$", "^[a-z]{4,}$"])
def test_the_recommended_rewrite_is_measured_and_holds(pattern, engine):
    # outlines-core cannot write some characters in any string, which is a warning about the type.
    assert {verdict for _, verdict in found({"type": "string", "pattern": pattern}, engine)} <= {"rejects_valid"}
    assert "/pattern" in held({"type": "string", "pattern": pattern}, engine)


def test_a_refusal_of_one_schema_is_not_passed_on_to_another():
    schema = {"type": "object", "properties": {"id": {"type": "string"}}, "maxProperties": 1}
    assert at("refused", schema, "llguidance") == set()


def test_a_leak_with_other_bounds_is_not_reported_for_a_schema_nobody_measured():
    schema = {"type": "integer", "minimum": 10, "maximum": 19, "multipleOf": 2}
    assert at("not_enforced", schema, "xgrammar") == set()


def test_const_null_is_not_taken_for_a_rule_without_effect():
    assert "/const" in held({"const": None}, "llguidance")


def test_three_rules_are_not_enforced_on_the_word_of_two_pairs():
    """Each pair of these holds on llguidance, the three together were never measured."""
    schema = {"type": "integer", "minimum": 3, "maximum": 12, "enum": [3, 6]}
    assert at("unknown", schema, "llguidance") and not held(schema, "llguidance")


def test_the_sample_output_in_the_readme_is_what_the_command_prints(capsys):
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    sample = readme.split("Shortened output (`...` marks the cuts):\n\n```\n")[1].split("```")[0]
    cli.main(["lint", str(ROOT / "examples" / "create_refund.json"), "--engine", OUTLINES])
    printed = capsys.readouterr().out
    pieces = [piece.strip("\n") for piece in sample.split("...\n")]
    assert len(pieces) == 4
    assert all(piece in printed for piece in pieces)
