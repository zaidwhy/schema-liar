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

Four engines, 26 constraints an adversarial value violates. `enforced` = the engine rejects the
forbidden value; **`FAILS OPEN`** = it accepts a value `jsonschema` rejects; `refused` = it rejects
the schema itself (safe, loud).

| constraint class | outlines-core | lm-format-enforcer | llguidance | xgrammar |
|---|---|---|---|---|
| numeric bounds (`minimum`/`maximum`/`exclusiveMinimum`/`exclusiveMaximum`/`multipleOf`, incl. nested) | **FAILS OPEN** | **FAILS OPEN** | enforced | enforced |
| `format` (email / date-time / uuid) | enforced | **FAILS OPEN** | enforced | enforced |
| `prefixItems` positional typing | enforced | **FAILS OPEN** | enforced | enforced |
| `propertyNames` | **FAILS OPEN** | **FAILS OPEN** | refused | enforced |
| `uniqueItems` / `contains` / `dependentRequired` | **FAILS OPEN** | **FAILS OPEN** | refused | **FAILS OPEN** |
| `pattern` / `enum` / `minItems` / `additionalProperties:false` / type | enforced | enforced | enforced | enforced |
| **fail-open total (of 26)** | **11** | **15** | **0** | **3** |

The first three columns were run on 2026-12-24, xgrammar 0.2.9 on 2026-12-09.

1. **The guarantee depends on the engine.** The *same* schema is honored on a vLLM-default
   (xgrammar) deployment and silently violated on an Outlines or LM-Format-Enforcer deployment. A
   value constrained to `minimum: 5` comes back as `3`, with no error and no signal.

2. **Refusing is the fix that already exists.** No engine here enforces `uniqueItems`, `contains` or
   `dependentRequired`. Three of them accept the schema anyway. llguidance returns
   `Unimplemented keys: ["uniqueItems"]`, so the caller finds out before the first token.

Groq's strict `response_format: json_schema` validates **after** generation and returns HTTP 400 on a
violation. So one schema has three outcomes: a silently wrong value, an error, or an enforced bound.
Full data: [`results/FINDINGS-2026-12-09.md`](results/FINDINGS-2026-12-09.md).

## Rules that work alone and break together

Each engine below enforces both keywords when they are used separately. Put them on the same string
and most stop enforcing one of the two:

| on one string | outlines-core 0.2.14 | lm-format-enforcer 0.11.3 | llguidance 1.11.0 | llama.cpp `0e0a8c2e4` |
|---|---|---|---|---|
| `pattern` + `maxLength` | **drops pattern** | refuses the schema | enforces both | **drops maxLength** |
| `pattern` + `minLength` | **drops pattern** | refuses the schema | enforces both | **drops minLength** |
| `format` + `maxLength` | **drops format** | n/a | enforces both | **drops maxLength** |
| `enum` + `maxLength` | **drops maxLength** | **drops maxLength** | enforces both | **drops maxLength** |
| `enum` + `pattern` | **drops pattern** | **drops enum** | enforces both | **drops pattern** |

`pattern` + `maxLength` is the ordinary case: "lowercase letters, at most 4". llama.cpp keeps the
pattern and lets any length through; outlines-core keeps the length and lets any characters through.
lm-format-enforcer refuses, which is the honest answer. llguidance enforces both.

`n/a` means the engine does not enforce that keyword even alone. The llama.cpp column is read from the
grammar its own converter emits (identical with and without the second keyword), not from generated
text. xgrammar was not run for this table; the reports below cover `pattern` with a length limit.

**How common:** of 9,159 distinct schemas in JSONSchemaBench, 247 (2.7%) put a pattern and a length
limit on one string. In 186 (2.0%) the pattern has no cap of its own, so losing `maxLength` changes
what gets through. That is a rate for config-style schemas, mostly from GitHub: none of the 1,705
schemas in the benchmark's function-calling set (Glaive) combine the two.

**What to do:** put the limit inside the pattern, `"^[a-z]{1,4}$"` instead of `"^[a-z]+$"` plus
`maxLength: 4`. All four engines above enforce that form. For a pattern too complex to rewrite, or any
other pair, validate the output against the schema yourself.

**Already reported upstream.** These are known gaps, and this table only puts them side by side:

- llama.cpp: [#30749](https://github.com/ggml-org/llama.cpp/issues/30749) (`pattern` + length),
  [#30750](https://github.com/ggml-org/llama.cpp/issues/30750) (`enum` + anything),
  [#33889](https://github.com/ggml-org/llama.cpp/pull/33889) (open PR documenting which combinations work)
- outlines-core: [#276](https://github.com/dottxt-ai/outlines-core/pull/276) (closed unmerged),
  [#294](https://github.com/dottxt-ai/outlines-core/issues/294)
- xgrammar: [#895](https://github.com/mlc-ai/xgrammar/issues/895),
  [#683](https://github.com/mlc-ai/xgrammar/pull/683), [#960](https://github.com/mlc-ai/xgrammar/issues/960)

## Why it matters

A silent schema violation is a trust-boundary break. When a numeric range, a `pattern` or a
`dependentRequired` rule is dropped, a prompt-injection payload or an ordinary
hallucination can place exactly the value the developer's validation assumed was impossible - and the
"guarantee" is why no one is checking.

`poc/injection_bypass.py` makes this concrete with three guards a developer would trust the schema to
enforce - each bypassed because the engine drops the constraint (run it; no model needed):

```
Payment auto-approval (amount maximum:100)     -> amount 1000000 accepted by outlines-core, lm-format-enforcer
Refund needs authorization (dependentRequired) -> refund with no auth accepted by outlines-core, lm-format-enforcer, xgrammar
Deduplicated recipients (uniqueItems)          -> duplicates accepted by outlines-core, lm-format-enforcer, xgrammar
```

llguidance blocks all three: it enforces the cap and refuses the other two schemas.

## Run it

```bash
python -m venv .venv && .venv/Scripts/activate   # or source .venv/bin/activate
pip install -r requirements.txt
python harness/schema_liar.py          # one keyword at a time, 26 constraints
python harness/combinations.py         # two keywords on one string
python -m pytest harness               # checks the harness on engines with planted faults
python harness/corpus_count.py         # how common the combination is (downloads 29 MB)
python harness/llama_cpp/run.py        # llama.cpp column (needs a C++17 compiler)
python harness/groq_bound_probe.py     # provider probe (needs GROQ_API_KEY)
```

The first three need no model and run in seconds. Each `FAILS OPEN` row is a schema, a value the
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
