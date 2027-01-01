cmake_minimum_required(VERSION 3.20)
project(kicad_clippy_ffi_link_smoke LANGUAGES CXX)

if(NOT DEFINED CLIPPY_FFI_ARCHIVE OR CLIPPY_FFI_ARCHIVE STREQUAL "")
    message(FATAL_ERROR "Set CLIPPY_FFI_ARCHIVE to the built Rust static library.")
endif()

get_filename_component(
    CLIPPY_FFI_ARCHIVE
    "${CLIPPY_FFI_ARCHIVE}"
    ABSOLUTE
    BASE_DIR "${CMAKE_CURRENT_LIST_DIR}/../../..")
if(NOT EXISTS "${CLIPPY_FFI_ARCHIVE}")
    message(FATAL_ERROR "Rust FFI static library does not exist: ${CLIPPY_FFI_ARCHIVE}")
endif()

add_library(kicad_clippy_rust_ffi STATIC IMPORTED GLOBAL)
set_target_properties(kicad_clippy_rust_ffi PROPERTIES
    IMPORTED_LOCATION "${CLIPPY_FFI_ARCHIVE}")

add_executable(kicad_clippy_ffi_link_smoke ../ffi_link_smoke.cpp)
target_compile_features(kicad_clippy_ffi_link_smoke PRIVATE cxx_std_17)
target_link_libraries(kicad_clippy_ffi_link_smoke PRIVATE kicad_clippy_rust_ffi)

if(WIN32)
    # Rust's staticlib leaves Windows system import libraries to the consumer.
    target_link_libraries(kicad_clippy_ffi_link_smoke PRIVATE kernel32 ntdll userenv ws2_32 Synchronization)
elseif(UNIX AND NOT APPLE)
    target_link_libraries(kicad_clippy_ffi_link_smoke PRIVATE pthread dl m rt)
endif()

enable_testing()
add_test(NAME kicad_clippy_ffi_link_smoke COMMAND kicad_clippy_ffi_link_smoke)
