"""Lifecycle identity and Rust-library hand-off tests for the KUA-native extension."""

from __future__ import annotations

import importlib
import json
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
from pathlib import Path
from types import SimpleNamespace

NATIVE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(NATIVE))

# The host-provided KUA module exists only inside KiCad.
_fake_kua = types.ModuleType("kua")
_fake_kua.EditorKind = SimpleNamespace(schematic="schematic")
_fake_kua.current_editor = None
sys.modules["kua"] = _fake_kua
extension = importlib.import_module("extension")


class FakeEditor:
    def __init__(self):
        self._modified = False
        self._uuid = "root-document-uuid"
        self._sheet_path = "/root/child-sheet"

    def kind(self):
        return _fake_kua.EditorKind.schematic

    def modified(self):
        return self._modified

    def document_uuid(self):
        return self._uuid

    def sheet_path(self):
        return self._sheet_path


class FakeUi:
    def __init__(self, root_path: Path):
        self._root_path = str(root_path)
        self.status_text = None
        self.started_requests = []
        self.rendered_reports = []
        self.notifications = []
        self.closed = False
        self.canvas_input_activations = 0
        self.scheduled = []

    def activate_canvas_input(self):
        self.canvas_input_activations += 1

    def defer_until_load_progress_closed(self):
        return False

    def schedule(self, milliseconds):
        self.scheduled.append(milliseconds)

    def root_schematic_path(self):
        return self._root_path

    def start_lint(self, request_json):
        self.started_requests.append(request_json)

    def status(self, value):
        self.status_text = value

    def render_report(self, summary, rows, details, document_uuid, marks):
        self.rendered_reports.append((summary, rows, details, document_uuid, marks))

    def notify(self, message, error):
        self.notifications.append((message, error))

    def close(self):
        self.closed = True


class FakeNative:
    def __init__(self, ui):
        self.ui = ui

    def Editor(self, callback):
        return self.ui


class ExtensionIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="clippy-extension-test-")
        self.root_schematic = Path(self.temp.name) / "root.kicad_sch"
        self.child_schematic = Path(self.temp.name) / "child.kicad_sch"
        self.root_schematic.write_text("(kicad_sch (version 20250114))\\n", encoding="utf-8")
        self.child_schematic.write_text("(kicad_sch (version 20250114) (child))\\n", encoding="utf-8")
        self.editor = FakeEditor()
        self.ui = FakeUi(self.root_schematic)
        extension.kua.current_editor = self.editor
        extension._native = object()
        extension._ui = self.ui
        extension._active_lint = None

    def tearDown(self):
        extension._active_lint = None
        extension._ui = None
        extension._native = None
        extension._live_smoke_retry_attempts = 0
        extension._live_smoke_waiting_for_load_progress = False
        extension.kua.current_editor = None
        self.temp.cleanup()

    def test_normal_editor_activates_canvas_input_immediately(self):
        extension._native = FakeNative(self.ui)

        with patch.dict(extension.os.environ, {extension._LIVE_SMOKE_ENV: "0"}):
            with patch.object(extension, "_live_smoke_log"):
                extension.on_editor_created()

        self.assertEqual(self.ui.canvas_input_activations, 1)

    def test_live_editor_waits_for_kua_ui_marker_before_activating_canvas_input(self):
        log_path = Path(self.temp.name) / "kua-smoke.log"
        log_path.write_text("extension initialized\\n", encoding="utf-8")
        extension._native = FakeNative(self.ui)

        with patch.dict(extension.os.environ, {
            extension._LIVE_SMOKE_ENV: "1",
            "KUA_SMOKE_LOG": str(log_path),
        }):
            with patch.object(extension, "_live_smoke_log"):
                extension.on_editor_created()

        self.assertEqual(self.ui.canvas_input_activations, 0)
        self.assertEqual(self.ui.started_requests, [])
        self.assertEqual(self.ui.scheduled, [1000])

    def test_live_editor_activates_canvas_input_after_kua_ui_marker(self):
        log_path = Path(self.temp.name) / "kua-smoke.log"
        log_path.write_text("native-ui-ready|editor=1|\\n", encoding="utf-8")
        extension._native = FakeNative(self.ui)

        with patch.dict(extension.os.environ, {
            extension._LIVE_SMOKE_ENV: "1",
            "KUA_SMOKE_LOG": str(log_path),
        }):
            with patch.object(extension, "_live_smoke_log"):
                extension.on_editor_created()

        self.assertEqual(self.ui.canvas_input_activations, 1)
        self.assertEqual(len(self.ui.started_requests), 1)
        self.assertEqual(json.loads(self.ui.started_requests[0]), {
            "schematic": str(self.root_schematic),
            "skip_erc": True,
        })

    def test_start_lint_uses_root_path_not_active_child_screen_path(self):
        extension._start_lint()

        self.assertEqual(len(self.ui.started_requests), 1)
        request = json.loads(self.ui.started_requests[0])
        self.assertEqual(request, {"schematic": str(self.root_schematic), "skip_erc": False})
        self.assertEqual(extension._active_lint["path"], str(self.root_schematic))
        self.assertEqual(extension._active_lint["document_uuid"], "root-document-uuid")
        self.assertEqual(extension._active_lint["sheet_path"], "/root/child-sheet")
        self.assertEqual(extension._active_lint["source_size"], self.root_schematic.stat().st_size)
        self.assertEqual(
            extension._active_lint["source_mtime_ns"], self.root_schematic.stat().st_mtime_ns
        )

    def test_native_lint_options_map_to_canonical_rust_request(self):
        options = {
            "skip_erc": True,
            "strict": True,
            "kicad_cli": "kicad-cli-nightly",
            "project": str(Path(self.temp.name) / 'project "A".kicad_pro'),
            "profile": str(Path(self.temp.name) / "intent.json"),
            "policy": str(Path(self.temp.name) / "clippy.toml"),
            "board": str(Path(self.temp.name) / "board.kicad_pcb"),
        }

        extension._start_lint(json.dumps(options))

        request = json.loads(self.ui.started_requests[0])
        self.assertEqual(request, {
            "schematic": str(self.root_schematic),
            "skip_erc": True,
            "strict": True,
            "kicad_cli": "kicad-cli-nightly",
            "project": options["project"],
            "profile": options["profile"],
            "policy": options["policy"],
            "board": options["board"],
        })

    def test_empty_optional_lint_options_are_omitted(self):
        extension._start_lint(json.dumps({
            "skip_erc": False,
            "strict": False,
            "project": "",
            "profile": None,
            "policy": "   ",
            "board": "",
            "kicad_cli": "",
        }))

        self.assertEqual(json.loads(self.ui.started_requests[0]), {
            "schematic": str(self.root_schematic),
            "skip_erc": False,
        })

    def test_strict_and_board_lint_options_require_profile(self):
        for options in ({"strict": True}, {"board": "board.kicad_pcb"}):
            with self.subTest(options=options):
                with self.assertRaisesRegex(ValueError, "component-intent profile"):
                    extension._start_lint(json.dumps(options))
                self.assertEqual(self.ui.started_requests, [])
                self.assertIsNone(extension._active_lint)

    def test_invalid_native_lint_options_are_rejected_before_start(self):
        for options, message in (
            ({"skip_erc": "true"}, "skip_erc must be a boolean"),
            ({"strict": 1}, "strict must be a boolean"),
            ({"unknown": True}, "Unknown KiCad Clippy option"),
        ):
            with self.subTest(options=options):
                with self.assertRaisesRegex(ValueError, message):
                    extension._start_lint(json.dumps(options))
                self.assertEqual(self.ui.started_requests, [])
                self.assertIsNone(extension._active_lint)

    def test_start_lint_rejects_unsaved_document(self):
        self.editor._modified = True

        with self.assertRaisesRegex(ValueError, "unsaved changes"):
            extension._start_lint()

        self.assertEqual(self.ui.started_requests, [])
        self.assertIsNone(extension._active_lint)

    def test_start_lint_requires_existing_root_schematic(self):
        self.ui._root_path = str(Path(self.temp.name) / "missing.kicad_sch")

        with self.assertRaisesRegex(ValueError, "existing absolute root"):
            extension._start_lint()

        self.assertEqual(self.ui.started_requests, [])
        self.assertIsNone(extension._active_lint)

    def test_start_lint_requires_root_document_uuid(self):
        self.editor._uuid = ""

        with self.assertRaisesRegex(RuntimeError, "root schematic document UUID"):
            extension._start_lint()

        self.assertEqual(self.ui.started_requests, [])
        self.assertIsNone(extension._active_lint)

    def test_start_lint_prevents_concurrent_rust_jobs(self):
        extension._start_lint()

        with self.assertRaisesRegex(RuntimeError, "already linting"):
            extension._start_lint()

        self.assertEqual(len(self.ui.started_requests), 1)

    def test_same_document_accepts_unchanged_unmodified_root_snapshot(self):
        extension._start_lint()

        self.assertTrue(extension._same_document(extension._active_lint))

    def test_same_document_rejects_unsaved_edits(self):
        extension._start_lint()
        snapshot = extension._active_lint
        self.editor._modified = True

        self.assertFalse(extension._same_document(snapshot))

    def test_same_document_rejects_new_root_document(self):
        extension._start_lint()
        snapshot = extension._active_lint
        self.editor._uuid = "different-root-document"

        self.assertFalse(extension._same_document(snapshot))

    def test_same_document_rejects_different_root_path(self):
        extension._start_lint()
        snapshot = extension._active_lint
        self.ui._root_path = str(self.child_schematic)

        self.assertFalse(extension._same_document(snapshot))

    def test_same_document_rejects_source_saved_again_during_lint(self):
        extension._start_lint()
        snapshot = extension._active_lint
        self.root_schematic.write_text(
            "(kicad_sch (version 20250114) (uuid changed))\\n", encoding="utf-8"
        )

        self.assertFalse(extension._same_document(snapshot))

    @staticmethod
    def _report():
        return {
            "schema_version": "1",
            "summary": {"errors": 1, "warnings": 0, "notes": 1, "excluded": 0},
            "diagnostics": [
                {
                    "code": "ERC/RELATED",
                    "severity": "error",
                    "message": "related-item fixture",
                    "explanation": "A pin is not connected.",
                    "help": "Connect the wire to the pin.",
                    "sheet_path": "/root/child-sheet",
                    "schematic_location": {"x_mm": 4.5, "y_mm": 8.25},
                    "related": [
                        {
                            "description": "Pin",
                            "uuid": "related-item-uuid",
                            "location": {"x_mm": 4.5, "y_mm": 8.25},
                        }
                    ],
                },
                {
                    "code": "SCH010",
                    "severity": "note",
                    "message": "point-only fixture",
                    "sheet_path": "/root/child-sheet",
                    "schematic_location": {"x_mm": 10.0, "y_mm": 20.0},
                    "related": [],
                },
            ],
        }

    def test_utf8_source_byte_spans_show_code_point_line_and_column(self):
        source_text = "α\nβx\nz"
        source_bytes = source_text.encode("utf-8")
        self.root_schematic.write_bytes(source_bytes)
        report = self._report()
        report["schematic"] = str(self.root_schematic)
        diagnostic = report["diagnostics"][0]
        diagnostic["source"] = str(self.root_schematic)
        diagnostic["span"] = {
            "start": len("α\nβ".encode("utf-8")),
            "end": len("α\nβx".encode("utf-8")),
        }

        _, _, details, _ = extension._format_report(
            report,
            root_source_path=str(self.root_schematic),
            root_source_bytes=source_bytes,
        )

        self.assertIn("Source span (half-open UTF-8 byte offsets): [5, 6)", details[0])
        self.assertIn(
            "Source position (1-based line:Unicode-code-point column): 2:2 to 2:3",
            details[0],
        )

    def test_utf8_source_mid_character_byte_offset_keeps_bytes_without_fake_column(self):
        source_bytes = "αx".encode("utf-8")
        self.root_schematic.write_bytes(source_bytes)
        report = self._report()
        report["schematic"] = str(self.root_schematic)
        diagnostic = report["diagnostics"][0]
        diagnostic["span"] = {"start": 1, "end": 2}

        _, _, details, _ = extension._format_report(
            report,
            root_source_path=str(self.root_schematic),
            root_source_bytes=source_bytes,
        )

        self.assertIn("Source span (half-open UTF-8 byte offsets): [1, 2)", details[0])
        self.assertNotIn("Source position (1-based line:Unicode-code-point column)", details[0])

    def test_source_position_is_not_inferred_for_a_different_source_file(self):
        source_bytes = "αx".encode("utf-8")
        self.root_schematic.write_bytes(source_bytes)
        report = self._report()
        report["schematic"] = str(self.root_schematic)
        report["diagnostics"][0]["source"] = str(self.child_schematic)
        report["diagnostics"][0]["span"] = {"start": 2, "end": 3}

        _, _, details, _ = extension._format_report(
            report,
            root_source_path=str(self.root_schematic),
            root_source_bytes=source_bytes,
        )

        self.assertIn("Source span (half-open UTF-8 byte offsets): [2, 3)", details[0])
        self.assertNotIn("Source position (1-based line:Unicode-code-point column)", details[0])

    def test_rust_library_result_is_validated_and_rendered(self):
        extension._start_lint()
        response = json.dumps({"ok": True, "exit_code": 1, "report": self._report()})

        extension.on_command("lint_complete", response)

        self.assertEqual(len(self.ui.rendered_reports), 1)
        rendered = self.ui.rendered_reports[0]
        self.assertIn("1 error(s)", rendered[0])
        self.assertEqual(rendered[1][0], [
            "ERROR", "ERC/RELATED", "related-item fixture", "/root/child-sheet", "No"
        ])
        self.assertEqual(rendered[3], "root-document-uuid")
        self.assertEqual(len(rendered[4]), 2)
        self.assertEqual(rendered[4][0], [
            "0", "ERROR", "ERC/RELATED", "related-item fixture",
            "A pin is not connected.", "Connect the wire to the pin.",
            "/root/child-sheet", "0", "related-item-uuid", "4.5", "8.25", "Pin",
        ])
        self.assertEqual(rendered[4][1][0:2], ["1", "NOTE"])
        self.assertIsNone(extension._active_lint)
        self.assertEqual(self.ui.notifications, [])

    def test_live_smoke_report_is_persisted_for_cli_parity(self):
        report = self._report()
        report_path = Path(self.temp.name) / "nested" / "eeschema-report.json"

        with patch.dict(extension.os.environ, {
            extension._LIVE_SMOKE_ENV: "1",
            extension._LIVE_REPORT_PATH_ENV: str(report_path),
        }):
            extension._persist_live_smoke_report(report)

        self.assertEqual(json.loads(report_path.read_text(encoding="utf-8")), report)
        self.assertFalse(report_path.with_name(f"{report_path.name}.tmp").exists())

    def test_live_smoke_report_is_not_persisted_when_disabled(self):
        report_path = Path(self.temp.name) / "disabled-report.json"

        with patch.dict(extension.os.environ, {
            extension._LIVE_SMOKE_ENV: "0",
            extension._LIVE_REPORT_PATH_ENV: str(report_path),
        }):
            extension._persist_live_smoke_report(self._report())

        self.assertFalse(report_path.exists())

    def test_late_rust_result_is_discarded_after_document_changes(self):
        extension._start_lint()
        self.editor._uuid = "another-document"
        extension.on_command(
            "lint_complete", json.dumps({"ok": True, "exit_code": 0, "report": self._report()})
        )

        self.assertEqual(self.ui.rendered_reports, [])
        self.assertIsNone(extension._active_lint)

    def test_rust_library_error_envelope_is_displayed(self):
        extension._start_lint()

        extension.on_command(
            "lint_complete", json.dumps({"ok": False, "error": "fixture FFI failure"})
        )

        self.assertEqual(self.ui.notifications, [("fixture FFI failure", True)])
        self.assertIsNone(extension._active_lint)

    def test_malformed_rust_library_response_is_displayed(self):
        extension._start_lint()

        extension.on_command("lint_complete", "{not-json")

        self.assertEqual(len(self.ui.notifications), 1)
        self.assertIsNone(extension._active_lint)

    def test_editor_reset_invalidates_pending_rust_result_and_ui(self):
        extension._start_lint()

        extension.on_editor_reset()

        self.assertTrue(self.ui.closed)
        self.assertIsNone(extension._ui)
        self.assertIsNone(extension._active_lint)

    def test_related_uuid_without_location_falls_back_to_diagnostic_point(self):
        diagnostic = self._report()["diagnostics"][0]
        diagnostic["related"][0].pop("location")
        report = {
            "schema_version": "1",
            "summary": {"errors": 1, "warnings": 0, "notes": 0, "excluded": 0},
            "diagnostics": [diagnostic],
        }

        _, _, _, marks = extension._format_report(report)

        self.assertEqual(len(marks), 2)
        self.assertEqual(marks[0][8], "related-item-uuid")
        self.assertEqual(marks[0][9:11], ["", ""])
        self.assertEqual(marks[1], [
            "0", "ERROR", "ERC/RELATED", "related-item fixture",
            "A pin is not connected.", "Connect the wire to the pin.",
            "/root/child-sheet", "0", "", "4.5", "8.25", "",
        ])

    def test_format_report_does_not_invent_sheet_scope(self):
        report = self._report()
        report["diagnostics"][0].pop("sheet_path")
        report["diagnostics"][0]["related"][0]["location"] = {"x_mm": 1.0, "y_mm": 2.0}

        _, _, _, marks = extension._format_report(report)

        self.assertEqual(marks, [
            [
                "0", "ERROR", "ERC/RELATED", "related-item fixture",
                "A pin is not connected.", "Connect the wire to the pin.", "",
                "0", "related-item-uuid", "1", "2", "Pin",
            ],
            [
                "1", "NOTE", "SCH010", "point-only fixture", "", "", "/root/child-sheet",
                "0", "", "10", "20", "",
            ],
        ])


if __name__ == "__main__":
    unittest.main()
