"""One adapter per constrained-decoding engine, each driving the code that ships.

An adapter takes a JSON Schema and returns `accepts(text) -> bool`: could the engine have let a model
write exactly this text? It raises Refused when the engine declines the schema out loud. Any other
exception means the engine broke, and the caller records it as an error.

No adapter needs a model or a GPU: every engine is driven with a one-token-per-byte (or
per-character) vocabulary.
"""
from __future__ import annotations

import json
import os
import re
import string
import subprocess
from importlib.metadata import version
from pathlib import Path
from typing import Callable

from gbnf import Grammar
from llama_cpp import run as llama_converter
from regex_sets import Regex

Accepts = Callable[[str], bool]

LLAMA_GRAMMARS = Path(__file__).parent.parent / "results" / "llama_cpp_grammars.json"
XGRAMMAR_OUTCOMES = LLAMA_GRAMMARS.with_name("xgrammar_outcomes.json")


class Refused(Exception):
    """The engine reported that it will not build a constraint for this schema."""


def is_json(text: str) -> bool:
    try:
        json.loads(text)
    except ValueError:
        return False
    return True


class Noted:
    """An `accepts` function plus something a reader of the matrix has to know about it."""

    def __init__(self, accepts: Accepts, note: str):
        self.accepts, self.note = accepts, note

    def __call__(self, text: str) -> bool:
        return self.accepts(text)


class OutlinesCore:
    """outlines-core turns the schema into a regex and compiles that into an Index over the vocabulary.

    Two kinds of regex make 0.2.14 need hundreds of megabytes for the Index: an untyped array or object
    (a 7 KB regex) and a string length bound past about 14. Those are matched by regex_sets.py instead and the
    matrix marks the cell, because that cannot show the Index's own bugs (outlines-core #310).
    """
    name = "outlines-core"
    MAX_REGEX, MAX_REPEAT = 2000, 12

    def __init__(self):
        from outlines_core import Vocabulary
        self.version = version("outlines_core")
        # Token id = byte value; 256 is end-of-sequence.
        self.vocabulary = Vocabulary(256, {bytes([byte]): [byte] for byte in range(256)})

    def build(self, schema: dict) -> Accepts:
        from outlines_core import Guide, Index
        from outlines_core.json_schema import build_regex_from_schema
        try:
            regex = build_regex_from_schema(json.dumps(schema))
            longest_repeat = max(map(int, re.findall(r"(?<=[{,])\d+(?=[,}])", regex)), default=0)
            if len(regex) > self.MAX_REGEX or longest_repeat > self.MAX_REPEAT:
                try:
                    return Noted(Regex(regex).fullmatch, "regex only")
                except ValueError:      # a look-behind or back reference from a user's pattern
                    compiled = re.compile(regex)
                    return Noted(lambda text: compiled.fullmatch(text) is not None, "regex only")
            index = Index(regex, self.vocabulary)
        except Exception as error:
            raise Refused(str(error)) from error

        def accepts(text: str) -> bool:
            guide, tokens = Guide(index), list(text.encode())
            if not guide.accepts_tokens(tokens):
                return False
            for token in tokens:
                guide.advance(token)
            return guide.is_finished()

        return accepts


class LMFormatEnforcer:
    """lm-format-enforcer behind its TokenEnforcer, the class its vLLM and transformers integrations use."""
    name = "lm-format-enforcer"

    def __init__(self, characters: str = string.printable):
        from lmformatenforcer import TokenEnforcerTokenizerData
        self.version = version("lm-format-enforcer")
        self.characters = sorted(set(characters))
        self.tokens = {char: token for token, char in enumerate(self.characters)}
        self.end = len(self.tokens)
        self.vocabulary = TokenEnforcerTokenizerData(
            [(token, char, False) for char, token in self.tokens.items()], self._decode, self.end, False, self.end + 1)

    def _decode(self, tokens: list[int]) -> str:
        return "".join(self.characters[token] for token in tokens if token != self.end)

    def build(self, schema: dict) -> Accepts:
        from lmformatenforcer import JsonSchemaParser, TokenEnforcer
        from lmformatenforcer.exceptions import LMFormatEnforcerException
        try:
            enforcer = TokenEnforcer(self.vocabulary, JsonSchemaParser(schema))
        except Exception as error:
            raise Refused(f"{type(error).__name__}: {error}") from error

        def allowed_after(tokens: list[int]) -> list[int]:
            try:
                allowed = enforcer.get_allowed_tokens(tokens).allowed_tokens
            except LMFormatEnforcerException as error:
                raise Refused(f"{type(error).__name__}: {error}") from error
            # TokenEnforcer hides any other exception by allowing end-of-sequence, and it can lose track
            # of a string and think it is done. Either way the caller gets half a document.
            if self.end in allowed and not is_json(self._decode(tokens)):
                raise RuntimeError("TokenEnforcer allowed the output to end before the JSON was complete")
            return allowed

        def accepts(text: str) -> bool:
            tokens: list[int] = []
            for char in text:
                if self.tokens[char] not in allowed_after(tokens):
                    return False
                tokens.append(self.tokens[char])
            return self.end in allowed_after(tokens)

        return accepts


class LLGuidance:
    name = "llguidance"

    def __init__(self):
        from llguidance import LLTokenizer
        self.version = version("llguidance")
        self.tokenizer = LLTokenizer("byte")

    def build(self, schema: dict) -> Accepts:
        from llguidance import LLMatcher
        # Neither call raises on a bad schema: the matcher carries the error instead.
        matcher = LLMatcher(self.tokenizer, LLMatcher.grammar_from_json_schema(json.dumps(schema)), log_level=0)
        if matcher.is_error():
            raise Refused(matcher.get_error())

        def accepts(text: str) -> bool:
            tokens = self.tokenizer.tokenize_bytes(text.encode())
            attempt = matcher.deep_copy()
            if attempt.validate_tokens(tokens) < len(tokens):
                return False
            attempt.consume_tokens(tokens)
            if attempt.is_error():
                raise RuntimeError(attempt.get_error())
            return attempt.is_accepting()

        return accepts


class LlamaCpp:
    """llama.cpp's schema converter, judged by whether the grammar it emits matches a text.

    The converter is C++ (harness/llama_cpp). The grammars it emitted are committed in
    results/llama_cpp_grammars.json, so the matrix can be regenerated without a compiler.
    """
    name = "llama.cpp"

    def __init__(self):
        recorded = json.loads(LLAMA_GRAMMARS.read_text(encoding="utf-8"))
        self.version = recorded["version"]
        self.outputs = recorded["schemas"]

    def build(self, schema: dict) -> Accepts:
        output = self.outputs.get(json.dumps(schema))
        if output is None:
            raise LookupError("no recorded grammar for this schema: run matrix.py with the converter built")
        if "refused" in output:
            raise Refused(output["refused"])
        matches = Grammar(output["grammar"]).matches
        return Noted(matches, "logs a warning") if "warning" in output else matches


def refresh_llama_grammars(schemas: list[dict]) -> None:
    """Record the grammar llama_cpp/run.py's converter emits for each schema."""
    outputs = {}
    for schema in schemas:
        emitted = llama_converter.grammar(schema)
        if emitted == "refused":
            outputs[json.dumps(schema)] = {"refused": "the converter reported an error"}
            continue
        # The converter prints its warnings after the grammar.
        grammar, _, warning = emitted.partition("WARNING: ")
        outputs[json.dumps(schema)] = {"grammar": grammar} | ({"warning": warning.strip()} if warning else {})
    recorded = {"version": llama_converter.COMMIT[:9], "schemas": outputs}
    LLAMA_GRAMMARS.write_text(json.dumps(recorded, indent=1) + "\n", encoding="utf-8", newline="\n")


class XGrammar:
    """xgrammar's GrammarMatcher, with default options and one string at a time.

    It needs torch, so xgrammar_worker.py runs it under another interpreter and its answers are committed
    in results/xgrammar_outcomes.json. A text that was never asked about is an error, not a rejection.
    """
    name = "xgrammar"

    def __init__(self):
        recorded = json.loads(XGRAMMAR_OUTCOMES.read_text(encoding="utf-8"))
        self.version = recorded["version"]
        self.outcomes = recorded["schemas"]

    def build(self, schema: dict) -> Accepts:
        found = self.outcomes.get(json.dumps(schema))
        if found is None:
            raise LookupError("no recorded xgrammar outcome for this schema: run matrix.py --xgrammar-python")
        if "refused" in found:
            raise Refused(found["refused"])
        answers = dict.fromkeys(found["accept"], True) | dict.fromkeys(found["reject"], False)
        return Noted(answers.__getitem__, "logs a warning") if "warnings" in found else answers.__getitem__


def run_xgrammar(python: str, requests: list[tuple[dict, list[str]]], seconds: float = 600) -> dict:
    """What the xgrammar installed under `python` answers for every schema and text."""
    ran = subprocess.run([python, "-B", str(Path(__file__).with_name("xgrammar_worker.py"))],
                         input=json.dumps(requests).encode(), stdout=subprocess.PIPE, timeout=seconds, check=True,
                         env=os.environ | {"OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"})
    return json.loads(ran.stdout)


def refresh_xgrammar_outcomes(python: str, requests: list[tuple[dict, list[str]]]) -> None:
    XGRAMMAR_OUTCOMES.write_text(json.dumps(run_xgrammar(python, requests), indent=1) + "\n", encoding="utf-8", newline="\n")
