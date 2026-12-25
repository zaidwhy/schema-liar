"""Command line: schema-liar lint schema.json --engine outlines-core"""
from __future__ import annotations

import argparse
import json
import sys
import textwrap
from importlib import metadata

from .lint import MAX_BYTES, Enforced, Finding, Report, SchemaError, lint, load_support, parse_schema

EXIT_OK, EXIT_PROBLEM, EXIT_ERROR, EXIT_UNKNOWN = 0, 1, 2, 3
SHOWN_POINTERS, SHOWN_ROWS, WIDTH = 5, 3, 100
TITLES = {"not_enforced": "NOT ENFORCED", "refused": "REFUSED", "error": "BUILDS, THEN FAILS",
          "odd_name": "LEAKS ONLY WITH AN ODD NAME", "rejects_valid": "WARNING"}
COUNTED = {"not_enforced": "not enforced", "refused": "refused", "error": "failing at generation",
           "odd_name": "leaking only with an odd name",
           "rejects_valid": "warnings", "unknown": "unknown"}


def _installed_version(package: str | None) -> str | None:
    try:
        return metadata.version(package) if package else None
    except metadata.PackageNotFoundError:
        return None


def _exit_code(report: Report, allow_unknown: bool, strict_names: bool = False) -> int:
    verdicts = {f.verdict for f in report.findings}
    if verdicts & ({"not_enforced", "refused", "error"} | ({"odd_name"} if strict_names else set())):
        return EXIT_PROBLEM
    return EXIT_UNKNOWN if "unknown" in verdicts and not allow_unknown else EXIT_OK


def _places(pointers: list[str]) -> str:
    extra = len(pointers) - SHOWN_POINTERS
    shown = ", ".join(f"#{pointer}" for pointer in pointers[:SHOWN_POINTERS])
    return shown + (f" and {extra} more" if extra > 0 else "")


def _wrap(label: str, text: str) -> str:
    return textwrap.fill(text, WIDTH, initial_indent=f"  {label:<10}", subsequent_indent=" " * 12,
                         break_long_words=False, break_on_hyphens=False)


def _held(claims: list[Enforced]) -> list[str]:
    alike: dict[str, list[str]] = {}
    for e in claims:
        text = f"{e.label}: no counterexample in {e.probes} invalid probe value{'s' * (e.probes != 1)}"
        text += "" if e.same_value else ", measured with other values than yours"
        text += "; the engine does this without the keyword too" if e.same_without else ""
        text += f"; {e.note}" if e.note else ""
        text += "; NOT RELIABLE HERE, something it sits inside or consists of does not hold or is unknown" if e.inside_problem else ""
        alike.setdefault(text, []).append(e.pointer)
    return [line for text, pointers in alike.items() for line in (
        textwrap.fill(text, WIDTH, initial_indent="  ", subsequent_indent="    "), f"    at {_places(pointers)}")]


def _text(report: Report, name: str) -> str:
    """One block per distinct finding, however many places it applies to."""
    lines = []
    alike: dict[tuple, list[Finding]] = {}
    for f in report.findings:
        alike.setdefault((f.verdict, f.message, f.advice), []).append(f)
    for (verdict, message, advice), group in alike.items():
        if verdict == "unknown":
            continue
        file = group[0].evidence[0].split(": ")[0]
        rows = [line.removeprefix(f"{file}: ") for line in group[0].evidence]
        more = f"; {len(rows) - SHOWN_ROWS} more" if len(rows) > SHOWN_ROWS else ""
        lines += [f"{TITLES[verdict]}  {_places([f.pointer for f in group])}", _wrap("", f"{name} {message}."),
                  _wrap("evidence", f"{file} ({'; '.join(rows[:SHOWN_ROWS])}{more})"),
                  _wrap("instead", advice), ""]
    unknown = {message: group for (verdict, message, _), group in alike.items() if verdict == "unknown"}
    if unknown:
        lines.append("UNKNOWN  not measured, so validate the output after generation")
        for message, group in unknown.items():
            lines += [textwrap.fill(message, WIDTH, initial_indent="  ", subsequent_indent="    "),
                      f"    at {_places([f.pointer for f in group])}"]
        lines.append("")
    for title, claims in (("HOLDS UNLESS A PROPERTY NAME IS ODD  see LEAKS ONLY WITH AN ODD NAME", report.unless_odd_name),
                          ("ENFORCED  no counterexample in the probes, which is not a proof", report.enforced)):
        if claims:
            lines += [title, *_held(claims), ""]
    counts = [f"{sum(f.verdict == verdict for f in report.findings)} {word}" for verdict, word in COUNTED.items()]
    behind = sum(e.inside_problem for e in report.enforced)
    lines.append(f"{name}: {', '.join(counts)}, {len(report.enforced) - behind} enforced"
                 + (f", {len(report.unless_odd_name)} unless a name is odd" if report.unless_odd_name else "")
                 + (f", {behind} behind a problem" if behind else ""))
    return "\n".join(lines)


def _parser(engines: list[str]) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="schema-liar", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    cmd = commands.add_parser(
        "lint", help="report constraints an engine will not enforce",
        epilog="exit codes: 0 no counterexample was measured for any constraint, though warnings may be shown; "
               "1 something is not enforced, refused or fails at generation, or with --strict-names leaks "
               "when a property name is written oddly; 2 the input could not be linted; "
               "3 nothing failed but something is unknown")
    cmd.add_argument("schema", help="path to a JSON Schema file, or - for stdin")
    cmd.add_argument("--engine", required=True, choices=engines)
    cmd.add_argument("--format", choices=["text", "json"], default="text")
    cmd.add_argument("--allow-unknown", action="store_true",
                     help="exit 0 instead of 3 when the only findings are unknown")
    cmd.add_argument("--strict-names", action="store_true",
                     help="exit 1 also for a rule that only an escaped or repeated property name gets past")
    return parser


def _read(path: str) -> bytes:
    if path == "-":
        return sys.stdin.buffer.read(MAX_BYTES + 1)
    with open(path, "rb") as handle:
        return handle.read(MAX_BYTES + 1)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="backslashreplace")
    support = load_support()
    args = _parser(list(support["engines"])).parse_args(argv)
    engine = support["engines"][args.engine]
    try:
        report = lint(parse_schema(_read(args.schema)), args.engine, support)
    except (OSError, SchemaError) as exc:
        print(f"schema-liar: {exc}", file=sys.stderr)
        return EXIT_ERROR

    warnings = []
    installed = _installed_version(engine["package"])
    if installed and installed != engine["version"]:
        warnings.append(f"{args.engine} {installed} is installed here, but these verdicts were "
                        f"measured on {engine['version']}")
    for warning in warnings:
        print(f"schema-liar: warning: {warning}", file=sys.stderr)
    if args.format == "json":
        print(json.dumps({"engine": args.engine, "engine_version": engine["version"],
                          "evidence": engine["evidence"], "warnings": warnings,
                          **report.as_dict()}, indent=2))
    else:
        print(_text(report, f"{args.engine} {engine['version']}"))
    return _exit_code(report, args.allow_unknown, args.strict_names)


if __name__ == "__main__":
    sys.exit(main())
