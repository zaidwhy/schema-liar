# HANDOFF - schema-liar (round19), updated 2026-12-10

## v0.2 (2026-12-24)
Adds `harness/combinations.py` (two keywords on one string), llguidance as a fourth engine, the
llama.cpp column, the corpus count and tests. Corrects v0.1: no keyword fails open on every engine once
llguidance is included, and `contains`/`dependentRequired` are expressible in a grammar. Next: run
xgrammar on the combinations (it pulls in torch, so check free disk first).
The section below describes v0.1.

## State: PUBLISHED. Live public at https://github.com/zaidwhy/schema-liar.
"JSON mode is a lie" - constrained-decoding engines silently let LLM output violate the JSON Schema
they "guarantee". Built into a real repo with a novel, verified finding + harness + exploit PoC.
Pushed 2026-12-10 on Zaid's "publish" go; `master` tracks origin/master, verified live (HTTP 200),
personal identity (zaidsyed7021@gmail.com). v1 = the 3-engine differential + injection PoC.

## The finding (see results/FINDINGS-2026-12-09.md, README.md)
- 3 engines x 26 constraints, no model needed. Fail-open counts: outlines-core 11/26,
  lm-format-enforcer 15/26, xgrammar 3/26.
- Numeric bounds (minimum/maximum/exclusive*/multipleOf, incl. nested): OSS engines FAIL OPEN,
  xgrammar enforces. Same schema, opposite behavior across stacks.
- uniqueItems / contains / dependentRequired FAIL OPEN on EVERY engine - relational constraints no
  CFG can express. Universal blind spot.
- Groq strict json_schema FAILS CLOSED (post-hoc jsonschema -> HTTP 400), a third behavior.
- poc/injection_bypass.py: three real agent guards bypassed (payment cap, refund-needs-auth, dedup).

## Run
`python -m venv .venv; .venv/Scripts/python -m pip install -r requirements.txt`
`python harness/schema_liar.py` (3-engine table) ; `python poc/injection_bypass.py` ; 
`python harness/groq_bound_probe.py` (needs GROQ_API_KEY). xgrammar optional (`pip install xgrammar`, pulls torch).

## Next steps (both need Zaid)
1. v0.2 COMMERCIAL-PROVIDER MATRIX (the headline breadth): OpenAI strict mode, Gemini responseSchema,
   Bedrock - classify each per keyword as silent-fail-open / fail-closed / enforced. BLOCKED on keys:
   only GROQ (done) and OPENROUTER (at $0) are set. A ~$10 OpenRouter top-up proxies OpenAI/Gemini/
   Anthropic structured-output through one key = cleanest unblock. Reuse groq_bound_probe.py design
   (factual question whose honest answer violates a bound; weak non-reasoning model as discriminator;
   temp 0; log raw payloads). Gemini responseSchema is the likeliest silent fail-open. Ships as a
   "we extended it to the paid APIs - same rot" follow-up commit on the live repo.
2. LAUNCH POST: Zaid writes the public words; I draft the technical content. The repo is already live
   to link.
3. A living results table that re-runs as engine versions change.

## Honest moat note
Coverage gaps were measured before (JSONSchemaBench, NeurIPS 2026 "Shape Is Not Cardinality"). The moat
is the reproducible CROSS-STACK differential (fail-open vs fail-closed vs enforced) + the one-command
harness + the injection PoC - not another coverage table. Ship those, not numbers.
