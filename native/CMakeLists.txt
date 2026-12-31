cmake_minimum_required(VERSION 3.20)
project(kicad_clippy_native LANGUAGES C CXX)

include(FetchContent)

# Keep the consumer pinned to the same KUA revision used by kicad-blocks.
# Override FETCHCONTENT_SOURCE_DIR_KUA with a local checkout when developing.
set(KUA_PINNED_COMMIT "52c88e040f9ba73532a2d79834377f0608699ebc")
FetchContent_Declare(kua
    GIT_REPOSITORY https://github.com/Uhrendoktor/kicad-unstable-api.git
    GIT_TAG ${KUA_PINNED_COMMIT}
    SOURCE_SUBDIR cmake)
FetchContent_MakeAvailable(kua)
include("${kua_SOURCE_DIR}/cmake/KuaPythonExtensions.cmake")

if(NOT DEFINED KUA_WX_BUILD_CONFIG OR NOT EXISTS "${KUA_WX_BUILD_CONFIG}")
    message(FATAL_ERROR
        "Set KUA_WX_BUILD_CONFIG to the wxWidgets metadata JSON exported from the matching KiCad build.")
endif()

kua_add_python_extension(kicad_clippy_native WX
    ENTRY extension.py
    BINDINGS clippy_ui.cpp
    WORKER lint_worker.py
    PYPROJECT pyproject.toml)

# Ship the Rust CLI beside the KUA Python archive. The worker resolves this
# deterministic path first; KICAD_CLIPPY_BIN remains available for development.
find_program(CARGO_EXECUTABLE cargo REQUIRED)
set(CLIPPY_CARGO_TARGET_DIR "${CMAKE_CURRENT_BINARY_DIR}/cargo-target")
set(CLIPPY_EXTENSION_DIR
    "${CMAKE_CURRENT_BINARY_DIR}/plugins/kicad_clippy_native/native/extensions")
set(CLIPPY_BINARY_NAME "kicad-clippy${CMAKE_EXECUTABLE_SUFFIX}")
set(CLIPPY_PACKAGED_BINARY "${CLIPPY_EXTENSION_DIR}/bin/${CLIPPY_BINARY_NAME}")

add_custom_target(kicad_clippy_rust_binary
    COMMAND "${CMAKE_COMMAND}" -E make_directory
        "${CLIPPY_EXTENSION_DIR}/bin"
    COMMAND "${CARGO_EXECUTABLE}" build --release --locked
        --manifest-path "${CMAKE_CURRENT_SOURCE_DIR}/../Cargo.toml"
        --target-dir "${CLIPPY_CARGO_TARGET_DIR}"
    COMMAND "${CMAKE_COMMAND}" -E copy_if_different
        "${CLIPPY_CARGO_TARGET_DIR}/release/${CLIPPY_BINARY_NAME}"
        "${CLIPPY_PACKAGED_BINARY}"
    BYPRODUCTS "${CLIPPY_PACKAGED_BINARY}"
    COMMENT "Building and staging the kicad-clippy Rust executable"
    USES_TERMINAL
    VERBATIM)
add_dependencies(kicad_clippy_native kicad_clippy_rust_binary)
