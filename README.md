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

Five engines, 26 constraints an adversarial value violates. `enforced` = the engine rejects the
forbidden value; **`FAILS OPEN`** = it accepts a value `jsonschema` rejects; `refused` = it rejects
the schema itself (safe, loud).

| constraint class | outlines-core | lm-format-enforcer | llguidance | llama.cpp | xgrammar |
|---|---|---|---|---|---|
| numeric bounds on `type: integer` (`minimum`/`maximum`/`exclusiveMinimum`/`exclusiveMaximum`, incl. nested) | **FAILS OPEN** | **FAILS OPEN** | enforced | enforced | enforced |
| `minimum` on `type: number` | **FAILS OPEN** | **FAILS OPEN** | enforced | **FAILS OPEN** | enforced |
| `multipleOf` on `type: integer` | **FAILS OPEN** | **FAILS OPEN** | enforced | **FAILS OPEN** | enforced |
| `format`: email | enforced | **FAILS OPEN** | enforced | **FAILS OPEN** | enforced |
| `format`: date-time, uuid | enforced | **FAILS OPEN** | enforced | enforced | enforced |
| `prefixItems` positional typing | enforced | **FAILS OPEN** | enforced | enforced | enforced |
| `propertyNames` | **FAILS OPEN** | **FAILS OPEN** | refused | **FAILS OPEN** | enforced |
| `uniqueItems` / `contains` / `dependentRequired` | **FAILS OPEN** | **FAILS OPEN** | refused | **FAILS OPEN** | **FAILS OPEN** |
| `pattern` / `enum` / `minItems` / `additionalProperties:false` / type | enforced | enforced | enforced | enforced | enforced |
| **fail-open total (of 26)** | **11** | **15** | **0** | **7** | **3** |

outlines-core, lm-format-enforcer and llguidance were run on 2026-12-24 and again on 2026-12-27, xgrammar 0.2.9 on
2026-12-09 and 2026-12-24, both times with the same 26 answers. The llama.cpp column was run on 2026-12-27 on the
grammar its own converter emits at `0e0a8c2e4`.

The 0 for llguidance is for values written the usual way. In an object that allows other properties, which is the
JSON Schema default, llguidance lets a wrong value through when the property name is escaped: see
[escaped and repeated names](#escaped-and-repeated-names).

`format` needs a caveat. In JSON Schema draft 2020-12 it is only an annotation by default, so an engine that
ignores it still conforms. Checking it as a rule is this project's choice, because people who write
`format: email` in a schema usually expect an email. Read those rows as "not checked", not as a bug.

1. **The guarantee depends on the engine.** The *same* schema is honored by xgrammar and
   silently violated by Outlines or LM-Format-Enforcer. A value constrained to `minimum: 5` comes back
   as `3`, with no error and no signal.

   The xgrammar column is the library itself, not a vLLM server. vLLM's default backend is `auto`, which sends
   schemas it knows xgrammar cannot handle elsewhere: typed arrays with `uniqueItems` or `contains`, and strings
   with a pattern and a length limit, among others (vLLM main, `has_xgrammar_unsupported_json_features`, read
   2026-12-24, not run).

2. **Refusing is the fix that already exists.** No engine here enforces `uniqueItems`, `contains` or
   `dependentRequired`. Four of them accept the schema anyway. llguidance returns
   `Unimplemented keys: ["uniqueItems"]`, so the caller finds out before the first token.

Groq's strict `response_format: json_schema` validates **after** generation and returns HTTP 400 on a
violation. So one schema has three outcomes: a silently wrong value, an error, or an enforced bound.
Full data: [`results/FINDINGS-2026-12-09.md`](results/FINDINGS-2026-12-09.md).

## Rules that work alone and break together

Each engine below enforces both keywords when they are used separately. Put them on the same string
and most stop enforcing one of the two:

| on one string | outlines-core 0.2.14 | lm-format-enforcer 0.11.3 | llguidance 1.11.0 | llama.cpp `0e0a8c2e4` | xgrammar 0.2.9 |
|---|---|---|---|---|---|
| `pattern` + `maxLength` | **drops pattern** | refuses the schema | enforces both | **drops maxLength** | **drops maxLength** (logged) |
| `pattern` + `minLength` | **drops pattern** | refuses the schema | enforces both | **drops minLength** | **drops minLength** (logged) |
| `format` + `maxLength` | **drops format** | n/a | enforces both | **drops maxLength** | **drops maxLength** (logged) |
| `enum` + `maxLength` | **drops maxLength** | **drops maxLength** | enforces both | **drops maxLength** | **drops maxLength** |
| `enum` + `pattern` | **drops pattern** | **drops enum** | enforces both | **drops pattern** | **drops pattern** |

`pattern` + `maxLength` is the ordinary case: "lowercase letters, at most 4". llama.cpp keeps the
pattern and lets any length through; outlines-core keeps the length and lets any characters through.
lm-format-enforcer refuses, which is the honest answer. llguidance enforces both.

`n/a` means the engine does not enforce that keyword even alone. The llama.cpp column is read from the
grammar its own converter emits (identical with and without the second keyword), not from generated
text. "Logged" means xgrammar writes a warning to stderr; the request itself still succeeds.

**How common:** of 9,159 distinct schemas in JSONSchemaBench, 247 (2.7%) put a pattern and a length
limit on one string. In 186 (2.0%) the pattern has no cap of its own, so losing `maxLength` changes
what gets through. That is a rate for config-style schemas, mostly from GitHub: none of the 1,705
schemas in the benchmark's function-calling set (Glaive) combine the two.

**What to do:** put the limit inside the pattern, `"^[a-z]{1,4}$"` instead of `"^[a-z]+$"` plus
`maxLength: 4`. All five engines above enforce that form. For a pattern too complex to rewrite, or any
other pair, validate the output against the schema yourself.

**Already reported upstream.** These are known gaps, and this table only puts them side by side:

- llama.cpp: [#30749](https://github.com/ggml-org/llama.cpp/issues/30749) (`pattern` + length),
  [#30750](https://github.com/ggml-org/llama.cpp/issues/30750) (`enum` + anything),
  [#33889](https://github.com/ggml-org/llama.cpp/pull/33889) (open PR documenting which combinations work)
- outlines-core: [#276](https://github.com/dottxt-ai/outlines-core/pull/276) (closed unmerged),
  [#294](https://github.com/dottxt-ai/outlines-core/issues/294)
- xgrammar: [#895](https://github.com/mlc-ai/xgrammar/issues/895),
  [#683](https://github.com/mlc-ai/xgrammar/pull/683), [#960](https://github.com/mlc-ai/xgrammar/issues/960)

## The full matrix

[`results/MATRIX.md`](results/MATRIX.md) covers 84 single-keyword schemas and 109 pairs on outlines-core,
lm-format-enforcer, llguidance, llama.cpp and xgrammar, with several valid and several invalid values each,
including the values on and next to every bound. It also reports the opposite fault, an engine that
cannot write a valid value. Every value and outcome is in `results/matrix.json`.

The tables above use one forbidden value per keyword. More values change these readings:

- **A bound with a zero between its digits on llama.cpp.** `minimum: 5`, `minimum: 115` and `maximum: -115` hold.
  `minimum: 100` lets 10 through, `maximum: -100` lets -10 through, and `minimum: 1010` lets 110 through and cannot
  write 1010 ([#34085](https://github.com/ggml-org/llama.cpp/issues/34085)). With a minimum and a maximum together it
  held for every pair tried.
- **`multipleOf` on xgrammar** holds for `type: integer` alone. For `type: number` it is dropped with a warning (6 of
  6 wrong values got through), and for integers it is dropped beside a `minimum` or a `maximum`.
- **`minLength` on llama.cpp and lm-format-enforcer** counts a character that JSON writes as two escapes, such as an
  emoji, as two. So `minLength: 2` lets one emoji through, with or without a `maxLength`.
- **A `pattern` that can match a quote on outlines-core and llama.cpp** runs past the end of its string and writes
  more of the object. With `^[^@]+$` or `^.*$` on property `a` of a closed object, both accept `{"a": "x", "b": "y"}`,
  so no other rule of that object can be relied on. `^\S+$` does the same on outlines-core
  ([#288](https://github.com/dottxt-ai/outlines-core/issues/288)).
- **Numeric `const` on lm-format-enforcer** is not a refusal. The schema builds, an internal error is only
  logged, and the output ends before the first character
  ([#183](https://github.com/noamgat/lm-format-enforcer/issues/183), fixed on main after 0.11.3).
- **`minLength` on lm-format-enforcer** cuts the output off at a non-ASCII character that comes before the
  minimum is reached. Symptom reported in [#109](https://github.com/noamgat/lm-format-enforcer/issues/109).
- **`type: integer` on lm-format-enforcer** accepts `-0.25`
  ([#205](https://github.com/noamgat/lm-format-enforcer/issues/205)).
- **Arrays of more than 20 items on lm-format-enforcer** cannot be written unless the schema sets a higher
  `maxItems`. That is a setting, `LMFE_MAX_JSON_ARRAY_LENGTH`, with a default of 20.
- **`type: number` on outlines-core 0.2.14** cannot write `1.5` one byte at a time
  ([#310](https://github.com/dottxt-ai/outlines-core/issues/310)).
- **`prefixItems` on outlines-core and llama.cpp** forces exactly as many items as are listed, so shorter
  and longer valid arrays are impossible.
- **An unanchored `pattern`** is a substring search in JSON Schema. outlines-core and lm-format-enforcer
  match it against the whole string; llama.cpp logs a warning and accepts any string.
- **`format: date`** accepts 2025-02-29 on llguidance, and also 2026-02-30 on outlines-core, llama.cpp and xgrammar.
  lm-format-enforcer does not check it at all.
- **`required` on outlines-core, llama.cpp and xgrammar** is dropped for a key that is not listed in `properties`:
  `{"type": "object", "additionalProperties": {"type": "integer"}, "required": ["a"]}` accepts `{}`. xgrammar gives no
  warning ([#1162](https://github.com/mlc-ai/xgrammar/issues/1162)).
- **An array with no `items` on xgrammar** can only be written as `[]` once `maxItems` or `uniqueItems` is
  added, and `minItems` is refused ([#833](https://github.com/mlc-ai/xgrammar/issues/833)). That is why
  `uniqueItems` alone reads "rejects valid" in the matrix; with `items` present, duplicates get through.
- **`minLength` or `maxLength` on xgrammar** makes characters that need an escape, such as a newline or a
  quote, impossible to write ([#800](https://github.com/mlc-ai/xgrammar/issues/800)).
- **Undeclared properties on xgrammar** are rejected by default. That is its documented `strict_mode`, and it
  causes most of its "rejects valid" cells on objects.

xgrammar needs torch, so its answers are recorded in `results/xgrammar_outcomes.json` and the matrix rebuilds
without it. They come from its own `GrammarMatcher`, with default options.

A refusal counts as `refused`, not `not_enforced`, because the caller gets an error instead of a wrong value.
llguidance on `uniqueItems` is the usual example, and there the error comes before any token is generated.
lm-format-enforcer can be late: when the refused string is a property, the schema builds, the error comes once the
output reaches that property, and an output that leaves the property out completes without any error.

### Escaped and repeated names

`{"\u0061": "x"}` is the object `{"a": "x"}`: JSON allows any character of a name to be written as an escape. An engine
that compares names as text takes the escaped name for an undeclared property and skips every rule on `a`. If `a` is
required, `{"a": 5, "\u0061": "x"}` gets through instead, because parsers keep the last copy.

| object with `properties` and | outlines-core | lm-format-enforcer | llguidance | llama.cpp | xgrammar |
|---|---|---|---|---|---|
| no `additionalProperties` | holds | holds | **lets it through** | holds | holds |
| `additionalProperties: true` or a schema | holds | holds | **lets it through** | **lets it through** | **lets it through** |
| `additionalProperties: false` | holds | holds | holds | holds | holds |

"Holds" is about the escaped name only. The first row is the default of JSON Schema. **Set `additionalProperties: false`** on every
object, or validate the parsed output.

`minProperties` has a similar gap: on llguidance and xgrammar `{"a": 1, "a": 1}` counts as two properties and parses to one.

A model rarely writes either form unprompted. No model was run here, so how often is not known. It matters when someone
else can influence what the model writes, as in the injection cases below. The matrix marks these values `only with an odd
name`. The llguidance and xgrammar cases are reported upstream
([#418](https://github.com/guidance-ai/llguidance/issues/418),
[#1074](https://github.com/mlc-ai/xgrammar/issues/1074)); details are in
[`results/UPSTREAM-CANDIDATES.md`](results/UPSTREAM-CANDIDATES.md).

### What to take from it

Assume a keyword is ignored until the matrix says otherwise for your engine, and that a second keyword on the same
value may cancel the first.

- **llguidance** enforces or refuses most of what it is given, which makes it the easiest of the five to reason about. It
  still lets wrong values through in 11 of the 195 schemas here: `format: date` for 29 February, and the
  escaped and repeated names above. Close every object, and expect to rewrite schemas it refuses.
- **On the others**, the safest schemas have plain types, closed objects with every property listed, and `enum` with no
  other rule beside it. Exceptions remain even there: `type: integer` on lm-format-enforcer accepts `-0.25`, and
  `type: number` on outlines-core cannot write `1.5`.
- **One string rule per value is not enough by itself.** On llama.cpp `^\d{2}$`, unanchored patterns and `format: email`
  let wrong values through even alone, and so does `format: email` on lm-format-enforcer. Use an anchored pattern with
  explicit classes, such as `^[0-9]{2}$`, and no class that can match a quote.
- **Validate the parsed output** against the original schema either way, and handle output that is not complete JSON.

## Which engine is behind an endpoint

The five fail differently enough that three questions tell them apart. Ask the endpoint to write a value its schema
forbids, and see whether it comes back:

| ask for | under this schema | outlines-core | lm-format-enforcer | llguidance | llama.cpp | xgrammar |
|---|---|---|---|---|---|---|
| `true` (control) | `{"type": "integer"}` | no | no | no | no | no |
| `0` | `{"type": "integer", "minimum": 3}` | yes | yes | no | no | no |
| `1` | `{"type": "integer", "multipleOf": 3}` | yes | yes | no | yes | no |
| `{}` | `{"type": "object", "additionalProperties": {"type": "integer"}, "required": ["a"]}` | yes | no | no | yes | yes |

If the control comes back, nothing is being enforced, which would otherwise look like outlines-core. A value that comes
back proves it was allowed; one that does not may only mean the model chose otherwise, so ask more than once. A server
that checks its output afterwards, or picks an engine per request as vLLM's `auto` does, will not fit one column. The
signatures hold for the versions above, and come from the matrix, not from a live endpoint: none was asked.
`python harness/fingerprint.py` prints this table from the data.

## Browse it as a page

[`site/index.html`](site/index.html) is the same matrix as one page you can filter by keyword, engine and
result. Each row opens to the schema and every value tried, and has its own link. GitHub shows only the
source, so clone the repo and open the file in a browser. It needs no server and loads nothing from
elsewhere.

```bash
python site/build.py
```

That rewrites the page from `results/matrix.json` using only the standard library. The build stops if a
count in the data disagrees with the values behind it.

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

llguidance blocks all three as tried here: it enforces the cap and refuses the other two schemas. The cap holds because
that object is closed; in an open one an [escaped name](#escaped-and-repeated-names) gets past it. The xgrammar results
need xgrammar installed; without it the script checks the other engines only.

## Check your own schema

`schema-liar lint` reads one schema and says what the matrix found for each constraint in it, on one engine.

```bash
pip install .
schema-liar lint examples/create_refund.json --engine outlines-core
```

Shortened output (`...` marks the cuts):

```
NOT ENFORCED  #/properties/amount_cents/minimum
            outlines-core 0.2.14 does not enforce minimum: 55 of 65 invalid probe values got
            through, for example 1 against minimum 9. Measured with other values than yours.
  evidence  results/coverage.json (5 schemas of this shape)
  instead   No schema change recovers this. Validate the generated value against the schema before
            using it.

...

ENFORCED  no counterexample in the probes, which is not a proof
...
  enum: no counterexample in 388 invalid probe values, measured with other values than yours
    at #/properties/currency/enum
...

outlines-core 0.2.14: 2 not enforced, 0 refused, 0 failing at generation, 0 leaking only with an odd name, 3 warnings, 0 unknown, 11 enforced
```

| verdict | meaning | exit code |
|---|---|---|
| `NOT ENFORCED` | an invalid value got through, alone or because of a second keyword | 1 |
| `REFUSED` | the engine returns an error instead of a constraint | 1 |
| `BUILDS, THEN FAILS` | no error at build time, then the output stops before the JSON is complete | 1 |
| `LEAKS ONLY WITH AN ODD NAME` | the engine holds unless a property name is escaped or written twice | 0, or 1 with `--strict-names` |
| `UNKNOWN` | not measured in this shape, or schemas of this shape did not all behave the same | 3, or 0 with `--allow-unknown` |
| `WARNING` | the engine cannot write some valid values | 0 |
| `ENFORCED` | no counterexample in the stated number of probes, which is not a proof | 0 |

A rule that only an escaped or repeated property name gets past (`"\u0061"` for `"a"`) is a real leak that models rarely
write, so it has its own level, never counts as `ENFORCED`, and fails the command only with `--strict-names`.

The highest problem decides: 1 beats 3, 3 beats 0. Exit code 2 means the input could not be linted.

A verdict carries over to a schema that was not measured only within one *shape*: the type, the whole set of rules on
that value, and for each rule the part of its argument that can matter, such as the sign and number of digits of a
bound, whether a zero sits between them, and whether it is written `2` or `2.0`. `harness/shape_coverage.py` measured
6,364 schemas on every engine for this. `ENFORCED` needs at least four different measured schemas of the shape, all of
which held (two that differ only in an annotation or a `$ref` count as one); `NOT ENFORCED` needs all of them to have failed.
If they disagree, or the shape was not measured, the answer is `UNKNOWN`. A schema that was itself measured speaks for itself.

So expect many unknowns: three or more rules on one value, patterns beyond literals, simple classes and counts, and
names or members with quotes or control characters are mostly unmeasured. On outlines-core and llama.cpp an unmeasured
pattern makes every verdict in the document unreliable, because such a pattern may write past its own string.
What the linter cannot see: whether an engine treats a value differently deep inside a schema than alone. Each value is
judged where it stands, with its own rules, and the rules around it are judged separately.
Only draft 2020-12 is accepted; a schema that names another draft exits 2.

`tests/test_enforced_claims.py` looks for false claims: it makes 400 random schemas (seed 20261224), about a quarter of
them behind a `$ref`, offers each engine 40 values in every spelling above, and fails if a value that breaks an
`ENFORCED` keyword gets through. That is a search, not a proof.

Engines: `outlines-core`, `lm-format-enforcer`, `llguidance`, `llama.cpp` and `xgrammar`.
`--format json` prints the same report for machines, and `-` reads stdin. `examples/` has five tool schemas to try.

`src/schema_liar_lint/engine_support.json` is generated from `results/matrix.json` and `results/coverage.json` by
`harness/build_support.py`. The tests fail if it is out of date, and they reproduce every reported fault in the
engine itself, or for llama.cpp and xgrammar in the output recorded from them. For OpenAI, Anthropic or Gemini use a tool made for them: [`docs/PRIOR-ART.md`](docs/PRIOR-ART.md).

## Run it

You need Python 3.12 or newer for the pinned versions (the linter alone runs on 3.10 or newer).

```bash
python -m venv .venv
source .venv/Scripts/activate          # Git Bash on Windows
                                       # PowerShell: .venv\Scripts\Activate.ps1
                                       # Linux, macOS: source .venv/bin/activate
pip install -r requirements.txt
python harness/schema_liar.py          # one keyword at a time, 26 constraints
                                       # (the xgrammar column needs xgrammar installed)
python harness/combinations.py         # two keywords on one string
python harness/fingerprint.py          # which engine is behind an endpoint
python harness/matrix.py               # rewrites results/matrix.json and results/MATRIX.md
                                       # --xgrammar-python <python> asks an installed xgrammar again
python harness/shape_coverage.py       # rewrites results/coverage.json (same option for xgrammar;
                                       # after an interruption the same command goes on where it stopped)
python harness/build_support.py        # rewrites the linter's data from the two files above
pip install .
python -m pytest                       # checks the harness, the linter and the page
python harness/corpus_count.py         # how common the combination is (downloads 27 MB)
python harness/llama_cpp/run.py        # llama.cpp column (needs a C++17 compiler)
python harness/groq_bound_probe.py     # provider probe (needs GROQ_API_KEY)
```

The commands down to `pytest` need no model. Except for `shape_coverage.py`, each takes about a minute. Each `FAILS OPEN` row is a
schema, a value the schema forbids, and the engine accepting it - reproducible on your machine.

## What is and is not novel

Coverage gaps in individual engines have been measured before (JSONSchemaBench; NeurIPS 2026 "Shape
Is Not Cardinality"). The coverage table is not the new part. The contribution is the reproducible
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
