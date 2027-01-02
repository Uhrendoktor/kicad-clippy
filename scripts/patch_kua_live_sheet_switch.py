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
            const VECTOR2I switch_target_position = switch_target->GetPosition();
            const VECTOR2I switch_target_size = switch_target->GetSize();
            const VECTOR2I switch_target_center(
                switch_target_position.x + switch_target_size.x / 2,
                switch_target_position.y + switch_target_size.y / 2);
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
    smoke_cpp = replace_once(
        smoke_cpp,
        target_anchor,
        target_probe + target_anchor,
        "report real sheet-switch click target",
    )

    visibility_anchor = r'''        if (m_editor_kind == KUA_EDITOR_SCHEMATIC && sheet_path_control_enabled() && item_ready && hierarchy_ready &&
            !m_sheet_path_control_probed) {
'''
    visibility_replacement = r'''        const char* sheet_switch_only = std::getenv("KUA_SMOKE_SHEET_SWITCH_ONLY");
        const bool wait_for_visible_sheet_switch_frame =
            sheet_switch_only && std::strcmp(sheet_switch_only, "1") == 0;
        const bool editor_frame_shown = frame->IsShownOnScreen();
        if (m_editor_kind == KUA_EDITOR_SCHEMATIC && sheet_path_control_enabled() && item_ready && hierarchy_ready &&
            (!wait_for_visible_sheet_switch_frame || editor_frame_shown) && !m_sheet_path_control_probed) {
'''
    smoke_cpp = replace_once(smoke_cpp, visibility_anchor, visibility_replacement,
                             "defer sheet coordinate probe until frame is visible")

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
 
    deadline_anchor = "        m_deadline = std::chrono::steady_clock::now() + std::chrono::seconds(60);\n"
    deadline_replacement = (
        '        const char* sheet_switch_only = std::getenv("KUA_SMOKE_SHEET_SWITCH_ONLY");\n'
        '        const int smoke_timeout_seconds = sheet_switch_only && std::strcmp(sheet_switch_only, "1") == 0 ? 120 : 60;\n'
        '        m_deadline = std::chrono::steady_clock::now() + std::chrono::seconds(smoke_timeout_seconds);\n'
    )
    smoke_cpp = replace_once(smoke_cpp, deadline_anchor, deadline_replacement,
                             "extend the dedicated sheet-switch load watchdog")
    active_target_anchor = r'''    record(ui_ok ? "native-ui-ready" : "native-ui-failed", context->editor_kind, ui_details);
'''
    active_target_probe = r'''    const char* sheet_switch_only = std::getenv("KUA_SMOKE_SHEET_SWITCH_ONLY");
    if (ui_ok && context->editor_kind == KUA_EDITOR_SCHEMATIC &&
        sheet_switch_only && std::strcmp(sheet_switch_only, "1") == 0) {
        auto& switch_state = runtime();
        if (switch_state.host && switch_state.host->editor &&
            switch_state.host->editor->ui_document_get_identity &&
            switch_state.host->editor->ui_schematic_get_sheet_path_count &&
            switch_state.host->editor->ui_schematic_get_sheet_path_at) {
            char document_uuid[64]{};
            const int32_t document_length = switch_state.host->editor->ui_document_get_identity(
                context->editor_window, document_uuid, sizeof(document_uuid));
            uint32_t path_count = 0;
            const int32_t count_result = switch_state.host->editor->ui_schematic_get_sheet_path_count(
                context->editor_window, document_uuid, &path_count);
            std::vector<std::string> paths;
            bool paths_valid = document_length == 36 && count_result == 1 && path_count >= 2;
            for (uint32_t index = 0; paths_valid && index < path_count; ++index) {
                char path_buffer[512]{};
                const int32_t path_length = switch_state.host->editor->ui_schematic_get_sheet_path_at(
                    context->editor_window, document_uuid, index, path_buffer, sizeof(path_buffer));
                if (path_length <= 0 || path_length >= static_cast<int32_t>(sizeof(path_buffer)) ||
                    std::strlen(path_buffer) != static_cast<size_t>(path_length) || path_buffer[0] != '/') {
                    paths_valid = false;
                    break;
                }
                paths.emplace_back(path_buffer);
            }

            const std::string root_path = paths_valid ? paths.front() : std::string{};
            const std::string child_path = paths_valid ? paths[1] : std::string{};
            const size_t separator = child_path.find_last_of('/');
            const std::string child_uuid =
                separator == std::string::npos ? std::string{} : child_path.substr(separator + 1);
            auto* editor_frame = static_cast<SCH_EDIT_FRAME*>(context_window(switch_state.host, context));
            SCH_SCREEN* root_screen = editor_frame ? static_cast<SCH_SCREEN*>(editor_frame->GetScreen()) : nullptr;
            SCH_SHEET* target_sheet = nullptr;
            if (root_screen && !child_uuid.empty()) {
                for (SCH_ITEM* item : root_screen->Items().OfType(SCH_SHEET_T)) {
                    auto* sheet = item ? static_cast<SCH_SHEET*>(item) : nullptr;
                    if (sheet && sheet->m_Uuid.AsStdString() == child_uuid) {
                        target_sheet = sheet;
                        break;
                    }
                }
            }

            auto* switch_canvas = context_canvas(switch_state.host, context);
            const bool child_is_direct_instance =
                !root_path.empty() && child_path.size() > root_path.size() &&
                child_path.compare(0, root_path.size(), root_path) == 0 &&
                child_path[root_path.size()] == '/';
            if (paths_valid && child_is_direct_instance && target_sheet && switch_canvas &&
                switch_state.host->graphics &&
                switch_state.host->graphics->ui_view_to_screen) {
                const VECTOR2I target_position = target_sheet->GetPosition();
                const VECTOR2I target_size = target_sheet->GetSize();
                const VECTOR2I target_center(
                    target_position.x + target_size.x / 2,
                    target_position.y + target_size.y / 2);
                double canvas_x = 0.0;
                double canvas_y = 0.0;
                const int32_t transform_result = switch_state.host->graphics->ui_view_to_screen(
                    context->editor_window, 1, static_cast<double>(target_center.x),
                    static_cast<double>(target_center.y), &canvas_x, &canvas_y);
                if (transform_result == 1) {
                    const wxPoint canvas_origin = switch_canvas->ClientToScreen(wxPoint(0, 0));
                    char target_details[1024]{};
                    std::snprintf(target_details, sizeof(target_details),
                                  "x=%d|y=%d|child_path=%s|root_path=%s|sheet_uuid=%s",
                                  canvas_origin.x + static_cast<int>(canvas_x),
                                  canvas_origin.y + static_cast<int>(canvas_y),
                                  child_path.c_str(), root_path.c_str(), child_uuid.c_str());
                    record("sheet-switch-target-ready", context->editor_kind, target_details);
                } else {
                    record("sheet-switch-target-failed", context->editor_kind, "ui-view-to-screen-failed");
                }
            } else {
                record("sheet-switch-target-failed", context->editor_kind,
                       paths_valid ? "target-sheet-or-canvas-unavailable" : "sheet-path-query-failed");
            }
        } else {
            record("sheet-switch-target-failed", context->editor_kind, "sheet-path-capability-unavailable");
        }
    }
'''
    smoke_cpp = replace_once(
        smoke_cpp, active_target_anchor, active_target_anchor + active_target_probe,
        "report child target after normal KUA UI readiness",
    )

    ui_graceful_anchor = r'''    if (ui_ok && graceful_exit && std::strcmp(graceful_exit, "1") == 0 && wxTheApp) {
        const uint32_t editor_kind = context->editor_kind;
        wxWeakRef<wxWindow> weak_frame(context_window(state.host, context));
        schedule_graceful_exit(editor_kind, weak_frame);
    }
'''
    ui_graceful_replacement = r'''    if (ui_ok && graceful_exit && std::strcmp(graceful_exit, "1") == 0 && wxTheApp) {
        const uint32_t editor_kind = context->editor_kind;
        wxWeakRef<wxWindow> weak_frame(context_window(state.host, context));
        const char* sheet_switch_only = std::getenv("KUA_SMOKE_SHEET_SWITCH_ONLY");
        const int delay_ms = sheet_switch_only && std::strcmp(sheet_switch_only, "1") == 0 ? 60000 : 10000;
        schedule_graceful_exit(editor_kind, weak_frame, delay_ms);
    }
'''
    smoke_cpp = replace_once(
        smoke_cpp, ui_graceful_anchor, ui_graceful_replacement,
        "reserve live GUI time after normal KUA smoke readiness",
    )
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
        '        editor_runs = install_specs[:1] if os.environ.get("KUA_SMOKE_SHEET_SWITCH_ONLY") == "1" else install_specs\n'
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
