"""Match a regex without backtracking, by following every position it can have reached at once.

outlines-core writes an untyped list as nested alternatives where an integer fits two of them. Python's `re` tries
all combinations before it says no, so a list of 23 integers against `maxItems: 20` takes 2^23 steps. Sets of
positions give the same answer in time that grows with the length of the text.
"""
from __future__ import annotations

import re
from functools import lru_cache
from re import _constants as op
from re import _parser

CATEGORIES = {op.CATEGORY_DIGIT: r"\d", op.CATEGORY_NOT_DIGIT: r"\D", op.CATEGORY_SPACE: r"\s", op.CATEGORY_NOT_SPACE: r"\S",
              op.CATEGORY_WORD: r"\w", op.CATEGORY_NOT_WORD: r"\W"}


class Regex:
    """Raises ValueError for what sets of positions cannot follow, such as a back reference."""

    def __init__(self, pattern: str):
        self.nodes = _prepared(_parser.parse(pattern))

    def fullmatch(self, text: str) -> bool:
        return len(text) in _after(self.nodes, frozenset([0]), text)


def _prepared(nodes) -> tuple:
    return tuple(_node(kind, argument) for kind, argument in nodes)


def _node(kind, argument) -> tuple:
    if kind in (op.LITERAL, op.NOT_LITERAL, op.ANY, op.IN):
        return "one", lru_cache(maxsize=None)(_one_character(kind, argument))
    if kind is op.BRANCH:
        return "either", tuple(_prepared(branch) for branch in argument[1])
    if kind is op.SUBPATTERN:
        return "either", (_prepared(argument[3]),)
    if kind in (op.MAX_REPEAT, op.MIN_REPEAT):
        low, high, inner = argument
        return "repeat", (low, None if high is op.MAXREPEAT else high, _prepared(inner))
    if kind in (op.ASSERT, op.ASSERT_NOT) and argument[0] == 1:
        return "ahead", (kind is op.ASSERT, _prepared(argument[1]))
    if kind is op.AT and argument in (op.AT_BEGINNING, op.AT_END):
        return "edge", argument is op.AT_BEGINNING
    raise ValueError(f"{kind} is not supported")


def _one_character(kind, argument):
    if kind is op.LITERAL:
        return lambda char: ord(char) == argument
    if kind is op.NOT_LITERAL:
        return lambda char: ord(char) != argument
    if kind is op.ANY:
        return lambda char: char != "\n"
    negated = argument[0][0] is op.NEGATE
    members = argument[1:] if negated else argument
    singles = {value for name, value in members if name is op.LITERAL}
    ranges = [value for name, value in members if name is op.RANGE]
    kinds = [re.compile(CATEGORIES[value]) for name, value in members if name is op.CATEGORY]
    return lambda char: negated != (ord(char) in singles or any(low <= ord(char) <= high for low, high in ranges)
                                    or any(category.match(char) for category in kinds))


def _after(nodes: tuple, starts: frozenset, text: str) -> frozenset:
    """Every position the sequence can end at from any of the starts."""
    for kind, argument in nodes:
        if not starts:
            break
        if kind == "one":
            starts = frozenset(at + 1 for at in starts if at < len(text) and argument(text[at]))
        elif kind == "either":
            starts = frozenset().union(*(_after(branch, starts, text) for branch in argument))
        elif kind == "repeat":
            starts = _repeated(*argument, starts, text)
        elif kind == "ahead":
            wanted, inner = argument
            starts = frozenset(at for at in starts if bool(_after(inner, frozenset([at]), text)) == wanted)
        else:
            starts = frozenset(at for at in starts if (at == 0 if argument else at == len(text) or text[at:] == "\n"))
    return starts


def _repeated(low: int, high: int | None, inner: tuple, starts: frozenset, text: str) -> frozenset:
    for _ in range(low):
        starts = _after(inner, starts, text)
        if not starts:
            return starts
    reached, fresh, count = starts, starts, low
    while fresh and (high is None or count < high):
        # A position reached before needs no second visit: it had at least as many rounds left then.
        fresh = _after(inner, fresh, text) - reached
        reached |= fresh
        count += 1
    return reached
