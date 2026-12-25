# Prior art for the schema linter

Searched 2026-12-24, before any code was written. The question: does a tool already read a JSON Schema and say
which constraints a structured-output backend will not enforce?

**Hosted APIs: yes, and well.** `schemafit` on PyPI already has versioned rule packs, JSON-Pointer locations,
CI exit codes and fixes. This repo adds nothing there, so `schema-liar lint` has no OpenAI, Anthropic or
Gemini engine.

**Local engines (outlines-core, lm-format-enforcer, llguidance, xgrammar, llama.cpp): I did not find one.**
That is the part built here.

## Tools that lint for hosted APIs

| tool | covers | where its rules come from |
|---|---|---|
| [schemafit](https://github.com/OrionArchitekton/schemafit) ([PyPI](https://pypi.org/project/schemafit/), 0.6.0) | OpenAI, Anthropic, Gemini, Mistral, Cohere | provider docs, one JSON rule pack each; optional live check |
| [schemalint](https://github.com/1nder-labs/schemalint) ([crates.io](https://crates.io/crates/schemalint), npm, PyPI) | OpenAI, Anthropic | dated profile files |
| [YasinzHyper/schemafit](https://github.com/YasinzHyper/schemafit) (npm) | OpenAI, Anthropic, Gemini; also reports constraints Gemini silently ignores | provider docs. Its README lists Ollama and vLLM as wanted, not done |
| [celaldrg/schemafit](https://github.com/celaldrg/schemafit) (Go) | OpenAI, Claude | provider docs |
| [mcp-gate](https://github.com/onlineopti/mcp-gate) (npm) | MCP tool schemas | one fixed keyword list |
| [llm-schema-compat](https://github.com/amanjhacodes55/llm-schema-compat) (npm) | rewrites a schema for OpenAI, Claude, Gemini | not read in detail |
| [Schema Gateway](https://dev.to/sravan27/your-structured-outputs-are-probably-less-portable-than-you-think-2p1l) (web) | OpenAI, Gemini, Anthropic, Ollama | the article does not say. The closest to a local backend found |

## Checks for local engines

- [vLLM `has_xgrammar_unsupported_json_features`](https://github.com/vllm-project/vllm/blob/main/vllm/v1/structured_output/backend_xgrammar.py)
  and [`has_guidance_unsupported_json_features`](https://github.com/vllm-project/vllm/blob/main/vllm/v1/structured_output/backend_guidance.py)
  walk a schema and return true or false. They are the closest existing work for local engines. They do not say
  which constraint or where, and they are internal to vLLM.
  The xgrammar check flags `multipleOf` and `pattern` with a length bound. The matrix here agrees in part:
  xgrammar 0.2.9 enforces `multipleOf` on a lone integer, not on a number or next to a bound, and it drops
  the length when a pattern is on the same string.
- [JSONSchemaBench](https://arxiv.org/abs/2501.10868) measures coverage per engine. It is a benchmark, not
  something a developer runs on their own schema.
- [A comparison of llguidance, XGrammar and Outlines](https://www.beri.net/article/structured-output-engines-buyers-guide-llguidance-xgrammar-outlines-schema-validation)
  makes per-engine keyword claims from docs and that benchmark, and ships no tool.

## What `schema-liar lint` adds

- Verdicts for local engines, each tied to a recorded measurement instead of documentation.
- Verdicts for pairs of keywords that work alone and break together.
- Verdicts generated from the matrix, with a test that rebuilds every reported fault in the engine itself.
- A warning when an engine cannot write some valid values.
- `unknown` as a visible result with its own exit code.

## Searches run

- Web: "lint JSON Schema for structured output compatibility OpenAI strict mode linter CLI unsupported keywords";
  "tool check JSON Schema keyword support across structured output engines xgrammar outlines guidance llama.cpp
  linter unsupported constraints silently ignored"; "structured outputs schema linter OpenAI Gemini Anthropic
  provider compatibility lint JSON pointer CI exit code"; "pip install lint JSON Schema vLLM Ollama llama.cpp
  xgrammar outlines lm-format-enforcer schema compatibility checker CLI per backend keyword support"; "analyze
  JSON schema which keywords ignored by llama.cpp grammar OR xgrammar OR outlines under-constrained".
- GitHub repositories and npm: "llm schema lint", "structured output schema linter", "json schema structured
  output compatibility", "constrained decoding schema lint", "llm schema compat", "openai strict schema lint",
  "json schema llm provider support".
- GitHub repositories only: "constrained decoding linter", "xgrammar lint", "structured output lint", "json schema
  linter llm", "guided decoding schema check", "json-schema llm portability", "schemafit", "structured outputs
  compatibility checker".
- GitHub code: "has_xgrammar_unsupported_json_features", "outlines-core unsupported json schema keywords linter".
- PyPI has no search API, so it was covered by web search and by probing nine likely names. `schema-liar` was free.
