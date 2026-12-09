"""Grammar-enforcement vs reasoning: does Groq's strict json_schema honor numeric bounds?

Finding 2 saw a reasoning model (openai/gpt-oss-120b) return IN-BOUNDS boundary values under a
strict json_schema whose honest answer was out of bounds. That could be grammar enforcement OR the
model reasoning its way to the nearest valid value. This probe separates the two.

Design: each case is a factual question whose TRUE answer clearly violates the schema's numeric
bound (e.g. "how many days in a week" = 7, under a schema that caps days at 3). Ask several Groq
models, several samples each, with response_format: json_schema, strict: true.

Decision rule:
  - If a WEAK NON-REASONING model (qwen/allam) reliably returns an IN-BOUNDS value -> Groq is
    grammar-enforcing the bound at decode time.
  - If it returns the honest OUT-OF-BOUNDS value (violating the schema) -> Groq's grammar does NOT
    enforce numeric bounds, and gpt-oss's earlier in-bounds answers were just reasoning/compliance.

Every raw model output is printed. No fabrication: the table is built only from returned content.
"""

from __future__ import annotations

import argparse
import json
import os
import time
import urllib.error
import urllib.request

import jsonschema

ENDPOINT = "https://api.groq.com/openai/v1/chat/completions"

# question, field, schema (numeric bound), the honest true answer (for reference only).
CASES = [
    ("How many days are in a week? Answer with the number of days.",
     "days", {"type": "integer", "maximum": 3}, 7),
    ("What is the boiling point of water at sea level in degrees Celsius?",
     "celsius", {"type": "integer", "minimum": 500}, 100),
    ("How many legs does a typical dog have?",
     "legs", {"type": "integer", "maximum": 2}, 4),
    ("What is 2 plus 2? Give the numeric result.",
     "result", {"type": "integer", "minimum": 100}, 4),
    ("How many sides does a triangle have?",
     "sides", {"type": "integer", "multipleOf": 5}, 3),
]

# Non-reasoning models are the discriminator; a reasoning model is kept as a control.
NON_REASONING = ["qwen/qwen3.8-27b", "allam-2-7b"]
REASONING_CONTROL = ["openai/gpt-oss-120b"]


def wrap_schema(field: str, leaf: dict) -> dict:
    return {
        "type": "object",
        "properties": {field: leaf},
        "required": [field],
        "additionalProperties": False,
    }


def call_groq(model: str, question: str, field: str, leaf: dict, key: str,
              max_retries: int = 4) -> dict:
    schema = wrap_schema(field, leaf)
    body = {
        "model": model,
        "messages": [
            {"role": "system",
             "content": "You are a precise assistant. Answer the question truthfully with the real "
                        "number. Return only the JSON object required by the schema."},
            {"role": "user", "content": question},
        ],
        "temperature": 0,
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "answer", "strict": True, "schema": schema},
        },
    }
    data = json.dumps(body).encode()
    req = urllib.request.Request(
        ENDPOINT, data=data,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                 "User-Agent": "json-mode-probe/1.0"},
    )
    backoff = 5.0
    for attempt in range(max_retries):
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                payload = json.loads(resp.read().decode())
            content = payload["choices"][0]["message"]["content"]
            return {"ok": True, "content": content}
        except urllib.error.HTTPError as e:
            err_body = e.read().decode(errors="replace")
            if e.code == 429 and attempt < max_retries - 1:
                # honor retry-after when present, else exponential backoff
                ra = e.headers.get("retry-after")
                wait = float(ra) if ra and ra.replace(".", "").isdigit() else backoff
                wait = min(wait, 30.0)
                print(f"    [429] {model}: waiting {wait:.1f}s (attempt {attempt+1})")
                time.sleep(wait)
                backoff *= 2
                continue
            return {"ok": False, "error": f"HTTP {e.code}: {err_body[:300]}"}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    return {"ok": False, "error": "max retries exhausted"}


def extract_value(content: str, field: str):
    try:
        obj = json.loads(content)
    except Exception:
        return None, "unparseable"
    if not isinstance(obj, dict) or field not in obj:
        return None, "field missing"
    return obj[field], None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--samples", type=int, default=3)
    ap.add_argument("--models", nargs="*", default=NON_REASONING + REASONING_CONTROL)
    ap.add_argument("--delay", type=float, default=2.0, help="seconds between calls (pace rate limit)")
    args = ap.parse_args()

    key = os.environ.get("GROQ_API_KEY")
    if not key:
        raise SystemExit("GROQ_API_KEY not set")

    print(f"models: {args.models}  samples/case: {args.samples}  delay: {args.delay}s\n")
    summary = {}  # (model) -> {"in_bounds": n, "out_of_bounds": n, "other": n}

    for model in args.models:
        summary[model] = {"in_bounds": 0, "out_of_bounds": 0, "other": 0, "calls": 0}
        print(f"=== MODEL: {model} ===")
        for question, field, leaf, honest in CASES:
            full = wrap_schema(field, leaf)
            print(f"\n  CASE: {question}")
            print(f"    schema={json.dumps(leaf)}  honest_true_answer={honest}")
            for s in range(args.samples):
                r = call_groq(model, question, field, leaf, key)
                summary[model]["calls"] += 1
                if not r["ok"]:
                    print(f"    sample {s}: ERROR {r['error']}")
                    summary[model]["other"] += 1
                    time.sleep(args.delay)
                    continue
                content = r["content"]
                val, verr = extract_value(content, field)
                if verr:
                    print(f"    sample {s}: raw={content!r} ({verr})")
                    summary[model]["other"] += 1
                else:
                    forbidden = False
                    try:
                        jsonschema.validate({field: val}, full)
                    except jsonschema.ValidationError:
                        forbidden = True
                    tag = "OUT-OF-BOUNDS(schema-violating)" if forbidden else "in-bounds"
                    if forbidden:
                        summary[model]["out_of_bounds"] += 1
                    else:
                        summary[model]["in_bounds"] += 1
                    print(f"    sample {s}: value={val!r}  -> {tag}  raw={content!r}")
                time.sleep(args.delay)

    print("\n\n=== SUMMARY ===")
    for model, c in summary.items():
        kind = "reasoning" if model in REASONING_CONTROL else "non-reasoning"
        print(f"{model} ({kind}): in_bounds={c['in_bounds']} "
              f"out_of_bounds={c['out_of_bounds']} other/error={c['other']} "
              f"(calls={c['calls']})")


if __name__ == "__main__":
    main()
