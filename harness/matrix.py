"""Measure which JSON Schema keywords each engine enforces, alone and in pairs.

    python harness/matrix.py        # rewrites results/matrix.json and results/MATRIX.md

Every value in cases.py is judged by `jsonschema` and then offered to every engine in several JSON
spellings (spacing, key order, escapes, number notation). An engine "accepts" a value when it accepts
any spelling, because its constraint allows a model to write any of them, and has an error when any
spelling breaks it. Two spellings are odd: a property name with its ASCII letters escaped, and a name
written twice, where parsers keep the last. A model rarely writes either unprompted, so a cell says how
many of its leaks need one. For each schema and engine:

  enforced       every valid value accepted, every invalid value rejected
  not_enforced   at least one invalid value accepted
  rejects_valid  no invalid value accepted, but at least one valid value rejected
  refused        the engine declined the schema with an error the caller sees
  error          the engine broke while checking a value

Each keyword of a pair is also measured alone on the same values. A value a keyword stops alone but
not in the pair is a combination effect; a keyword that never works is not reported as one.

The llama.cpp grammars are committed. They are emitted again when harness/llama_cpp/run.py has built
its converter. xgrammar needs torch, so its answers are committed too; refresh them with

    python harness/matrix.py --xgrammar-python <an interpreter that has xgrammar installed>
"""
from __future__ import annotations

import argparse
import json
import logging
import string
from collections import Counter
from functools import lru_cache
from importlib.metadata import version
from itertools import permutations
from pathlib import Path
from typing import Callable

import jsonschema

import engines
from cases import PAIR_CASES, SINGLE_CASES, Case
from engines import Refused
from schema_liar import CASES as SINGLE_VALUE_CASES

RESULTS = Path(__file__).parent.parent / "results"
ACCEPT, REJECT = "accept", "reject"
ERROR = "error: "           # may follow an accept, when another spelling of the same value broke the engine


def accepted(outcome: str) -> bool:
    return outcome.startswith(ACCEPT)


def renderings(value) -> list[str]:
    """JSON texts that all parse back to `value`."""
    orders = [value]
    if isinstance(value, dict):
        orders = [dict(items) for items in permutations(value.items())]
    texts = [json.dumps(order, separators=separators, ensure_ascii=ascii_only)
             for order in orders for separators in ((",", ":"), (", ", ": ")) for ascii_only in (True, False)]
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        texts += [text for text in (f"{value:.1f}", f"{value:.17e}", f"{value:.1e}") if json.loads(text) == value]
    if isinstance(value, (str, list, dict)):
        texts.append(spell(value, json.dumps, escaped))
    return list(dict.fromkeys(texts))


def escaped(text: str) -> str:
    """The JSON string with every character written as \\uXXXX."""
    units = text.encode("utf-16-be")
    return '"' + "".join(f"\\u{units[i:i + 2].hex()}" for i in range(0, len(units), 2)) + '"'


def spell(value, name: Callable[[str], str], string: Callable[[str], str]) -> str:
    """Compact JSON with property names and string values written by the given functions."""
    if isinstance(value, dict):
        return "{" + ",".join(f"{name(k)}:{spell(v, name, string)}" for k, v in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ",".join(spell(item, name, string) for item in value) + "]"
    return string(value) if isinstance(value, str) else json.dumps(value)


def odd_name_renderings(value, pool: list) -> list[str]:
    """More texts that parse to `value`, with a property name escaped or written twice.

    An engine that compares names as text takes an escaped name for an undeclared one. A second copy of a name
    may follow a harmless first one, taken from another value of the pool: parsers keep the last.
    """
    texts = [spell(value, escaped, json.dumps)]
    if isinstance(value, dict) and value:
        def members(items, name) -> list[str]:
            return [f"{name(k)}:{spell(v, name, json.dumps)}" for k, v in items]

        first = next(iter(value.items()))
        copies = [(value, [first])]
        for other in pool:
            if isinstance(other, dict) and set(other) <= set(value):
                copies.append((other, [(k, v) for k, v in value.items()
                                       if k not in other or json.dumps(other[k]) != json.dumps(v)]))
        texts += ["{" + ",".join(members(kept.items(), json.dumps) + members(again, name)) + "}"
                  for kept, again in copies if again for name in (escaped, json.dumps)]
    plain = json.dumps(value, separators=(",", ":"))
    return [text for text in dict.fromkeys(texts) if text != plain]


def broken_keywords(schema: dict, value) -> set[str]:
    """The top-level keywords of `schema` that jsonschema says `value` violates."""
    validator = jsonschema.Draft202012Validator(schema, format_checker=jsonschema.Draft202012Validator.FORMAT_CHECKER)
    # Asked keyword by keyword, because a combined error names the inner keyword for "$ref" and "if".
    broken = {keyword for keyword, argument in schema.items()
              if (check := validator.VALIDATORS.get(keyword)) and any(check(validator, argument, value, schema))}
    if bool(broken) == validator.is_valid(value):
        raise RuntimeError(f"jsonschema contradicts itself on {value!r} and {json.dumps(schema)}")
    return broken


def measure(engine, schema: dict, values: list) -> dict:
    """What one engine does with one schema: {"refused": why}, or {"outcomes": [per value]} and, for the
    values accepted only with an odd property name, {"odd_name": {index: the text}}."""
    return _measure(engine, json.dumps(schema), json.dumps(values))


@lru_cache(maxsize=None)        # pairs share their base and single-keyword schemas
def _measure(engine, schema_text: str, values_text: str) -> dict:
    values = json.loads(values_text)
    try:
        accepts = engine.build(json.loads(schema_text))
        outcomes, by_name = [], {}
        for index, value in enumerate(values):
            found = {}
            plain = renderings(value)
            for text in plain + odd_name_renderings(value, values):
                try:
                    through = accepts(text)
                    if through and ACCEPT not in found and text not in plain:
                        by_name[index] = text
                    found[ACCEPT if through else REJECT] = True
                except Refused:
                    raise
                except Exception as error:
                    found[f"{ERROR}{type(error).__name__}: {error}"] = True
            broke = sorted(name for name in found if name.startswith(ERROR))
            outcomes.append(" ".join([ACCEPT] * (ACCEPT in found) + broke) or REJECT)
    except Refused as error:
        return {"refused": str(error).strip()}
    except Exception as error:
        return {"outcomes": [f"{ERROR}{type(error).__name__}: {error}"] * len(values)}
    note = getattr(accepts, "note", None)
    return {"outcomes": outcomes, "odd_name": by_name} | ({"note": note} if note else {})


def classify(measured: dict, valid: list[bool]) -> dict:
    """The label plus the counts behind it."""
    if "refused" in measured:
        return {"label": "refused", "reason": measured["refused"]}
    outcomes = measured["outcomes"]
    leaked = sum(accepted(outcome) and not ok for outcome, ok in zip(outcomes, valid))
    lost = sum(outcome == REJECT and ok for outcome, ok in zip(outcomes, valid))
    errors = sum(ERROR in outcome for outcome in outcomes)
    label = ("not_enforced" if leaked else "error" if errors else "rejects_valid" if lost else "enforced")
    by_name = sum(not valid[index] for index in measured.get("odd_name", ()))
    return {"label": label, "invalid_accepted": leaked, "valid_rejected": lost, "errors": errors} | (
        {"only_with_odd_name": by_name} if by_name else {})


def combination_effects(case: Case, pair: dict, controls: dict[str, dict], broken: list[set]) -> list[str]:
    """Behaviour of the pair that neither keyword shows alone, on the same values."""
    refused_alone = [keyword for keyword, control in controls.items() if "refused" in control]
    if refused_alone:
        return []
    if "refused" in pair:
        return ["refuses the pair"]
    effects = []
    for keyword, control in controls.items():
        alone = [broken_keywords(case.control(keyword), value) for value in case.values]
        dropped = sum(accepted(outcome) and keyword in now and keyword in before and by_itself == REJECT
                      for outcome, now, before, by_itself in zip(pair["outcomes"], broken, alone, control["outcomes"]))
        if dropped:
            effects.append(f"drops {keyword}")
    newly_lost = any(outcome == REJECT and not now and all(accepted(c["outcomes"][i]) for c in controls.values())
                     for i, (outcome, now) in enumerate(zip(pair["outcomes"], broken)))
    return effects + (["rejects valid values"] if newly_lost else [])


def run_case(case: Case, engine_list: list) -> dict:
    broken = [broken_keywords(case.schema, value) for value in case.values]
    valid = [not keywords for keywords in broken]
    if len(set(valid)) < 2:
        raise ValueError(f"{case.name}: the pool needs valid and invalid values")
    if stray := set().union(*broken) - set(case.fragments):
        raise ValueError(f"{case.name}: values break {stray}, which the case is not about")

    row = {"name": case.name, "schema": case.schema, "engines": {}}
    outcomes, written = {}, {}
    for engine in engine_list:
        measured = measure(engine, case.schema, case.values)
        cell = classify(measured, valid) | {key: measured[key] for key in ("note",) if key in measured}
        if case.base:
            base = measure(engine, case.base, case.values)
            if "refused" not in measured and "refused" not in base:
                # What the engine already did before the keyword was added is not the keyword's doing.
                cell["same_without_keywords"] = measured["outcomes"] == base["outcomes"]
                cell["valid_rejected_without_keywords"] = sum(
                    ok and with_it == without_it == REJECT
                    for ok, with_it, without_it in zip(valid, measured["outcomes"], base["outcomes"]))
        if len(case.fragments) == 2:
            controls = {keyword: measure(engine, case.control(keyword), case.values) for keyword in case.fragments}
            cell["alone"] = {
                keyword: classify(control, [not broken_keywords(case.control(keyword), v) for v in case.values])["label"]
                for keyword, control in controls.items()}
            cell["combination"] = combination_effects(case, measured, controls, broken)
        if "outcomes" in measured:
            leaked = [keywords for keywords, outcome in zip(broken, measured["outcomes"]) if accepted(outcome)]
            cell["keywords_leaked"] = [k for k in case.fragments if any(k in keywords for keywords in leaked)]
            outcomes[engine.name] = measured["outcomes"]
            for index, text in measured.get("odd_name", {}).items():
                if not valid[index]:
                    written.setdefault(index, {})[engine.name] = text
        row["engines"][engine.name] = cell
    row["probes"] = [{"value": value, "valid": ok, "breaks": sorted(keywords),
                      **{name: listed[i] for name, listed in outcomes.items()},
                      **({"only_as": written[i]} if i in written else {})}
                     for i, (value, ok, keywords) in enumerate(zip(case.values, valid, broken))]
    return row


def all_requests(cases: list[Case]) -> list[tuple[dict, list[str]]]:
    """Every schema the run builds, with every text it is asked about."""
    requests: dict[str, tuple[dict, dict]] = {}
    for case in cases:
        texts = [text for value in case.values
                 for text in renderings(value) + odd_name_renderings(value, case.values)]
        for schema in [case.schema, case.base, *(case.control(keyword) for keyword in case.fragments)]:
            requests.setdefault(json.dumps(schema), (schema, {}))[1].update(dict.fromkeys(texts))
    return [(schema, list(texts)) for schema, texts in requests.values()]


def describe(cell: dict, row: dict) -> str:
    """One table cell."""
    label = cell["label"]
    if label == "refused":
        return "refused"
    invalid = sum(not probe["valid"] for probe in row["probes"])
    valid = len(row["probes"]) - invalid
    inherited = cell.get("valid_rejected_without_keywords")
    by_name = cell.get("only_with_odd_name")
    parts = {"not_enforced": f"**not enforced** {cell['invalid_accepted']}/{invalid}"
                             + (f" ({by_name} only with an odd name)" if by_name else ""),
             "rejects_valid": f"rejects valid {cell['valid_rejected']}/{valid}"
                              + (f" ({inherited} without it too)" if inherited else ""),
             "error": f"error {cell['errors']}/{len(row['probes'])}", "enforced": "enforced"}
    text = parts[label]
    if label == "not_enforced" and cell["valid_rejected"]:
        text += f", {parts['rejects_valid']}"
    if label == "not_enforced" and cell["errors"]:
        text += f", {parts['error']}"
    if cell.get("same_without_keywords") and label == "enforced":
        text += " (same without it)"
    return text + (f" [{cell['note']}]" if "note" in cell else "")


def table(rows: list[dict], names: list[str], cell_text) -> list[str]:
    lines = ["| schema | " + " | ".join(names) + " |", "|---" * (len(names) + 1) + "|"]
    for row in rows:
        lines.append(f"| {row['name']} | " + " | ".join(cell_text(row["engines"][n], row) for n in names) + " |")
    return lines


def label_counts(rows: list[dict], names: list[str]) -> list[str]:
    labels = ["enforced", "not_enforced", "rejects_valid", "refused", "error"]
    lines = ["| engine | " + " | ".join(labels) + " |", "|---" * (len(labels) + 1) + "|"]
    for name in names:
        found = [row["engines"][name]["label"] for row in rows]
        lines.append(f"| {name} | " + " | ".join(str(found.count(label)) for label in labels) + " |")
    return lines


def messages(rows: list[dict], names: list[str]) -> list[str]:
    """Why cells say refused or error, with the number of schemas behind each message."""
    found = Counter()
    for row in rows:
        for name in names:
            cell = row["engines"][name]
            if cell["label"] == "refused":
                found[name, "refused", cell["reason"]] += 1
            else:
                errors = {probe[name].split(ERROR, 1)[1] for probe in row["probes"] if ERROR in probe[name]}
                found.update((name, "error", text) for text in errors)
    return ["| engine | label | message | schemas |", "|---|---|---|---|",
            *(f"| {name} | {label} | {' '.join(text.split())} | {count} |"
              for (name, label, text), count in sorted(found.items()))]


def report(matrix: dict) -> str:
    names = list(matrix["engines"])
    singles, pairs = matrix["single"], matrix["pairs"]

    def pair_text(cell: dict, row: dict) -> str:
        effects = f"; pair {', '.join(cell['combination'])}" if cell["combination"] else ""
        leaked = f" ({', '.join(cell['keywords_leaked'])})" if cell.get("keywords_leaked") else ""
        return describe(cell, row) + leaked + effects

    changed = [row for row in pairs if any(row["engines"][name]["combination"] for name in names)]
    probes = sum(len(row["probes"]) for row in singles + pairs)
    lines = [
        "# Keyword enforcement matrix", "",
        "Generated by `python harness/matrix.py`; do not edit. Schemas, values and per-value outcomes are in",
        "`matrix.json`. Label definitions are at the top of `harness/matrix.py`.", "",
        "Versions: " + ", ".join(f"{name} {number}" for name, number in matrix["engines"].items())
        + f"; ground truth jsonschema {matrix['jsonschema']}.", "",
        f"{len(singles)} single-keyword schemas and {len(pairs)} pairs, {probes} probe values per engine.", "",
        "`not enforced 3/7` means the engine accepted 3 of the 7 values that `jsonschema` rejects.",
        "`rejects valid 2/5` means it could not write 2 of the 5 values that `jsonschema` accepts.",
        "`(3 only with an odd name)`: the engine stops these values as usually written, and lets them through when a",
        "property name is escaped, such as `\\u0061` for `a`, or written twice. A model rarely does either unprompted.",
        "`(2 without it too)` and `(same without it)`: the engine did that before the keyword was added.", "",
        "`[regex only]`: matched against outlines-core's regex, because its compiled Index would not fit in memory.",
        "`[logs a warning]`: the engine reported on its log that it could not honour part of the schema.", "",
        "## Totals, single keywords", "", *label_counts(singles, names), "",
        "## Totals, pairs", "", *label_counts(pairs, names), "",
        "## Single keywords", "", *table(singles, names, describe), "",
        "## Pairs that behave differently from their keywords alone", "",
        "A keyword is listed as dropped only if the engine stopped the same value when that keyword was alone.", "",
        *table(changed, names, lambda cell, _: ", ".join(cell["combination"]) or "-"), "",
        "## All pairs", "",
        "Keywords in brackets are the ones broken by the invalid values that got through.", "",
        *table(pairs, names, pair_text), "",
        "## Refusal and error messages", "", *messages(singles + pairs, names), "",
    ]
    return "\n".join(lines)


def as_json(matrix: dict) -> str:
    """Indented down to rows, one probe per line, so a diff shows which value changed."""
    def rows(name: str) -> str:
        blocks = []
        for row in matrix[name]:
            head = ",\n".join(f"  {json.dumps(k)}: {json.dumps(v)}" for k, v in row.items() if k != "probes")
            probes = ",\n".join(f"   {json.dumps(probe)}" for probe in row["probes"])
            blocks.append(f" {{\n{head},\n  \"probes\": [\n{probes}\n  ]\n }}")
        return f"{json.dumps(name)}: [\n" + ",\n".join(blocks) + "\n]"

    head = [f"{json.dumps(key)}: {json.dumps(matrix[key])}" for key in ("engines", "jsonschema")]
    return "{\n" + ",\n".join([*head, rows("single"), rows("pairs")]) + "\n}\n"


def main() -> None:
    options = argparse.ArgumentParser()
    options.add_argument("--xgrammar-python", help="interpreter with xgrammar, to record its answers again")
    xgrammar_python = options.parse_args().xgrammar_python
    logging.disable(logging.CRITICAL)       # lm-format-enforcer logs a traceback for every error cell
    requests = all_requests(SINGLE_CASES + PAIR_CASES)
    if engines.llama_converter.CONVERTER.exists():
        engines.refresh_llama_grammars([schema for schema, _ in requests] + [schema for _, schema, _ in SINGLE_VALUE_CASES])
    if xgrammar_python:
        engines.refresh_xgrammar_outcomes(xgrammar_python, requests)
    characters = "".join(sorted({char for _, texts in requests for text in texts for char in text}))
    engine_list = [engines.OutlinesCore(), engines.LMFormatEnforcer(string.printable + characters),
                   engines.LLGuidance(), engines.LlamaCpp(), engines.XGrammar()]
    matrix = {
        "engines": {engine.name: engine.version for engine in engine_list},
        "jsonschema": version("jsonschema"),
        "single": [run_case(case, engine_list) for case in SINGLE_CASES],
        "pairs": [run_case(case, engine_list) for case in PAIR_CASES],
    }
    (RESULTS / "matrix.json").write_text(as_json(matrix), encoding="utf-8", newline="\n")
    (RESULTS / "MATRIX.md").write_text(report(matrix), encoding="utf-8", newline="\n")
    print("\n".join(label_counts(matrix["single"] + matrix["pairs"], list(matrix["engines"]))))


if __name__ == "__main__":
    main()
