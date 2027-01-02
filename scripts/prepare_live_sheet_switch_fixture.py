#!/usr/bin/env python3
"""Prepare a small root/child Eeschema fixture for live Clippy overlay transitions."""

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


def _label_block(marker: str, label_uuid: str) -> str:
    """Return one deterministic unconnected root label."""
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
    """Return a minimal empty child schematic with the correct root instance."""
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


def prepare_fixture(path: Path) -> bool:
    """Prepare either KUA's unchanged hierarchy control or the fast UI fixture."""
    target = path.resolve()
    if not target.is_file() or target.suffix != ".kicad_sch":
        raise ValueError(f"Expected an existing .kicad_sch fixture: {target}")

    source = target.read_text(encoding="utf-8")
    sheet_instances_count = source.count(SHEET_INSTANCES_MARKER)
    if sheet_instances_count != 1:
        raise ValueError(
            f"Expected one root sheet_instances section in {target}, found {sheet_instances_count}"
        )
    root_uuid_match = re.search(r'\(uuid\s+"?([0-9a-fA-F-]{36})"?\s*\)', source)
    if not root_uuid_match:
        raise ValueError(f"Could not identify the root schematic UUID in {target}")
    root_uuid = root_uuid_match.group(1).lower()
    changed = False

    # Keep the original issue10926 fixture's seven-path hierarchy untouched;
    # only add its floating label for the independent KUA path-control run.
    if target.name == "issue10926_1.kicad_sch":
        if HIERARCHY_LABEL_MARKER not in source:
            source = source.replace(
                SHEET_INSTANCES_MARKER,
                _label_block(HIERARCHY_LABEL_MARKER, LABEL_UUID) + SHEET_INSTANCES_MARKER,
                1,
            )
            changed = True
        if changed:
            target.write_text(source, encoding="utf-8")
        return changed

    if LIVE_LABEL_MARKER not in source:
        source = source.replace(
            SHEET_INSTANCES_MARKER,
            _label_block(LIVE_LABEL_MARKER, LABEL_UUID) + SHEET_INSTANCES_MARKER,
            1,
        )
        changed = True

    sheet_marker = f'(property "Sheetfile" "{SHEET_FILE}"'
    if sheet_marker not in source:
        source = source.replace(
            SHEET_INSTANCES_MARKER,
            _sheet_block(root_uuid, target.stem) + SHEET_INSTANCES_MARKER,
            1,
        )
        changed = True
    elif source.count(sheet_marker) != 1:
        raise ValueError(f"Expected exactly one Clippy test child sheet in {target}")

    child_path = target.parent / SHEET_FILE
    child_content = _child_schematic(root_uuid)
    if not child_path.is_file() or child_path.read_text(encoding="utf-8") != child_content:
        child_path.write_text(child_content, encoding="utf-8")
        changed = True

    if changed:
        target.write_text(source, encoding="utf-8")
    return changed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("schematic", type=Path)
    args = parser.parse_args()
    changed = prepare_fixture(args.schematic)
    state = "prepared" if changed else "already prepared"
    print(f"Clippy live sheet-switch fixture {state}: {args.schematic.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
