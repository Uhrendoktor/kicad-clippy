# KUA-native KiCad Clippy prototype

This directory contains the first KUA-native integration slice. The standalone
Rust CLI remains the canonical linter; this extension provides an Eeschema menu
and runs that executable in KUA's private one-shot worker process.

The C++/wxWidgets binding provides a bottom-docked diagnostics pane with an
indeterminate progress gauge while a worker is active, a native table, severity
selector and case-insensitive text search over severity, rule, message, sheet
and exclusion columns. The detail view displays normalized CLI diagnostic
context, including source byte spans and related item UUIDs. When a diagnostic
has a related-item UUID, the native pane offers selection and focus only when
the current root document UUID and full active sheet-instance path exactly
match the report's copied scope. Other-sheet targets are not activated
implicitly. The pane is created and tracked through KUA window/AUI clients;
filtering, row selection and navigation use copied report data and weak window
references rather than retaining the editor binding. Process cancellation
remains a subsequent milestone.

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

Build against the exact KiCad source/build and wxWidgets runtime used
by the installation. Set `KUA_WX_BUILD_CONFIG` to the metadata JSON exported
from that matching KiCad build (KUA provides
`tools/export_wx_build_config.py` for this purpose). KUA validates the
compiler, architecture, build mode and shared wxWidgets runtime; an arbitrary
system wxWidgets installation is not an acceptable substitute.

From the repository root, with the KUA checkout and matching wx metadata
available:

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install uv==0.13.15 pybind11==3.1.0
python -m pip install -r /absolute/path/to/kicad-unstable-api/tools/python-sdk-codegen-requirements.txt

cmake -S native -B build/native -DCMAKE_BUILD_TYPE=Release \
  -DFETCHCONTENT_SOURCE_DIR_KUA=/absolute/path/to/kicad-unstable-api \
  -DKUA_WX_BUILD_CONFIG=/absolute/path/to/matching/kicad-wx-build.json \
  -DPython3_EXECUTABLE="$(command -v python)"
cmake --build build/native --config Release --parallel
```

The `FETCHCONTENT_SOURCE_DIR_KUA` override is optional; omit it to let CMake
fetch the pinned KUA commit. The build creates the KUA module and Python
archive beneath `build/native/plugins/kicad_clippy_native/native/extensions/`.
It also builds the Rust CLI with `cargo build --release --locked` and stages
it under that directory's `bin/` subdirectory.

This prototype currently documents the build output; the end-user installer
and cross-platform release flow remain open work. Use a disposable KiCad
installation and preserve the original KIFACE modules before testing.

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
- The Rust CLI runs in KUA's separate one-shot worker process. While any
  worker is pending, the native pane displays a pulsing indeterminate progress
  gauge; it hides after all workers finish, fail or time out. This reports
  activity, not a measured percentage. Results are discarded if the originating
  document identity has changed; live KiCad responsiveness and reset behavior
  still require acceptance testing.
- Editor reset removes the private result directory. The one-shot process is
  allowed to finish; process cancellation is not implemented in this slice.
- Root-schematic path behavior from a child-sheet context still requires a
  live KiCad acceptance test before it is treated as a supported contract.
- The diagnostics pane displays source spans as half-open UTF-8 byte offsets.
  They are not character offsets and are not yet mapped to editor positions.
- Diagnostic rows can be filtered by severity or case-insensitive text search
  across severity, rule, message, sheet path and exclusion state. The pane
  distinguishes an empty report from filters with no matches.
- A related-item focus action is available only for UUID-bearing entries whose
  diagnostic sheet path exactly matches the current active sheet and whose
  root UUID still matches the report. The action revalidates the scope at click
  time, then asks KUA to select and focus the item. It does not activate another
  sheet; targets without a trustworthy UUID or matching scope remain
  informational only.
- A per-run cancel control is not implemented. The current KUA one-shot worker
  API does not expose safe process-tree cancellation.
- Closing/resetting the editor tears down the KUA-managed pane and its Python
  result directory; cancelling an already-running child process is not yet
  supported.

Run the portable worker and manifest tests with:

```sh
python3 -m unittest discover -s native/tests -p 'test_*.py' -v
```
