#pragma once
#include <cstdlib>
#define GGML_ASSERT(x) do { if (!(x)) std::abort(); } while (0)
