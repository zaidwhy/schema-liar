"""Tell the five engines apart from what an endpoint writes, using the measured matrix.

    python harness/fingerprint.py

Each probe is one schema and one value that schema forbids. Ask the endpoint for exactly that value under that
schema, and note whether it came back. An engine accepts or rejects, so two probes tell at most four engines apart
and three is the least that can separate five. The control is a value every engine stops: if it comes back,
nothing is being enforced, which would otherwise read as outlines-core.

A value that comes back is proof that it was allowed. A value that does not may only mean the model chose
otherwise, so ask more than once. The signatures hold for the versions in results/matrix.json.
"""
from __future__ import annotations

import json
from pathlib import Path

MATRIX = Path(__file__).parent.parent / "results" / "matrix.json"

CONTROL = ({"type": "integer"}, True)
PROBES = [
    ({"type": "integer", "minimum": 3}, 0),
    ({"type": "integer", "multipleOf": 3}, 1),
    ({"type": "object", "additionalProperties": {"type": "integer"}, "required": ["a"]}, {}),
]


def written_by(matrix: dict, schema: dict, value: object) -> dict[str, bool]:
    """For each engine, whether it let the forbidden value through in its usual spelling."""
    for row in matrix["single"] + matrix["pairs"]:
        if row["schema"] != schema:
            continue
        for probe in row["probes"]:
            if json.dumps(probe["value"]) == json.dumps(value) and probe["breaks"]:
                seen = {engine: probe[engine] for engine in matrix["engines"]}
                if set(seen.values()) <= {"accept", "reject"} and "only_as" not in probe:
                    return {engine: outcome == "accept" for engine, outcome in seen.items()}
    raise LookupError(f"not measured as a plain yes or no on every engine: {json.dumps(value)} under {json.dumps(schema)}")


def signatures(matrix: dict) -> dict[str, tuple[bool, ...]]:
    """Per engine: did the control and then each probe come back."""
    answers = [written_by(matrix, *probe) for probe in (CONTROL, *PROBES)]
    return {engine: tuple(answer[engine] for answer in answers) for engine in matrix["engines"]}


def main() -> None:
    matrix = json.loads(MATRIX.read_text(encoding="utf-8"))
    for name, (schema, value) in zip(("control", "A", "B", "C"), [CONTROL, *PROBES]):
        print(f"{name:<8} ask for {json.dumps(value):<6} under {json.dumps(schema)}")
    print(f"\n{'engine':<20} {'version':<11} control A       B       C")
    for engine, signature in signatures(matrix).items():
        cells = "".join(f"{'yes' if came_back else 'no':<8}" for came_back in signature)
        print(f"{engine:<20} {matrix['engines'][engine]:<11} {cells}")


if __name__ == "__main__":
    main()
