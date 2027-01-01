"""Lifecycle identity tests for the KUA-native extension entry."""

from __future__ import annotations

import importlib
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace

NATIVE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(NATIVE))


# The host-provided KUA module exists only inside KiCad. Keep these tests
# portable by substituting the tiny portion used by the extension entry.
_fake_kua = types.ModuleType("kua")
_fake_kua.EditorKind = SimpleNamespace(schematic="schematic")
_fake_kua.current_editor = None
sys.modules["kua"] = _fake_kua
extension = importlib.import_module("extension")


class FakeEditor:
    def __init__(self, path: Path):
        self._path = str(path)
        self._modified = False
        self._uuid = "root-document-uuid"
        self._sheet_path = "/root/child-sheet"
        self._selection = [SimpleNamespace(uuid="selected-item-uuid")]

    def kind(self):
        return _fake_kua.EditorKind.schematic

    def path(self):
        return self._path

    def modified(self):
        return self._modified

    def document_uuid(self):
        return self._uuid

    def sheet_path(self):
        return self._sheet_path

    def selection(self):
        return list(self._selection)


class FakeNative:
    def __init__(self):
        self.arguments = None

    def launch_worker(self, arguments):
        self.arguments = list(arguments)
        return 1234


class FakeUi:
    def __init__(self):
        self.status_text = None
        self.scheduled = []
        self.busy_states = []
        self.rendered_reports = []
        self.notifications = []
        self.closed = False

    def status(self, value):
        self.status_text = value

    def schedule(self, milliseconds):
        self.scheduled.append(milliseconds)

    def set_busy(self, value):
        self.busy_states.append(value)

    def render_report(self, summary, rows, details, document_uuid, navigation):
        self.rendered_reports.append((summary, rows, details, document_uuid, navigation))

    def notify(self, message, error):
        self.notifications.append((message, error))

    def close(self):
        self.closed = True


class ExtensionIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="clippy-extension-test-")
        self.schematic = Path(self.temp.name) / "fixture.kicad_sch"
        self.schematic.write_text("(kicad_sch (version 20250114))\n", encoding="utf-8")
        self.editor = FakeEditor(self.schematic)
        self.native = FakeNative()
        self.ui = FakeUi()
        extension.kua.current_editor = self.editor
        extension._native = self.native
        extension._ui = self.ui
        extension._workers.clear()

    def tearDown(self):
        for worker in extension._workers:
            worker["directory"].cleanup()
        extension._workers.clear()
        extension._ui = None
        extension._native = None
        extension.kua.current_editor = None
        self.temp.cleanup()

    def test_start_lint_copies_root_sheet_and_selection_identity(self):
        extension._start_lint()

        self.assertEqual(len(extension._workers), 1)
        worker = extension._workers[0]
        self.assertEqual(worker["document_uuid"], "root-document-uuid")
        self.assertEqual(worker["sheet_path"], "/root/child-sheet")
        self.assertEqual(worker["selection_uuids"], ("selected-item-uuid",))
        self.assertEqual(worker["source_size"], self.schematic.stat().st_size)
        self.assertEqual(worker["source_mtime_ns"], self.schematic.stat().st_mtime_ns)
        self.assertEqual(worker["pid"], 1234)
        self.assertEqual(self.native.arguments[0], "lint")
        self.assertEqual(self.native.arguments[1], str(self.schematic))
        self.assertEqual(self.ui.scheduled, [100])
        self.assertEqual(self.ui.busy_states, [True])

    def test_worker_progress_state_stops_after_result_is_consumed(self):
        extension._start_lint()
        worker = extension._workers[0]
        report = {
            "schema_version": "1",
            "summary": {"errors": 0, "warnings": 0, "notes": 0, "excluded": 0},
            "diagnostics": [
                {
                    "code": "ERC/RELATED",
                    "severity": "note",
                    "message": "related-item fixture",
                    "sheet_path": "/root/child-sheet",
                    "related": [{"description": "Pin", "uuid": "related-item-uuid"}],
                }
            ],
        }
        worker["result_file"].write_text(
            json.dumps({"ok": True, "exit_code": 0, "report": report}),
            encoding="utf-8",
        )
        worker_directory = Path(worker["directory"].name)

        extension._poll_workers()

        self.assertEqual(self.ui.busy_states, [True, False])
        self.assertEqual(len(self.ui.rendered_reports), 1)
        self.assertEqual(self.ui.rendered_reports[0][1], [
            ["NOTE", "ERC/RELATED", "related-item fixture", "/root/child-sheet", "No"]
        ])
        self.assertEqual(self.ui.rendered_reports[0][3], "root-document-uuid")
        self.assertEqual(
            self.ui.rendered_reports[0][4],
            [[["Pin", "related-item-uuid", "/root/child-sheet"]]],
        )
        self.assertEqual(extension._workers, [])
        self.assertFalse(worker_directory.exists())
        self.assertEqual(self.ui.notifications, [])

    def test_same_document_accepts_unchanged_unmodified_snapshot(self):
        extension._start_lint()

        self.assertTrue(extension._same_document(extension._workers[0]))

    def test_same_document_rejects_unsaved_edits(self):
        extension._start_lint()
        self.editor._modified = True

        self.assertFalse(extension._same_document(extension._workers[0]))

    def test_same_document_rejects_a_new_root_document(self):
        extension._start_lint()
        self.editor._uuid = "different-root-document"

        self.assertFalse(extension._same_document(extension._workers[0]))

    def test_same_document_rejects_a_different_open_file(self):
        extension._start_lint()
        self.editor._path = str(Path(self.temp.name) / "other.kicad_sch")

        self.assertFalse(extension._same_document(extension._workers[0]))

    def test_same_document_rejects_a_file_saved_again_during_lint(self):
        extension._start_lint()
        self.schematic.write_text("(kicad_sch (version 20250114) (uuid changed))\n", encoding="utf-8")

        self.assertFalse(extension._same_document(extension._workers[0]))

    def test_start_lint_requires_a_root_document_uuid(self):
        self.editor._uuid = ""

        with self.assertRaisesRegex(RuntimeError, "root schematic document UUID"):
            extension._start_lint()

        self.assertEqual(self.native.arguments, None)
        self.assertEqual(extension._workers, [])


    def test_editor_reset_cleans_pending_worker_directory_and_ui(self):
        extension._start_lint()
        worker_directory = Path(extension._workers[0]["directory"].name)

        self.assertTrue(worker_directory.is_dir())
        self.assertEqual(len(extension._workers), 1)

        extension.on_editor_reset()

        self.assertTrue(self.ui.closed)
        self.assertIsNone(extension._ui)
        self.assertEqual(extension._workers, [])
        self.assertFalse(worker_directory.exists())

    def test_format_report_only_offers_related_items_with_uuid_and_sheet_scope(self):
        report = {
            "summary": {"errors": 0, "warnings": 0, "notes": 1, "excluded": 0},
            "diagnostics": [
                {
                    "code": "SCH010",
                    "severity": "note",
                    "message": "informational finding",
                    "sheet_path": "/root/child",
                    "related": [
                        {"description": "Pin", "uuid": "pin-uuid"},
                        {"description": "Wire", "uuid": None},
                        {"description": "Label", "uuid": ""},
                    ],
                },
                {
                    "code": "SCH011",
                    "severity": "note",
                    "message": "root-scope diagnostic",
                    "related": [{"description": "No sheet", "uuid": "orphan-uuid"}],
                },
            ],
        }

        _, _, _, navigation = extension._format_report(report)

        self.assertEqual(navigation, [[["Pin", "pin-uuid", "/root/child"]], []])

    def test_format_report_retains_full_diagnostic_context_and_byte_spans(self):
        report = {
            "summary": {"errors": 1, "warnings": 0, "notes": 1, "excluded": 0},
            "diagnostics": [
                {
                    "code": "SCH001",
                    "severity": "error",
                    "message": "wire is not orthogonal",
                    "explanation": "A schematic wire must be horizontal or vertical.",
                    "help": "Rotate or redraw the wire.",
                    "source": "fixture.kicad_sch",
                    "span": {"start": 12, "end": 23},
                    "sheet_path": "/root/child-sheet",
                    "schematic_location": {"x_mm": 4.5, "y_mm": 8.25},
                    "related": [
                        {
                            "description": "Wire",
                            "uuid": "wire-item-uuid",
                            "location": {"x_mm": 4.5, "y_mm": 8.25},
                        }
                    ],
                    "excluded": True,
                }
            ],
        }

        summary, rows, details, navigation = extension._format_report(report)

        self.assertIn("1 error(s)", summary)
        self.assertEqual(rows[0], [
            "ERROR", "SCH001", "wire is not orthogonal", "/root/child-sheet", "Yes"
        ])
        self.assertIn("Explanation:", details[0])
        self.assertIn("Suggested help:", details[0])
        self.assertIn("Source span (half-open UTF-8 byte offsets): [12, 23)", details[0])
        self.assertIn("Schematic location: X 4.5 mm, Y 8.25 mm", details[0])
        self.assertIn("wire-item-uuid", details[0])
        self.assertIn("marked excluded", details[0])
        self.assertEqual(navigation, [[["Wire", "wire-item-uuid", "/root/child-sheet"]]])

if __name__ == "__main__":
    unittest.main()
