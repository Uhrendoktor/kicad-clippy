# KUA-native KiCad Clippy prototype

This directory contains the first KUA-native integration slice. The standalone
Rust CLI remains the canonical linter; this extension provides an Eeschema menu
and runs that executable in KUA's private one-shot worker process.

The current prototype reports a compact summary in a native wxWidgets dialog.
A dockable, filterable diagnostics pane and diagnostic-to-item navigation are
subsequent milestones.

## Build prerequisites

- A CMake/C++ toolchain compatible with the target KiCad build.
- Rust stable with Cargo, for the packaged kicad-clippy executable.
- CPython 3.12 development/embed files, KUA Python-extension build dependencies and `uv==0.13.15` (required by the KUA archive packager).
- A KUA checkout/build and KiCad/wxWidgets configuration matching the installation.
- A disposable KiCad installation for proxy and extension testing.

KUA is an experimental, build-coupled interface. Build against the exact
KiCad source/build and wxWidgets runtime used by the target installation. Do
not replace the only usable KIFACE modules; preserve the originals and verify
the rollback path first.

## Configure and build

From the repository root:

```sh
cmake -S native -B build/native \
  -DFETCHCONTENT_SOURCE_DIR_KUA=/absolute/path/to/kicad-unstable-api \
  -DCMAKE_BUILD_TYPE=Release
cmake --build build/native --config Release --parallel
```

Omit FETCHCONTENT_SOURCE_DIR_KUA to let CMake fetch the pinned KUA commit.
The build creates the KUA module and Python archive beneath
build/native/plugins/kicad_clippy_native/native/extensions/. It also builds
the Rust CLI with cargo build --release --locked and stages it under that
directory's bin/ subdirectory.

For local development, set KICAD_CLIPPY_BIN to an existing executable to
override the staged binary. The override is honored by the worker process.
The packaged binary is preferred when the override is absent; the worker falls
back to PATH only after checking the packaged location.

## Current behavior and limits

- The menu is registered only for Eeschema. PCB Editor and Symbol Editor are
  ignored.
- The active schematic must be saved and unmodified before linting.
- The initial command invokes kicad-clippy lint FILE --format json, including
  native ERC by default. The worker preserves valid JSON diagnostics even when
  the Rust CLI exits nonzero because active errors were found.
- The editor UI remains responsive while the worker runs. Results are discarded
  when their originating document is no longer active.
- Editor reset removes the private result directory. The one-shot process is
  allowed to finish; process cancellation is not implemented in this slice.
- Root-schematic path behavior from a child-sheet context still requires a
  live KiCad acceptance test before it is treated as a supported contract.
- The first dialog is a temporary result surface, not the final diagnostics UI.

Run the portable worker and manifest tests with:

```sh
python3 -m unittest discover -s native/tests -p 'test_*.py' -v
```
