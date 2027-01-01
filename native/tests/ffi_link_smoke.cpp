#include "../rust_ffi.h"

#include <cstring>

int main()
{
    char* response = kicad_clippy_lint_json(nullptr, 0);
    if (response == nullptr)
        return 1;

    const bool is_structured_error = std::strstr(response, "\"ok\":false") != nullptr;
    kicad_clippy_free_string(response);
    return is_structured_error ? 0 : 2;
}
