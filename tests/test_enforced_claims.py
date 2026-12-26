"""Random schemas: whatever the linter calls enforced, the engine itself must not let through."""
import json
import logging
import random
import string
from importlib.util import find_spec

import engines
import jsonschema
import pytest
from cases import CLEF
from gbnf import Grammar
from matrix import odd_name_renderings, renderings

from schema_liar_lint.lint import lint, parse_schema

SEED = 20261224
SCHEMAS = 400
VALUES = 40

STRINGS = ["", "a", "ab", "abc", "abcd", "abcdefgh", "ABC", "a b", "a\nb", 'a"b', "12", "1234", "a1", "x-1", "aa",
           "2025-02-28", "2025-13-01", "a@b.co", "00000000-0000-0000-0000-000000000000", CLEF, CLEF * 2]
PATTERNS = ["^[a-z]+$", "^[A-Z]+$", "^[0-9]{4}$", "^ab$", "^[a-z]{2}-[0-9]+$", "^a", "b$", "b", "^.*$", "^a|b$",
            "^(?=.*x)[a-z]+$", r"^\ba+$", r"^(a|b)\1$", r"^\d+$", r"^\S+$", "^[^a]+$", "^(ab)+$", "^a?b*$", "^[a-z]{1,4}$"]
BOUNDS = [0, 1, -1, 5, 10, 12, -12, 99, 100, 109, 1000, 1009, -100, -115, -205, 1024, 1922]


ANYTHING = [1, "x", True, False, None, 2.5, [], {}, [1], {"n": 1}]


def number(rng, whole):
    bound = rng.choice(BOUNDS)
    return bound if whole or rng.random() < 0.6 else bound + rng.choice([0.5, 0.25])


def some(rng, options, most):
    return rng.sample(options, rng.randint(1, most))


def random_schema(rng, depth=0):
    kind = rng.choice(["string", "integer", "number", "array", "object"] if depth < 2 else ["string", "integer"])
    node = {"type": kind}
    if kind == "string":
        make = {"minLength": lambda: rng.choice([0, 1, 2, 3]), "maxLength": lambda: rng.choice([0, 1, 3, 5, 12]),
                "pattern": lambda: rng.choice(PATTERNS), "format": lambda: rng.choice(["date", "uuid", "email"]),
                "enum": lambda: some(rng, STRINGS, 3), "const": lambda: rng.choice(STRINGS)}
    elif kind in ("integer", "number"):
        whole = kind == "integer"
        make = {k: lambda: number(rng, whole) for k in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum")}
        make |= {"multipleOf": lambda: rng.choice([2, 3, 5, 10, 100] if whole else [2, 5, 0.5, 1.5]), "enum": lambda: some(rng, BOUNDS, 3),
                 "const": lambda: rng.choice(BOUNDS)}
    elif kind == "array":
        make = {"minItems": lambda: rng.choice([0, 1, 2]), "maxItems": lambda: rng.choice([0, 1, 2, 4]),
                "uniqueItems": lambda: True, "contains": lambda: {"type": "integer"}}
        if rng.random() < 0.8:
            node["items"] = random_schema(rng, depth + 1)
    else:
        names = some(rng, ["a", "b", "minimum"], 2)
        node["properties"] = {name: random_schema(rng, depth + 1) for name in names}
        make = {"required": lambda: some(rng, names, len(names)), "additionalProperties": lambda: rng.choice([False, False, True, {"type": "string"}]),
                "minProperties": lambda: rng.choice([1, 2]), "maxProperties": lambda: rng.choice([0, 1])}
    for keyword in rng.sample(list(make), rng.choice([0, 1, 1, 2, 2, 3])):
        node[keyword] = make[keyword]()
        if type(node[keyword]) is int and rng.random() < 0.1:
            node[keyword] = float(node[keyword])        # 2.0 means 2, and not every engine reads it so
    if depth == 0 and rng.random() < 0.25:
        # Behind a reference, sometimes with one of the rules left beside it.
        beside = {k: node.pop(k) for k in [k for k in node if k not in ("type", "properties", "items")][:rng.randint(0, 1)]}
        node = {"$defs": {"p": node}, "$ref": "#/$defs/p"} | ({"type": kind} | beside if beside else {})
    return node


def random_value(rng, schema, root):
    """A value near the schema: usually of its type, often off by one from a bound."""
    if "$ref" in schema:
        return random_value(rng, root["$defs"]["p"], root)
    if rng.random() < 0.08:
        return rng.choice(["a", 1, 1.5, None, True, [], {}])
    if schema.keys() & {"enum", "const"} and rng.random() < 0.4:
        return rng.choice(schema.get("enum") or [schema["const"]])
    kind = schema["type"]
    if kind == "string":
        return rng.choice(STRINGS)
    if kind in ("integer", "number"):
        bounds = [v for k, v in schema.items() if k in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum")]
        near = rng.choice(bounds or BOUNDS) + rng.choice([-1, 0, 1])
        return rng.choice([near, rng.choice([0, 3, 7, 10, 98, 110, 999, -5, -10, -100]), near + 0.5])
    if kind == "array":
        same = rng.choice(ANYTHING)
        items = [random_value(rng, schema["items"], root) if "items" in schema else same if rng.random() < 0.8 else rng.choice(ANYTHING)
                 for _ in range(rng.randint(0, 3))]
        return items + items[:1] if rng.random() < 0.3 else items
    names = [name for name in schema["properties"] if rng.random() < 0.8] + ["extra"] * (rng.random() < 0.15)
    return {name: random_value(rng, schema["properties"].get(name, {"type": "integer"}), root) for name in names}


def _through_reference(validator, reference, value, schema):
    """jsonschema leaves "$ref" out of an error's schema path, so a rule behind one would look like a rule outside it."""
    for error in jsonschema.Draft202012Validator.VALIDATORS["$ref"](validator, reference, value, schema):
        error.schema_path.appendleft("$ref")
        yield error


Judge = jsonschema.validators.extend(jsonschema.Draft202012Validator, {"$ref": _through_reference})


def broken_at(validator, value):
    """JSON pointers of the keywords the value violates, with references followed as the linter does."""
    for error in validator.iter_errors(value):
        steps = []
        for step in error.absolute_schema_path:
            steps = ["$defs", "p"] if steps and steps[-1] == "$ref" else steps
            steps.append(str(step))
        yield "/" + "/".join(steps)


class LiveLlama:
    name = "llama.cpp"

    def build(self, schema):
        emitted = engines.llama_converter.grammar(schema)
        if emitted == "refused":
            raise engines.Refused("the converter refuses the schema")
        return Grammar(emitted.partition("WARNING: ")[0]).matches


class LiveXGrammar:
    name = "xgrammar"

    def build(self, schema):
        import xgrammar
        from xgrammar.testing import _get_matcher_from_grammar
        try:
            matcher = _get_matcher_from_grammar(xgrammar.Grammar.from_json_schema(json.dumps(schema)))
        except RuntimeError as error:
            raise engines.Refused(str(error)) from error

        def accepts(text):
            matcher.reset()
            return matcher.accept_string(text) and matcher.is_terminated()
        return accepts


def installed():
    yield engines.OutlinesCore()
    yield engines.LMFormatEnforcer(string.printable + CLEF)
    yield engines.LLGuidance()
    if engines.llama_converter.CONVERTER.exists():
        yield LiveLlama()
    if find_spec("xgrammar"):
        yield LiveXGrammar()


def false_claims(engine, schema, values):
    """(what went wrong, number of claims put to the engine)"""
    report = lint(parse_schema(json.dumps(schema).encode()), engine.name)
    claims = {e.pointer for e in report.enforced if not e.inside_problem}
    usual = {e.pointer for e in report.unless_odd_name}     # these say nothing about odd names
    clear = not {f.verdict for f in report.findings} & {"not_enforced", "odd_name", "refused", "error", "unknown"}
    try:
        accepts = engine.build(schema)
    except engines.Refused as error:
        return ([f"all clear, but refused: {error}"[:150]] if clear else []), 0
    validator = Judge(
        schema, format_checker=jsonschema.Draft202012Validator.FORMAT_CHECKER)
    wrong, asked = [], set()
    for value in values:
        broken = set(broken_at(validator, value))
        disproved = broken & (claims | usual)
        if not disproved:
            continue
        asked |= disproved
        for text in renderings(value) + (odd_name_renderings(value, values) if broken & claims else []):
            try:
                through = accepts(text)
            except engines.Refused as error:
                return ([f"all clear, but refused: {error}"[:150]] if clear else []), 0
            except Exception as error:  # an engine fault while generating is a finding, whatever its type
                through = False
                if clear:
                    wrong.append(f"all clear, but {type(error).__name__} on {text}")
            if through:
                wrong.append(f"{sorted(disproved)} let {text} through")
                break
    return wrong, len(asked)


@pytest.mark.parametrize("engine", installed(), ids=lambda engine: engine.name)
def test_no_enforced_claim_has_a_counterexample(engine, record_property):
    logging.disable(logging.CRITICAL)
    rng = random.Random(SEED)
    wrong, asked = {}, 0
    try:
        for _ in range(SCHEMAS):
            schema = random_schema(rng)
            values = [random_value(rng, schema, schema) for _ in range(VALUES)]
            found, count = false_claims(engine, schema, values)
            asked += count
            if found:
                wrong[json.dumps(schema)] = found[:2]
    finally:
        logging.disable(logging.NOTSET)
    record_property("claims", asked)
    print(f"{engine.name}: {asked} enforced claims probed, {len(wrong)} schemas with a false one")
    assert not wrong, "\n".join(f"{schema}: {found}" for schema, found in list(wrong.items())[:10])
    assert asked > SCHEMAS / 4


class LetsEverythingThrough:
    def __init__(self, name):
        self.name = name

    def build(self, schema):
        return lambda text: True


@pytest.mark.parametrize("engine", [engines.OutlinesCore.name, engines.LLGuidance.name])
def test_the_search_catches_an_engine_that_accepts_everything_behind_a_reference_too(engine):
    rng = random.Random(SEED)
    caught = {"direct": 0, "referenced": 0}
    for _ in range(SCHEMAS):
        schema = random_schema(rng)
        values = [random_value(rng, schema, schema) for _ in range(VALUES)]
        wrong, asked = false_claims(LetsEverythingThrough(engine), schema, values)
        assert bool(wrong) == bool(asked), "every claim put to this engine is false"
        found = sum("/$defs/p/" in line for line in wrong)
        caught["referenced"] += found
        caught["direct"] += len(wrong) - found
    assert min(caught.values()) >= 20, caught


def test_a_rule_behind_a_reference_is_located_where_the_linter_reports_it():
    schema = {"$defs": {"p": {"type": "integer", "maximum": 5}}, "$ref": "#/$defs/p"}
    assert set(broken_at(Judge(schema), 9)) == {"/$defs/p/maximum"}
    inside = {"$defs": {"p": {"type": "integer"}}, "type": "object", "properties": {"a": {"$ref": "#/$defs/p"}}}
    assert set(broken_at(Judge(inside), {"a": "x"})) == {"/$defs/p/type"}
