# KUA-native KiCad Clippy prototype

This directory contains the KUA-native Eeschema integration. The standalone
Rust CLI remains available, but the extension does not spawn or package a
second `kicad-clippy` executable. Both front ends call the same Rust lint
implementation through `src/api.rs`; the native extension links the isolated
`ffi/` static library through a narrow `extern "C"` interface.

## Runtime architecture

- Rust owns schematic parsing, rule evaluation, diagnostics, project/profile
  validation and the versioned JSON report. Python does not implement lint rules.
- `ffi/` owns the unsafe pointer boundary, validates request sizes, catches
  Rust panics and returns an allocated JSON response that C++ releases through
  the paired free function.
- The C++ binding starts the Rust library call on a native background thread.
  That thread touches no KUA or wxWidgets objects. A GUI-thread timer polls its
  shared result and dispatches the response back into the Python entry.
- Python copies root document identity and source-file metadata, rejects stale
  results, validates the report envelope and passes copied diagnostic rows and
  overlay candidates to the C++ UI.
- Native ERC and flattened-netlist export remain optional parts of the Rust
  lint pipeline. When enabled, the Rust library may invoke `kicad-cli` for
  those KiCad-native operations; the Clippy rule engine itself runs in-process.
- KUA owns the menu, docked diagnostics pane, progress gauge, GAL overlays and
  canvas-input subscription. All overlay drawing and hit testing run on the
  editor GUI thread.

## Diagnostic overlays and hover

For each diagnostic on the active full sheet-instance path, the extension
prefers a related item UUID and resolves its native bounding rectangle through
KUA using the copied root document UUID and exact sheet scope. It draws an
outline directly over that object. If a diagnostic has a concrete schematic
coordinate but no resolvable item bounds, it draws a circle and crosshair at
the coordinate. Severity is distinguished with error, warning and note colors;
excluded findings are muted.

The pointer-move callback hit-tests only the rectangles and markers that
Clippy itself drew. It does not use KUA's generic candidate-query API as a
topmost/visible-object oracle, and it always passes native mouse events through
to KiCad. When marks overlap, the smallest containing mark wins, followed by
the stable diagnostic order. A compact GAL callout displays severity, rule,
message and suggested help. Changing filters redraws the same visible marks;
changing the active sheet rebuilds them for that exact sheet, and changing the
root document clears them. While report marks exist, the editor GUI timer polls
KUA's active document UUID and full sheet-instance path every 250 ms. A sheet
transition rebuilds the geometry for the new path; a document transition clears
the previous drawing, and returning to the report's root document rebuilds it.
The keep/rebuild/clear decision is covered by a native C++17 runtime regression
test. This decision test does not replace the remaining end-to-end live
Eeschema sheet-switch interaction check.

The old related-item focus button has been removed. The main diagnostic
affordance is now a concrete outline/marker with hover detail rather than an
arrow/focus action.

## Build prerequisites

- A CMake/C++ toolchain compatible with the target KiCad build.
- Rust stable with Cargo, for the linked FFI static library.
- CPython 3.12 development/embed files, KUA Python-extension build dependencies
  and `uv==0.13.15` (required by the KUA archive packager).
- A KUA checkout/build and KiCad/wxWidgets configuration matching the
  installation.
- A disposable KiCad installation for native rendering and lifecycle tests.

KUA is an experimental, build-coupled interface. Build against the exact
KiCad source/build and wxWidgets runtime used by the target installation. Do
not replace the only usable KIFACE modules; preserve the originals and verify
the rollback path first.

## Configure and build

Set `KUA_WX_BUILD_CONFIG` to the metadata JSON exported from the matching
KiCad build (KUA provides `tools/export_wx_build_config.py`). KUA validates
the compiler, architecture, build mode and shared wxWidgets runtime; an
arbitrary system wxWidgets installation is not an acceptable substitute.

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

The KUA dependency is pinned to the root-schematic-path capability revision
`bb5262d7a00b3b176ed99543b6e715a56d1a09f1`. The build creates the KUA module
and Python archive beneath
`build/native/plugins/kicad_clippy_native/native/extensions/`, and builds
`libkicad_clippy_ffi.a` (or the platform-equivalent static library) from the
Rust workspace. No Clippy executable is staged beside the extension.

## Current behavior and limits

- The menu is registered only for Eeschema. PCB Editor and Symbol Editor are
  ignored.
- Linting uses the root schematic file even while a child sheet is active.
  The source must be saved and unmodified; source size, modification time and
  root UUID are rechecked before accepting a result.
- Before each run, the native C++ dialog exposes the existing CLI request
  options: skip ERC, project, component-intent profile, rule policy, board,
  strict profile validation and an explicit `kicad-cli` path/command. Board
  checks and strict validation require a profile. Empty optional fields are
  omitted from the Rust request.
- The default request runs native KiCad ERC as well as the Rust rules. The
  Rust worker runs on a native background thread; the progress gauge pulses
  until the native result is returned to the GUI thread.
- Diagnostics with UUID-addressable geometry get native outlines. Diagnostics
  with valid rule-provided coordinates get point markers. Findings without a
  sheet path or without usable geometry remain in the diagnostics list/detail
  view but are not given a guessed position.
- Hover callouts use copied report strings. Source spans remain half-open UTF-8
  byte offsets and are always shown as the authoritative range. When a span
  belongs to the unchanged root schematic, the extension also derives 1-based
  line and Unicode-code-point column positions from the snapshotted UTF-8 bytes.
  Mid-character offsets, different source files and source files above the
  bounded read limit keep their byte range without an invented line/column.
- A per-run cancellation control is not implemented. Closing/resetting the
  editor stops UI delivery, clears overlays and unsubscribes canvas input. An
  in-flight Rust call remains on a joinable native worker transferred with
  its completion state to a module-lifetime registry. A dedicated reaper joins
  completed workers and releases their thread handles off the GUI thread during
  normal operation. Module unload stops the reaper and joins every remaining
  call. Editor close/reset does not block the GUI thread to wait for lint
  completion.
- The portable CI additionally builds the Rust FFI static library and
  links/runs a minimal native C++ caller on Ubuntu, macOS and Windows. This
  checks the static archive and exported C ABI allocation/free boundary; it
  does not establish full KUA plugin packaging or host integration on those OSes.
- The C++ header-contract job remains a syntax-only compile against pinned KUA
  public headers plus system wxWidgets/pybind11 headers. The opt-in exact-source
  Linux job builds and loads the KUA C++ module against the matching KiCad and
  wxWidgets source/runtime, then checks Eeschema/PCB editor lifecycle, native
  lint and overlay evidence.
- Native rendering/hover behavior, shared-screen hierarchical sheet behavior
  and teardown are not considered complete until the exact-source live editor
  acceptance job passes.
- Cross-platform extension packaging and installer acceptance remain open.

Run the portable checks with:

```sh
cargo test --workspace --locked
python3 -m unittest discover -s native/tests -p 'test_*.py' -v
```


## Live KiCad acceptance

The full Eeschema load/render/hover/teardown check installs the exact pinned KiCad nightly runtime and matching wxWidgets headers. It runs automatically with the single pull-request workflow for `feat/kua-native-extension-issue-47`; other branches can trigger it by dispatching the existing CI workflow with `full_editor_validation=true`. Feature-branch pushes do not start a second push workflow; push-triggered CI is reserved for `main`. The live job follows KUA's own split acceptance pattern: it first runs the pinned KiCad `issue10926_1.kicad_sch` shared-screen hierarchy as a separate `--sheet-path-control-fixture` process, then runs the full modal/AUI UI smoke and Clippy integration on KUA's `modal_properties_flat_smoke.kicad_sch` project fixture. The flat fixture preserves the modal-properties symbols but does not load child sheets; the dedicated control process covers shared-screen sheet-instance paths. One unconnected Clippy label is added to the flat fixture before launch. Clippy waits for KiCad's `Load Schematic` progress dialog to be destroyed, then waits for KUA's `native-ui-ready` marker before activating its canvas-input subscription, creating its diagnostics pane and starting the Rust worker. This keeps Clippy's earlier wx input handler from changing the handler order observed by KUA's own right-click consume/pass-through probe; normal, non-smoke editor sessions still activate the subscription immediately. It also keeps recurring Clippy timer events out of KiCad's nested document-load loop and lets KUA complete its own modal/AUI/menu checks first. It requires a non-zero diagnostic count and native GAL overlay-hit count, exact report parity with the CLI, and a clean extension shutdown.


### Live active-sheet overlay transition smoke

The exact-source live-editor job runs a dedicated root-to-child-to-root overlay smoke on a generated minimal schematic containing one unconnected local label and one child sheet. The label gives Clippy a concrete root-sheet diagnostic location; the single child keeps KiCad's file load small and avoids the unrelated modal/AUI fixture. The test-only KUA path waits for the real `Load Schematic` progress dialog to be destroyed, then performs read-only checks of the editor frame, root file, root/child instance paths, active root scope and child-sheet canvas coordinates. It briefly creates and destroys a KUA GAL overlay to verify the graphics capability, emits the normal smoke readiness markers, and reports the child's screen coordinate. Clippy then starts its normal Rust lint and GAL overlay path. An xdotool driver uses ordinary GUI input to enter the child and KiCad's `Alt+Up` shortcut to return; Clippy's scope log must show overlay hits changing from one to zero and back to one. The KUA API is not used to mutate KiCad's private sheet-navigation state. The original `issue10926_1.kicad_sch` shared-screen hierarchy remains separate for the seven-path control in the full live smoke. The temporary KUA source changes and the generated root/child fixture exist only in the CI workspace.

In sheet-switch-only mode, the KUA runner launches Eeschema alone and defers graceful shutdown for 60 seconds so the driver can exercise both transitions. The dedicated KUA probe deliberately skips the full modal/AUI UI suite; that suite continues to run in the separate full live Eeschema acceptance. Normal KUA live smoke retains its existing editor set and shutdown timing.
