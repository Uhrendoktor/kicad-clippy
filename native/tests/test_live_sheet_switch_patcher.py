"""Regression tests for the pinned KUA live sheet-switch instrumentation."""

from __future__ import annotations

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


if __name__ == "__main__":
    unittest.main()
