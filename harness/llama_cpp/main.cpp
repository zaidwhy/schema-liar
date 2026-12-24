// Prints the grammar llama.cpp builds for each JSON Schema given as an argument.
#include "common.h"
#include "json-schema-to-grammar.h"

#include <cstdio>
#include <exception>

// The converter needs three string helpers from common.cpp, which would pull in the rest of llama.cpp.
std::string string_join(const std::vector<std::string> & values, const std::string & separator) {
    std::string joined;
    for (size_t i = 0; i < values.size(); ++i) {
        joined += (i ? separator : "") + values[i];
    }
    return joined;
}

std::vector<std::string> string_split(const std::string & str, const std::string & delimiter) {
    std::vector<std::string> parts;
    size_t start = 0;
    for (size_t end; (end = str.find(delimiter, start)) != std::string::npos; start = end + delimiter.length()) {
        parts.push_back(str.substr(start, end - start));
    }
    parts.push_back(str.substr(start));
    return parts;
}

std::string string_repeat(const std::string & str, size_t n) {
    std::string repeated;
    while (n--) {
        repeated += str;
    }
    return repeated;
}

int main(int argc, char ** argv) {
    for (int i = 1; i < argc; ++i) {
        try {
            printf("%s\n", json_schema_to_grammar(common_json::parse(argv[i])).c_str());
        } catch (const std::exception & error) {
            fprintf(stderr, "refused: %s\n", error.what());
            return 3;
        }
    }
    return 0;
}
