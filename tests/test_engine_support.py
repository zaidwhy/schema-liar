"""engine_support.json against the matrix it is generated from and against the engines themselves."""
import copy
import json
import logging
import re
from importlib import metadata
from importlib.util import find_spec
from pathlib import Path

import build_support
import engines
import jsonschema
import pytest
from matrix import accepted, measure, renderings

from schema_liar_lint.lint import COVERED, Shapes, lint, load_support

ROOT = Path(__file__).resolve().parents[1]
SUPPORT = load_support()
ENTRIES = SUPPORT["entries"]
ADAPTERS = {"outlines-core": engines.OutlinesCore, "lm-format-enforcer": engines.LMFormatEnforcer,
            "llguidance": engines.LLGuidance, "llama.cpp": engines.LlamaCpp, "xgrammar": engines.XGrammar}


def test_the_file_is_what_the_generator_writes_today():
    assert build_support.TARGET.read_text(encoding="utf-8") == build_support.build(), (
        "stale: run python harness/build_support.py")


def valid(schema, value):
    checker = jsonschema.Draft202012Validator.FORMAT_CHECKER
    return jsonschema.Draft202012Validator(schema, format_checker=checker).is_valid(value)


def mismatches(adapter, entry):
    """Claims of one entry that building the engine's constraint and offering the example do not confirm."""
    schema, cell = entry["schema"], entry["engines"][adapter.name]
    wrong = []

    def outcome(value):
        return measure(adapter, schema, [value]).get("outcomes", ["refused"])[0]

    if "refused" in cell or "refuses_pair" in cell:
        if outcome(None) != "refused":
            wrong.append("does not refuse")
    for keyword, found in cell.get("keywords", {}).items():
        if "written" in found:
            accepts = adapter.build(schema)
            if (json.loads(found["written"]) != found["example"] or valid(schema, found["example"])
                    or not accepts(found["written"]) or any(map(accepts, renderings(found["example"])))):
                wrong.append(f"{keyword}: {found['written']} is not what gets through, or not only so written")
        elif found.get("leaked") and (valid(schema, found["example"]) or not accepted(outcome(found["example"]))):
            wrong.append(f"{keyword}: {found['example']!r} does not get through")
    if "lost" in cell and (not valid(schema, cell["lost"]["example"]) or outcome(cell["lost"]["example"]) != "reject"):
        wrong.append(f"can write {cell['lost']['example']!r}")
    if "errors" in cell and "error: " not in outcome(cell["errors"]["example"]):
        wrong.append(f"does not fail on {cell['errors']['example']!r}")
    return wrong


@pytest.fixture(scope="module", params=ADAPTERS)
def adapter(request):
    logging.disable(logging.CRITICAL)       # lm-format-enforcer logs a traceback for every failure
    if request.param == "lm-format-enforcer":
        examples = "".join(str(cell) for entry in ENTRIES for cell in entry["engines"].values())
        yield engines.LMFormatEnforcer(engines.string.printable + examples)
    else:
        yield ADAPTERS[request.param]()
    logging.disable(logging.NOTSET)


def test_every_reported_fault_is_reproduced_by_the_engine(adapter):
    assert adapter.version == SUPPORT["engines"][adapter.name]["version"], "re-measure before changing the version"
    claims = [entry for entry in ENTRIES if adapter.name in entry["engines"]]
    wrong = {entry["names"][0]: found for entry in claims if (found := mismatches(adapter, entry))}
    assert len(claims) > 180
    assert wrong == {}


def test_a_false_claim_is_caught():
    entry = copy.deepcopy(next(e for e in ENTRIES if e["names"] == ["string maxLength"] and "llguidance" in e["engines"]))
    entry["engines"]["llguidance"] = {"keywords": {"maxLength": {"probes": 9, "leaked": 1, "example": "abcdef"}},
                                      "lost": {"probes": 9, "rejected": 1, "example": "abc"}}
    assert mismatches(engines.LLGuidance(), entry) == [
        "maxLength: 'abcdef' does not get through", "can write 'abc'"]


def test_a_false_claim_about_an_odd_name_is_caught():
    entry = copy.deepcopy(next(e for e in ENTRIES if "written" in e["engines"]["llguidance"].get("keywords", {}).get("properties", {})))
    assert mismatches(engines.LLGuidance(), entry) == []
    found = entry["engines"]["llguidance"]["keywords"]["properties"]
    found["written"] = json.dumps(found["example"])
    assert len(mismatches(engines.LLGuidance(), entry)) == 1


def test_leak_counts_match_the_published_table():
    """MATRIX.md is written by other code, so it is an independent reading of the same run."""
    text = (ROOT / "results" / "MATRIX.md").read_text(encoding="utf-8")
    singles = text.split("## Single keywords")[1].split("## Pairs that")[0]
    names = list(ADAPTERS)
    ours = {(e["names"][0], engine): cell["keywords"][e["tested"][0]] for e in ENTRIES if len(e["tested"]) == 1
            for engine, cell in e["engines"].items() if len(e["names"]) == 1
            and cell.get("keywords", {}).get(e["tested"][0], {}).get("leaked")}
    published = {}
    for line in singles.splitlines():
        name, *cells = [part.strip() for part in line.strip("|").split(" | ")]
        for engine, cell in zip(names, cells):
            if match := re.match(r"\*\*not enforced\*\* (\d+)/(\d+)", cell):
                published[name, engine] = (int(match[1]), int(match[2]))
    # These leaks belong to a keyword nested inside the one the row is named after.
    nested = {(name, engine) for name in ("anyOf across types", "minimum on a nested property",
                                          "minimum on a property, object left open",
                                          "object properties, additionalProperties a schema")
              for engine in ("outlines-core", "lm-format-enforcer")}
    merged = {key for key in published if key[0].startswith("string minLength")}
    assert set(published) - set(ours) == nested | merged
    assert len(published) > 90
    for key, found in ours.items():
        if key in published:
            assert (found["leaked"], found["probes"]) == published[key], key


if find_spec("xgrammar"):
    def test_the_recorded_xgrammar_answers_are_what_xgrammar_gives_now():
        import xgrammar_worker
        recorded = engines.XGrammar()
        assert metadata.version("xgrammar") == recorded.version
        changed = [schema for schema, found in recorded.outcomes.items() if "refused" not in found
                   and xgrammar_worker.outcomes(json.loads(schema), found["accept"] + found["reject"]) != found]
        assert changed == []


def test_the_pattern_advice_works_on_outlines_core_and_llguidance():
    for adapter in (engines.OutlinesCore(), engines.LLGuidance()):
        accepts = adapter.build({"type": "string", "pattern": "^[a-z]{1,4}$"})
        assert [accepts(text) for text in ('"ab"', '"abcdef"', '"ABCD"')] == [True, False, False]


def test_every_shape_the_linter_trusts_has_enough_different_members():
    """COVERED is applied by the linter. This says what the file must contain for it to mean something."""
    coverage = json.loads((ROOT / "results" / "coverage.json").read_text(encoding="utf-8"))
    members = {}
    for row in coverage["schemas"]:
        shapes = Shapes(row["schema"])
        members.setdefault(shapes.of(row["schema"]), set()).add(json.dumps(shapes.plain(row["schema"]), sort_keys=True))
    for shape, found in SUPPORT["shapes"].items():
        only = found.get("only")
        assert (only is None) == (len(members[shape]) >= COVERED or Shapes.is_exact(shape))
        assert {engine: cell["members"] for engine, cell in found.items() if engine != "only"} == dict.fromkeys(ADAPTERS, len(members[shape]))


def coverage_row(schema, cell, tests):
    return {"schema": schema, "values": 9, "valid": 4, "tests": tests, "engines": {"e": cell}}


def test_schemas_that_differ_in_an_annotation_or_a_reference_count_once():
    item = {"type": "boolean"}
    ways = [{"items": item}, {"items": item | {"title": "t"}}, {"items": item, "description": "d"},
            {"$defs": {"b": item}, "items": {"$ref": "#/$defs/b"}}]
    rows = [coverage_row({"type": "array"} | way, {}, {"items": [3, 3]}) for way in ways]
    [(_, found)] = build_support.shapes({"engines": {"e": {}}, "schemas": rows}).items()
    assert found["e"]["members"] == 1
    assert found["only"] == [{"type": "array", "items": item}]


def test_a_property_named_like_an_annotation_is_not_dropped():
    node = {"type": "object", "properties": {"title": {"type": "string", "title": "t"}}}
    assert Shapes(node).plain(node) == {"type": "object", "properties": {"title": {"type": "string"}}}


def test_odd_names_and_ordinary_leaks_are_counted_apart():
    def leak(n, *written):
        return {"through": {"properties": [1, {"a": n}, *written]}}
    schemas = [{"type": "object", "properties": {name: {"type": "integer"}}} for name in "abcd"]
    odd = [coverage_row(schema, leak(1, "{}"), {"properties": [2, 2]}) for schema in schemas]
    cell = build_support.one_shape(odd, "e")["keywords"]["properties"]
    assert (cell["members"], cell.get("leaking"), cell["odd"], cell["written"]) == (4, None, 4, "{}")
    cell = build_support.one_shape([*odd[:3], coverage_row(schemas[3], leak(12345), {"properties": [2, 2]})], "e")["keywords"]["properties"]
    assert (cell["leaking"], cell["odd"], "written" in cell, cell["example"]) == (1, 3, False, {"a": 12345})


def test_an_ordinary_leak_seen_later_replaces_one_that_needs_an_odd_name():
    schema = {"type": "object", "properties": {"a": {"type": "integer"}}}
    entry = {"schema": schema, "engines": {"e": {"keywords": {"properties": {"probes": 2, "leaked": 1, "example": {"a": "x"}, "written": "{}"}}}}}
    row = coverage_row(schema, {"through": {"properties": [3, {"a": "y"}]}}, {"properties": [5, 5]})
    build_support.add_leaks_seen_later([entry], {"schemas": [row]})
    assert entry["engines"]["e"]["keywords"]["properties"] == {"probes": 5, "leaked": 3, "example": {"a": "y"}}


def test_the_committed_matrix_gets_through_the_generator():
    matrix = json.loads((ROOT / "results" / "matrix.json").read_text(encoding="utf-8"))
    rows = matrix["single"] + matrix["pairs"]
    build_support.check_pools(rows)
    for engine in matrix["engines"]:
        faults = build_support.faulty_keywords(matrix["single"], engine)
        for group in build_support.merge_same_schema(rows):
            build_support.summarise(group, engine, faults)


def test_a_pair_that_was_not_offered_the_leak_of_its_half_stops_the_build():
    def row(name, schema, probes, label):
        return {"name": name, "schema": schema, "engines": {"e": {"label": label}},
                "probes": [{"value": v, "breaks": b, "e": outcome} for v, b, outcome in probes]}
    alone = row("alone", {"type": "string", "minLength": 2}, [("x", ["minLength"], "reject"), ("\U0001d11e", ["minLength"], "accept")],
                "not_enforced")
    pair = row("pair", {"type": "string", "minLength": 2, "maxLength": 5},
               [("x", ["minLength"], "reject"), ("abcdef", ["maxLength"], "reject")], "enforced")
    with pytest.raises(ValueError, match="was not tried here"):
        build_support.check_pools([alone, pair])


def test_a_keyword_is_not_blamed_for_what_its_partner_lets_through():
    """outlines-core drops minLength next to an enum, which says nothing about minLength on its own."""
    def row(name, schema, probes, label):
        return {"name": name, "schema": schema, "engines": {"e": {"label": label}},
                "probes": [{"value": v, "breaks": b, "e": outcome} for v, b, outcome in probes]}
    beside = row("beside an enum", {"type": "string", "minLength": 3, "enum": ["ab", "abcd"]},
                 [("ab", ["minLength"], "accept"), ("x", ["enum", "minLength"], "reject")], "not_enforced")
    other = row("other pair", {"type": "string", "minLength": 3, "maxLength": 5},
                [("x", ["minLength"], "reject"), ("abcdef", ["maxLength"], "reject")], "enforced")
    build_support.check_pools([beside, other])


@pytest.mark.skipif(not engines.llama_converter.CONVERTER.exists(), reason="needs harness/llama_cpp/run.py to have built the converter")
def test_the_digit_rule_for_lone_bounds_is_what_the_converter_does():
    """Every bound of three digits, both directions: the linter's answer against the grammar llama.cpp emits."""
    wrong = []
    for size in range(100, 1000, 3):
        for keyword, bound in (("minimum", size), ("maximum", -size)):
            schema = {"type": "integer", keyword: bound}
            matches = engines.Grammar(engines.llama_converter.grammar(schema)).matches
            nearer = [n if bound > 0 else -n for n in {size - 1, *range(size // 10 - 1, size // 10 + 2), *range(10, 100, 7), 0, 1, 9}]
            leaks = any(matches(str(n)) for n in nearer)
            report = lint(schema, "llama.cpp")
            says = {f.verdict for f in report.findings} & {"not_enforced"}, {e.keyword for e in report.enforced} >= {keyword}
            if says != (({"not_enforced"}, False) if leaks else (set(), True)):
                wrong.append((keyword, bound, leaks, says))
    assert wrong == []
