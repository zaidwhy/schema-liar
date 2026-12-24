"""Two JSON Schema keywords an engine enforces alone: does it still enforce both on one value?

`jsonschema` is the ground truth. Each pair has a valid value and two forbidden ones, and each
forbidden value breaks exactly one half, so an accepted value names the half that was dropped.
Each keyword is also tested alone: if the engine never enforces it, the pair says nothing about
combining, and the cell reads "n/a" with the keyword that already failed.

    python harness/combinations.py
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from importlib import metadata
from typing import Callable

import jsonschema

Accepts = Callable[[object], bool]


class Refused(Exception):
    """The engine declined the schema with an error, so the caller finds out."""


@dataclass(frozen=True)
class Pair:
    schema: dict
    first: str
    second: str
    valid: object
    breaks_first: object
    breaks_second: object

    def alone(self, keyword: str) -> dict:
        return {k: v for k, v in self.schema.items() if k in ("type", keyword)}


PAIRS = [
    Pair({"type": "string", "pattern": "^[a-z]+$", "maxLength": 4}, "pattern", "maxLength",
         valid="ab", breaks_first="ABCD", breaks_second="abcdef"),
    Pair({"type": "string", "pattern": "^[a-z]+$", "minLength": 4}, "pattern", "minLength",
         valid="abcd", breaks_first="ABCD", breaks_second="ab"),
    Pair({"type": "string", "format": "date-time", "maxLength": 20}, "format", "maxLength",
         valid="2026-12-24T00:00:00Z", breaks_first="tomorrow", breaks_second="2026-12-24T00:00:00.123456Z"),
    Pair({"type": "string", "enum": ["xy", "abcdef"], "maxLength": 4}, "enum", "maxLength",
         valid="xy", breaks_first="zz", breaks_second="abcdef"),
    Pair({"type": "string", "enum": ["ABC", "abc"], "pattern": "^[A-Z]+$"}, "enum", "pattern",
         valid="ABC", breaks_first="XYZ", breaks_second="abc"),
]


def schema_accepts(schema: dict, value: object) -> bool:
    cls = jsonschema.Draft202012Validator
    return cls(schema, format_checker=cls.FORMAT_CHECKER).is_valid(value)


def check_probes(pair: Pair) -> None:
    """Raise unless each forbidden value breaks its own half and only that half."""
    expected = {
        "valid": (pair.valid, True, True),
        "breaks_first": (pair.breaks_first, False, True),
        "breaks_second": (pair.breaks_second, True, False),
    }
    for label, (value, first_ok, second_ok) in expected.items():
        found = (schema_accepts(pair.alone(pair.first), value), schema_accepts(pair.alone(pair.second), value))
        if found != (first_ok, second_ok):
            raise ValueError(f"{pair.first}+{pair.second}: {label}={value!r} gives {found}")


def outlines_core(schema: dict) -> Accepts:
    from outlines_core.json_schema import build_regex_from_schema
    try:
        regex = build_regex_from_schema(json.dumps(schema))
    except (ValueError, TypeError, NotImplementedError) as error:
        raise Refused(str(error)) from error
    compiled = re.compile(regex)
    return lambda value: compiled.fullmatch(json.dumps(value)) is not None


def lm_format_enforcer(schema: dict) -> Accepts:
    from lmformatenforcer import JsonSchemaParser
    from lmformatenforcer.exceptions import LMFormatEnforcerException

    def accepts(value: object) -> bool:
        try:
            parser = JsonSchemaParser(schema)
            for char in json.dumps(value):
                if char not in parser.get_allowed_characters():
                    return False
                parser = parser.add_character(char)
            return parser.can_end()
        except LMFormatEnforcerException as error:
            raise Refused(str(error)) from error

    return accepts


def llguidance(schema: dict) -> Accepts:
    import llguidance as llg
    tokenizer = llg.LLTokenizer("byte")
    grammar = llg.LLMatcher.grammar_from_json_schema(json.dumps(schema))
    problem = llg.LLMatcher.validate_grammar(grammar, tokenizer)
    if problem:
        raise Refused(problem)

    def accepts(value: object) -> bool:
        matcher = llg.LLMatcher(tokenizer, grammar, log_level=0)
        tokens = tokenizer.tokenize_str(json.dumps(value))
        return matcher.try_consume_tokens(tokens) == len(tokens) and matcher.is_accepting()

    return accepts


ENGINES = {"outlines-core": outlines_core, "lm-format-enforcer": lm_format_enforcer, "llguidance": llguidance}


def enforces_alone(engine: Callable[[dict], Accepts], pair: Pair, keyword: str, forbidden: object) -> bool:
    accepts = engine(pair.alone(keyword))
    return accepts(pair.valid) and not accepts(forbidden)


def verdict(engine: Callable[[dict], Accepts], pair: Pair) -> str:
    for keyword, forbidden in ((pair.first, pair.breaks_first), (pair.second, pair.breaks_second)):
        try:
            if not enforces_alone(engine, pair, keyword, forbidden):
                return f"n/a ({keyword} not enforced alone)"
        except Refused:
            return f"n/a ({keyword} refused alone)"
    try:
        accepts = engine(pair.schema)
        if not accepts(pair.valid):
            return "rejects a valid value"
        dropped = [keyword for keyword, value in
                   ((pair.first, pair.breaks_first), (pair.second, pair.breaks_second)) if accepts(value)]
    except Refused:
        return "refuses the schema"
    return "drops " + " and ".join(dropped) if dropped else "enforces both"


def main() -> None:
    for pair in PAIRS:
        check_probes(pair)
    print("| combination | " + " | ".join(f"{name} {metadata.version(name)}" for name in ENGINES) + " |")
    print("|---" * (len(ENGINES) + 1) + "|")
    for pair in PAIRS:
        cells = [verdict(engine, pair) for engine in ENGINES.values()]
        print(f"| `{pair.first}` + `{pair.second}` | " + " | ".join(cells) + " |")


if __name__ == "__main__":
    main()
