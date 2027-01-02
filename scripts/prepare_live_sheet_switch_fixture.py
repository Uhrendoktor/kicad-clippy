#!/usr/bin/env python3
"""Add a deterministic floating label to the root of KUA's live hierarchy fixture."""

from __future__ import annotations

import argparse
import uuid
from pathlib import Path

LABEL_MARKER = "CLIPPY_LIVE_SHEET_SWITCH_FLOATING_LABEL"
SHEET_INSTANCES_MARKER = "  (sheet_instances\n"


def prepare_fixture(path: Path) -> bool:
    target = path.resolve()
    if not target.is_file() or target.suffix != ".kicad_sch":
        raise ValueError(f"Expected an existing hierarchical .kicad_sch fixture: {target}")

    source = target.read_text(encoding="utf-8")
    if LABEL_MARKER in source:
        return False
    count = source.count(SHEET_INSTANCES_MARKER)
    if count != 1:
        raise ValueError(f"Expected one root sheet_instances section, found {count}: {target}")

    label = (
        f'  (label "{LABEL_MARKER}"\n'
        "    (at 25.4 25.4 0)\n"
        "    (effects\n"
        "      (font\n"
        "        (size 1.27 1.27)\n"
        "      )\n"
        "      (justify left bottom)\n"
        "    )\n"
        f'    (uuid "{uuid.uuid4()}")\n'
        "  )\n\n"
    )
    target.write_text(
        source.replace(SHEET_INSTANCES_MARKER, label + SHEET_INSTANCES_MARKER, 1),
        encoding="utf-8",
    )
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("schematic", type=Path)
    args = parser.parse_args()
    changed = prepare_fixture(args.schematic)
    state = "added" if changed else "already present"
    print(f"Clippy live sheet-switch finding {state}: {args.schematic.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
