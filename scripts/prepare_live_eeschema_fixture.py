#!/usr/bin/env python3
"""Add a deterministic Clippy finding to KUA's flat live Eeschema fixture."""

from __future__ import annotations

import argparse
import uuid
from pathlib import Path

LABEL_MARKER = "CLIPPY_LIVE_SMOKE_FLOATING_LABEL"
SHEET_INSTANCES_MARKER = "  (sheet_instances\n"
SHARED_SHEET = "sheet_path_shared.kicad_sch"


def prepare_fixture(path: Path) -> bool:
    """Insert one unconnected label while preserving the KUA project fixture."""
    target = path.resolve()
    if not target.is_file() or target.suffix != ".kicad_sch":
        raise ValueError(f"Expected an existing .kicad_sch fixture: {target}")

    project_file = target.with_suffix(".kicad_pro")
    shared_sheet = target.parent / SHARED_SHEET
    for required in (project_file, shared_sheet):
        if not required.is_file():
            raise ValueError(f"Missing KUA live fixture companion file: {required}")

    source = target.read_text(encoding="utf-8")
    if LABEL_MARKER in source:
        return False

    marker_count = source.count(SHEET_INSTANCES_MARKER)
    if marker_count != 1:
        raise ValueError(
            f"Expected one root sheet_instances section in {target}, found {marker_count}"
        )

    label_uuid = str(uuid.uuid4())
    label = (
        f'  (label "{LABEL_MARKER}"\n'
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
    target.write_text(
        source.replace(SHEET_INSTANCES_MARKER, label + SHEET_INSTANCES_MARKER, 1),
        encoding="utf-8",
    )
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("schematic", type=Path, help="KUA modal_properties_flat_smoke.kicad_sch fixture")
    args = parser.parse_args()
    changed = prepare_fixture(args.schematic)
    state = "added" if changed else "already present"
    print(f"Clippy live finding {state}: {args.schematic.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
