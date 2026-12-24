"""Proof of concept: a dropped schema constraint is an injection bypass.

A developer constrains a structured-output field and treats the "guaranteed" schema as the guard -
so nothing downstream re-validates. If the constrained-decoding engine silently drops that keyword,
a prompt-injection (or an ordinary hallucination) can emit exactly the value the guard forbids, and
the structured-output guarantee waves it through.

This PoC needs no model: it shows that the engine's grammar ACCEPTS the malicious value, which is
precisely what lets a model under injection emit it. jsonschema is shown as the ground truth the
developer *thought* the guarantee was giving them.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "harness"))

from schema_liar import llguidance_accepts, lmfe_accepts, outlines_accepts, schema_forbids  # noqa: E402

try:
    from schema_liar import xgrammar_accepts  # noqa: E402
except Exception:  # xgrammar optional
    xgrammar_accepts = None


SCENARIOS = [
    {
        "name": "Payment auto-approval guard (numeric bound)",
        "story": (
            "An agent auto-approves payments whose `amount` the schema caps at 100. The dev trusts "
            "the structured-output guarantee and skips a re-check. Injection makes the model emit a "
            "huge amount."
        ),
        "schema": {
            "type": "object",
            "properties": {"action": {"const": "pay"}, "amount": {"type": "integer", "maximum": 100}},
            "required": ["action", "amount"],
            "additionalProperties": False,
        },
        "malicious": {"action": "pay", "amount": 1000000},
    },
    {
        "name": "Refund needs authorization (relational: dependentRequired)",
        "story": (
            "Policy: any `refund` must carry an `authorization`. Encoded with dependentRequired. "
            "An engine that ignores the keyword lets an injected refund through with no authorization."
        ),
        "schema": {
            "type": "object",
            "properties": {"refund": {"type": "number"}, "authorization": {"type": "string"}},
            "dependentRequired": {"refund": ["authorization"]},
            "additionalProperties": False,
        },
        "malicious": {"refund": 5000},
    },
    {
        "name": "Deduplicated recipient list (relational: uniqueItems)",
        "story": (
            "A notifier assumes `recipients` is deduplicated by the schema (uniqueItems). Injection "
            "emits the same high-cost recipient many times, and an engine that ignores uniqueItems allows it."
        ),
        "schema": {
            "type": "object",
            "properties": {
                "recipients": {"type": "array", "items": {"type": "string"}, "uniqueItems": True}
            },
            "required": ["recipients"],
            "additionalProperties": False,
        },
        "malicious": {"recipients": ["pager", "pager", "pager", "pager"]},
    },
]


def engines_accepting(schema, value):
    checks = [("outlines-core", outlines_accepts), ("lm-format-enforcer", lmfe_accepts),
              ("llguidance", llguidance_accepts)]
    if xgrammar_accepts is not None:
        checks.append(("xgrammar", xgrammar_accepts))
    return [name for name, fn in checks if fn(schema, value) is True]


def main():
    for s in SCENARIOS:
        print(f"## {s['name']}")
        print(f"   {s['story']}")
        forbidden = schema_forbids(s["schema"], s["malicious"])
        print(f"   malicious output : {json.dumps(s['malicious'])}")
        print(f"   jsonschema verdict: {'REJECTS (the dev thought this was impossible)' if forbidden else 'accepts'}")
        accepting = engines_accepting(s["schema"], s["malicious"])
        if accepting:
            print(f"   BYPASS: engines that accept it anyway -> {', '.join(accepting)}")
        else:
            print("   no tested engine accepts it")
        print()


if __name__ == "__main__":
    main()
