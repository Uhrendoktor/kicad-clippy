"""Regression tests for the pinned KUA live sheet-switch instrumentation."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class LiveSheetSwitchPatcherTests(unittest.TestCase):
    def test_patcher_uses_a_minimal_read_only_kua_readiness_probe(self):
        patcher = (ROOT / "scripts" / "patch_kua_live_sheet_switch.py").read_text(
            encoding="utf-8"
        )

        self.assertIn("run_sheet_switch_smoke_now(context);", patcher)
        self.assertIn("ui_schematic_get_root_path", patcher)
        self.assertIn("ui_schematic_get_sheet_path_count", patcher)
        self.assertIn("ui_schematic_get_sheet_path_at", patcher)
        self.assertIn("ui_schematic_get_current_sheet_path", patcher)
        self.assertIn("ui_view_to_screen", patcher)
        self.assertIn("overlay_destroy", patcher)
        self.assertIn('record("sheet-switch-target-ready"', patcher)
        self.assertIn('record("native-ui-ready"', patcher)
        self.assertIn("OfType(SCH_SHEET_T)", patcher)
        self.assertIn("install_specs[:1]", patcher)
        self.assertIn("smoke_timeout_seconds", patcher)
        self.assertIn('std::strcmp(sheet_switch_only, "1") == 0 ? 120 : 60', patcher)

    def test_minimal_fixture_has_one_root_label_and_one_exact_child_instance(self):
        script = ROOT / "scripts" / "prepare_live_sheet_switch_fixture.py"
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            schematic = directory / "clippy_live_sheet_switch.kicad_sch"
            command = [sys.executable, str(script), "--minimal-output", str(schematic)]

            for _ in range(2):
                subprocess.run(command, check=True, capture_output=True, text=True)

            root = schematic.read_text(encoding="utf-8")
            child = (directory / "clippy_live_sheet_switch_child.kicad_sch").read_text(encoding="utf-8")
            self.assertEqual(root.count('label "CLIPPY_LIVE_SMOKE_FLOATING_LABEL"'), 1)
            self.assertEqual(
                root.count('property "Sheetfile" "clippy_live_sheet_switch_child.kicad_sch"'),
                1,
            )
            self.assertIn('(uuid "776ab682-a66a-485f-8b01-1127e87612ac")', root)
            self.assertIn('uuid "11111111-1111-4111-8111-111111111111"', root)
            self.assertIn('uuid "22222222-2222-4222-8222-222222222222"', child)
            self.assertIn(
                '(path "/776ab682-a66a-485f-8b01-1127e87612ac/'
                '11111111-1111-4111-8111-111111111111" (page "2"))',
                child,
            )
            self.assertEqual(root.count('(path "/" (page "1"))'), 1)
            self.assertEqual(child.count("(sheet_instances"), 1)
            self.assertTrue(schematic.with_suffix(".kicad_pro").is_file())

    def test_shared_screen_control_fixture_is_only_given_its_live_label(self):
        script = ROOT / "scripts" / "prepare_live_sheet_switch_fixture.py"
        with tempfile.TemporaryDirectory() as temporary:
            schematic = Path(temporary) / "issue10926_1.kicad_sch"
            original = (
                '(kicad_sch\n  (uuid "30037e9f-fb8a-4b65-9af4-98689a2fae61")\n'
                '  (sheet_instances\n    (path "/" (page "1"))\n  )\n)\n'
            )
            schematic.write_text(original, encoding="utf-8")
            subprocess.run(
                [sys.executable, str(script), str(schematic)],
                check=True,
                capture_output=True,
                text=True,
            )
            prepared = schematic.read_text(encoding="utf-8")
            self.assertIn("CLIPPY_LIVE_SHEET_SWITCH_FLOATING_LABEL", prepared)
            self.assertNotIn(
                'property "Sheetfile" "clippy_live_sheet_switch_child.kicad_sch"',
                prepared,
            )


if __name__ == "__main__":
    unittest.main()
