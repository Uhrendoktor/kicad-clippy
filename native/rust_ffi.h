#ifndef KICAD_CLIPPY_RUST_FFI_H
#define KICAD_CLIPPY_RUST_FFI_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/*
 * Executes the shared Rust lint API from a background native thread.
 * request_json is UTF-8 JSON; the returned JSON string is owned by Rust and
 * must be released with kicad_clippy_free_string().
 * Returns NULL only if response allocation fails.
 */
char* kicad_clippy_lint_json(const uint8_t* request_json, size_t request_len);

/* Release a response returned by kicad_clippy_lint_json(). */
void kicad_clippy_free_string(char* response_json);

#ifdef __cplusplus
}
#endif

#endif
