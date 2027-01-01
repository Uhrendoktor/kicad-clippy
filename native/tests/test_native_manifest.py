"""Static packaging and UI-boundary checks for the native extension."""

from __future__ import annotations

import ast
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

    def test_native_build_pins_kua_and_declares_the_worker(self):
        cmake = (NATIVE / "CMakeLists.txt").read_text(encoding="utf-8")

        self.assertRegex(cmake, r'GIT_TAG \$\{KUA_PINNED_COMMIT\}')
        self.assertRegex(cmake, r'set\(KUA_PINNED_COMMIT "[0-9a-f]{40}"\)')
        self.assertIn("ENTRY extension.py", cmake)
        self.assertIn("BINDINGS clippy_ui.cpp", cmake)
        self.assertNotIn("WORKER lint_worker.py", cmake)
        self.assertIn("add_library(kicad_clippy_rust_ffi STATIC IMPORTED GLOBAL)", cmake)
        self.assertIn("ffi/Cargo.toml", cmake)
        self.assertIn("PYPROJECT pyproject.toml", cmake)
        self.assertIn("KUA_WX_BUILD_CONFIG", cmake)
        self.assertTrue((NATIVE / "uv.lock").is_file())
        # CMake separates the executable from its arguments across tokens/lines.
        self.assertIn("build --release --locked", cmake)

    def test_python_runtime_has_no_visual_toolkit_imports(self):
        forbidden = {"tkinter", "wx", "wxPython", "gi"}
        for path in (NATIVE / "extension.py", NATIVE / "lint_worker.py"):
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
        self.assertIn(
            "[detail_weak, details_snapshot, visible_snapshot, navigation_snapshot,", selection_binding
        )
        self.assertIn("related_choice_weak, focus_related_weak]", selection_binding)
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
        self.assertIn("_ui.set_busy(True)", extension)
        self.assertIn("_ui.set_busy(bool(pending))", extension)

    def test_related_item_navigation_revalidates_exact_active_scope_without_editor_capture(self):
        cpp = (NATIVE / "clippy_ui.cpp").read_text(encoding="utf-8")
        extension = (NATIVE / "extension.py").read_text(encoding="utf-8")

        self.assertIn("#include <kicad_unstable_api/editor_client.hpp>", cpp)
        self.assertIn("const auto active_scope = editor.active_scope()", cpp)
        self.assertIn("active_scope->document_uuid != *document_uuid_snapshot", cpp)
        self.assertIn("active_scope->sheet_path != target[2]", cpp)
        self.assertIn("editor.set_selected(item, true)", cpp)
        self.assertIn("editor.focus(item, 0.2)", cpp)
        self.assertIn("Open the diagnostic's exact sheet", cpp)
        self.assertIn("report_navigation", cpp)
        self.assertIn("diagnostic_navigation.append([description, uuid, sheet_path])", extension)

        focus_start = cpp.index("focus_related->Bind(wxEVT_BUTTON")
        focus_end = cpp.index("});", focus_start)
        focus_binding = cpp[focus_start:focus_end]
        self.assertNotIn("[this]", focus_binding)
        self.assertIn("frame_weak", focus_binding)
        self.assertIn("visible_snapshot", focus_binding)
        self.assertIn("navigation_snapshot", focus_binding)

    def test_diagnostics_ui_filters_by_severity_and_search_without_editor_capture(self):
        cpp = (NATIVE / "clippy_ui.cpp").read_text(encoding="utf-8")

        self.assertIn("#include <wx/choice.h>", cpp)
        self.assertIn("#include <wx/searchctrl.h>", cpp)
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
