cmake_minimum_required(VERSION 3.20)
project(kicad_clippy_native LANGUAGES C CXX)

include(FetchContent)

# Keep the consumer pinned to the same KUA revision used by kicad-blocks.
# Override FETCHCONTENT_SOURCE_DIR_KUA with a local checkout when developing.
set(KUA_PINNED_COMMIT "bb5262d7a00b3b176ed99543b6e715a56d1a09f1")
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
    PYPROJECT pyproject.toml)

# Link the Rust rule engine as a static library. The CLI and KUA extension
# share the same kicad-clippy library implementation; no separate Clippy
# executable is packaged or launched by the extension.
find_program(CARGO_EXECUTABLE cargo REQUIRED)
set(CLIPPY_CARGO_TARGET_DIR "${CMAKE_CURRENT_BINARY_DIR}/cargo-target")
if(WIN32)
    set(CLIPPY_RUST_FFI_LIBRARY "${CLIPPY_CARGO_TARGET_DIR}/release/kicad_clippy_ffi.lib")
else()
    set(CLIPPY_RUST_FFI_LIBRARY "${CLIPPY_CARGO_TARGET_DIR}/release/libkicad_clippy_ffi.a")
endif()
file(GLOB_RECURSE CLIPPY_RUST_SOURCES CONFIGURE_DEPENDS
    "${CMAKE_CURRENT_SOURCE_DIR}/../src/*.rs"
    "${CMAKE_CURRENT_SOURCE_DIR}/../ffi/src/*.rs")
add_custom_command(OUTPUT "${CLIPPY_RUST_FFI_LIBRARY}"
    COMMAND "${CARGO_EXECUTABLE}" build --release --locked
        --manifest-path "${CMAKE_CURRENT_SOURCE_DIR}/../ffi/Cargo.toml"
        --target-dir "${CLIPPY_CARGO_TARGET_DIR}"
    DEPENDS
        "${CMAKE_CURRENT_SOURCE_DIR}/../Cargo.toml"
        "${CMAKE_CURRENT_SOURCE_DIR}/../Cargo.lock"
        "${CMAKE_CURRENT_SOURCE_DIR}/../ffi/Cargo.toml"
        ${CLIPPY_RUST_SOURCES}
    COMMENT "Building the kicad-clippy Rust C ABI library"
    USES_TERMINAL
    VERBATIM)
add_custom_target(kicad_clippy_rust_ffi_build DEPENDS "${CLIPPY_RUST_FFI_LIBRARY}")
add_library(kicad_clippy_rust_ffi STATIC IMPORTED GLOBAL)
set_target_properties(kicad_clippy_rust_ffi PROPERTIES IMPORTED_LOCATION "${CLIPPY_RUST_FFI_LIBRARY}")
add_dependencies(kicad_clippy_native kicad_clippy_rust_ffi_build)
target_link_libraries(kicad_clippy_native PRIVATE kicad_clippy_rust_ffi)
if(WIN32)
    # Rust's staticlib leaves Windows system import libraries to the consumer.
    target_link_libraries(kicad_clippy_native PRIVATE kernel32 ntdll userenv ws2_32 Synchronization)
elseif(UNIX AND NOT APPLE)
    target_link_libraries(kicad_clippy_native PRIVATE pthread dl m rt)
endif()
