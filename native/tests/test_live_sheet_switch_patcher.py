"""Regression tests for the pinned KUA live sheet-switch instrumentation."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class LiveSheetSwitchPatcherTests(unittest.TestCase):
    def test_click_target_probe_is_inserted_into_the_kua_smoke_source(self):
        patcher = (ROOT / "scripts" / "patch_kua_live_sheet_switch.py").read_text(
            encoding="utf-8"
        )

        probe_definition = "target_probe = r'''"
        probe_insertion = (
            "smoke_cpp = replace_once(\n"
            "        smoke_cpp,\n"
            "        target_anchor,\n"
            "        target_probe + target_anchor,\n"
            '        "report real sheet-switch click target",\n'
            "    )"
        )

        self.assertIn(probe_definition, patcher)
        self.assertIn(probe_insertion, patcher)
        self.assertLess(patcher.index(probe_definition), patcher.index(probe_insertion))
        self.assertIn('record("sheet-switch-target-ready"', patcher)
        self.assertIn('record("sheet-switch-target-failed"', patcher)

    def test_normal_kua_ui_probe_reports_the_active_root_child_target(self):
        patcher = (ROOT / "scripts" / "patch_kua_live_sheet_switch.py").read_text(
            encoding="utf-8"
        )

        self.assertIn("active_target_anchor = r'''    record(ui_ok ?", patcher)
        self.assertIn("ui_schematic_get_sheet_path_count", patcher)
        self.assertIn("ui_schematic_get_sheet_path_at", patcher)
        self.assertIn("child_path.compare", patcher)
        self.assertNotIn("child_path.starts_with", patcher)
        self.assertIn("context_canvas(switch_state.host, context)", patcher)
        self.assertIn('record("sheet-switch-target-ready"', patcher)
        self.assertIn("install_specs[:1]", patcher)
        self.assertIn("delay_ms = sheet_switch_only", patcher)

    def test_fast_live_fixture_adds_one_root_label_and_one_child_idempotently(self):
        script = ROOT / "scripts" / "prepare_live_sheet_switch_fixture.py"
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            schematic = directory / "modal_properties_flat_smoke.kicad_sch"
            schematic.write_text(
                '(kicad_sch\n'
                '  (version 20250114)\n'
                '  (uuid "776ab682-a66a-485f-8b01-1127e87612ac")\n'
                '  (paper "A4")\n'
                '  (lib_symbols)\n'
                '  (sheet_instances\n'
                '    (path "/" (page "1"))\n'
                '  )\n'
                ')\n',
                encoding="utf-8",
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
            self.assertEqual(
                prepared.count('property "Sheetfile" "clippy_live_sheet_switch_child.kicad_sch"'),
                1,
            )
            child = directory / "clippy_live_sheet_switch_child.kicad_sch"
            self.assertTrue(child.is_file())
            child_text = child.read_text(encoding="utf-8")
            self.assertIn("22222222-2222-4222-8222-222222222222", child_text)
            self.assertIn(
                '(path "/776ab682-a66a-485f-8b01-1127e87612ac/'
                '11111111-1111-4111-8111-111111111111" (page "2"))',
                child_text,
            )
            self.assertIn('uuid "11111111-1111-4111-8111-111111111111"', prepared)

    def test_original_shared_screen_control_fixture_is_not_given_an_extra_sheet(self):
        script = ROOT / "scripts" / "prepare_live_sheet_switch_fixture.py"
        with tempfile.TemporaryDirectory() as temporary:
            schematic = Path(temporary) / "issue10926_1.kicad_sch"
            schematic.write_text(
                '(kicad_sch\n  (uuid "30037e9f-fb8a-4b65-9af4-98689a2fae61")\n'
                '  (sheet_instances\n    (path "/" (page "1"))\n  )\n)\n',
                encoding="utf-8",
            )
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
