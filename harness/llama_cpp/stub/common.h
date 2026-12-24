#pragma once
#include <string>
#include <vector>
#define COMMON_RECURSIVE_LIMIT 128
std::string string_join(const std::vector<std::string> & values, const std::string & separator);
std::vector<std::string> string_split(const std::string & str, const std::string & delimiter);
std::string string_repeat(const std::string & str, size_t n);
