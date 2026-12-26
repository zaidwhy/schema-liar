"""Walk a JSON Schema and look up each constraint in engine_support.json.

No engine verdict lives in this file. It knows JSON Schema (where subschemas sit, which keywords
constrain a value) and nothing about what any engine does with them.
"""
from __future__ import annotations

import json
import math
import re
from collections import deque
from dataclasses import asdict, dataclass, replace
from importlib import resources
from itertools import combinations, product
from urllib.parse import unquote

import jsonschema

MAX_BYTES = 1_000_000
MAX_DEPTH = 64
DRAFT = "https://json-schema.org/draft/2020-12/schema"

ANNOTATIONS = {
    "$schema", "$id", "id", "$comment", "$defs", "definitions", "$anchor", "$vocabulary", "title",
    "description", "default", "examples", "deprecated", "readOnly", "writeOnly", "contentEncoding",
    "contentMediaType", "contentSchema",
}
# Where a subschema can sit. `not`, `if`, `contains` and `propertyNames` are looked up as a whole:
# a constraint inside them does not constrain the value directly.
SUBSCHEMA = {"additionalProperties", "unevaluatedProperties", "unevaluatedItems", "additionalItems",
             "then", "else"}
SUBSCHEMA_LIST = {"prefixItems", "anyOf", "oneOf", "allOf"}
SUBSCHEMA_MAP = {"properties", "patternProperties", "dependentSchemas"}
# A keyword with this value rejects nothing.
NO_EFFECT = {"uniqueItems": False, "additionalProperties": True, "unevaluatedProperties": True,
             "unevaluatedItems": True, "additionalItems": True, "items": True, "required": [],
             "minItems": 0, "minLength": 0, "minProperties": 0, "properties": {},
             "patternProperties": {}, "dependentRequired": {}, "dependentSchemas": {}}


class SchemaError(ValueError):
    """The input cannot be linted: not JSON, not a schema, over a limit, or a dangling $ref."""


@dataclass(frozen=True)
class Finding:
    pointer: str
    keywords: list[str]
    verdict: str        # not_enforced, odd_name, refused, error, rejects_valid or unknown
    message: str
    advice: str
    evidence: list[str]


@dataclass(frozen=True)
class Enforced:
    """No invalid probe value got through. That is evidence, not a proof."""
    pointer: str
    keyword: str
    label: str                  # the keyword, with the type spelled out when it is `type`
    probes: int
    same_value: bool            # measured with this very value, not only with others
    same_without: bool          # the engine did the same before the keyword was added
    note: str | None            # how the measurement was limited
    inside_problem: bool        # sits behind a keyword that is unknown or not enforced, or is made of such rules
    evidence: list[str]


@dataclass(frozen=True)
class Report:
    findings: list[Finding]
    enforced: list[Enforced]
    # Held for names as they are usually written, but behind a rule that an escaped or repeated name gets past.
    unless_odd_name: list[Enforced]

    def as_dict(self) -> dict:
        return asdict(self)


def load_support() -> dict:
    text = resources.files(__package__).joinpath("engine_support.json").read_text(encoding="utf-8")
    return json.loads(text)


def _child(pointer: str, key: object) -> str:
    return f"{pointer}/{str(key).replace('~', '~0').replace('/', '~1')}"


def _same(a: object, b: object) -> bool:
    """JSON equality: Python's == would call False and 0 the same value."""
    return isinstance(a, bool) == isinstance(b, bool) and a == b


def _no_effect(keyword: str, value: object) -> bool:
    return keyword in NO_EFFECT and _same(value, NO_EFFECT[keyword])


def json_type(value: object) -> str:
    if value is None:
        return "null"
    names = {bool: "boolean", int: "integer", float: "number", str: "string", list: "array",
             dict: "object"}
    return names[type(value)]


def _check_depth(document: object) -> None:
    stack = [(document, 1)]
    while stack:
        value, depth = stack.pop()
        if not isinstance(value, (dict, list)):
            continue
        if depth > MAX_DEPTH:
            raise SchemaError(f"schema nests deeper than the limit of {MAX_DEPTH} levels (MAX_DEPTH)")
        stack.extend((v, depth + 1) for v in (value.values() if isinstance(value, dict) else value))


def _check_draft(document: object) -> None:
    """Every measurement was judged by draft 2020-12, and older drafts read some keywords differently."""
    stack = [document]
    while stack:
        value = stack.pop()
        if isinstance(value, dict) and isinstance(value.get("$schema"), str) and value["$schema"].rstrip("#") != DRAFT:
            raise SchemaError(f"$schema is {value['$schema']!r}, but only draft 2020-12 ({DRAFT}) is supported. "
                              "Convert the schema, or remove $schema if it uses nothing that changed")
        if isinstance(value, (dict, list)):
            stack.extend(value.values() if isinstance(value, dict) else value)


def _reject_constant(name: str) -> None:
    raise SchemaError(f"schema is not valid JSON: {name} is not a JSON number")


def _finite(text: str) -> float:
    value = float(text)
    if math.isinf(value):
        raise SchemaError(f"schema has the number {text[:40]}, which is too large for a 64-bit float")
    return value


def _unique_keys(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise SchemaError("schema has the same key twice in one object, so its meaning is ambiguous")
    return result


def parse_schema(raw: bytes) -> dict | bool:
    if len(raw) > MAX_BYTES:
        raise SchemaError(f"schema is larger than the limit of {MAX_BYTES} bytes (MAX_BYTES)")
    try:
        schema = json.loads(raw.decode("utf-8-sig"), parse_constant=_reject_constant, parse_float=_finite,
                            object_pairs_hook=_unique_keys)
    except RecursionError:
        raise SchemaError(
            f"schema nests deeper than the limit of {MAX_DEPTH} levels (MAX_DEPTH)") from None
    except SchemaError:
        raise
    except ValueError as exc:
        raise SchemaError(f"schema is not valid JSON: {exc}") from exc
    _check_depth(schema)
    if not isinstance(schema, (dict, bool)):
        raise SchemaError(f"a JSON Schema is an object or a boolean, not {json_type(schema)}")
    _check_draft(schema)
    try:
        # Without the format checks, which would reject any regex that Python's own `re` cannot read.
        jsonschema.Draft202012Validator.check_schema(schema, format_checker=jsonschema.FormatChecker(formats=()))
    except jsonschema.SchemaError as exc:
        where = "".join(f"/{part}" for part in exc.absolute_path) or "the root"
        raise SchemaError(f"not a valid JSON Schema at {where}: {exc.message[:300]}") from exc
    return schema


PLAIN = re.compile(r"[A-Za-z0-9_-]+")
TEXT = re.compile(r"[^\"\\\x00-\x1f\x7f]+")        # nothing JSON has to escape
QUANTIFIER = r"(?:[+*?]|\{[0-9]{1,2}(?:,(?:[0-9]{1,2})?)?\})"
ATOM = r"(?:\[(?:a-z|A-Z|0-9|[A-Za-z0-9_])+-?\]|[A-Za-z0-9_-])"
SIMPLE_PATTERN = re.compile(rf"\^(?:{ATOM}{QUANTIFIER}?)+\$")
NUMERIC = {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf"}
COUNTS = {"minLength", "maxLength", "minItems", "maxItems", "minProperties", "maxProperties"}
# What these mean depends on the listed properties, so they are never looked up without them.
BESIDE_PROPERTIES = {"required", "additionalProperties", "minProperties", "maxProperties", "dependentRequired",
                     "unevaluatedProperties"}
# An engine copies the argument of these into its grammar, so an unmeasured one can break the text around it.
COPIED = {"pattern", "format", "patternProperties", "propertyNames", "enum", "const"}

# What a measurement covers. A verdict carries over to a schema that was not measured only between schemas
# of one shape (`Shapes.of`), and only if this many of that shape were measured on this engine, every one of
# them with values that break the keyword, and all with the same result. One exception to the "holds" cases
# is enough for `unknown`, and so is a shape nobody measured. A schema that was itself measured is its own
# evidence, whatever the number. Schemas that differ only in annotations or in what they put behind a
# reference count once (`Shapes.plain`). The members of each shape are chosen in harness/shape_coverage.py and counted per engine and
# keyword in engine_support.json, so what is covered differs from engine to engine.
COVERED = 4


class Shapes:
    """The part of a schema that decides how an engine treats it, as far as the measurements can tell.

    Anything not described below is its own shape: only that very value speaks for it.
    """

    def __init__(self, root: dict | bool):
        self.root = root

    def of(self, node: dict) -> str:
        """The shape of one subschema: its type, every rule on it, and how the numbers among them compare."""
        rules = _constraints(node)
        parts = {k: self.part(k, v, node) for k, v in sorted(rules.items())}
        return _canonical([_type(node), parts, _order(rules)])

    @staticmethod
    def is_exact(shape: str) -> bool:
        """Whether every schema of this shape is the same schema."""
        return all(part[0] == "exactly" for part in json.loads(shape)[1].values())

    def part(self, keyword: str, value: object, node: dict) -> list:
        exact = ["exactly", _canonical(value)]
        if keyword in COUNTS:
            # 2.0 is not 2 here: outlines-core drops such a length and llama.cpp refuses the schema.
            kind = "count as float" if isinstance(value, float) else "count"
            return exact if value < 2 else [kind, len(str(int(value)))]
        if keyword in NUMERIC:
            return self._number(value) or exact
        if keyword == "pattern":
            return self._pattern(value) or exact
        if keyword in ("enum", "const"):
            members = value if keyword == "enum" else [value]
            small = all(abs(m) < 10**6 for m in members if isinstance(m, int))
            words = self._words([m for m in members if isinstance(m, str)])
            if not members or not small or {json_type(m) for m in members} <= {"null", "boolean"} or words is None or any(isinstance(m, (float, list, dict)) for m in members):
                return exact
            return ["members", sorted({json_type(m) for m in members}), len(members) > 1, words]
        if keyword == "required" and value:
            words = self._words(value)
            return ["names", set(value) <= set(node.get("properties", {})), words] if words else exact
        if keyword == "properties" and value:
            words = self._words(value)
            return ["names", words] if words else exact          # each property has a verdict of its own
        if keyword == "dependentRequired" and value:
            names = {name for trigger, needed in value.items() for name in (trigger, *needed)}
            words = self._words(names)
            return ["names", names <= set(node.get("properties", {})), words] if words else exact
        if keyword in ("items", "additionalProperties") and isinstance(value, dict):
            return ["schema", self.kind(value)]
        if keyword == "if":
            return ["exactly", _canonical([value, node.get("then"), node.get("else")])]
        if keyword == "$ref":
            target = self._target(value)
            if target is None:
                return exact
            if set(_constraints(node)) - {"$ref"} or "type" in node:
                # Next to other keywords an engine may keep only one side, so what the target says matters.
                return ["exactly", _canonical(target)]
            return ["to", _type(target), json.dumps(value) in json.dumps(target)]
        if keyword == "anyOf" and set(_constraints(node)) == {"anyOf"} and "type" not in node:
            # Alternatives of different types cannot overlap, so each is judged on its own.
            types = [self.kind(branch) for branch in value]
            if len(types) == 2 and all(isinstance(kind, str) for kind in types) and len(set(types)) == 2 \
                    and set(types) != {"integer", "number"}:
                return ["types", types]
        return exact

    @staticmethod
    def _number(value: float) -> list | None:
        """Sign, digits before and after the point, and whether a zero sits between other digits.

        llama.cpp spells a bound out digit by digit and drops the zeros that follow the first digit unless
        they are the last: `minimum: 1024` lets 124 through and `minimum: 1922` holds.
        """
        text = repr(value).lstrip("-")
        if value == 0 or "e" in text:
            return None
        whole, _, fraction = text.partition(".")
        kind, fraction = ("number as float", "") if fraction == "0" else ("number", fraction)
        return [kind, value < 0, 0 if whole == "0" else len(whole), len(fraction), not fraction and "0" in whole[1:-1]]

    @staticmethod
    def atoms(pattern: str) -> list[tuple[str, int, int | None]]:
        """The parts of a simple anchored pattern with how often each may occur; [] for any other pattern."""
        if not SIMPLE_PATTERN.fullmatch(pattern):
            return []
        found = []
        for atom, quantifier in re.findall(rf"({ATOM})({QUANTIFIER}?)", pattern[1:-1]):
            low, comma, high = quantifier.strip("{}").partition(",")
            times = {"": (1, 1), "+": (1, None), "*": (0, None), "?": (0, 1)}.get(quantifier) or (
                int(low), int(high) if high else None if comma else int(low))
            if times[1] is not None and times[0] > times[1]:
                return []
            found.append((atom, *times))
        return found

    def _pattern(self, value: str) -> list | None:
        atoms = self.atoms(value)
        if not atoms:
            return None
        classes = [atom[0] == "[" for atom, _, _ in atoms]
        # {2} and {3} are one kind, {2} and {12} are not.
        kinds = {re.sub(r"[0-9]", "n", mark) for mark in re.findall(QUANTIFIER, value)}
        return ["pattern", len(atoms) > 1, any(classes), not all(classes), sorted(kinds)]

    @staticmethod
    def _words(words) -> str | None:
        if all(map(PLAIN.fullmatch, words)):
            return "plain"
        return "text" if all(map(TEXT.fullmatch, words)) else None

    def kind(self, node: object) -> object:
        """The type of a subschema, looked up behind a reference."""
        if isinstance(node, dict) and "type" not in node and "$ref" in node:
            node = self._target(node["$ref"])
        return _type(node) if isinstance(node, dict) else None

    def plain(self, node: object) -> object:
        """The schema without annotations and with every reference replaced by its target.

        Two schemas that agree in this say the same to an engine, so measuring both is one measurement.
        """
        if isinstance(node, list):
            return [self.plain(item) for item in node]
        if not isinstance(node, dict):
            return node
        target = self._target(node["$ref"]) if isinstance(node.get("$ref"), str) else None
        if target is not None and json.dumps(node["$ref"]) not in json.dumps(target):
            beside = self.plain({k: v for k, v in node.items() if k != "$ref"})
            return beside | {"$ref": self.plain(target)} if beside else self.plain(target)
        return {k: {name: self.plain(inner) for name, inner in v.items()} if k in SUBSCHEMA_MAP
                else v if k in ("enum", "const") else self.plain(v) for k, v in node.items() if k not in ANNOTATIONS}

    def _target(self, ref: str) -> dict | None:
        name = ref.removeprefix("#/$defs/")
        target = self.root.get("$defs", {}).get(name) if name != ref and PLAIN.fullmatch(name) else None
        return target if isinstance(target, dict) and "$ref" not in target else None


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True)


def _order(constraints: dict) -> list:
    """How the numbers on one value compare: minimum 5 with maximum 3 was not measured by 3 with 12."""
    numbers = sorted((k, v) for k, v in constraints.items() if k in NUMERIC | COUNTS)
    sizes = [(k, len(constraints[k])) for k in ("prefixItems", "properties", "required") if k in constraints]
    against = [pair for pair in product(numbers, sizes) if pair[0][0] in COUNTS]
    return [[a, b, (x > y) - (x < y)] for (a, x), (b, y) in [*combinations(numbers, 2), *against]]


def _constraints(node: dict) -> dict:
    """The keywords on one subschema that constrain the value, `type` apart."""
    return {k: v for k, v in node.items()
            if k not in ANNOTATIONS and k != "type"
            and not (k in ("then", "else") and "if" in node)}


def _alike(mine: list, measured: list, keyword: str) -> bool:
    """Close enough for a warning. An unanchored pattern says nothing about an anchored one, nor 1 about 3."""
    if keyword in COUNTS or keyword == "pattern":
        return mine[0] == measured[0] and (mine[0] != "exactly" or mine == measured)
    if keyword in NUMERIC or keyword in ("enum", "const"):
        return mine[:2] == measured[:2] if keyword in ("enum", "const") else True
    return mine == measured or (mine[0] == measured[0] != "exactly")


def _type(node: dict) -> object:
    kind = node.get("type")
    return sorted(kind) if isinstance(kind, list) else kind


class _Row:
    """One schema of the matrix and what one engine did with it. It names the value that got through."""

    def __init__(self, entry: dict, engine: str):
        self.name = entry["names"][0]
        self.type = _type(entry["schema"])
        self.values = _constraints(entry["schema"])
        self.shape = Shapes(entry["schema"]).of(entry["schema"])
        cell = entry["engines"][engine]
        self.found: dict[str, dict] = cell.get("keywords", {})
        self.refused = "refused" in cell or "refuses_pair" in cell
        self.lost: dict | None = cell.get("lost")
        self.errors: dict | None = cell.get("errors")
        self.same_without = cell.get("same_without", False)
        self.note: str | None = cell.get("note")
        self.tested: list[str] = entry["tested"]
        self.subject = self.tested[0] if len(self.tested) == 1 else None

    def exact(self, constraints: dict) -> bool:
        return all(k in constraints and _same(constraints[k], v) for k, v in self.values.items())


@dataclass(frozen=True)
class _Verdict:
    """What one engine does with one keyword in schemas of one shape."""
    outcome: str                # holds, leaks, odd, refused, or why nothing is known: mixed, untested, uncovered
    members: int = 0
    probes: int = 0
    failed: int = 0             # how many of the probes got through
    example: str = ""
    note: str | None = None
    evidence: tuple[str, ...] = ()


def _short(value: object) -> str:
    text = json.dumps(value)
    return text if len(text) <= 60 else text[:57] + "..."


class _Linter:
    def __init__(self, schema: dict | bool, engine: str, support: dict):
        self.schema = schema
        self.shapes = Shapes(schema)
        self.validator = jsonschema.Draft202012Validator(
            schema, format_checker=jsonschema.Draft202012Validator.FORMAT_CHECKER)
        measured = support["engines"][engine]
        self.name = f"{engine} {measured['version']}"
        self.source, self.coverage = measured["evidence"], measured["coverage"]
        self.spills: dict[str, dict] = measured["spills"]
        self.advice = support["advice"]
        self.rows = [_Row(entry, engine) for entry in support["entries"] if engine in entry["engines"]]
        self.classes = {shape: found[engine] for shape, found in support["shapes"].items() if engine in found}
        # Shapes with fewer than COVERED members speak only for those members.
        self.only = {shape: found["only"] for shape, found in support["shapes"].items() if "only" in found}
        self.findings: list[Finding] = []
        self.enforced: list[Enforced] = []
        self.spilled = False

    def run(self) -> Report:
        # References go last, so a definition that is also reached directly is judged there.
        direct = deque([("", self.schema, False)])
        refs: deque = deque()
        inside: dict[str, list[tuple[str, str]]] = {}        # pointer -> (keyword, subschema under it)
        unsafe: dict[str, set[str]] = {}                     # pointer -> keywords that do not hold or are unknown
        odd: dict[str, set[str]] = {}                        # pointer -> keywords that an odd name gets past
        while direct or refs:
            pointer, node, rebased = (direct or refs).popleft()
            if pointer in inside:
                continue
            links = inside.setdefault(pointer, [])
            if node is False:
                self._unknown(pointer, [], "a `false` schema, which allows no value")
                unsafe[pointer] = {"false"}
            if not isinstance(node, dict):
                continue
            rebased = rebased or (pointer != "" and "$id" in node)
            unsafe[pointer], odd[pointer] = self._judge(pointer, node)
            for key, child_pointer, child in self._children(pointer, node):
                direct.append((child_pointer, child, rebased))
                links.append((key, child_pointer))
            if "$ref" in node:
                target = self._resolve(pointer, node["$ref"], rebased)
                if target:
                    refs.append((*target, False))
                    links.append(("$ref", target[0]))
        order = ["not_enforced", "refused", "error", "odd_name", "rejects_valid", "unknown"]
        self.findings.sort(key=lambda f: order.index(f.verdict))
        doubtful = set(inside) if self.spilled else self._doubtful(inside, unsafe)
        loose = self._doubtful(inside, odd)
        claims = [(claim, claim.pointer.rpartition("/")[0]) for claim in self.enforced]
        behind = [(replace(claim, inside_problem=(place in doubtful) or (claim.pointer in doubtful)),
                   place in loose or claim.pointer in loose) for claim, place in claims]
        return Report(self.findings, [claim for claim, by_name in behind if claim.inside_problem or not by_name],
                      [claim for claim, by_name in behind if by_name and not claim.inside_problem])

    @staticmethod
    def _doubtful(inside: dict[str, list[tuple[str, str]]], broken: dict[str, set[str]]) -> set[str]:
        """What the broken keywords make unreliable: every subschema that some path reaches through one of them,
        and every choice between subschemas (by its own pointer) if one of these has a broken keyword in it."""
        behind: set[str] = set()
        queue = [child for pointer, links in inside.items() for key, child in links if key in broken.get(pointer, ())]
        while queue:
            pointer = queue.pop()
            if pointer not in behind:
                behind.add(pointer)
                queue += [child for _, child in inside.get(pointer, [])]
        for pointer, links in inside.items():
            for key in {key for key, _ in links} & {"anyOf", "oneOf"}:
                reached: set[str] = set()
                queue = [child for name, child in links if name == key]
                while queue:
                    if (part := queue.pop()) not in reached:
                        reached.add(part)
                        queue += [child for _, child in inside.get(part, [])]
                if any(broken.get(part) for part in reached):
                    behind.add(_child(pointer, key))
        return behind

    def _children(self, pointer: str, node: dict):
        for key, value in node.items():
            base = _child(pointer, key)
            if key in SUBSCHEMA or (key == "items" and not isinstance(value, list)):
                if not isinstance(value, bool):  # a boolean here is judged as the keyword's own value
                    yield key, base, value
            elif key in SUBSCHEMA_LIST or key == "items":
                yield from ((key, _child(base, i), v) for i, v in enumerate(value))
            elif key in SUBSCHEMA_MAP:
                yield from ((key, _child(base, name), v) for name, v in value.items())

    def _resolve(self, pointer: str, ref: str, rebased: bool) -> tuple[str, object] | None:
        """Follow a local JSON-pointer reference; report any other kind as not followed."""
        where = _child(pointer, "$ref")
        if rebased or not (ref == "#" or ref.startswith("#/")):
            self._unknown(where, ["$ref"], f"the reference {ref!r}, which was not followed "
                          "(only pointers into this file are), so nothing behind it was checked")
            return None
        node: object = self.schema
        target = ""
        for part in unquote(ref[1:]).split("/")[1:]:
            key = part.replace("~1", "/").replace("~0", "~")
            try:
                node = node[int(key)] if isinstance(node, list) else node[key]
            except (KeyError, IndexError, ValueError, TypeError):
                raise SchemaError(f"$ref {ref!r} at {where} points at nothing") from None
            target = _child(target, key)
        if not isinstance(node, (dict, bool)):
            raise SchemaError(f"$ref {ref!r} at {where} does not point at a schema")
        return target, node

    def _judge(self, pointer: str, node: dict) -> tuple[set[str], set[str]]:
        """Record a verdict for every constraint on this subschema.

        Returns the keywords that do not hold or are unknown, and those that only an odd name gets past."""
        rules = _constraints(node)
        keywords = [*(["type"] if "type" in node else []), *rules]
        if self._contradicts_itself(node):
            self._unknown(pointer, [], "rules that no value can satisfy together. Some engines refuse such a schema")
        verdicts = {k: self._verdict(k, node) for k in keywords}
        self._note_spills(pointer, node, rules, verdicts)
        warnings = len(self.findings)
        for keyword in (*rules, *(["type"] if "type" in node else [])):
            self._lost_values(_child(pointer, keyword), node, keyword, rules)
        writes_nothing = self._lost_in_shape(pointer, node, keywords, warned=len(self.findings) > warnings)

        if any(v.outcome == "refused" for v in verdicts.values()):
            self._refused(pointer, node, rules, next(iter(verdicts.values())))
            return set(keywords), set()
        if all(v.outcome == "uncovered" for v in verdicts.values()):
            self._not_measured(pointer, node, keywords)
            return set(keywords), set()
        odd = {k for k, verdict in verdicts.items() if verdict.outcome == "odd"}
        unsafe = writes_nothing | {k for k in rules if self._breaks(pointer, node, k, rules)}
        for keyword, verdict in verdicts.items():
            if verdict.outcome in ("holds", "odd") and keyword in unsafe:
                continue
            if verdict.outcome == "holds":
                self._holds(pointer, node, keyword, rules, verdict)
            elif verdict.outcome == "odd":
                self._gets_past_by_name(pointer, node, keyword, rules, verdict)
            elif self._changes_nothing(node, keyword):
                continue
            else:
                unsafe.add(keyword)
                self._problem(pointer, node, keyword, rules, verdict)
        return unsafe, odd - unsafe

    def _verdict(self, keyword: str, node: dict) -> _Verdict:
        """Does the evidence cover this keyword in this schema, and what does it say? See COVERED.

        The matrix comes first where it measured this very schema. harness/build_support.py has already turned
        its "held" into a leak wherever the coverage run found one for the same schema.
        """
        shape, rules = self.shapes.of(node), _constraints(node)
        same = [row for row in self.rows if row.shape == shape and len(row.values) == len(rules) and row.exact(rules)]
        for row in same:
            if row.refused:
                return _Verdict("refused", evidence=self._evidence([row]))
            if keyword in row.found:
                found = row.found[keyword]
                failed = found.get("leaked", 0)
                return _Verdict("odd" if "written" in found else "leaks" if failed else "holds", 1, found["probes"], failed,
                                self._example(found) if failed else "", row.note, self._evidence([row]))
        measured, alone = self._cell(node)
        if measured is None:
            return _Verdict("uncovered")
        evidence = (f"{self.coverage}: {measured['members']} schemas of this shape",)
        if refused := measured.get("refused"):
            return _Verdict("refused" if refused == measured["members"] else "mixed", refused, evidence=evidence)
        found = measured["keywords"].get(keyword)
        if found is None or (found["members"] < COVERED and not alone):
            return _Verdict("untested")
        leaking, odd = found.get("leaking", 0), found.get("odd", 0)
        outcome = "leaks" if leaking == found["members"] else "mixed" if leaking else "odd" if odd else "holds"
        return _Verdict(outcome, found["members"], found["probes"], found.get("leaked", 0),
                        self._example(found) if leaking or odd else "", measured.get("note"), evidence)

    def _cell(self, node: dict) -> tuple[dict | None, bool]:
        """What the coverage run found for this shape, if that covers this schema, and whether it measured this very one."""
        shape = self.shapes.of(node)
        alone = Shapes.is_exact(shape) or (shape in self.only and self.shapes.plain(node) in self.only[shape])
        cell = self.classes.get(shape)
        return (cell if cell and (alone or shape not in self.only) else None), alone

    @staticmethod
    def _without_neighbours(keyword: str, node: dict) -> dict:
        """The node with only this rule, and those that give it its meaning."""
        only = {keyword, "type"} | ({"properties"} if keyword in BESIDE_PROPERTIES else {"then", "else"} if keyword == "if" else set())
        return {k: v for k, v in node.items() if k in only}

    def _alone(self, keyword: str, node: dict) -> _Verdict:
        """The verdict for this keyword without its neighbours."""
        return self._verdict(keyword, self._without_neighbours(keyword, node))

    def _breaks(self, pointer: str, node: dict, keyword: str, rules: dict) -> bool:
        """Report a keyword that makes the engine fail on some value, which ends the output early."""
        alone = self._without_neighbours(keyword, node)
        rows = [row for row in self.rows if row.subject == keyword and row.errors and row.shape == self.shapes.of(alone)
                and row.exact(_constraints(alone))]
        measured = self._cell(alone)[0] or {}
        found = rows[0].errors if rows else measured.get("errors")
        if not found or keyword not in found.get("keywords", [keyword]):
            return False
        where = _child(pointer, keyword)
        evidence = self._evidence(rows) or (f"{self.coverage}: {measured['members']} schemas of this shape",)
        count = f"{found['failed']} of {found['probes']} probe values, for example {self._example(found)}"
        if rows or found["members"] == measured["members"]:
            self._report(where, [keyword], "error", f"builds a constraint for {keyword}, then fails at generation time, on {count}. "
                         "The output stops before the JSON is complete", self.advice["error"], _Verdict("error", evidence=evidence))
        else:
            self._unknown(where, [keyword], f"{keyword}: in some measured schemas of this shape the engine failed on {count}", evidence)
        return True

    def _holds(self, pointer: str, node: dict, keyword: str, rules: dict, verdict: _Verdict) -> None:
        similar = [row for row in self.rows if row.subject == keyword and row.type == _type(node)
                   and row.values.keys() == rules.keys()]
        self.enforced.append(Enforced(
            _child(pointer, keyword), keyword, self._label(keyword, node), verdict.probes,
            self.source in verdict.evidence[0], bool(similar) and all(row.same_without for row in similar),
            verdict.note, False, list(verdict.evidence)))

    def _gets_past_by_name(self, pointer: str, node: dict, keyword: str, rules: dict, verdict: _Verdict) -> None:
        self._report(_child(pointer, keyword), [keyword], "odd_name",
                     f"holds for {keyword} as usually written and lets invalid values through when a property name is escaped or "
                     f"written twice: {verdict.failed} of {verdict.probes} invalid probe values, for example {verdict.example}",
                     self.advice.get(keyword, self.advice["default"]), verdict)

    def _problem(self, pointer: str, node: dict, keyword: str, rules: dict, verdict: _Verdict) -> None:
        where = _child(pointer, keyword)
        if verdict.outcome == "leaks":
            count = (f"{verdict.failed} of {verdict.probes} invalid probe values got through, for example "
                     + verdict.example + (f"; {verdict.note}" if verdict.note else ""))
            others = [k for k in rules if k != keyword and not (k == "properties" and keyword in BESIDE_PROPERTIES)]
            if others and keyword != "type" and self._alone(keyword, node).outcome == "holds":
                self._report(where, [keyword, *others], "not_enforced",
                             f"drops {keyword} when {' and '.join(others)} {'is' if len(others) == 1 else 'are'} "
                             f"on the same value: {count}", self._pair_advice([keyword, *others]), verdict)
            else:
                self._report(where, [keyword], "not_enforced", f"does not enforce {keyword}: {count}",
                             self.advice.get(keyword, self.advice["default"]), verdict)
        elif verdict.outcome == "mixed":
            self._unknown(where, [keyword], f"{keyword}: {self._history(keyword, node) or 'it did not do the same for every measured schema of this shape'}"
                          "; your value was not measured", verdict.evidence)
        elif _no_effect(keyword, node[keyword]):
            self._unknown(where, [keyword], self._harmless(keyword, node))
        else:
            self._unknown(where, [keyword], f"{keyword}: no value was tried that breaks only this rule in a schema of this shape")

    def _refused(self, pointer: str, node: dict, rules: dict, verdict: _Verdict) -> None:
        blamed = [k for k in rules if self._alone(k, node).outcome == "refused"]
        for keyword in blamed:
            self._report(_child(pointer, keyword), [keyword], "refused", f"refuses a schema with {keyword}",
                         self.advice["refused"], verdict)
        if not blamed:
            self._report(pointer, list(rules), "refused", f"refuses a schema with {' and '.join(rules)} on one value",
                         self._pair_advice(list(rules)), verdict)
        named = blamed or list(rules)
        rest = [k for k in ("type", *rules) if k in node and k not in named]
        if rest:
            self._unknown(pointer, rest, f"{', '.join(rest)}: nothing to measure, because the engine refuses the schema "
                          f"for its {' and '.join(named)}")

    def _not_measured(self, pointer: str, node: dict, keywords: list[str]) -> None:
        """No verdict for this combination of rules. Say which of them are unmeasured even alone."""
        odd = []
        for keyword in keywords:
            if keyword == "type" and len(keywords) > 1:
                continue
            if _no_effect(keyword, node[keyword]):
                odd.append(keyword)
                self._unknown(_child(pointer, keyword), [keyword], self._harmless(keyword, node))
            elif self._alone(keyword, node).outcome in ("uncovered", "untested", "mixed"):
                odd.append(keyword)
                past = self._history(keyword, node)
                self._unknown(_child(pointer, keyword), [keyword], f"{keyword}: {past}; your value was not measured"
                              if past else self._describe(keyword, node))
        rest = [k for k in keywords if k not in odd]
        if odd and rest:
            self._unknown(pointer, rest, f"{', '.join(rest)}: not measured next to {', '.join(odd)} in the shape used here")
        elif rest:
            leaky = [k for k in rest if k != "type" and self._alone(k, node).outcome == "leaks"]
            self._unknown(pointer, rest, f"{' together with '.join(rest)}: not measured on one value in the shapes used here"
                          + (f". Alone, {' and '.join(leaky)} let invalid values through" if leaky else ""))

    def _note_spills(self, pointer: str, node: dict, rules: dict, verdicts: dict[str, _Verdict]) -> None:
        """A pattern that can match a quote may write past its own string, and then no rule around it is safe.

        Measured per engine with patterns, formats and members of that kind inside a closed object (`spills`).
        Where one got out, any that did not go through the same test makes every verdict in the document
        unreliable. A verdict for the rule on a lone string is no such test, not even one for this very schema.
        """
        for keyword in COPIED & rules.keys() & self.spills.keys():
            if self.spilled or verdicts[keyword].outcome == "refused" or not self._can_write_a_quote(keyword, rules[keyword]) \
                    or rules[keyword] in self.spills[keyword]["kept"]:
                continue
            self.spilled = True
            self._unknown(_child(pointer, keyword), [keyword], f"every rule in this schema: this {keyword} was not seen to "
                          f"stay inside its string, and on this engine {self.spills[keyword]['example']}")

    @staticmethod
    def _can_write_a_quote(keyword: str, value: object) -> bool:
        if keyword == "pattern":
            return not Shapes.atoms(value)
        if keyword in ("enum", "const"):
            text = json.dumps(value, ensure_ascii=False)
            return "\\" in text or "\x7f" in text
        return True

    def _lost_in_shape(self, pointer: str, node: dict, keywords: list[str], warned: bool) -> set[str]:
        """What the coverage run could not get out of the engine for this shape, where the matrix has no warning yet.

        Returns the keywords, if nothing valid can be written at all."""
        measured, exact = self._cell(node)
        if not measured or "refused" in measured:
            return set()
        evidence = _Verdict("lost", evidence=(f"{self.coverage}: {measured['members']} schemas of this shape",))
        names = " and ".join(self._label(k, node) for k in keywords)
        if text := measured.get("not_json"):
            where = [k for k in ("enum", "const") if k in node]
            self._report(_child(pointer, where[0]), where, "not_enforced", f"writes {text}, which is not JSON", self.advice["not_json"], evidence, exact)
            return set(keywords)
        lost = measured.get("lost")
        if lost and lost["all"] == measured["members"]:
            self._report(pointer, keywords, "error", f"builds a constraint for {names} that none of the {lost['probes']} valid probe values "
                         f"fits, for example {_short(lost['example'])}", self.advice["error"], evidence, exact)
            return set(keywords)
        if lost and not warned:
            self._report(pointer, keywords, "rejects_valid", f"cannot produce some valid values under {names}: {lost['rejected']} of "
                         f"{lost['probes']} valid probe values in {lost['members']} of these schemas, for example {_short(lost['example'])}",
                         self.advice["rejects_valid"], evidence, exact)
        return set()

    def _lost_values(self, where: str, node: dict, keyword: str, rules: dict) -> None:
        """Valid values the keyword makes impossible.

        A warning may come from another value of the same kind, and says so: it never turns into an all-clear.
        """
        shape = json.loads(self.shapes.of(node))[1]
        about = [row for row in self.rows if row.subject == keyword and row.type == _type(node)
                 and row.values.keys() <= rules.keys()
                 and all(_alike(shape[k], part, k) for k, part in json.loads(row.shape)[1].items())]
        about = [row for row in about if row.exact(rules)] or about
        lossy = [row for row in about if row.lost and not any(
            all(_same(node.get(k), v) for k, v in way.items()) for way in row.lost.get("gone_with", []))]
        if lossy:
            worst = max(lossy, key=lambda row: row.lost["rejected"] / row.lost["probes"])
            ways = worst.lost.get("gone_with")
            advice = (f"Add {json.dumps(ways[0])[1:-1]} so the schema says what the engine does. Otherwise: "
                      if ways else "") + self.advice["rejects_valid"]
            self._report(where, [keyword], "rejects_valid",
                         f"cannot produce some valid values under {self._label(keyword, node)}: "
                         f"{worst.lost['rejected']} of {worst.lost['probes']} valid probe values, for example "
                         f"{self._example(worst.lost, worst, keyword, rules)}"
                         + ("" if len(lossy) == len(about) else ". Other measured values were fine"), advice,
                         _Verdict("lost", evidence=self._evidence(lossy)), exact=worst.exact(rules))

    def _contradicts_itself(self, node: dict) -> bool:
        """The contradictions that need no solver. Bounds in an unmeasured order are caught by their shape."""
        if node.keys() & {"enum", "const"}:
            allowed = self.validator.evolve(schema=node)
            try:
                return not any(allowed.is_valid(member) for member in node.get("enum", [node.get("const")]))
            except re.error:            # a pattern Python cannot read, which is unknown already
                return False
        if node.get("additionalProperties") is False and "patternProperties" not in node:
            names = node.get("properties", {})
            return node.get("minProperties", 0) > len(names) or not set(node.get("required", [])) <= set(names)
        return False

    def _satisfied_by_every_member(self, node: dict, keyword: str) -> bool:
        """An enum or const whose members all obey the keyword loses nothing when it is ignored."""
        if keyword in ("enum", "const", "type") or not node.keys() & {"enum", "const"}:
            return False
        members = node["enum"] if "enum" in node else [node["const"]]
        only = self.validator.evolve(schema={keyword: node[keyword]})
        try:
            return all(only.is_valid(member) for member in members)
        except re.error:                # a pattern Python cannot read
            return False

    def _changes_nothing(self, node: dict, keyword: str) -> bool:
        """The rule rejects nothing the rest of a covered schema allows, so ignoring it changes nothing."""
        return _no_effect(keyword, node[keyword]) or self._satisfied_by_every_member(node, keyword)

    def _history(self, keyword: str, node: dict) -> str:
        """What the matrix saw for other values of this keyword."""
        seen: dict[str, dict[str, None]] = {}
        for row in self.rows:
            if row.subject == keyword and row.type == _type(node) and (row.refused or keyword in row.found):
                outcome = "refused" if row.refused else "leaks" if row.found[keyword].get("leaked") else "holds"
                seen.setdefault(outcome, {})[_short(row.values.get(keyword))] = None
        words = {"holds": "held for", "leaks": "let invalid values through for", "refused": "was refused for"}
        parts = [f"{words[k]} {', '.join(list(values)[:4])}" for k, values in seen.items()]
        return f"it {' and '.join(parts)}" if parts else ""

    @staticmethod
    def _harmless(keyword: str, node: dict) -> str:
        return (f"{keyword}: {_short(node[keyword])}, which allows everything but can still switch off a rule beside it. "
                "Leave it out")

    @staticmethod
    def _example(found: dict, row: _Row | None = None, keyword: str = "", rules: dict | None = None) -> str:
        """The value that shows it, how it was written if that matters, and the rule it was tried against."""
        text = _short(found["example"])
        if "written" in found:
            text += f" written as {found['written']}"
        against = found.get("against")
        if row and keyword in row.values and not _same(row.values[keyword], rules.get(keyword)):
            against = {keyword: row.values[keyword]}
        return text + "".join(f" against {k} {_short(v)}" for k, v in (against or {}).items())

    @staticmethod
    def _label(keyword: str, node: dict) -> str:
        return f"type {json.dumps(node['type'])}" if keyword == "type" else keyword

    @staticmethod
    def _describe(keyword: str, node: dict) -> str:
        if keyword in ("type", "format"):
            return f"{keyword}: {json.dumps(node[keyword])}"
        kind = f" on type {json.dumps(node['type'])}" if "type" in node else " without a type beside it"
        return f"{keyword}{kind}, in the shape used here"

    def _pair_advice(self, pair: list[str]) -> str:
        for name in ("+".join(pair), "+".join(reversed(pair))):
            if name in self.advice:
                return self.advice[name]
        return self.advice["enum+other" if "enum" in pair else "pair" if len(pair) == 2 else "default"]

    def _evidence(self, rows: list[_Row]) -> tuple[str, ...]:
        return tuple(f"{self.source}: {row.name}" for row in rows)

    def _report(self, pointer: str, keywords: list[str], kind: str, message: str, advice: str, verdict: _Verdict,
                exact: bool | None = None) -> None:
        exact = self.source in verdict.evidence[0] if exact is None else exact
        self.findings.append(Finding(pointer, keywords, kind, message + ("" if exact else ". Measured with other values than yours"),
                                     advice, list(verdict.evidence)))

    def _unknown(self, pointer: str, keywords: list[str], what: str, evidence: tuple[str, ...] = ()) -> None:
        self.findings.append(Finding(pointer, keywords, "unknown", what, self.advice["default"], list(evidence)))


def lint(schema: dict | bool, engine: str, support: dict | None = None) -> Report:
    """Lint a schema that `parse_schema` returned."""
    support = support or load_support()
    if engine not in support["engines"]:
        raise ValueError(f"unknown engine {engine!r}")
    return _Linter(schema, engine, support).run()
