#!/usr/bin/env python3
"""Prepare the deterministic one-child fixture for the live Clippy overlay transition test."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

HIERARCHY_LABEL_MARKER = "CLIPPY_LIVE_SHEET_SWITCH_FLOATING_LABEL"
LIVE_LABEL_MARKER = "CLIPPY_LIVE_SMOKE_FLOATING_LABEL"
SHEET_INSTANCES_MARKER = "  (sheet_instances\n"
SHEET_FILE = "clippy_live_sheet_switch_child.kicad_sch"
SHEET_UUID = "11111111-1111-4111-8111-111111111111"
CHILD_UUID = "22222222-2222-4222-8222-222222222222"
LABEL_UUID = "33333333-3333-4333-8333-333333333333"
MINIMAL_ROOT_UUID = "776ab682-a66a-485f-8b01-1127e87612ac"


def _label_block(marker: str, label_uuid: str) -> str:
    """Return one deterministic unconnected local label with a concrete location."""
    return (
        f'  (label "{marker}"\n'
        "    (at 25.4 25.4 0)\n"
        "    (effects\n"
        "      (font\n"
        "        (size 1.27 1.27)\n"
        "      )\n"
        "      (justify left bottom)\n"
        "    )\n"
        f'    (uuid "{label_uuid}")\n'
        "  )\n\n"
    )


def _sheet_block(root_uuid: str, project_name: str) -> str:
    """Return one child sheet symbol bound to the fixture root instance."""
    return (
        "  (sheet (at 228.6 152.4) (size 50.8 25.4) (fields_autoplaced)\n"
        "    (stroke (width 0.1524) (type solid))\n"
        "    (fill (color 0 0 0 0.0000))\n"
        f'    (uuid "{SHEET_UUID}")\n'
        '    (property "Sheetname" "Clippy child" (at 228.6 151.6884 0)\n'
        "      (effects (font (size 1.27 1.27)) (justify left bottom))\n"
        "    )\n"
        f'    (property "Sheetfile" "{SHEET_FILE}" (at 228.6 178.2446 0)\n'
        "      (effects (font (size 1.27 1.27)) (justify left top))\n"
        "    )\n"
        "    (instances\n"
        f'      (project "{project_name}"\n'
        f'        (path "/{root_uuid}" (page "2"))\n'
        "      )\n"
        "    )\n"
        "  )\n\n"
    )


def _child_schematic(root_uuid: str) -> str:
    """Return a minimal empty child schematic with one exact instance path."""
    return (
        "(kicad_sch\n"
        "  (version 20250114)\n"
        '  (generator "eeschema")\n'
        '  (generator_version "10.0")\n'
        f'  (uuid "{CHILD_UUID}")\n'
        '  (paper "A4")\n'
        "  (lib_symbols)\n"
        "  (sheet_instances\n"
        f'    (path "/{root_uuid}/{SHEET_UUID}" (page "2"))\n'
        "  )\n"
        "  (embedded_fonts no)\n"
        ")\n"
    )


def write_minimal_fixture(path: Path) -> bool:
    """Write a tiny saved root schematic with one label and one child sheet."""
    target = path.resolve()
    if target.suffix != ".kicad_sch":
        raise ValueError(f"Expected a .kicad_sch output path: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    root_uuid = MINIMAL_ROOT_UUID
    project_name = target.stem
    source = (
        "(kicad_sch\n"
        "  (version 20250114)\n"
        '  (generator "eeschema")\n'
        '  (generator_version "10.0")\n'
        f'  (uuid "{root_uuid}")\n'
        '  (paper "A4")\n'
        "  (lib_symbols)\n"
        + _label_block(LIVE_LABEL_MARKER, LABEL_UUID)
        + _sheet_block(root_uuid, project_name)
        + "  (sheet_instances\n"
        '    (path "/" (page "1"))\n'
        "  )\n"
        "  (embedded_fonts no)\n"
        ")\n"
    )
    child_path = target.parent / SHEET_FILE
    child_source = _child_schematic(root_uuid)
    project_path = target.with_suffix(".kicad_pro")
    changed = False
    if not target.is_file() or target.read_text(encoding="utf-8") != source:
        target.write_text(source, encoding="utf-8")
        changed = True
    if not child_path.is_file() or child_path.read_text(encoding="utf-8") != child_source:
        child_path.write_text(child_source, encoding="utf-8")
        changed = True
    if not project_path.is_file() or project_path.read_text(encoding="utf-8") != "{}\n":
        project_path.write_text("{}\n", encoding="utf-8")
        changed = True
    return changed


def prepare_fixture(path: Path) -> bool:
    """Add the live-only label to an existing KUA shared-screen hierarchy fixture."""
    target = path.resolve()
    if not target.is_file() or target.suffix != ".kicad_sch":
        raise ValueError(f"Expected an existing .kicad_sch fixture: {target}")

    source = target.read_text(encoding="utf-8")
    if target.name == "issue10926_1.kicad_sch":
        marker = HIERARCHY_LABEL_MARKER
    else:
        marker = LIVE_LABEL_MARKER
    count = source.count(SHEET_INSTANCES_MARKER)
    if count != 1:
        raise ValueError(f"Expected one root sheet_instances section in {target}, found {count}")
    if marker in source:
        return False

    root_uuid_match = re.search(r'\(uuid\s+"?([0-9a-fA-F-]{36})"?\s*\)', source)
    if not root_uuid_match:
        raise ValueError(f"Could not identify the root schematic UUID in {target}")
    label = _label_block(marker, LABEL_UUID)
    target.write_text(source.replace(SHEET_INSTANCES_MARKER, label + SHEET_INSTANCES_MARKER, 1), encoding="utf-8")
    return True


def main() -> int:
    """Prepare either a standalone live fixture or a label-only shared-screen control fixture."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("schematic", type=Path, nargs="?")
    parser.add_argument("--minimal-output", type=Path)
    args = parser.parse_args()
    if args.minimal_output is not None:
        changed = write_minimal_fixture(args.minimal_output)
        target = args.minimal_output.resolve()
    elif args.schematic is not None:
        changed = prepare_fixture(args.schematic)
        target = args.schematic.resolve()
    else:
        parser.error("Supply a schematic path or --minimal-output.")
    state = "prepared" if changed else "already prepared"
    print(f"Clippy live sheet-switch fixture {state}: {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
