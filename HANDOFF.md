# HANDOFF - schema-liar (round19), 2026-12-09

## State: the chosen flagship lead. Publish-ready repo, committed locally, NOT pushed.
"JSON mode is a lie" - constrained-decoding engines silently let LLM output violate the JSON Schema
they "guarantee". Built into a real repo with a novel, verified finding + harness + exploit PoC.
Two commits (0a4ae7e, d3d7f4d) on `master`, personal identity (zaidsyed7021@gmail.com). No remote yet.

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

## Next steps to finish + launch (both need Zaid)
1. COMMERCIAL-PROVIDER MATRIX (the headline breadth): OpenAI strict mode, Gemini responseSchema,
   Bedrock - classify each per keyword as silent-fail-open / fail-closed / enforced. BLOCKED on keys:
   only GROQ (done) and OPENROUTER (at $0) are set. A ~$10 OpenRouter top-up proxies OpenAI/Gemini/
   Anthropic structured-output through one key = cleanest unblock. Reuse groq_bound_probe.py design
   (factual question whose honest answer violates a bound; weak non-reasoning model as discriminator;
   temp 0; log raw payloads). Gemini responseSchema is the likeliest silent fail-open.
2. PUBLISH: push to github.com/zaidwhy (outward = Zaid's go). Then Zaid writes the launch post; I draft
   the technical content. Consider a crisper repo name before publishing (working name: schema-liar).
3. A living results table that re-runs as engine versions change.

## Honest moat note
Coverage gaps were measured before (JSONSchemaBench, NeurIPS 2026 "Shape Is Not Cardinality"). The moat
is the reproducible CROSS-STACK differential (fail-open vs fail-closed vs enforced) + the one-command
harness + the injection PoC - not another coverage table. Ship those, not numbers.
