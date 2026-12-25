"""Ask xgrammar's own grammar matcher about texts. Runs under an interpreter that has xgrammar.

    <python with xgrammar> harness/xgrammar_worker.py < requests.json > outcomes.json

matrix.py starts this as a subprocess because xgrammar needs torch and the matrix environment has none.
Input is [[schema, [text, ...]], ...]. Output is what engines.XGrammar reads back.
"""
import json
import os
import re
import sys
import tempfile
from importlib.metadata import version

import xgrammar
from xgrammar.testing import _get_matcher_from_grammar


def convert(schema: dict) -> tuple[xgrammar.Grammar, list[str]]:
    """The grammar and the warnings the C++ converter printed, which only reach file descriptor 2."""
    stderr = os.dup(2)
    with tempfile.TemporaryFile() as log:
        os.dup2(log.fileno(), 2)
        try:
            # The defaults: strict_mode on, any whitespace, properties in the declared order.
            grammar = xgrammar.Grammar.from_json_schema(json.dumps(schema))
        finally:
            os.dup2(stderr, 2)
            os.close(stderr)
        log.seek(0)
        lines = log.read().decode(errors="replace").splitlines()
    # Each line starts with a time and a build path.
    return grammar, sorted({line.split("Warning: ", 1)[1] for line in lines if "Warning: " in line})


def outcomes(schema: dict, texts: list) -> dict:
    try:
        grammar, warnings = convert(schema)
        matcher = _get_matcher_from_grammar(grammar)
    except Exception as error:
        # The C++ part of the message starts with a time and a build path, which change between runs.
        return {"refused": re.sub(r"\[[\d:]+\] \S+\.cc:\d+: ", "", f"{type(error).__name__}: {error}")}
    found = {"warnings": warnings} if warnings else {}
    found |= {"accept": [], "reject": []}
    for text in texts:
        matcher.reset()
        found["accept" if matcher.accept_string(text) and matcher.is_terminated() else "reject"].append(text)
    return found


def main() -> None:
    requests = json.loads(sys.stdin.buffer.read())
    recorded = {"version": version("xgrammar"),
                "schemas": {json.dumps(schema): outcomes(schema, texts) for schema, texts in requests}}
    sys.stdout.buffer.write(json.dumps(recorded).encode())


if __name__ == "__main__":
    main()
