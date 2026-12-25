# Behaviours checked against upstream, 2026-12-24 and 2026-12-25

| behaviour | still on main | verdict |
|---|---|---|
| llguidance accepts 2025-02-29 for `format: date` | yes | **known**, recorded in their tests as a limitation |
| lm-format-enforcer ends the output after an early non-ASCII character when `minLength` is set | yes | symptom **known** (#109), this trigger **not found** |
| outlines-core memory doubles with each extra character of a string length bound | yes | slow, large compiles **known** and documented, this trigger **not found** |
| llguidance and xgrammar take an escaped property name for an undeclared one | yes | **known**, reported in both, fixes open |
| llama.cpp does the same | yes | **not found** |
| llguidance and xgrammar count a repeated name twice for `minProperties` | not checked | **not found** |
| lm-format-enforcer counts `[true,true]` as three items | not checked | nested arrays **known** (#160), booleans and null **not found** |
| outlines-core drops a length or count written `2.0` | not checked | **not found** |
| lm-format-enforcer writes `True` for `{"enum": [true]}` | fixed there (#190) | **known** (#183) |

"Still on main" comes from reading the source of the commit named below; main was not built or run.
The reproductions ran on the released versions in `requirements.txt`. "Not found" means the searches
listed found no report. GitHub search covers titles, bodies and comments, not code or discussions.

## 1. llguidance: 29 February in a year that is not a leap year

```python
import json
from llguidance import LLMatcher, LLTokenizer

tokenizer = LLTokenizer("byte")
grammar = LLMatcher.grammar_from_json_schema(json.dumps({"type": "string", "format": "date"}))
for day in ("2024-02-29", "2025-02-29", "1900-02-29", "2025-02-30"):
    matcher = LLMatcher(tokenizer, grammar, log_level=0)
    print(day, matcher.consume_tokens(tokenizer.tokenize_bytes(json.dumps(day).encode())) and matcher.is_accepting())
```

llguidance 1.11.0 prints True, True, True, False. The second and third are not real dates.

- **Main** (`59008fe594`, 2026-12-23): `lookup_format` in `parser/src/json/formats.rs` allows days 01 to 29
  for every February. `date-time` has the same rule.
- **Already recorded:** `regex_accepts_but_invalid_date` in `parser/tests/test_json_string_format.rs` lists
  2021-02-29, 1900-02-29 and 2100-02-29 under a TODO. It was added by
  [#293](https://github.com/guidance-ai/llguidance/pull/293). The pull request that set the month lengths,
  [#96](https://github.com/guidance-ai/llguidance/pull/96), says leap years could be checked too and leaves
  them out. Open [#508](https://github.com/guidance-ai/llguidance/pull/508) fixes leap seconds and keeps
  non-leap 29 February as a TODO.
- **Docs:** `docs/json_schema.md` lists `date` as supported and does not mention this limit.
- **Searched** in guidance-ai/llguidance: date, leap, leap year, format date, 02-29, lookup_format, calendar,
  February, regex_accepts_but_invalid; and CHANGELOG.md.

## 2. lm-format-enforcer: `minLength` and an early non-ASCII character

```python
from lmformatenforcer import JsonSchemaParser, TokenEnforcer, TokenEnforcerTokenizerData

characters = 'ab"\u00e9'
END = len(characters)
tokenizer = TokenEnforcerTokenizerData(
    [(token, character, False) for token, character in enumerate(characters)],
    lambda tokens: "".join(characters[token] for token in tokens if token < END), END, False, END + 1)
for schema in ({"type": "string", "minLength": 2}, {"type": "string"}):
    enforcer = TokenEnforcer(tokenizer, JsonSchemaParser(schema))
    enforcer.get_allowed_tokens([])
    offered = 3 in enforcer.get_allowed_tokens([2]).allowed_tokens
    print(schema, offered, enforcer.get_allowed_tokens([2, 3]).allowed_tokens == [END])
```

lm-format-enforcer 0.11.3 prints `True True` with `minLength` and `True False` without it. With
`minLength`, the `é` is offered, and once it is chosen the only token allowed is end-of-sequence, so the
output is `"é` with no closing quote. After the minimum is reached the same character is fine.

- **Cause, from the source:** `JsonSchemaParser.__init__` copies `config.alphabet` into
  `context.alphabet_without_quotes`. `TokenEnforcer.__init__` later replaces `config.alphabet` with the
  tokenizer's characters, but not that copy. Below the minimum, `StringParsingState.get_allowed_characters`
  uses the old ASCII copy, while the token list comes from a cache that ignores it.
- **Check of the cause:** setting `LMFE_DEFAULT_ALPHABET` to an alphabet that contains `é` makes the
  problem disappear.
- **Main** (`48d4708f09`, 2026-12-03): `jsonschemaparser.py` still makes the copy, and `tokenenforcer.py`
  still replaces only the config. Open [#188](https://github.com/noamgat/lm-format-enforcer/pull/188)
  rewrites length counting and keeps the copy.
- **Closest reports:** [#109](https://github.com/noamgat/lm-format-enforcer/issues/109), open since May 2024,
  shows output cut at a Japanese character and at `Ⅱ`, and does not mention `minLength` or give a cause.
  [#187](https://github.com/noamgat/lm-format-enforcer/issues/187) is about length counting and names #109 as
  a separate problem. [#202](https://github.com/noamgat/lm-format-enforcer/issues/202) is a stale alphabet in
  the regex parser, not in this one.
- **Docs:** README.md and CHANGELOG.md do not mention alphabet, unicode, ASCII or length. Nothing found calls
  this intended.
- **Searched** in noamgat/lm-format-enforcer: minLength, min_length, minLength unicode, min_length unicode,
  unicode, non-ascii, Chinese, Japanese, truncated, alphabet, alphabet_without_quotes, root_alphabet,
  LMFE_DEFAULT_ALPHABET, StringParsingState, ForceStopParser, json_freetext.

## 3. outlines-core: memory against a string length bound

```python
import json, sys
from outlines_core import Index, Vocabulary
from outlines_core.json_schema import build_regex_from_schema

vocabulary = Vocabulary(256, {bytes([byte]): [byte] for byte in range(256)})
regex = build_regex_from_schema(json.dumps({"type": "string", "maxLength": int(sys.argv[1])}))
print(len(Index(regex, vocabulary).get_transitions()), "states")
```

Peak committed memory of the whole process on outlines-core 0.2.14, Windows, one process per row:

| `maxLength` | states in the Index | peak MB |
|---|---|---|
| 8 | 83 | 18 |
| 12 | 123 | 44 |
| 13 | 133 | 72 |
| 14 | 143 | 128 |
| 15 | 153 | 239 |
| 16 | none | allocation failed under a 450 MB cap |

`minLength: 14` peaks at 127 MB. The finished Index is small; the memory goes into building it.

- **Trigger:** the escaped quote. Same regex at bound 14, with `"` removed from the escape branch
  (`\\[\\/bfnrt]`), peaks at 16 MB, and at bound 100 at 19 MB.
- **Likely cause, not confirmed in their code:** `Index::new` builds the automaton with `DFA::new`, which also
  builds the unanchored form, and then uses only the anchored start state. In a search that may start
  anywhere, every escaped quote could be the start of a new string, so the automaton has to track sets of
  positions. A small hand-written subset construction of the same shape gives 28 states anchored and 12,288
  unanchored at bound 12, and the unanchored count doubles with each step.
- **Main** (`116a7c381b`, 2026-08-05): `src/index.rs` still calls `DFA::new(regex)`. Open
  [#273](https://github.com/dottxt-ai/outlines-core/pull/273) changes the match kind, not the anchoring.
- **Closest reports:** [outlines #658](https://github.com/dottxt-ai/outlines/issues/658), closed, is out of
  memory from `max_length` in the older Python implementation.
  [#193](https://github.com/dottxt-ai/outlines-core/issues/193), open, is compile time growing exponentially
  with the number of object fields. [#179](https://github.com/dottxt-ai/outlines-core/issues/179), open, asks
  to document what makes compilation slow. None names the escaped quote or the unanchored automaton.
- **Docs:** the comment on `Index` says its size "may grow significantly with the complexity of the input" and
  that building it may take considerable time and resources. The growth is acknowledged in general. The
  repository has no changelog file at its root.
- **Searched** in dottxt-ai/outlines-core: memory, OOM, maxLength, minLength, maxLength memory, quantifier,
  exponential, state explosion, size limit, dfa, dense DFA, dfa_size_limit, determinize, anchored, unanchored,
  start_kind, StartKind, Index::new; in dottxt-ai/outlines: maxLength memory, max_length memory, maxLength slow.

## 4. llguidance, xgrammar, llama.cpp: an escaped property name

`{"\u0061": "x"}` is the object `{"a": "x"}`. An engine that compares the text of the name takes it for an
undeclared property, so the rules of `a` do not apply. It needs an object that allows other properties.

| schema, with `"properties": {"a": {"type": "integer"}}` | llguidance 1.11.0 | xgrammar 0.2.9 | llama.cpp `0e0a8c2e4` |
|---|---|---|---|
| no `additionalProperties` | accepts | rejects | rejects |
| `additionalProperties: true` or a schema | accepts | accepts | accepts |
| `additionalProperties: false` | rejects | rejects | rejects |

xgrammar and llama.cpp treat the first schema as closed, which is their default. With `a` required,
`{"a": 5, "\u0061": "x"}` gets through instead, and parsers keep the last value. outlines-core 0.2.14 and
lm-format-enforcer 0.11.3 rejected every escaped name offered here. The rows are `object properties` and the two
after `minimum on a property, object left open` in `MATRIX.md`; the accepted texts are under `only_as` in
`matrix.json`.

- **llguidance:** [#418](https://github.com/guidance-ai/llguidance/issues/418), open since 2026-10-27, and
  [#449](https://github.com/guidance-ai/llguidance/issues/449), open since 2026-11-14 and measured there on 1.9.1.
  The text of [#427](https://github.com/guidance-ai/llguidance/pull/427), an open fix for #418, dates it to
  [#374](https://github.com/guidance-ai/llguidance/pull/374), merged 2026-08-10. #427 was not merged on 2026-12-25.
- **xgrammar:** [#1074](https://github.com/mlc-ai/xgrammar/issues/1074), open since 2026-11-14, reproduced there on
  0.2.8 and 0.2.9. [#1082](https://github.com/mlc-ai/xgrammar/pull/1082) was closed without merging;
  [#1092](https://github.com/mlc-ai/xgrammar/pull/1092) is open.
- **llama.cpp:** not found. On master (`830f776cda`, 2026-12-24) `_not_strings` in `common/json-schema-to-grammar.cpp`
  still ends each level with a class such as `[^"a]`, which includes the backslash. The nearest report,
  [#32869](https://github.com/ggml-org/llama.cpp/issues/32869), is about names that contain `]` or `^`.
- **Searched** in guidance-ai/llguidance: escaped property name, duplicate key, unicode escape key,
  additionalProperties escape, additionalProperties, u0061; in mlc-ai/xgrammar: u0061, escaped key, duplicate key; in
  ggml-org/llama.cpp: escaped key additionalProperties, json schema escape property name, u0061, grammar unicode escape
  key additionalProperties, json-schema-to-grammar duplicate key, not_strings.

## 5. llguidance, xgrammar: a repeated name and `minProperties`

With `{"type": "object", "additionalProperties": {"type": "integer"}, "minProperties": 2}`, both accept
`{"a": 1, "a": 1}`, which parses to one property, and reject `{"a": 1}`. JSON leaves repeated names to the parser
(RFC 8259, section 4), so this matters only because common parsers keep one of them.

- **Searched** in guidance-ai/llguidance: minProperties, repeated key, duplicate property, duplicate key; in
  mlc-ai/xgrammar: minProperties, duplicate properties minProperties, duplicate key.
  [xgrammar #1226](https://github.com/mlc-ai/xgrammar/issues/1226) is about repeated keys with `any_order=True`,
  which is not the default.

## Reports that already cover other rows of the matrix

- llama.cpp, a lone bound with a zero between its digits, such as `maximum: -100` or `minimum: 1024`:
  [#34085](https://github.com/ggml-org/llama.cpp/issues/34085), with
  [#34123](https://github.com/ggml-org/llama.cpp/pull/34123) open.
- outlines-core, a `pattern` that can match a quote and leaves its string:
  [#288](https://github.com/dottxt-ai/outlines-core/issues/288). For llama.cpp no report of this was found with: json schema
  pattern breaks out of string, _visit_pattern, json-schema-to-grammar pattern negated class, pattern quote json schema grammar.
- lm-format-enforcer, `True` for `{"enum": [true]}`, which is not JSON, while `true` is rejected. Reproduced on 0.11.3, also
  with its own `JsonSchemaParser`: [#183](https://github.com/noamgat/lm-format-enforcer/issues/183), closed 2026-12-03, with
  [#190](https://github.com/noamgat/lm-format-enforcer/pull/190) merged.

## 6. lm-format-enforcer: `minItems` is counted wrongly for some element types

With `{"type": "array", "minItems": 3}`, 0.11.3 accepts `[true,true]`, `[null,null]` and `[[],[]]`, one element short, and
rejects `[1,1]`. The same holds for bounds 4, 5 and 9 and for `"items": {"type": "boolean"}`. With `minItems: 2`, `[true]` is rejected.
Its own `JsonSchemaParser` gives the same answer for `[true,true]`.

- **Closest reports:** [#160](https://github.com/noamgat/lm-format-enforcer/issues/160), open, is about arrays of arrays, with
  [#173](https://github.com/noamgat/lm-format-enforcer/pull/173) open. Nothing was found that names booleans or null.
- **Searched** in noamgat/lm-format-enforcer: minItems, minItems boolean, array boolean items, num_items_seen, min_items, array
  too short, maxItems boolean null.

## 7. outlines-core: a length or count written `2.0` is dropped

0.2.14 ignores `minLength`, `maxLength`, `minItems` and `maxItems` written `2.0`, `2.00` or `2e0`, which JSON Schema reads as 2: `"a"`
passes `{"type": "string", "minLength": 2.0}`. llguidance and lm-format-enforcer read it as 2; llama.cpp's converter refuses the
schema for these four keywords.

- **Searched** in dottxt-ai/outlines-core: minLength float, maxLength 2.0, minItems float, as_u64, integer bound float. No results.
