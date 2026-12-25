"""llama.cpp row: compile its own schema-to-grammar converter and compare the grammars it emits.

    python harness/llama_cpp/run.py

Needs a C++17 compiler on PATH: cl (from a Visual Studio developer prompt), c++, g++ or clang++.
Downloads about 1.1 MB of MIT-licensed source from ggml-org/llama.cpp at a pinned commit into
build/, which git ignores. No model is loaded.

If the grammar for two keywords is identical to the grammar for one of them alone, the other keyword
had no effect. A grammar that matches neither is printed for reading instead of being judged.
"""
import json
import pathlib
import shutil
import subprocess
import sys
import time
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from combinations import PAIRS  # noqa: E402

COMMIT = "0e0a8c2e4f414ba22a5ce609c2d89dd62c0e7976"
SOURCES = [
    "common/json-schema-to-grammar.cpp", "common/json-schema-to-grammar.h", "common/json-schema.cpp",
    "common/json-schema.h", "common/json.cpp", "common/json.h", "common/trie.cpp", "common/trie.h",
    "common/unicode.cpp", "common/unicode.h", "vendor/nlohmann/json.hpp", "vendor/nlohmann/json_fwd.hpp",
]
BUILD = HERE / "build"
CONVERTER = BUILD / ("converter.exe" if sys.platform == "win32" else "converter")


def fetch() -> None:
    for source in SOURCES:
        target = BUILD / source
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            url = f"https://raw.githubusercontent.com/ggml-org/llama.cpp/{COMMIT}/{source}"
            with urllib.request.urlopen(url, timeout=60) as response:
                target.write_bytes(response.read())


def compile_converter() -> None:
    units = [str(HERE / "main.cpp"), *(str(BUILD / s) for s in SOURCES if s.endswith(".cpp"))]
    includes = [str(HERE / "stub"), str(BUILD / "common"), str(BUILD / "vendor")]
    if shutil.which("cl"):
        command = ["cl", "/nologo", "/std:c++17", "/EHsc", "/utf-8", *(f"/I{i}" for i in includes), *units,
                   f"/Fe:{CONVERTER}"]
    else:
        compiler = next((name for name in ("c++", "g++", "clang++") if shutil.which(name)), None)
        if compiler is None:
            raise SystemExit("no C++ compiler on PATH (looked for cl, c++, g++, clang++)")
        command = [compiler, "-std=c++17", "-O1", *(f"-I{i}" for i in includes), *units, "-o", str(CONVERTER)]
    subprocess.run(command, cwd=BUILD, check=True, stdout=subprocess.DEVNULL)


def grammar(schema: dict) -> str:
    payload = json.dumps(schema)
    done = subprocess.run([str(CONVERTER), payload], capture_output=True, text=True, timeout=30)
    for extra in range(3):
        if done.returncode in (0, 3):
            break
        # A non-zero code other than 3 is the OS failing to start or run the converter under memory
        # pressure, not the schema being rejected: let memory settle and retry before giving up.
        time.sleep(0.5 * (extra + 1))
        done = subprocess.run([str(CONVERTER), payload], capture_output=True, text=True, timeout=30)
    if done.returncode == 3:
        return "refused"
    done.check_returncode()
    return done.stdout + done.stderr


def main() -> None:
    fetch()
    if not CONVERTER.exists():
        compile_converter()
    print(f"llama.cpp {COMMIT[:9]}")
    for pair in PAIRS:
        both, first, second = (grammar(s) for s in (pair.schema, pair.alone(pair.first), pair.alone(pair.second)))
        if first == second:
            result = "cannot tell: each keyword alone gives the same grammar"
        elif both == first:
            result = f"drops {pair.second}"
        elif both == second:
            result = f"drops {pair.first}"
        else:
            result = "read the grammar:\n" + both
        print(f"{pair.first} + {pair.second}: {result}")


if __name__ == "__main__":
    main()
