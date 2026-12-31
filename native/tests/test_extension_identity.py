"""Lifecycle identity tests for the KUA-native extension entry."""

from __future__ import annotations

import importlib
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

    def status(self, value):
        self.status_text = value

    def schedule(self, milliseconds):
        self.scheduled.append(milliseconds)

    def close(self):
        pass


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


if __name__ == "__main__":
    unittest.main()
