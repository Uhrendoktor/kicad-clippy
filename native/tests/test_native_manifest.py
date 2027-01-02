"""Static packaging and UI-boundary checks for the native extension."""

from __future__ import annotations

import ast
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NATIVE = ROOT / "native"


class NativeManifestTests(unittest.TestCase):
    def test_manifest_and_entry_names_match(self):
        manifest = tomllib.loads((NATIVE / "kua-plugin.toml").read_text(encoding="utf-8"))
        extension = manifest["tool"]["kicad-unstable-api"]

        self.assertEqual(extension["manifest-version"], 1)
        self.assertEqual(extension["python-entry"], "extension")
        self.assertEqual(
            extension["extension-modules"],
            ["native/extensions/kicad_clippy_native"],
        )

    def test_native_build_pins_kua_and_links_the_rust_ffi(self):
        cmake = (NATIVE / "CMakeLists.txt").read_text(encoding="utf-8")

        self.assertRegex(cmake, r'GIT_TAG \$\{KUA_PINNED_COMMIT\}')
        self.assertRegex(cmake, r'set\(KUA_PINNED_COMMIT "[0-9a-f]{40}"\)')
        self.assertIn("set(KUA_PINNED_COMMIT \"bb5262d7a00b3b176ed99543b6e715a56d1a09f1\")", cmake)
        self.assertIn("ENTRY extension.py", cmake)
        self.assertIn("BINDINGS clippy_ui.cpp", cmake)
        self.assertNotIn("WORKER lint_worker.py", cmake)
        self.assertIn("add_library(kicad_clippy_rust_ffi STATIC IMPORTED GLOBAL)", cmake)
        workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("Native KUA C++ header contract", workflow)
        self.assertIn("bb5262d7a00b3b176ed99543b6e715a56d1a09f1", workflow)
        self.assertIn("native/clippy_ui.cpp", workflow)
        self.assertIn("-std=c++17 -fsyntax-only", workflow)
        self.assertIn("ffi/Cargo.toml", cmake)
        self.assertIn("PYPROJECT pyproject.toml", cmake)
        self.assertIn("KUA_WX_BUILD_CONFIG", cmake)
        self.assertTrue((NATIVE / "uv.lock").is_file())
        # CMake separates the executable from its arguments across tokens/lines.
        self.assertIn("build --release --locked", cmake)

    def test_live_clippy_build_uses_installed_rustup_toolchain(self):
        workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        step = (
            "      - name: Build the Clippy KUA extension against the exact KiCad and wxWidgets metadata\n"
            "        env:\n"
            "          RUSTUP_TOOLCHAIN: stable\n"
            "        run: |\n"
        )
        self.assertIn(step, workflow)

    def test_rust_ffi_archive_links_and_runs_on_supported_host_families(self):
        workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        cmake = (NATIVE / "tests" / "ffi-link-smoke" / "CMakeLists.txt").read_text(encoding="utf-8")
        source = (NATIVE / "tests" / "ffi_link_smoke.cpp").read_text(encoding="utf-8")

        self.assertIn("native-ffi-platform:", workflow)
        for runner in ("ubuntu-24.04", "macos-15", "windows-2022"):
            self.assertIn(runner, workflow)
        self.assertIn("cargo build --release --locked --manifest-path ffi/Cargo.toml", workflow)
        self.assertIn('if [[ "$RUNNER_OS" == "Windows" ]]', workflow)
        self.assertIn('-C link-arg=/STACK:8388608', workflow)
        self.assertIn("kicad_clippy_ffi.lib", workflow)
        self.assertIn("libkicad_clippy_ffi.a", workflow)
        self.assertIn("ctest --test-dir build/ffi-link-smoke", workflow)
        self.assertIn("kicad_clippy_rust_ffi", cmake)
        self.assertIn("pthread dl m rt", cmake)
        self.assertIn('#include "../rust_ffi.h"', source)
        self.assertIn("kicad_clippy_lint_json", source)
        self.assertIn("kicad_clippy_free_string", source)

    def test_feature_branch_runs_once_through_pull_request_ci(self):
        workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        push_block = workflow.split("  push:\n", 1)[1].split("\n\npermissions:", 1)[0]
        pull_request_types = workflow.split("  pull_request:\n", 1)[1].split("\n  push:", 1)[0]
        self.assertNotIn("labeled", pull_request_types)
        self.assertIn("      - main", push_block)
        self.assertNotIn("feat/kua-native-extension-issue-47", push_block)
        live_gate = workflow.split("  native-live-eeschema:\n", 1)[1].split("    name:", 1)[0]
        self.assertNotIn("github.event_name == 'push'", live_gate)
        self.assertIn("github.event_name == 'workflow_dispatch'", live_gate)
        self.assertIn("github.event_name == 'pull_request'", live_gate)
        self.assertIn("github.event.pull_request.head.ref == 'feat/kua-native-extension-issue-47'", live_gate)

    def test_live_fixture_preparation_adds_one_clippy_label_idempotently(self):
        script = ROOT / "scripts" / "prepare_live_eeschema_fixture.py"
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            schematic = directory / "modal_properties_flat_smoke.kicad_sch"
            schematic.write_text(
                '(kicad_sch\n  (uuid "root")\n  (sheet_instances\n  )\n)\n',
                encoding="utf-8",
            )
            schematic.with_suffix(".kicad_pro").write_text("{}", encoding="utf-8")
            (directory / "sheet_path_shared.kicad_sch").write_text(
                "(kicad_sch)\n", encoding="utf-8"
            )

            for _ in range(2):
                subprocess.run(
                    [sys.executable, str(script), str(schematic)],
                    check=True,
                    capture_output=True,
                    text=True,
                )

            prepared = schematic.read_text(encoding="utf-8")
            self.assertEqual(prepared.count('label "CLIPPY_LIVE_SMOKE_FLOATING_LABEL"'), 1)
            self.assertIn("  (sheet_instances\n", prepared)

    def test_windows_native_consumers_link_rust_system_libraries(self):
        production = (NATIVE / "CMakeLists.txt").read_text(encoding="utf-8")
        smoke = (NATIVE / "tests" / "ffi-link-smoke" / "CMakeLists.txt").read_text(encoding="utf-8")
        libraries = "kernel32 ntdll userenv ws2_32 Synchronization"
        self.assertIn(f"target_link_libraries(kicad_clippy_native PRIVATE {libraries})", production)
        self.assertIn(f"target_link_libraries(kicad_clippy_ffi_link_smoke PRIVATE {libraries})", smoke)

    def test_native_lint_options_dialog_maps_all_existing_cli_request_fields(self):
        cpp = (NATIVE / "clippy_ui.cpp").read_text(encoding="utf-8")
        extension = (NATIVE / "extension.py").read_text(encoding="utf-8")

        for include in ("<wx/dialog.h>", "<wx/filedlg.h>", "<wx/checkbox.h>"):
            self.assertIn(include, cpp)
        for label in (
            "Skip KiCad ERC",
            "KiCad project (.kicad_pro)",
            "Component-intent profile (.json)",
            "Rule policy (.toml)",
            "KiCad board (.kicad_pcb)",
            "kicad-cli path or command",
            "Strict profile validation",
        ):
            self.assertIn(label, cpp)
        self.assertIn("show_lint_options_dialog()", cpp)
        self.assertIn("wxFileDialog picker", cpp)
        self.assertIn("wxFD_FILE_MUST_EXIST", cpp)
        self.assertIn("json_quoted(", cpp)
        self.assertIn('send("lint", options)', cpp)
        self.assertIn("def _build_lint_request(schematic_path, options_json=\"{}\")", extension)
        for field in ("skip_erc", "kicad_cli", "project", "profile", "policy", "board", "strict"):
            self.assertIn(f'\\\"{field}\\\":', cpp)
            self.assertIn(field, extension)
        self.assertIn("strict and \"profile\" not in request", extension)
        self.assertIn('"board" in request and "profile" not in request', extension)

    def test_python_runtime_has_no_visual_toolkit_imports(self):
        forbidden = {"tkinter", "wx", "wxPython", "gi"}
        for path in (NATIVE / "extension.py",):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            imported = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported.update(alias.name.split(".", 1)[0] for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imported.add(node.module.split(".", 1)[0])
            self.assertFalse(imported & forbidden, f"visual toolkit imported by {path.name}")


    def test_diagnostics_ui_uses_kua_tracked_native_aui_pane(self):
        cpp = (NATIVE / "clippy_ui.cpp").read_text(encoding="utf-8")

        self.assertIn("#include <kicad_unstable_api/aui_client.hpp>", cpp)
        self.assertIn("#include <kicad_unstable_api/window_client.hpp>", cpp)
        self.assertIn("windows.create(editor_frame, KUA_UI_WINDOW_PANEL", cpp)
        self.assertIn("docking.add_pane(*manager, *panel_handle, options)", cpp)
        self.assertIn("docking.detach_pane(report_manager, report_panel_handle)", cpp)
        self.assertIn("render_report", cpp)
        self.assertIn("wxListCtrl", cpp)
        self.assertIn("wxTextCtrl", cpp)
        binding_start = cpp.index("list->Bind(wxEVT_LIST_ITEM_SELECTED")
        binding_end = cpp.index("});", binding_start)
        selection_binding = cpp[binding_start:binding_end]

        self.assertIn("const wxWeakRef<wxTextCtrl> detail_weak(detail);", cpp)
        self.assertIn("[detail_weak, details_snapshot, visible_snapshot]", selection_binding)
        self.assertNotIn("[this]", selection_binding)
        self.assertIn("std::shared_ptr<DiagnosticDetails>", cpp)

    def test_native_progress_indicator_tracks_background_worker_lifecycle(self):
        cpp = (NATIVE / "clippy_ui.cpp").read_text(encoding="utf-8")
        extension = (NATIVE / "extension.py").read_text(encoding="utf-8")

        self.assertIn("#include <wx/gauge.h>", cpp)
        self.assertIn('progress->SetName("kicad.clippy.diagnostics.progress")', cpp)
        self.assertIn("progress->Pulse()", cpp)
        self.assertIn("bool worker_busy{}", cpp)
        self.assertIn("if (closed || worker_busy == busy)", cpp)
        self.assertIn("void set_busy(bool busy)", cpp)
        self.assertIn('.def("set_busy", &Editor::set_busy', cpp)
        self.assertIn("_ui.start_lint(request_json)", extension)
        self.assertIn("std::thread([job, request = request_json, worker_registry]", cpp)
        self.assertIn("lint_thread = std::thread", cpp)
        self.assertIn("lint_thread.join()", cpp)
        self.assertIn("worker_registry->notify_completion()", cpp)
        self.assertIn("retired_worker_threads().retain(std::move(lint_thread), lint_job)", cpp)
        self.assertNotIn("}).detach()", cpp)
        self.assertIn("kicad_clippy_lint_json(bytes, request.size())", cpp)
        self.assertIn('send("lint_complete", response)', cpp)
        self.assertNotIn("launch_worker", extension)
        self.assertNotIn("_workers", extension)
        self.assertNotIn("tempfile", extension)

    def test_retired_worker_reaper_joins_completed_threads_off_the_gui_thread(self):
        cpp = (NATIVE / "clippy_ui.cpp").read_text(encoding="utf-8")
        header = (NATIVE / "worker_reaper.hpp").read_text(encoding="utf-8")

        self.assertIn('#include "worker_reaper.hpp"', cpp)
        self.assertIn("using kicad_clippy::native_detail::retired_worker_threads", cpp)
        self.assertIn("worker_registry->notify_completion()", cpp)
        self.assertIn("std::shared_ptr<RustLintJob> job", header)
        self.assertIn("std::size_t visible_hit_count() const noexcept", cpp)
        self.assertIn("return overlay_state->visible_hit_count();", cpp)
        self.assertIn("std::size_t render_report(", cpp)
        self.assertIn("std::condition_variable changed", header)
        self.assertIn("std::thread reaper", header)
        self.assertIn("worker.job->complete.load(std::memory_order_acquire)", header)
        self.assertIn("changed.wait(lock", header)
        self.assertIn("changed.notify_one()", header)
        self.assertIn("completed.join()", header)
        self.assertIn("std::unique_lock<std::mutex> lock(mutex)", header)
        self.assertIn("stopping = true", header)
        self.assertIn("reaper.join()", header)
        self.assertIn("workers.emplace_back()", header)
        self.assertIn("wait_until_idle_for", header)

    def test_exact_kicad_live_eeschema_job_is_opt_in_and_loads_clippy(self):
        workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        extension = (NATIVE / "extension.py").read_text(encoding="utf-8")

        self.assertIn("native-live-eeschema:", workflow)
        self.assertIn("full_editor_validation", workflow)
        self.assertIn("github.event.pull_request.head.ref == 'feat/kua-native-extension-issue-47'", workflow)
        self.assertNotIn("full-editor-validation", workflow)
        self.assertNotIn("startsWith(github.event.head_commit.message", workflow)
        self.assertIn("KUA_COMMIT: bb5262d7a00b3b176ed99543b6e715a56d1a09f1", workflow)
        self.assertIn('KICAD_CLIPPY_LIVE_SMOKE: "1"', workflow)
        self.assertIn("scripts/prepare_live_eeschema_fixture.py", workflow)
        self.assertIn("--sheet-path-control-fixture", workflow)
        self.assertIn(
            "$GITHUB_WORKSPACE/.cache/kicad-source/qa/data/eeschema/issue10926_1.kicad_sch",
            workflow,
        )
        self.assertIn(".cache/kua/tests/fixtures/modal_properties_flat_smoke.kicad_sch", workflow)
        self.assertNotIn(
            '--eeschema-arg "$GITHUB_WORKSPACE/.cache/kua/tests/fixtures/modal_properties_smoke.kicad_sch"',
            workflow,
        )
        self.assertIn('wx_dev_cache="$GITHUB_WORKSPACE/.cache/wx-dev"', workflow)
        self.assertIn('find "$wx_dev_cache" -maxdepth 1 -type f', workflow)
        self.assertIn('apt-get install -y --no-install-recommends "$headers_deb"', workflow)
        self.assertLess(
            workflow.index("Save wxWidgets development packages"),
            workflow.index("Install and verify wxWidgets 3.4 headers and libraries"),
        )
        self.assertIn(
            'KICAD_CLIPPY_LIVE_REPORT_PATH: "${{ github.workspace }}/build/clippy-live-report.json"',
            workflow,
        )
        self.assertIn("cargo build --release --locked --bin kicad-clippy", workflow)
        self.assertIn(
            'build/clippy-live/cargo-target/release/kicad-clippy lint "$fixture" --skip-erc --format json',
            workflow,
        )
        self.assertIn("if eeschema != cli:", workflow)
        self.assertIn("expected_status = 1 if cli[\"summary\"][\"errors\"] else 0", workflow)
        self.assertIn("smoke_real_kicad.py", workflow)
        self.assertLess(
            workflow.index("Install KiCad proxy and live-editor prerequisites"),
            workflow.index("Fetch the pinned KUA source"),
        )
        self.assertIn("KICAD_CLIPPY_LIVE_SMOKE", extension)
        self.assertIn("overlay_marks={overlay_count}", extension)
        self.assertIn("grep -Eq 'diagnostics=[1-9][0-9]* overlay_marks=[1-9][0-9]*'", workflow)

    def test_live_eeschema_smoke_is_opt_in_and_exercises_lint_render_and_shutdown(self):
        extension = (NATIVE / "extension.py").read_text(encoding="utf-8")
        cpp = (NATIVE / "clippy_ui.cpp").read_text(encoding="utf-8")

        self.assertIn('_LIVE_SMOKE_ENV = "KICAD_CLIPPY_LIVE_SMOKE"', extension)
        self.assertIn(
            '_LIVE_REPORT_PATH_ENV = "KICAD_CLIPPY_LIVE_REPORT_PATH"',
            extension,
        )
        self.assertIn("_persist_live_smoke_report(report)", extension)
        self.assertIn('if not _live_smoke_enabled():', extension)
        self.assertIn('kua.host.core().log(1, f"KiCad Clippy live smoke: {message}")', extension)
        self.assertIn('_live_smoke_log("Eeschema native menu ready")', extension)
        self.assertIn('_start_lint(\'{"skip_erc":true}\')', extension)
        self.assertIn("def _try_start_live_smoke_lint():", extension)
        self.assertIn("if _ui.defer_until_load_progress_closed():", extension)
        self.assertIn("_kua_live_smoke_ui_state()", extension)
        self.assertIn("_ui.activate_canvas_input()", extension)
        self.assertIn("void activate_input()", cpp)
        self.assertIn("overlay_state->activate_input();", cpp)
        self.assertIn('.def("activate_canvas_input", &Editor::activate_canvas_input)', cpp)
        self.assertIn('log_path = os.environ.get("KUA_SMOKE_LOG")', extension)
        self.assertIn('native-ui-ready|editor=1|', extension)
        self.assertIn('native-ui-failed|editor=1|', extension)
        self.assertIn("_ui.schedule(1000)", extension)
        self.assertIn('if action == "scheduled":', extension)
        self.assertIn("#include <wx/progdlg.h>", cpp)
        self.assertIn("bool defer_until_load_progress_closed()", cpp)
        self.assertIn('.def("defer_until_load_progress_closed", &Editor::defer_until_load_progress_closed)', cpp)
        self.assertIn("progress->Bind(wxEVT_DESTROY, &Editor::on_load_progress_destroy, this)", cpp)
        self.assertIn("timer.StartOnce(1)", cpp)
        self.assertIn("scheduled_callback_armed", cpp)
        initialize_start = cpp.index("void initialize(const KUA_HostApi* api")
        activate_start = cpp.index("void activate_input()", initialize_start)
        initialize_body = cpp[initialize_start:activate_start]
        self.assertNotIn("ui_canvas_input_subscribe", initialize_body)
        self.assertIn('send("scheduled", "")', cpp)
        self.assertIn('f"lint complete diagnostics={len(report[\'diagnostics\'])} "', extension)
        self.assertIn('_live_smoke_log("shutdown")', extension)
        self.assertIn("return overlay_state->visible_hit_count();", cpp)
        self.assertIn("std::size_t visible_hit_count() const noexcept", cpp)

    def test_native_overlay_draws_scoped_bounds_and_non_consuming_hover_callouts(self):
        cpp = (NATIVE / "clippy_ui.cpp").read_text(encoding="utf-8")
        extension = (NATIVE / "extension.py").read_text(encoding="utf-8")

        self.assertIn("#include <kicad_unstable_api/graphics_client.hpp>", cpp)
        self.assertNotIn("};\n\n\n{\nbool aui_contains_window", cpp)
        self.assertIn("editor.active_scope()", cpp)
        self.assertIn("scope->document_uuid != document_uuid", cpp)
        self.assertIn("scoped_sheet_path != scope->sheet_path", cpp)
        self.assertIn("if (!visible(diagnostic_index, *visible_indices))", cpp)
        self.assertLess(
            cpp.index("if (!visible(diagnostic_index, *visible_indices))"),
            cpp.index("if (scoped_sheet_path.empty() || scoped_sheet_path != scope->sheet_path)"),
        )
        self.assertNotIn(
            "!visible(diagnostic_index, *visible_indices) || mark[6] != scope->sheet_path",
            cpp,
        )
        self.assertIn("editor.bounds(item)", cpp)
        self.assertIn("editor.sheet_paths(root_uuid)", cpp)
        self.assertIn("left.size() < right.size()", cpp)
        self.assertIn("requested_sheet_path.empty() ? root_sheet_path : requested_sheet_path", cpp)
        self.assertIn("graphics.rectangle(*markings_overlay", cpp)
        self.assertIn("graphics.circle(*markings_overlay", cpp)
        self.assertIn("graphics.line(*markings_overlay", cpp)
        self.assertIn("graphics.bitmap_text(*tooltip_overlay", cpp)
        self.assertIn("event.world_x", cpp)
        self.assertIn("event.world_y", cpp)
        self.assertIn("graphics.screen_size(frame)", cpp)
        self.assertIn("std::clamp(event.canvas_x + 16", cpp)
        self.assertIn("world_units_per_pixel_x", cpp)
        self.assertIn("world_units_per_pixel_y", cpp)
        self.assertIn("glyph_width, glyph_height", cpp)
        self.assertIn("overlay_state->check_scope();", cpp)
        self.assertIn(
            "hit.area < best_area",
            (NATIVE / "overlay_hit_test.hpp").read_text(encoding="utf-8"),
        )
        self.assertIn("KUA_UI_CANVAS_POINTER_MOVE", cpp)
        self.assertIn("ui_canvas_input_subscribe", cpp)
        self.assertIn("ui_canvas_input_unsubscribe", cpp)
        self.assertIn("return 0;", cpp)
        self.assertIn("graphics.destroy_overlay(*tooltip_overlay)", cpp)
        self.assertIn("overlay_snapshot->refresh()", cpp)
        self.assertIn("overlay_state->check_scope()", cpp)
        self.assertIn("overlay_state->needs_scope_poll()", cpp)
        self.assertIn("timer.StartOnce(250)", cpp)
        self.assertIn("Redraw even when the same diagnostic", cpp)
        self.assertIn("has_related_coordinate = any(mark[9] and mark[10] for mark in diagnostic_marks)", extension)
        self.assertIn('diagnostic_marks.append', extension)
        self.assertNotIn("ui_canvas_query_unique_item_candidate", cpp)

    def test_native_overlay_scope_transitions_use_executable_decision_helper(self):
        cpp = (NATIVE / "clippy_ui.cpp").read_text(encoding="utf-8")
        header = (NATIVE / "overlay_scope.hpp").read_text(encoding="utf-8")
        test_source = (NATIVE / "tests" / "overlay_scope_test.cpp").read_text(encoding="utf-8")
        workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

        self.assertIn('#include "overlay_scope.hpp"', cpp)
        self.assertEqual(cpp.count("native_detail::overlay_scope_action("), 2)
        self.assertIn("OverlayScopeAction::clear", cpp)
        self.assertIn("OverlayScopeAction::rebuild", cpp)
        self.assertIn("drawn_sheet_path != active_sheet_path", header)
        self.assertIn("active_document_uuid != root_document_uuid", header)
        self.assertIn("second_child", test_source)
        self.assertIn("other-document", test_source)
        self.assertIn("OverlayScopeAction::keep", test_source)
        self.assertIn("OverlayScopeAction::clear", test_source)
        self.assertIn("OverlayScopeAction::rebuild", test_source)
        self.assertIn("overlay_scope_test.cpp", workflow)
        self.assertIn("Test native overlay sheet-scope transitions", workflow)
        self.assertIn(
            'c++ -std=c++17 -Wall -Wextra -Werror -I native native/tests/overlay_scope_test.cpp -o "$RUNNER_TEMP/overlay_scope_test"',
            workflow,
        )
        self.assertIn(
            '      - name: Build standalone CLI for live parity comparison\n'
            '        env:\n'
            '          RUSTUP_TOOLCHAIN: stable\n'
            '        run: |\n',
            workflow,
        )
        self.assertIn("overlay_state->check_scope();", cpp)
        self.assertIn("overlay_state->needs_scope_poll()", cpp)
        self.assertIn("timer.StartOnce(250)", cpp)

    def test_live_eeschema_sheet_switch_smoke_uses_real_gui_input(self):
        cpp = (NATIVE / "clippy_ui.cpp").read_text(encoding="utf-8")
        workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        driver = (ROOT / "scripts" / "drive_live_sheet_switch.py").read_text(encoding="utf-8")
        patcher = (ROOT / "scripts" / "patch_kua_live_sheet_switch.py").read_text(encoding="utf-8")
        fixture = (ROOT / "scripts" / "prepare_live_sheet_switch_fixture.py").read_text(encoding="utf-8")

        self.assertIn("KICAD_CLIPPY_LIVE_SCOPE_SMOKE", cpp)
        self.assertIn(
            "KICAD_CLIPPY_SCOPE|source=%s|action=%s|sheet_path=%s|overlay_marks=%zu",
            cpp,
        )
        self.assertEqual(cpp.count("log_live_scope_transition("), 5)
        self.assertIn("Run live Eeschema overlay sheet-switch smoke", workflow)
        self.assertIn('KICAD_CLIPPY_LIVE_SCOPE_SMOKE: "1"', workflow)
        self.assertIn("drive_live_sheet_switch.py", workflow)
        self.assertIn("--timeout 150", workflow)
        self.assertIn("clippy-live-sheet-switch-diagnostics", workflow)
        self.assertIn("ui_view_to_screen", patcher)
        self.assertIn("ClientToScreen", patcher)
        self.assertIn("GetPosition()", patcher)
        self.assertIn("GetSize()", patcher)
        self.assertNotIn("GetBodyBoundingBox()", patcher)
        self.assertIn("IsShownOnScreen()", patcher)
        self.assertIn("wait_for_visible_sheet_switch_frame", patcher)
        self.assertIn("smoke_timeout_seconds", patcher)
        self.assertIn("std::chrono::seconds(smoke_timeout_seconds)", patcher)
        self.assertIn('std::strcmp(sheet_switch_only, "1") == 0 ? 120 : 60', patcher)
        self.assertIn("KUA_SMOKE_SHEET_SWITCH_ONLY", patcher)
        self.assertEqual(patcher.count('os.environ.get("KUA_SMOKE_SHEET_SWITCH_ONLY") == "1"'), 1)
        self.assertIn("str(args.runner_python.absolute())", driver)
        self.assertIn('"--timeout", "180"', driver)
        self.assertNotIn("str(args.runner_python.resolve())", driver)
        self.assertIn("sheet-switch-target-ready", patcher)
        self.assertIn('"--minimal-output"', driver)
        self.assertIn("clippy_live_sheet_switch.kicad_sch", driver)
        self.assertNotIn("modal_properties_flat_smoke.kicad_sch", driver)
        self.assertNotIn("--fixture", driver)
        expected_kua_commit = next(
            line.split('"', 2)[1]
            for line in patcher.splitlines()
            if line.startswith("EXPECTED_KUA_COMMIT =")
        )
        workflow_kua_commit = next(
            line.split(":", 1)[1].strip()
            for line in workflow.splitlines()
            if line.strip().startswith("KUA_COMMIT:")
        )
        self.assertEqual(expected_kua_commit, workflow_kua_commit)
        self.assertIn("visible_window_ids()", driver)
        self.assertIn('"--class"', driver)
        self.assertIn('"visible Eeschema X11 window"', driver)
        self.assertIn("visible_window_snapshot()", driver)
        self.assertIn("alt+Up", driver)
        self.assertIn("xdotool", driver)
        self.assertIn("overlay_marks", driver)
        self.assertIn("CLIPPY_LIVE_SHEET_SWITCH_FLOATING_LABEL", fixture)
        self.assertIn("prepare_live_sheet_switch_fixture.py", workflow)

    def test_native_overlay_hover_hit_selection_is_deterministic(self):
        cpp = (NATIVE / "clippy_ui.cpp").read_text(encoding="utf-8")
        header = (NATIVE / "overlay_hit_test.hpp").read_text(encoding="utf-8")
        test_source = (NATIVE / "tests" / "overlay_hit_test_test.cpp").read_text(encoding="utf-8")
        workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

        self.assertIn('#include "overlay_hit_test.hpp"', cpp)
        self.assertIn("best_overlay_hit(hits, x, y)", cpp)
        self.assertIn("smallest diagnostic hit box", header)
        self.assertIn("diagnostic_index < best_diagnostic", header)
        self.assertIn("best_overlay_hit(hits, 3.0, 3.0) == std::size_t{2}", test_source)
        self.assertIn("quiet_NaN()", test_source)
        self.assertIn("Test deterministic native overlay hover hit selection", workflow)

    def test_native_overlay_uses_eeschema_world_units_for_points_and_dimensions(self):
        cpp = (NATIVE / "clippy_ui.cpp").read_text(encoding="utf-8")

        # KUA exposes the active editor's native world IU. The schematic scale
        # is 10,000 IU/mm, whereas PCBNew uses 1,000,000 IU/mm.
        self.assertIn("constexpr double millimetres_to_iu = 10000.0;", cpp)
        self.assertIn("constexpr double margin = 0.18 * millimetres_to_iu;", cpp)
        self.assertIn("constexpr double marker_radius = 0.14 * millimetres_to_iu;", cpp)
        self.assertIn("constexpr double marker_half_length = 0.22 * millimetres_to_iu;", cpp)
        self.assertIn("constexpr double line_width = 0.062 * millimetres_to_iu;", cpp)
        self.assertIn("*x_mm * millimetres_to_iu", cpp)
        self.assertIn("*y_mm * millimetres_to_iu", cpp)

    def test_kua_root_schematic_path_is_used_for_lint_requests(self):
        cpp = (NATIVE / "clippy_ui.cpp").read_text(encoding="utf-8")
        extension = (NATIVE / "extension.py").read_text(encoding="utf-8")

        self.assertIn(".root_schematic_path()", cpp)
        self.assertIn('.def("root_schematic_path"', cpp)
        self.assertIn('_ui.root_schematic_path()', extension)
        self.assertIn('_ui.root_schematic_path() != snapshot["path"]', extension)

    def test_diagnostics_ui_filters_by_severity_and_search_without_editor_capture(self):
        cpp = (NATIVE / "clippy_ui.cpp").read_text(encoding="utf-8")

        self.assertIn("#include <wx/choice.h>", cpp)
        self.assertIn("#include <wx/srchctrl.h>", cpp)
        self.assertIn("SetDescriptiveText(\"Search diagnostics\")", cpp)
        self.assertIn('"All severities"', cpp)
        self.assertIn("GetStringSelection()", cpp)
        self.assertIn("GetValue().Lower()", cpp)
        self.assertIn("wxEVT_TEXT", cpp)
        self.assertIn("wxEVT_CHOICE", cpp)
        self.assertIn("report_visible_indices", cpp)
        self.assertIn("No diagnostics match the current filters.", cpp)
        self.assertIn("No diagnostics reported.", cpp)

        filter_start = cpp.index("apply_report_filter = [")
        filter_end = cpp.index("search->Bind(wxEVT_TEXT", filter_start)
        filter_binding = cpp[filter_start:filter_end]
        self.assertIn("rows_weak", filter_binding)
        self.assertIn("details_snapshot", filter_binding)
        self.assertNotIn("[this]", filter_binding)

        selection_start = cpp.index("list->Bind(wxEVT_LIST_ITEM_SELECTED")
        selection_end = cpp.index("});", selection_start)
        selection_binding = cpp[selection_start:selection_end]
        self.assertIn("visible_snapshot", selection_binding)
        self.assertNotIn("[this]", selection_binding)


if __name__ == "__main__":
    unittest.main()
