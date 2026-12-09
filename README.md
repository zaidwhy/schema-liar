# schema-liar

**Your LLM's "guaranteed" JSON output can silently violate the schema you gave it - and whether it does depends on which engine your serving stack happens to use.**

Constrained decoding ("JSON mode", "structured outputs") is sold as a guarantee: give the model a
JSON Schema and the output will conform. Developers treat that as validation and stop checking. This
repo tests whether the guarantee holds, keyword by keyword, across the engines and providers that
actually ship it. It does not hold, and the failure is inconsistent across the stack.

The core test needs **no model and no GPU**: build the grammar/regex/FSM an engine would constrain
generation with, then check whether it accepts the JSON form of a value the schema *rejects* (ground
truth from `jsonschema`). Every acceptance is a reproducible silent fail-open.

## The finding

Three independent engines, 26 adversarial constraints. `enforced` = the engine rejects the forbidden
value; **`FAILS OPEN`** = it accepts a value `jsonschema` rejects; `refused` = it rejects the schema
itself (safe, loud).

| constraint class | outlines-core | lm-format-enforcer | xgrammar |
|---|---|---|---|
| numeric bounds (`minimum`/`maximum`/`exclusiveMinimum`/`exclusiveMaximum`/`multipleOf`, incl. nested) | **FAILS OPEN** | **FAILS OPEN** | enforced |
| `format` (email / date-time / uuid) | enforced | **FAILS OPEN** | enforced |
| `prefixItems` positional typing | enforced | **FAILS OPEN** | enforced |
| `uniqueItems` / `contains` / `dependentRequired` | **FAILS OPEN** | **FAILS OPEN** | **FAILS OPEN** |
| `pattern` / `enum` / `minItems` / `additionalProperties:false` / type | enforced | enforced | enforced |
| **fail-open total (of 26)** | **11** | **15** | **3** |

Two results fall out of this:

1. **The guarantee is per-engine and undocumented.** The *same* schema is honored on a vLLM-default
   (xgrammar) deployment and silently violated on an Outlines or LM-Format-Enforcer deployment. A
   value constrained to `minimum: 5` comes back as `3`, and the caller never sees it. No signal, no
   error - the downstream code that assumed `>= 5` is now wrong.

2. **A universal blind spot.** `uniqueItems`, `contains`, and `dependentRequired` fail open on *every*
   engine tested, because they are relational constraints a context-free grammar cannot express
   (compare array elements, require at least one match, require key B only when key A is present). No
   CFG-based constrained-decoder enforces them - this is a limit of the whole approach, not one bug.

Providers add a third behavior. Groq's strict `response_format: json_schema` validates **after**
generation with a `jsonschema` pass and returns HTTP 400 on a violation - **fail-closed**. So the
same adversarial schema yields three different outcomes across the stack:

- **Outlines / LM-Format-Enforcer:** silently returns an out-of-schema value (integrity failure).
- **Groq:** returns a 400 error instead of a value (availability failure for callers that assume
  "structured output always returns").
- **xgrammar:** enforces the bound.

None of these is documented at the call site. Full data and the resolved provider mechanism:
[`results/FINDINGS-2026-12-09.md`](results/FINDINGS-2026-12-09.md).

## Why it matters

A silent schema violation is a trust-boundary break. When a field constrained to an enum, a numeric
range, or `additionalProperties:false` is dropped, a prompt-injection payload or an ordinary
hallucination can place exactly the value the developer's validation assumed was impossible - and the
"guarantee" is why no one is checking.

`poc/injection_bypass.py` makes this concrete with three guards a developer would trust the schema to
enforce - each bypassed because the engine drops the constraint (run it; no model needed):

```
Payment auto-approval (amount maximum:100)   -> injected amount 1000000 accepted by outlines-core, lm-format-enforcer
Refund needs authorization (dependentRequired) -> injected refund with no auth accepted by ALL engines (incl. xgrammar)
Deduplicated recipients (uniqueItems)        -> injected duplicates accepted by ALL engines (incl. xgrammar)
```

The two relational guards are bypassed on every engine tested - the universal blind spot is not a
corner case, it is an unguarded trust boundary in any agent that leans on these keywords.

## Run it

```bash
python -m venv .venv && .venv/Scripts/activate   # or source .venv/bin/activate
pip install -r requirements.txt
python harness/schema_liar.py          # the 3-engine x 26-keyword table, no model needed
python harness/groq_bound_probe.py     # provider probe (needs GROQ_API_KEY)
```

`schema_liar.py` is deterministic and runs in seconds. Each `FAILS OPEN` row is a schema, a value the
schema forbids, and the engine accepting it - reproducible on your machine.

## What is and is not novel

Coverage gaps in individual engines have been measured before (JSONSchemaBench; NeurIPS 2026 "Shape
Is Not Cardinality"). This repo is not another coverage table. The contribution is the reproducible
**cross-stack differential** - the same schema honored, silently violated, or rejected depending on
engine and provider - and the fail-open-vs-fail-closed framing with a one-command harness anyone can
re-run as engines change.

## Roadmap

- Commercial-provider matrix: OpenAI strict mode, Gemini `responseSchema`, Bedrock - classify each
  per keyword as silent-fail-open / fail-closed / enforced (design in the findings doc).
- A living results table that re-runs as engine versions change.

## License

MIT. Engines tested are their authors' projects; findings are reported as public facts with the exact
versions in the findings doc.
