"""Does a llama.cpp GBNF grammar match a whole string?

Written from llama.cpp's grammars/README.md, sharing no code with llama.cpp, so it can check the
emitted grammars without a compiler and act as a second opinion on llama.cpp's own matcher.
Covers what the schema converter emits: literals, character classes, groups, alternatives,
references and repetition. Left recursion is not supported (llama.cpp rejects it too).
"""
from __future__ import annotations

import re
from functools import lru_cache

_ESCAPES = {"n": "\n", "r": "\r", "t": "\t"}
_HEX_LENGTH = {"x": 2, "u": 4, "U": 8}
_RULE_START = re.compile(r"\s*([a-zA-Z0-9-]+)\s*::=")
_NAME = re.compile(r"[a-zA-Z0-9-]+")
_BRACES = re.compile(r"\{(\d+)(,(\d*))?\}")
_SPACE = re.compile(r"(?:[ \t\r\n]|#[^\n]*)*")


class Grammar:
    def __init__(self, text: str, root: str = "root"):
        self.text = text
        self.position = 0
        self.rules: dict[str, tuple] = {}
        while start := _RULE_START.match(text, self.position):
            self.position = start.end()
            self.rules[start[1]] = self._alternatives()
        if self._peek():
            raise ValueError(f"unexpected {self._peek()!r} at {self.position}")
        self.root = self.rules[root]

    # --- parsing: every node is a tuple whose first item names its kind ---

    def _peek(self) -> str:
        self.position = _SPACE.match(self.text, self.position).end()
        return self.text[self.position:self.position + 1]

    def _alternatives(self) -> tuple:
        options = [self._sequence()]
        while self._peek() == "|":
            self.position += 1
            options.append(self._sequence())
        return ("any", tuple(options))

    def _sequence(self) -> tuple:
        parts = []
        while (char := self._peek()) and char not in "|)" and not _RULE_START.match(self.text, self.position):
            parts.append(self._repetition(self._atom(char)))
        return ("all", tuple(parts))

    def _atom(self, char: str) -> tuple:
        if char == '"':
            self.position += 1
            literal = []
            while self.text[self.position] != '"':
                literal.append(self._character())
            self.position += 1
            return ("text", "".join(literal))
        if char == "[":
            return self._character_class()
        if char == "(":
            self.position += 1
            group = self._alternatives()
            if self._peek() != ")":
                raise ValueError(f"unclosed group at {self.position}")
            self.position += 1
            return group
        if char == ".":
            self.position += 1
            return ("class", (), True)
        name = _NAME.match(self.text, self.position)
        if not name:
            raise ValueError(f"unexpected {char!r} at {self.position}")
        self.position = name.end()
        return ("rule", name[0])

    def _character_class(self) -> tuple:
        self.position += 1
        negated = self.text[self.position] == "^"
        self.position += negated
        ranges = []
        while self.text[self.position] != "]":
            low = high = self._character()
            if self.text[self.position] == "-" and self.text[self.position + 1] != "]":
                self.position += 1
                high = self._character()
            ranges.append((low, high))
        self.position += 1
        return ("class", tuple(ranges), negated)

    def _character(self) -> str:
        char = self.text[self.position]
        self.position += 1
        if char != "\\":
            return char
        kind = self.text[self.position]
        self.position += 1
        if length := _HEX_LENGTH.get(kind):
            digits = self.text[self.position:self.position + length]
            self.position += length
            return chr(int(digits, 16))
        return _ESCAPES.get(kind, kind)

    def _repetition(self, node: tuple) -> tuple:
        while True:
            char = self._peek()
            if char and char in "*+?":
                low, high = {"*": (0, None), "+": (1, None), "?": (0, 1)}[char]
                self.position += 1
            elif braces := _BRACES.match(self.text, self.position):
                low = int(braces[1])
                high = low if braces[2] is None else int(braces[3]) if braces[3] else None
                self.position = braces.end()
            else:
                return node
            node = ("repeat", node, low, high)

    # --- matching: ends(node, start) is every position where the node can stop ---

    def matches(self, subject: str) -> bool:
        @lru_cache(maxsize=None)
        def ends(node: tuple, start: int) -> frozenset[int]:
            kind = node[0]
            if kind == "text":
                return frozenset([start + len(node[1])]) if subject.startswith(node[1], start) else frozenset()
            if kind == "class":
                if start == len(subject):
                    return frozenset()
                inside = any(low <= subject[start] <= high for low, high in node[1])
                return frozenset([start + 1]) if inside != node[2] else frozenset()
            if kind == "rule":
                return ends(self.rules[node[1]], start)
            if kind == "any":
                return frozenset().union(*(ends(option, start) for option in node[1]))
            if kind == "all":
                reached = frozenset([start])
                for part in node[1]:
                    reached = frozenset().union(*(ends(part, at) for at in reached))
                return reached
            return repeated(node, start)

        def repeated(node: tuple, start: int) -> frozenset[int]:
            _, item, low, high = node
            reached, count = frozenset([start]), 0
            while count < low and reached:
                reached = frozenset().union(*(ends(item, at) for at in reached))
                count += 1
            frontier = found = reached
            while frontier and (high is None or count < high):
                frontier = frozenset().union(*(ends(item, at) for at in frontier)) - found
                found |= frontier
                count += 1
            return found

        return len(subject) in ends(self.root, 0)
