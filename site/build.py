"""Write site/index.html from results/matrix.json.

    python site/build.py

Labels and their meaning come from harness/matrix.py. Every count shown is recomputed from the probes
and compared with the label's own counts, so a page that disagrees with its data does not get built.
"""
from __future__ import annotations

import json
import re
from collections.abc import Iterable
from html import escape
from pathlib import Path

HERE = Path(__file__).parent
MATRIX = HERE.parent / "results" / "matrix.json"
PAGE = HERE / "index.html"

ACCEPT, REJECT, ERROR = "accept", "reject", "error: "      # the outcome strings harness/matrix.py writes
WORDS = {"enforced": "enforced", "not_enforced": "not enforced", "rejects_valid": "rejects valid",
         "refused": "refused", "error": "error", "not_measured": "not measured"}
NOTES = {
    "regex only": "Matched against outlines-core's regex, because its compiled Index would not fit in memory.",
    "logs a warning": "The engine reported on its log that it could not honour part of the schema.",
}
# matrix.json records versions but no date. A date belongs to one version, so a new version shows
# "date not recorded" until its run is entered here, instead of inheriting an old date.
MEASURED = {
    ("outlines-core", "0.2.14"): "2026-12-24",
    ("lm-format-enforcer", "0.11.3"): "2026-12-24",
    ("llguidance", "1.11.0"): "2026-12-24",
    ("llama.cpp", "0e0a8c2e4"): "2026-12-24",
    ("xgrammar", "0.2.9"): "2026-12-24",
}
OPENING_CASE = "string pattern + maxLength"
OPENING_PATTERN = "^[a-z]+$"
CELL_VALUE_LIMIT = 60


def json_text(value) -> str:
    """JSON with every character a reader could not see written as an escape."""
    return "".join(char if char.isprintable() else json.dumps(char)[1:-1]
                   for char in json.dumps(value, ensure_ascii=False))


def code(value) -> str:
    return f"<code>{escape(json_text(value))}</code>"


def short_code(value) -> str:
    text = json_text(value)
    if len(text) <= CELL_VALUE_LIMIT:
        return code(value)
    return f"<code>{escape(text[:CELL_VALUE_LIMIT])}</code>... ({len(text)} characters, full value below)"


def css_string(text: str) -> str:
    return '"' + "".join(char if char.isalnum() and char.isascii() else f"\\{ord(char):06x}" for char in text) + '"'


def slug(name: str) -> str:
    signed = re.sub(r"(?<= )-(?=[0-9])", "minus ", name.lower())
    return re.sub(r"[^a-z0-9]+", "-", signed).strip("-")


def link_map(rows: list[dict]) -> dict[str, str]:
    """A unique anchor per row name. A numeric suffix separates names that reduce to the same slug,
    such as two patterns that differ only in symbols (`^[^@]+$` and `^.*$`)."""
    names = [row["name"] for row in rows]
    if duplicates := {name for name in names if names.count(name) > 1}:
        raise ValueError(f"two schemas share the name {sorted(duplicates)}")
    used: dict[str, int] = {}
    links: dict[str, str] = {}
    for name in names:
        base = slug(name)
        used[base] = used.get(base, 0) + 1
        links[name] = base if used[base] == 1 else f"{base}-{used[base]}"
    return links


def got_through(probe: dict, engine: str) -> bool:
    return not probe["valid"] and probe[engine].startswith(ACCEPT)


def odd_spelling(probe: dict, engine: str) -> str | None:
    """The accepted text, when the engine stops this value as usually written."""
    return probe.get("only_as", {}).get(engine)


def cannot_write(probe: dict, engine: str) -> bool:
    return probe["valid"] and probe[engine] == REJECT


def broke(probe: dict, engine: str) -> bool:
    return ERROR in probe[engine]


def check_counts(row: dict, engine: str) -> None:
    cell = row["engines"][engine]
    if cell["label"] not in WORDS:
        raise ValueError(f"{row['name']}, {engine}: unknown label {cell['label']!r}")
    if cell["label"] == "refused":
        return
    for count, test in (("invalid_accepted", got_through), ("valid_rejected", cannot_write), ("errors", broke),
                        ("only_with_odd_name", odd_spelling)):
        counted = sum(bool(test(probe, engine)) for probe in row["probes"])
        if counted != cell.get(count, 0):
            raise ValueError(f"{row['name']}, {engine}: {count} is {cell.get(count, 0)} but the probes show {counted}")


def dropped_keywords(cell: dict) -> list[str]:
    return [effect.removeprefix("drops ") for effect in cell.get("combination", []) if effect.startswith("drops ")]


def telling(probes: Iterable[dict], engine: str, dropped: Iterable[str] = ()) -> dict:
    """The probe to print in the cell: in its usual spelling, breaking only a dropped keyword, and not empty, if possible."""
    return min(probes, key=lambda probe: (odd_spelling(probe, engine) is not None,
                                          not (probe["breaks"] and set(probe["breaks"]) <= set(dropped)),
                                          probe["value"] in ("", [], {})))


def leak_example(row: dict, engine: str) -> dict:
    return telling((probe for probe in row["probes"] if got_through(probe, engine)),
                   engine, dropped_keywords(row["engines"][engine]))


def without(row: dict) -> str:
    return "without them" if "+" in row["name"] else "without it"


def cell_kinds(cell: dict) -> list[str]:
    """What the result filter can find this cell by. A cell may leak and also reject valid values."""
    kinds = [cell["label"]]
    kinds += ["rejects_valid"] * (cell.get("valid_rejected", 0) > 0) + ["error"] * (cell.get("errors", 0) > 0)
    kinds += ["same"] * bool(cell.get("same_without_keywords")) + ["pair_effect"] * bool(cell.get("combination"))
    return list(dict.fromkeys(kinds))


def cell_lines(row: dict, engine: str) -> list[str]:
    """The table cell: verdict, the count behind it, the value that shows it, and whose doing it is."""
    cell = row["engines"].get(engine, {"label": "not_measured"})
    label, probes = cell["label"], row["probes"]
    lines = [f"<b>{WORDS[label]}</b>"]
    if label == "not_measured":
        return lines
    if label == "refused":
        return lines + ["error instead of a constraint"] + [escape(effect) for effect in cell.get("combination", [])]
    invalid = sum(not probe["valid"] for probe in probes)
    leaks = f"{cell['invalid_accepted']} of {invalid} invalid values got through"
    if cell["invalid_accepted"]:
        shown = leak_example(row, engine)
        broken = f", which breaks {escape(' and '.join(shown['breaks']))}" if "+" in row["name"] else ""
        written = odd_spelling(shown, engine)
        leaks += f", such as {short_code(shown['value'])}{f' written as <code>{escape(written)}</code>' if written else ''}{broken}"
        if odd := cell.get("only_with_odd_name"):
            leaks += f". {'All' if odd == cell['invalid_accepted'] else odd} only when a name is escaped or repeated"
    lines.append(leaks)
    if cell["valid_rejected"]:
        inherited = cell.get("valid_rejected_without_keywords")
        shown = telling((probe for probe in probes if cannot_write(probe, engine)), engine)
        lines.append(f"cannot write {cell['valid_rejected']} of {len(probes) - invalid} valid values"
                     + (f" ({inherited} {without(row)} too)" if inherited else "")
                     + f", such as {short_code(shown['value'])}")
    if cell["errors"]:
        lines.append(f"error on {cell['errors']} of {len(probes)} values")
    if cell.get("same_without_keywords"):
        lines.append(f"<em>same {without(row)}</em>")
    if cell.get("combination"):
        lines.append(f"<em>pair {escape(', '.join(cell['combination']))}</em>")
    if "note" in cell:
        lines.append(f"[{escape(cell['note'])}]")
    return lines


def engine_facts(row: dict, engine: str) -> list[str]:
    """What the opened row adds to the cell."""
    cell = row["engines"].get(engine, {"label": "not_measured"})
    facts = [f"<b>{WORDS[cell['label']]}</b>."]
    if "reason" in cell:
        facts.append(f"The engine says: <q>{escape(cell['reason'])}</q>")
    if cell.get("same_without_keywords"):
        facts.append(f"It did exactly the same {without(row)}, so these values show no effect of its own.")
    elif cell.get("same_without_keywords") is False:
        facts.append(f"It behaved differently {without(row)}.")
    if "alone" in cell:
        facts.append("Alone, on the same values: "
                     + ", ".join(f"{escape(keyword)} {WORDS[label]}" for keyword, label in cell["alone"].items()) + ".")
    if dropped := dropped_keywords(cell):
        facts.append(f"Dropped by the pair: {escape(', '.join(dropped))}. "
                     "The engine stopped the same value when that keyword was alone.")
    if "note" in cell:
        facts.append(escape(NOTES.get(cell["note"], cell["note"])))
    messages = dict.fromkeys(probe[engine].split(ERROR, 1)[1] for probe in row["probes"] if ERROR in probe.get(engine, ""))
    facts += [f"Error: <q>{escape(message)}</q>" for message in messages]
    return facts


def outcome(probe: dict, engine: str, cell: dict | None) -> str:
    if engine not in probe:
        return "schema refused" if cell and cell["label"] == "refused" else "not measured"
    if got_through(probe, engine):
        written = odd_spelling(probe, engine)
        text = "<b>got through</b>" + (f" as <code>{escape(written)}</code>" if written else "")
    elif cannot_write(probe, engine):
        text = "<b>cannot write</b>"
    elif probe[engine].startswith(ACCEPT):
        text = "accepts"
    elif probe[engine] == REJECT:
        text = "rejects"
    else:
        return "<b>error</b>"
    return text + (" <b>+ error</b>" if broke(probe, engine) else "")


def probe_rows(row: dict, engines: list[str]) -> str:
    lines = []
    for probe in row["probes"]:
        verdict = "valid" if probe["valid"] else f"invalid: {escape(', '.join(probe['breaks']))}"
        outcomes = "".join(f"<td>{outcome(probe, engine, row['engines'].get(engine))}</td>" for engine in engines)
        lines.append(f"<tr><th scope=row>{code(probe['value'])}</th><td>{verdict}</td>{outcomes}</tr>")
    return "\n".join(lines)


def case_rows(row: dict, engines: dict[str, str], links: dict[str, str]) -> str:
    link = links[row["name"]]
    cells = []
    for engine in engines:
        if engine in row["engines"]:
            check_counts(row, engine)
        kinds = " ".join(cell_kinds(row["engines"].get(engine, {"label": "not_measured"})))
        cells.append(f'<td class="{kinds}">' + "".join(f"<span>{line}</span>" for line in cell_lines(row, engine)) + "</td>")
    facts = "".join(f"<div><dt>{escape(engine)}</dt><dd>{' '.join(engine_facts(row, engine))}</dd></div>"
                    for engine in engines)
    heads = "".join(f"<th scope=col>{escape(engine)}</th>" for engine in engines)
    name = escape(row["name"])
    return f"""<tbody id="{link}" data-name="{escape(row['name'].lower())}">
<tr class=case><th scope=row><a href="#{link}">{name}</a></th>{''.join(cells)}</tr>
<tr class=more><td colspan={len(engines) + 1}><details><summary>{code(row['schema'])} <span>{len(row['probes'])} values tried</span></summary>
<dl class=facts>{facts}</dl>
<table class=probes><caption>Every value tried against {name}</caption>
<thead><tr><th scope=col>value</th><th scope=col>jsonschema</th>{heads}</tr></thead><tbody>
{probe_rows(row, list(engines))}
</tbody></table></details></td></tr></tbody>"""


def section(title: str, intro: str, rows: list[dict], engines: dict[str, str], kind: str, links: dict[str, str]) -> str:
    heads = "".join(f"<th scope=col>{escape(name)} <small>{escape(number)}</small></th>" for name, number in engines.items())
    bodies = "\n".join(case_rows(row, engines, links) for row in rows)
    return f"""<section data-kind={kind} aria-labelledby={kind}-title>
<h2 id={kind}-title>{title}</h2>
<p>{intro}</p>
<table class=matrix>
<thead><tr><th scope=col>schema</th>{heads}</tr></thead>
{bodies}
</table></section>"""


def opening(matrix: dict) -> str:
    """The finding, told with one row of the data."""
    row = next((row for row in matrix["pairs"] if row["name"] == OPENING_CASE), None)
    if row is None or row["schema"].get("pattern") != OPENING_PATTERN:
        raise ValueError(f"the opening describes {OPENING_CASE!r} with pattern {OPENING_PATTERN}, which the matrix lacks")
    items = []
    for engine, cell in row["engines"].items():
        label = cell["label"]
        if label == "not_enforced":
            shown = leak_example(row, engine)
            text = f"lets {short_code(shown['value'])} through, which breaks {escape(' and '.join(shown['breaks']))}"
        elif label == "refused":
            text = "refuses the schema with an error instead of a constraint"
        elif label == "enforced":
            invalid = sum(not probe["valid"] for probe in row["probes"])
            text = f"enforces both: 0 of {invalid} invalid values got through"
        else:
            text = WORDS[label]
        items.append(f"<li><b>{escape(engine)}</b> {text}.</li>")
    alone = {label for cell in row["engines"].values() for label in cell.get("alone", {}).values()}
    each_holds = "Every engine here enforces each of the two rules when it is used alone. " if alone == {"enforced"} else ""
    return f"""<p>Structured output is sold as a guarantee: give the engine a JSON Schema and the output will conform.
It depends on the engine and on the keyword. This schema asks for lowercase letters, at most {row['schema']['maxLength']}:</p>
<pre>{code(row['schema'])}</pre>
<p>{each_holds}Together:</p>
<ul class=example>{''.join(items)}</ul>"""


def versions(matrix: dict) -> str:
    rows = "".join(f"<tr><th scope=row>{escape(name)}</th><td>{escape(number)}</td>"
                   f"<td>{MEASURED.get((name, number), 'date not recorded')}</td></tr>"
                   for name, number in matrix["engines"].items())
    return f"""<table class=versions><caption>What was measured, and when</caption>
<thead><tr><th scope=col>engine</th><th scope=col>version</th><th scope=col>measured</th></tr></thead>
<tbody>{rows}</tbody></table>"""


def keyword_options(matrix: dict) -> str:
    keywords = {keyword for row in matrix["single"] + matrix["pairs"] for keyword in row["schema"]
                if keyword.lower() in row["name"].lower()}
    return "".join(f'<option value="{escape(keyword)}"></option>' for keyword in sorted(keywords, key=lambda k: (k.lower(), k)))


def column_css(engines: list[str]) -> str:
    """Hide the other engines when one is chosen, and name the engine beside each outcome on a phone."""
    hide, name = [], []
    for index, engine in enumerate(engines):
        in_matrix, in_probes = index + 2, index + 3
        others = ", ".join(f'main:not([data-engine=""], [data-engine="{index}"]) {part}' for part in (
            f".matrix > * > tr:not(.more) > :nth-child({in_matrix})",
            f".probes > * > tr > :nth-child({in_probes})", f".facts > :nth-child({index + 1})"))
        hide.append(f"{others} {{ display: none; }}")
        name.append(f".case > td:nth-child({in_matrix})::before, .probes td:nth-child({in_probes})::before "
                    f"{{ content: {css_string(engine)}; }}")
    return "\n".join([*hide, "@media (max-width: 760px) {", *name, "}"])


def render(matrix: dict) -> str:
    links = link_map(matrix["single"] + matrix["pairs"])
    engines = matrix["engines"]
    template = (HERE / "template.html").read_text(encoding="utf-8")
    parts = {
        "COLUMN_CSS": column_css(list(engines)),
        "OPENING": opening(matrix),
        "VERSIONS": versions(matrix),
        "GROUND_TRUTH": escape(matrix["jsonschema"]),
        "KEYWORDS": keyword_options(matrix),
        "ENGINES": "".join(f'<option value="{index}">{escape(name)}</option>' for index, name in enumerate(engines)),
        "SINGLE": section("One keyword at a time", "Each keyword on its own, added to a schema with only the type or the "
                          "properties it needs. An \"object\" row lists its properties, and several engines treat "
                          "that list as closed. A \"map\" row lists none, so the keyword decides.", matrix["single"], engines, "single", links),
        "PAIRS": section("Two keywords on one value", "A keyword that holds alone can stop holding when a second one is "
                         "added. \"Pair drops\" is printed only if the engine stopped the same value when that keyword "
                         "was alone.", matrix["pairs"], engines, "pairs", links),
    }
    # One pass, so a value that happens to contain a placeholder is left as it is.
    return re.sub(r"\{\{([A-Z_]+)\}\}", lambda match: parts[match[1]], template)


def main() -> None:
    page = render(json.loads(MATRIX.read_text(encoding="utf-8")))
    PAGE.write_text(page, encoding="utf-8", newline="\n")
    print(f"{PAGE}: {len(page.encode()):,} bytes")


if __name__ == "__main__":
    main()
