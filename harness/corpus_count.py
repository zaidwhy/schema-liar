"""How many real schemas put a pattern and a length limit on the same string?

    python harness/corpus_count.py

Streams the JSONSchemaBench repository (about 27 MB) at a pinned commit and counts in memory;
nothing is written to disk. Exact duplicate schemas are counted once.
"""
import collections
import io
import json
import re
import tarfile
import urllib.request

COMMIT = "9a94995b9279ae3af3aed4b2629172790b968d14"
URL = f"https://codeload.github.com/guidance-ai/jsonschemabench/tar.gz/{COMMIT}"
MAX_BYTES = 200_000_000
LITERAL_KEYWORDS = ("enum", "const", "default", "examples")
NAME_MAPS = ("properties", "patternProperties", "$defs", "definitions")


def is_length(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def has_no_length_cap(pattern: str) -> bool:
    """Heuristic: the regex is unanchored, or repeats something without an upper limit."""
    bare = re.sub(r"\\.|\[(?:\\.|[^\]])*\]", "x", pattern)
    return not (bare.startswith("^") and bare.endswith("$")) or bool(re.search(r"[*+]|\{\d+,\}", bare))


def subschemas(node: object, is_name_map: bool = False):
    """Yield every object that is a schema, skipping maps whose keys are property names."""
    if isinstance(node, list):
        for child in node:
            yield from subschemas(child)
    elif isinstance(node, dict):
        if not is_name_map:
            yield node
        for name, child in node.items():
            if is_name_map or name not in LITERAL_KEYWORDS:
                yield from subschemas(child, name in NAME_MAPS and not is_name_map)


def corpus():
    """Yield (source folder, schema) for every row of the benchmark."""
    with urllib.request.urlopen(URL, timeout=60) as response:
        archive = response.read(MAX_BYTES + 1)
    if len(archive) > MAX_BYTES:
        raise SystemExit(f"corpus archive is over {MAX_BYTES} bytes")
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        for member in tar:
            parts = member.name.split("/")
            if member.isfile() and parts[1] == "data":
                text = tar.extractfile(member).read().decode("utf-8")
                try:
                    rows = [json.loads(text)]
                except ValueError:
                    rows = [json.loads(line) for line in text.splitlines() if line.strip()]
                for row in rows:
                    schema = row.get("json_schema", row.get("schema", row))
                    yield parts[2], json.loads(schema) if isinstance(schema, str) else schema


def main() -> None:
    total, distinct = 0, {}
    for source, schema in corpus():
        total += 1
        distinct.setdefault(json.dumps(schema, sort_keys=True), (source, schema))
    both, affected = collections.Counter(), collections.Counter()
    for source, schema in distinct.values():
        strings = [s for s in subschemas(schema) if isinstance(s.get("pattern"), str)]
        both[source] += any(is_length(s.get("minLength")) or is_length(s.get("maxLength")) for s in strings)
        affected[source] += any(is_length(s.get("maxLength")) and has_no_length_cap(s["pattern"]) for s in strings)
    sizes = collections.Counter(source for source, _ in distinct.values())
    print(f"{total} rows, {len(distinct)} distinct schemas")
    print(f"pattern with a length limit: {both.total()} ({both.total() / len(distinct):.2%})")
    print(f"  of which the pattern has no cap of its own: {affected.total()} ({affected.total() / len(distinct):.2%})")
    for source, size in sizes.most_common():
        print(f"  {source:<16} {size:>5} schemas, {both[source]:>3} with both, {affected[source]:>3} with no cap")


if __name__ == "__main__":
    main()
