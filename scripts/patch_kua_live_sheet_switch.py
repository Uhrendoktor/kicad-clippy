#!/usr/bin/env python3
"""Apply test-only sheet-switch instrumentation to the pinned KUA checkout."""

from __future__ import annotations

import argparse
from pathlib import Path
import subprocess

EXPECTED_KUA_COMMIT = "bb5262d7a00b3b176ed99543b6e715a56d1a09f1"


def replace_once(source: str, old: str, new: str, label: str) -> str:
    count = source.count(old)
    if count != 1:
        raise RuntimeError(f"{label}: expected exactly one source anchor, found {count}")
    return source.replace(old, new, 1)


def patch_checkout(root: Path) -> None:
    root = root.resolve()
    head = subprocess.check_output(
        ["git", "-C", str(root), "rev-parse", "HEAD"], text=True
    ).strip()
    if head != EXPECTED_KUA_COMMIT:
        raise RuntimeError(f"Refusing to patch unexpected KUA revision {head}")

    smoke_cpp_path = root / "tests/native/test_real_smoke_extension.cpp"
    smoke_cpp = smoke_cpp_path.read_text(encoding="utf-8")
    target_anchor = "        SCH_SHEET* shared_a = find_sheet(root_screen, last_path_component(paths[2]));\n"
    target_probe = r'''        // Report the first child sheet's actual desktop click point. The live Clippy
        // acceptance driver uses ordinary X11 input; it never invokes KiCad's private
        // navigation tools or mutates the active sheet path directly.
        const std::string switch_target_uuid = last_path_component(paths[2]);
        SCH_SHEET* switch_target = find_sheet(root_screen, switch_target_uuid);
        auto* switch_canvas = context_canvas(state.host, context);
        if (switch_target && switch_canvas && state.host->graphics &&
            state.host->graphics->ui_view_to_screen) {
            const VECTOR2I switch_target_center = switch_target->GetBodyBoundingBox().GetCenter();
            double canvas_x = 0.0;
            double canvas_y = 0.0;
            const int32_t transform_result = state.host->graphics->ui_view_to_screen(
                context->editor_window, 1, static_cast<double>(switch_target_center.x),
                static_cast<double>(switch_target_center.y), &canvas_x, &canvas_y);
            if (transform_result == 1) {
                const wxPoint canvas_origin = switch_canvas->ClientToScreen(wxPoint(0, 0));
                const int click_x = canvas_origin.x + static_cast<int>(canvas_x);
                const int click_y = canvas_origin.y + static_cast<int>(canvas_y);
                char target_details[1024]{};
                std::snprintf(target_details, sizeof(target_details),
                              "x=%d|y=%d|child_path=%s|root_path=%s|sheet_uuid=%s",
                              click_x, click_y, paths[2].c_str(), paths[0].c_str(),
                              switch_target_uuid.c_str());
                record("sheet-switch-target-ready", context->editor_kind, target_details);
            } else {
                record("sheet-switch-target-failed", context->editor_kind, "ui-view-to-screen-failed");
            }
        } else {
            record("sheet-switch-target-failed", context->editor_kind, "target-sheet-or-canvas-unavailable");
        }

'''
    smoke_cpp = replace_once(smoke_cpp, target_anchor, target_probe + target_anchor,
                             "live sheet-symbol screen-coordinate probe")

    graceful_anchor = r'''    if (control_ready && graceful_exit && std::strcmp(graceful_exit, "1") == 0 && wxTheApp) {
        wxWeakRef<wxWindow> weak_frame(context_window(state.host, context));
        schedule_graceful_exit(context->editor_kind, weak_frame);
    }
'''
    graceful_replacement = r'''    if (control_ready && graceful_exit && std::strcmp(graceful_exit, "1") == 0 && wxTheApp) {
        wxWeakRef<wxWindow> weak_frame(context_window(state.host, context));
        // Reserve time for the test driver to enter the child sheet and navigate back.
        schedule_graceful_exit(context->editor_kind, weak_frame, 60000);
    }
'''
    smoke_cpp = replace_once(smoke_cpp, graceful_anchor, graceful_replacement,
                             "sheet-control graceful-exit window")
    smoke_cpp_path.write_text(smoke_cpp, encoding="utf-8")

    runner_path = root / "tools/smoke_real_kicad.py"
    runner = runner_path.read_text(encoding="utf-8")
    control_anchor = r'''                temp_root / "eeschema-sheet-path-control-process.log",
                args.timeout,
                False,
                args.shutdown_timeout,'''
    control_replacement = r'''                temp_root / "eeschema-sheet-path-control-process.log",
                args.timeout,
                os.environ.get("KUA_SMOKE_SHEET_SWITCH_ONLY") == "1",
                args.shutdown_timeout,'''
    runner = replace_once(runner, control_anchor, control_replacement,
                          "sheet-control graceful-exit opt-in")

    loop_anchor = "        for module, _, executable, editor_kind, arguments, label in install_specs:\n"
    loop_replacement = (
        '        editor_runs = [] if os.environ.get("KUA_SMOKE_SHEET_SWITCH_ONLY") == "1" else install_specs\n'
        "        for module, _, executable, editor_kind, arguments, label in editor_runs:\n"
    )
    runner = replace_once(runner, loop_anchor, loop_replacement,
                          "sheet-switch-only runner mode")
    runner_path.write_text(runner, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kua_checkout", type=Path)
    args = parser.parse_args()
    patch_checkout(args.kua_checkout)
    print(f"Patched pinned KUA {EXPECTED_KUA_COMMIT} test harness for real GUI sheet switching.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
