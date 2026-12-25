"""Generate src/schema_liar_lint/engine_support.json, the only source of verdicts for `schema-liar lint`.

    python harness/build_support.py

Everything is computed from results/matrix.json and results/coverage.json. Nothing is entered by hand.

"entries" holds the matrix: per schema, engine and keyword under test, how many invalid values were offered,
how many got through, which valid values the keyword made impossible, and what broke.

"shapes" holds the coverage run: per shape of schema and engine, how many different schemas of that shape were
measured, and for each keyword in how many of them it was tested, in how many an invalid value got through, and
in how many it did so only with an odd property name. The linter decides from these counts what carries over to
an unmeasured value (`COVERED` in lint.py). A shape with fewer lists its schemas under "only".
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import jsonschema

from matrix import ERROR, REJECT, accepted

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "src"))
from schema_liar_lint.lint import COVERED, Shapes  # noqa: E402

TARGET = ROOT / "src" / "schema_liar_lint" / "engine_support.json"
MATRIX, COVERAGE = "results/matrix.json", "results/coverage.json"
PACKAGES = {"outlines-core": "outlines_core", "lm-format-enforcer": "lm-format-enforcer", "llguidance": "llguidance",
            "xgrammar": "xgrammar"}

VALIDATE = "No schema change recovers this. Validate the generated value against the schema before using it."
ADVICE = {
    "default": "Validate the generated value against the full schema before using it.",
    "refused": "Remove it from the schema you send, then validate the output against the full schema.",
    "error": "Remove it from the schema you send, and treat output that is not complete JSON as a failure.",
    "not_json": "Remove it from the schema you send, and check the parsed value against the listed ones.",
    "rejects_valid": "Make sure no correct answer needs such a value. Validating the output cannot reveal this.",
    "minimum": VALIDATE, "maximum": VALIDATE, "exclusiveMinimum": VALIDATE, "exclusiveMaximum": VALIDATE,
    "multipleOf": VALIDATE,
    "properties": 'Add "additionalProperties": false, or validate the parsed output against the full schema.',
    "uniqueItems": "Check the generated array for duplicates before using it.",
    "contains": "Check the generated array for the required element before using it.",
    "dependentRequired": "Check the generated object for the dependent key before using it.",
    "format": "Parse the generated string with a real parser for this format before using it.",
    "pair": "Keep one of the two in the schema you send, and check the other after generation.",
    "enum+other": "Delete the enum members that break the other keyword, then delete that keyword.",
    "pattern+maxLength": "Fold the length into the pattern, for example ^[a-z]{1,4}$ instead of ^[a-z]+$ with "
                         "maxLength 4, and delete maxLength.",
    "pattern+minLength": "Fold the length into the pattern, for example ^[a-z]{4,}$ instead of ^[a-z]+$ with "
                         "minLength 4, and delete minLength.",
}


NOTES = {"regex only": "checked on the engine's regex, not on the index it compiles from it",
         "logs a warning": "the engine logs a warning about it"}


def merge_same_schema(rows: list[dict]) -> list[dict]:
    """Two matrix rows may put different values to one schema. They are one body of evidence."""
    merged: dict[str, dict] = {}
    for row in rows:
        key = json.dumps(row["schema"], sort_keys=True)
        merged.setdefault(key, {"schema": row["schema"], "rows": []})["rows"].append(row)
    return list(merged.values())


def tested_keywords(row: dict) -> list[str]:
    return sorted({keyword for probe in row["probes"] for keyword in probe["breaks"]})


def faulty_keywords(singles: list[dict], engine: str) -> dict[str, set]:
    """(type, keyword, format) that can explain a fault of the keyword around it.

    Only a keyword that never stopped anything explains a leak: one that fails on a rare value would
    otherwise excuse every leak around it. Any failure at generation can explain a failure.
    """
    holds, leaks, errors = set(), set(), set()
    for row in singles:
        cell = row["engines"][engine]
        if cell["label"] == "refused":
            continue
        invalid = sum(not probe["valid"] for probe in row["probes"])
        for keyword in tested_keywords(row):
            key = fault_key(row["schema"], keyword)
            (leaks if cell["invalid_accepted"] == invalid else holds).add(key)
            if cell["errors"]:
                errors.add(key)
    return {"leaks": leaks - holds, "errors": errors}


def fault_key(schema: dict, keyword: str) -> tuple:
    return json.dumps(schema.get("type")), keyword, schema["format"] if keyword == "format" else None


def without_nested(schema, faults: set, top: bool = True):
    """The schema minus every faulty keyword below the top level."""
    if isinstance(schema, list):
        return [without_nested(item, faults, False) for item in schema]
    if not isinstance(schema, dict):
        return schema
    return {keyword: without_nested(value, faults, False) for keyword, value in schema.items()
            if top or fault_key(schema, keyword) not in faults}


def tested(rows: list[dict]) -> list[str]:
    """The keywords a schema is about: one, or the two of a pair."""
    return sorted({keyword for row in rows for keyword in tested_keywords(row)})


def shortest(values: list):
    return min(values, key=lambda value: len(json.dumps(value)))


def leak_example(leaked: list[tuple[object, str | None]]) -> dict:
    """The shortest leaked value, before any that gets through only in an odd spelling, which is then shown."""
    value, written = min(leaked, key=lambda leak: (leak[1] is not None, len(json.dumps(leak[0]))))
    return {"example": value} | ({"written": written} if written else {})


def summarise(group: dict, engine: str, faults: dict[str, set]) -> dict:
    """What one engine did with one schema, attributed to the keywords under test."""
    schema, rows = group["schema"], group["rows"]
    cells = [row["engines"][engine] for row in rows]
    about = tested(rows)
    if any(cell["label"] == "refused" for cell in cells):
        cell = cells[0]
        if len(about) == 1:
            return {"refused": cell["reason"]}
        # A pair refused because one half is refused alone says nothing about the other half.
        return {"refuses_pair": cell["reason"]} if cell["combination"] else {}

    written = {json.dumps(probe["value"]): probe["only_as"][engine] for row in rows for probe in row["probes"]
               if engine in probe.get("only_as", {})}
    probes = [(probe["value"], probe["breaks"], probe[engine]) for row in rows for probe in row["probes"]]
    relaxed = without_nested(schema, faults["leaks"])
    if relaxed != schema:
        # A leaked value that is valid once the nested faulty keyword is gone is that keyword's leak.
        judge = jsonschema.Draft202012Validator(relaxed)
        probes = [(value, breaks, outcome) for value, breaks, outcome in probes
                  if not (breaks and accepted(outcome) and judge.is_valid(value))]
    keywords = {}
    for keyword in about:
        offered = [value for value, breaks, _ in probes if breaks == [keyword]]
        leaked = [value for value, breaks, outcome in probes if keyword in breaks and accepted(outcome)]
        invalid = [value for value, breaks, _ in probes if keyword in breaks]
        if leaked:
            keywords[keyword] = {"probes": len(invalid), "leaked": len(leaked)} | leak_example(
                [(value, written.get(json.dumps(value))) for value in leaked])
        elif offered:
            keywords[keyword] = {"probes": len(offered)}
    summary: dict = {"keywords": keywords}
    if len(about) == 1:
        lost = [value for value, breaks, outcome in probes if not breaks and outcome == REJECT]
        inherited = sum(cell.get("valid_rejected_without_keywords", 0) for cell in cells)
        if 0 < inherited < len(lost):
            # The matrix counts the values lost without the keyword too, but does not name them. They are the
            # ones the schema without the keyword forbids, if there are exactly that many.
            without = jsonschema.Draft202012Validator({k: v for k, v in schema.items() if k not in about})
            own = [value for value in lost if without.is_valid(value)]
            if len(lost) - len(own) != inherited:
                raise ValueError(f"{rows[0]['name']}: cannot tell which lost values the keyword caused")
            lost = own
        elif inherited:
            lost = []
        if lost:
            valid = sum(not breaks for _, breaks, _ in probes)
            summary["lost"] = {"probes": valid, "rejected": len(lost), "example": shortest(lost)}
        broke = [(value, outcome) for value, _, outcome in probes if ERROR in outcome]
        if broke and without_nested(schema, faults["errors"]) == schema:
            value = shortest([value for value, _ in broke])
            summary["errors"] = {"probes": len(probes), "failed": len(broke), "example": value}
        if all(cell.get("same_without_keywords") for cell in cells):
            summary["same_without"] = True
    else:
        if "rejects valid values" in cells[0]["combination"]:
            raise ValueError(f"{rows[0]['name']}: a pair that rejects valid values is not modelled yet")
        # One keyword's own row says whether it fails alone. The label under "alone" does not: a leak outranks an error there.
        if cells[0]["errors"] and not any(fault_key(schema, keyword) in faults["errors"] for keyword in about):
            raise ValueError(f"{rows[0]['name']}: a pair that fails only together is not modelled yet")
        if drops := [effect.removeprefix("drops ") for effect in cells[0]["combination"]]:
            summary["drops"] = drops
    if notes := sorted({cell["note"] for cell in cells if "note" in cell}):
        summary["note"] = "; ".join(NOTES[note] for note in notes)
    return summary


def add_ways_out(entries: list[dict]) -> None:
    """Record which `keyword: false` makes a lost value invalid, so that nothing is lost any more."""
    for entry in entries:
        lossy = {name: cell for name, cell in entry["engines"].items() if "lost" in cell}
        for other in entries if lossy else ():
            extra = {k: v for k, v in other["schema"].items() if k not in entry["schema"]}
            if [value is False for value in extra.values()] != [True] or entry["schema"] | extra != other["schema"]:
                continue
            judge = jsonschema.Draft202012Validator(other["schema"])
            for cell in lossy.values():
                if not judge.is_valid(cell["lost"]["example"]):
                    cell["lost"].setdefault("gone_with", []).append(extra)


def alone(schema: dict, about: list[str], keyword: str) -> str:
    """The schema with only this one of the keywords it is about, as text."""
    left = {k: v for k, v in schema.items() if k == keyword or k not in about}
    for extra, owner in (("$defs", "$ref"), ("then", "if"), ("else", "if")):
        if owner not in left and extra in left:
            left = {k: v for k, v in left.items() if k != extra}
    return json.dumps(left, sort_keys=True)


def check_pools(rows: list[dict]) -> None:
    """A pair must be offered every value that gets through one of its halves, or its "enforced" hides that leak.

    Only a row about one keyword says what gets through that keyword. In a pair the other one may have switched
    it off, and beside other properties it is another rule.
    """
    for engine in rows[0]["engines"]:
        leaks: dict[str, dict[str, object]] = {}
        for row in rows:
            if len(tested_keywords(row)) == 1:
                leaks.setdefault(json.dumps(row["schema"], sort_keys=True), {}).update(
                    {json.dumps(p["value"]): p["value"] for p in row["probes"] if p["breaks"] and accepted(p.get(engine, ""))})
        for row in rows:
            about = tested_keywords(row)
            offered = {json.dumps(probe["value"]) for probe in row["probes"]}
            if len(about) == 1 or row["engines"][engine]["label"] == "refused" or any(accepted(p[engine]) and p["breaks"] for p in row["probes"]):
                continue
            for keyword in about:
                judge = jsonschema.Draft202012Validator(row["schema"])
                others = jsonschema.Draft202012Validator({k: v for k, v in row["schema"].items() if k != keyword})
                missed = [value for text, value in leaks.get(alone(row["schema"], about, keyword), {}).items()
                          if text not in offered and not judge.is_valid(value) and others.is_valid(value)]
                if missed:
                    raise ValueError(f"{row['name']}: {engine} lets {missed[0]!r} through {keyword} alone, and it was not tried here")


def shapes(coverage: dict) -> dict[str, dict]:
    """What each engine did with all measured schemas of one shape."""
    grouped: dict[str, list[dict]] = {}
    for row in coverage["schemas"]:
        grouped.setdefault(Shapes(row["schema"]).of(row["schema"]), []).append(row)
    found = {}
    for shape, rows in sorted(grouped.items()):
        found[shape] = {engine: cell for engine in coverage["engines"] if (cell := one_shape(rows, engine))}
        same = same_schemas(rows)
        if len(same) < COVERED and not Shapes.is_exact(shape):
            found[shape]["only"] = [json.loads(plain) for plain in sorted(same)]
    return found


def same_schemas(rows: list[dict]) -> dict[str, list[dict]]:
    """The rows by what is left of their schema without annotations and references."""
    same: dict[str, list[dict]] = {}
    for row in rows:
        same.setdefault(json.dumps(Shapes(row["schema"]).plain(row["schema"]), sort_keys=True), []).append(row)
    return same


def one_shape(rows: list[dict], engine: str) -> dict | None:
    """Every count of "members" is a count of different schemas; the probes are those of every row. None if a row has no answer."""
    if any("timeout" in row["engines"][engine] for row in rows):
        return None
    groups = list(same_schemas(rows).values())
    found: dict = {"members": len(groups), "keywords": {}}
    if refused := sum(any("refused" in row["engines"][engine] for row in group) for group in groups):
        found["refused"] = refused
    built = [[(row, row["engines"][engine]) for row in group if "refused" not in row["engines"][engine]] for group in groups]
    if notes := sorted({cell["note"] for group in built for _, cell in group if "note" in cell}):
        found["note"] = "; ".join(NOTES[note] for note in notes)
    for keyword in sorted({keyword for group in built for row, _ in group for keyword in row["tests"]}):
        if cell := one_keyword(keyword, built):
            found["keywords"][keyword] = cell

    def members(key: str) -> list[tuple[dict, dict]]:
        return [next(pair for pair in group if key in pair[1]) for group in built if any(key in cell for _, cell in group)]

    if broke := members("broke"):
        row, cell = min(broke, key=lambda pair: (len(json.dumps(pair[1]["broke"][1])), len(json.dumps(pair[0]["schema"]))))
        found["errors"] = {"members": len(broke), "failed": sum(cell["broke"][0] for _, cell in broke),
                           "probes": sum(row["values"] for row, _ in broke), "example": cell["broke"][1]}
    if lost := members("lost"):
        found["lost"] = {"members": len(lost), "all": sum(cell["lost"][0] == row["valid"] for row, cell in lost),
                         "rejected": sum(cell["lost"][0] for _, cell in lost), "probes": sum(row["valid"] for row, _ in lost),
                         "example": shortest([cell["lost"][1] for _, cell in lost])}
    if texts := members("not_json"):
        found["not_json"] = min((cell["not_json"] for _, cell in texts), key=len)
    return found


def one_keyword(keyword: str, built: list[list[tuple[dict, dict]]]) -> dict | None:
    """In how many schemas the keyword was tested, and in how many something got through, in an odd spelling or not."""
    members = {"tested": 0, "leaking": 0, "odd": 0}
    tested, leaks = [], []
    for group in built:
        # A schema tests a keyword if some value breaks nothing else, or if one that breaks it got through.
        cells = [(row, row["tests"].get(keyword, [0, 0]), cell.get("through", {}).get(keyword)) for row, cell in group]
        cells = [(row, tests, leak) for row, tests, leak in cells if tests[0] or leak]
        through = [(leak, row) for row, _, leak in cells if leak]
        members["tested"] += bool(cells)
        members["leaking" if any(len(leak) == 2 for leak, _ in through) else "odd"] += bool(through)
        tested += [tests for _, tests, _ in cells]
        leaks += through
    if not tested:
        return None
    found = {"members": members["tested"], "probes": sum(tests[bool(leaks)] for tests in tested)}
    if leaks:
        (count, value, *written), row = min(leaks, key=lambda leak: (len(leak[0]), len(json.dumps(leak[0][1])), len(json.dumps(leak[1]["schema"]))))
        found |= {name: members[name] for name in ("leaking", "odd") if members[name]}
        found |= {"leaked": sum(leak[0] for leak, _ in leaks), "example": value} | ({"written": written[0]} if written else {})
        if keyword != "type" and keyword in row["schema"]:
            found["against"] = {keyword: row["schema"][keyword]}
    return found


def add_leaks_seen_later(entries: list[dict], coverage: dict) -> None:
    """The coverage run offers more values to the matrix's own schemas. A leak found there outranks "held" here."""
    rows = {json.dumps(row["schema"], sort_keys=True): row for row in coverage["schemas"]}
    for entry in entries:
        row = rows.get(json.dumps(entry["schema"], sort_keys=True))
        for engine, cell in entry["engines"].items() if row else ():
            through = row["engines"][engine].get("through", {})
            for keyword, found in cell.get("keywords", {}).items():
                # A leak in usual spelling also outranks one that needs an odd name.
                if keyword in through and (not found.get("leaked") or "written" in found and len(through[keyword]) == 2):
                    count, value, *written = through[keyword]
                    found.pop("written", None)
                    found |= {"probes": row["tests"][keyword][1], "leaked": count, "example": value}
                    found |= {"written": written[0]} if written else {}


def spills(found: dict) -> dict[str, dict]:
    """For each keyword whose argument let the output leave its string: one example in words, and what stayed inside."""
    said = {}
    for keyword, cell in found.items():
        if cell["left"]:
            schema, text = cell["example"]
            said[keyword] = {"example": f"another one let {text} through for {json.dumps(schema)}, which allows only what is listed",
                             "kept": cell["kept"]}
    return said


def build() -> str:
    matrix = json.loads((ROOT / MATRIX).read_text(encoding="utf-8"))
    coverage = json.loads((ROOT / COVERAGE).read_text(encoding="utf-8"))
    measured = {name: found["version"] for name, found in coverage["engines"].items()}
    if measured != matrix["engines"]:
        raise ValueError(f"matrix.json and coverage.json measured different versions: {matrix['engines']}, {measured}")
    check_pools(matrix["single"] + matrix["pairs"])
    faults = {engine: faulty_keywords(matrix["single"], engine) for engine in matrix["engines"]}
    entries = [{"names": [row["name"] for row in group["rows"]], "tested": tested(group["rows"]),
                "schema": group["schema"],
                "engines": {engine: summarise(group, engine, faults[engine]) for engine in matrix["engines"]}}
               for group in merge_same_schema(matrix["single"] + matrix["pairs"])]
    add_ways_out(entries)
    add_leaks_seen_later(entries, coverage)
    engines = {name: {"version": number, "package": PACKAGES.get(name), "evidence": MATRIX, "coverage": COVERAGE,
                      "spills": spills(coverage["engines"][name]["spills"])}
               for name, number in matrix["engines"].items()}
    head = {"generated_by": "python harness/build_support.py; do not edit", "engines": engines, "advice": ADVICE}
    lines = ",\n".join("  " + json.dumps(entry) for entry in entries)
    measured_shapes = ",\n".join(f"  {json.dumps(shape)}: {json.dumps(found)}" for shape, found in shapes(coverage).items())
    return (json.dumps(head, indent=1)[:-2] + ',\n "entries": [\n' + lines + '\n ],\n "shapes": {\n' + measured_shapes
            + "\n }\n}\n")


if __name__ == "__main__":
    TARGET.write_text(build(), encoding="utf-8", newline="\n")
