#!/usr/bin/env python3
"""Apply test-only minimal live sheet-switch instrumentation to the pinned KUA checkout."""

from __future__ import annotations

import argparse
from pathlib import Path
import subprocess

EXPECTED_KUA_COMMIT = "bb5262d7a00b3b176ed99543b6e715a56d1a09f1"


def replace_once(source: str, old: str, new: str, label: str) -> str:
    """Replace one exact source anchor and reject unexpected upstream drift."""
    count = source.count(old)
    if count != 1:
        raise RuntimeError(f"{label}: expected exactly one source anchor, found {count}")
    return source.replace(old, new, 1)


def patch_checkout(root: Path) -> None:
    """Instrument the pinned KUA smoke for a small, read-only live sheet transition."""
    root = root.resolve()
    head = subprocess.check_output(
        ["git", "-C", str(root), "rev-parse", "HEAD"], text=True
    ).strip()
    if head != EXPECTED_KUA_COMMIT:
        raise RuntimeError(f"Refusing to patch unexpected KUA revision {head}")

    smoke_cpp_path = root / "tests/native/test_real_smoke_extension.cpp"
    smoke_cpp = smoke_cpp_path.read_text(encoding="utf-8")

    helper_anchor = "void run_window_smoke_now(const KUA_EditorContext* context)\n"
    helper = r'''#if defined(KUA_SMOKE_WITH_WX)
void run_sheet_switch_smoke_now(const KUA_EditorContext* context)
{
    auto& state = runtime();
    const KUA_EditorApi* editor_api = state.host ? state.host->editor : nullptr;
    const auto* graphics_api = state.host ? state.host->graphics : nullptr;
    wxWindow* frame_window = context_window(state.host, context);
    auto* frame = static_cast<SCH_EDIT_FRAME*>(frame_window);
    auto* canvas = context_canvas(state.host, context);
    auto* view = context_view(state.host, context);

    char document_uuid[64]{};
    char root_file_path[4096]{};
    char current_sheet_path[512]{};
    uint32_t path_count = 0;
    const int32_t document_length =
        editor_api && editor_api->ui_document_get_identity
            ? editor_api->ui_document_get_identity(context->editor_window, document_uuid, sizeof(document_uuid))
            : -1;
    const int32_t root_file_length =
        editor_api && editor_api->ui_schematic_get_root_path
            ? editor_api->ui_schematic_get_root_path(context->editor_window, root_file_path, sizeof(root_file_path))
            : -1;
    const int32_t count_result =
        editor_api && editor_api->ui_schematic_get_sheet_path_count && document_length == 36
            ? editor_api->ui_schematic_get_sheet_path_count(context->editor_window, document_uuid, &path_count)
            : -1;
    const int32_t current_path_length =
        editor_api && editor_api->ui_schematic_get_current_sheet_path
            ? editor_api->ui_schematic_get_current_sheet_path(
                  context->editor_window, current_sheet_path, sizeof(current_sheet_path))
            : -1;

    std::vector<std::string> paths;
    bool paths_valid = document_length == 36 && root_file_length > 0 &&
                       root_file_length < static_cast<int32_t>(sizeof(root_file_path)) &&
                       std::strlen(root_file_path) == static_cast<size_t>(root_file_length) &&
                       count_result == 1 && path_count == 2 &&
                       current_path_length > 0 &&
                       current_path_length < static_cast<int32_t>(sizeof(current_sheet_path)) &&
                       std::strlen(current_sheet_path) == static_cast<size_t>(current_path_length);
    for (uint32_t index = 0; paths_valid && index < path_count; ++index) {
        char path_buffer[512]{};
        const int32_t path_length = editor_api->ui_schematic_get_sheet_path_at(
            context->editor_window, document_uuid, index, path_buffer, sizeof(path_buffer));
        if (path_length <= 0 || path_length >= static_cast<int32_t>(sizeof(path_buffer)) ||
            std::strlen(path_buffer) != static_cast<size_t>(path_length) || path_buffer[0] != '/') {
            paths_valid = false;
            break;
        }
        paths.emplace_back(path_buffer);
    }

    std::string root_instance_path;
    std::string child_instance_path;
    if (paths_valid && paths.size() == 2) {
        const auto root = std::min_element(
            paths.begin(), paths.end(),
            [](const std::string& left, const std::string& right) { return left.size() < right.size(); });
        root_instance_path = *root;
        for (const std::string& path : paths) {
            const bool direct_child =
                path.size() > root_instance_path.size() &&
                path.compare(0, root_instance_path.size(), root_instance_path) == 0 &&
                path[root_instance_path.size()] == '/';
            if (direct_child) {
                child_instance_path = path;
                break;
            }
        }
        paths_valid = !root_instance_path.empty() && !child_instance_path.empty() &&
                      current_sheet_path == root_instance_path;
    } else {
        paths_valid = false;
    }

    const size_t last_separator = child_instance_path.find_last_of('/');
    const std::string child_uuid =
        last_separator == std::string::npos ? std::string{} : child_instance_path.substr(last_separator + 1);
    SCH_SCREEN* root_screen = frame ? static_cast<SCH_SCREEN*>(frame->GetScreen()) : nullptr;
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

    bool target_coordinates_valid = false;
    int click_x = -1;
    int click_y = -1;
    if (target_sheet && canvas && graphics_api && graphics_api->ui_view_to_screen) {
        const VECTOR2I position = target_sheet->GetPosition();
        const VECTOR2I size = target_sheet->GetSize();
        const VECTOR2I center(position.x + size.x / 2, position.y + size.y / 2);
        double screen_x = 0.0;
        double screen_y = 0.0;
        const int32_t transformed = graphics_api->ui_view_to_screen(
            context->editor_window, 1, static_cast<double>(center.x), static_cast<double>(center.y),
            &screen_x, &screen_y);
        if (transformed == 1) {
            const wxPoint canvas_origin = canvas->ClientToScreen(wxPoint(0, 0));
            click_x = canvas_origin.x + static_cast<int>(screen_x);
            click_y = canvas_origin.y + static_cast<int>(screen_y);
            target_coordinates_valid = true;
        }
    }

    uint64_t overlay = 0;
    int32_t overlay_style = -1;
    int32_t overlay_line = -1;
    int32_t overlay_destroy = -1;
    if (graphics_api && graphics_api->overlay_create && graphics_api->overlay_set_style &&
        graphics_api->overlay_line && graphics_api->overlay_destroy) {
        overlay = graphics_api->overlay_create(context->editor_window);
        if (overlay) {
            overlay_style = graphics_api->overlay_set_style(
                overlay, 0.10, 0.85, 0.20, 1.0, 0.10, 0.85, 0.20, 0.15, 1.0, 1, 0);
            overlay_line = graphics_api->overlay_line(overlay, 0.0, 0.0, 10000.0, 10000.0);
            overlay_destroy = graphics_api->overlay_destroy(overlay);
        }
    }
    const bool overlay_ready = overlay != 0 && overlay_style == 1 && overlay_line == 1 && overlay_destroy == 1;
    const bool window_ready = frame_window && frame_window->IsShownOnScreen() && canvas && view;
    const bool native_ready =
        window_ready && paths_valid && target_sheet && target_coordinates_valid && overlay_ready;

    char window_details[256]{};
    std::snprintf(window_details, sizeof(window_details), "frame=%d|canvas=%d|view=%d|shown=%d",
                  frame_window ? 1 : 0, canvas ? 1 : 0, view ? 1 : 0,
                  frame_window && frame_window->IsShownOnScreen() ? 1 : 0);
    record("window", context->editor_kind, window_details);

    char overlay_details[256]{};
    std::snprintf(overlay_details, sizeof(overlay_details),
                  "handle=%llu|style=%d|line=%d|destroy=%d",
                  static_cast<unsigned long long>(overlay), overlay_style, overlay_line, overlay_destroy);
    record(overlay_ready ? "overlay-ready" : "overlay-failed", context->editor_kind, overlay_details);

    char ready_details[1024]{};
    std::snprintf(ready_details, sizeof(ready_details),
                  "document_identity=%d|root_file=%d|path_count=%u|root_scope=%d|target_sheet=%d|"
                  "target_transform=%d|overlay=%d",
                  document_length == 36 ? 1 : 0, root_file_length > 0 ? 1 : 0, path_count,
                  paths_valid ? 1 : 0, target_sheet ? 1 : 0,
                  target_coordinates_valid ? 1 : 0, overlay_ready ? 1 : 0);

    if (native_ready) {
        char target_details[1024]{};
        std::snprintf(target_details, sizeof(target_details),
                      "x=%d|y=%d|child_path=%s|root_path=%s|sheet_uuid=%s",
                      click_x, click_y, child_instance_path.c_str(), root_instance_path.c_str(), child_uuid.c_str());
        record("sheet-switch-target-ready", context->editor_kind, target_details);
        record("native-ui-ready", context->editor_kind, ready_details);

        const char* graceful_exit = std::getenv("KUA_SMOKE_GRACEFUL_EXIT");
        if (graceful_exit && std::strcmp(graceful_exit, "1") == 0 && wxTheApp) {
            wxWeakRef<wxWindow> weak_frame(frame_window);
            // Give the external GUI driver time to enter the child and return to the root.
            schedule_graceful_exit(context->editor_kind, weak_frame, 60000);
        }
    } else {
        record("sheet-switch-target-failed", context->editor_kind, ready_details);
        record("native-ui-failed", context->editor_kind, ready_details);
    }
}
#endif

'''
    smoke_cpp = replace_once(
        smoke_cpp, helper_anchor, helper + helper_anchor,
        "add minimal live sheet-switch smoke",
    )

    normal_smoke_anchor = r'''    auto& state = runtime();
    DocumentViewResult document_view = run_document_view_smoke(state, context);
'''
    minimal_mode_branch = r'''    auto& state = runtime();
    const char* sheet_switch_only = std::getenv("KUA_SMOKE_SHEET_SWITCH_ONLY");
    if (context->editor_kind == KUA_EDITOR_SCHEMATIC &&
        sheet_switch_only && std::strcmp(sheet_switch_only, "1") == 0) {
        run_sheet_switch_smoke_now(context);
        return;
    }
    DocumentViewResult document_view = run_document_view_smoke(state, context);
'''
    smoke_cpp = replace_once(
        smoke_cpp, normal_smoke_anchor, minimal_mode_branch,
        "skip unrelated modal and AUI probes for the dedicated sheet-switch mode",
    )

    item_anchor = r'''            if (!screen)
                return false;

            for (SCH_ITEM* item : screen->Items().OfType(SCH_SYMBOL_T)) {
'''
    item_replacement = r'''            if (!screen)
                return false;

            const char* sheet_switch_only = std::getenv("KUA_SMOKE_SHEET_SWITCH_ONLY");
            if (sheet_switch_only && std::strcmp(sheet_switch_only, "1") == 0) {
                for (SCH_ITEM* item : screen->Items().OfType(SCH_SHEET_T)) {
                    if (item)
                        return true;
                }
            }

            for (SCH_ITEM* item : screen->Items().OfType(SCH_SYMBOL_T)) {
'''
    smoke_cpp = replace_once(
        smoke_cpp, item_anchor, item_replacement,
        "accept the small one-child fixture as document-ready",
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
    smoke_cpp = replace_once(
        smoke_cpp, visibility_anchor, visibility_replacement,
        "defer shared-screen coordinate probe until its frame is visible",
    )

    deadline_anchor = "        m_deadline = std::chrono::steady_clock::now() + std::chrono::seconds(60);\n"
    deadline_replacement = (
        '        const char* sheet_switch_only = std::getenv("KUA_SMOKE_SHEET_SWITCH_ONLY");\n'
        '        const int smoke_timeout_seconds = sheet_switch_only && std::strcmp(sheet_switch_only, "1") == 0 ? 120 : 60;\n'
        '        m_deadline = std::chrono::steady_clock::now() + std::chrono::seconds(smoke_timeout_seconds);\n'
    )
    smoke_cpp = replace_once(
        smoke_cpp, deadline_anchor, deadline_replacement,
        "extend the dedicated live load watchdog without adding recurring nested-loop timers",
    )
    smoke_cpp_path.write_text(smoke_cpp, encoding="utf-8")

    runner_path = root / "tools/smoke_real_kicad.py"
    runner = runner_path.read_text(encoding="utf-8")
    loop_anchor = "        for module, _, executable, editor_kind, arguments, label in install_specs:\n"
    loop_replacement = (
        '        editor_runs = install_specs[:1] if os.environ.get("KUA_SMOKE_SHEET_SWITCH_ONLY") == "1" else install_specs\n'
        "        for module, _, executable, editor_kind, arguments, label in editor_runs:\n"
    )
    runner = replace_once(runner, loop_anchor, loop_replacement, "run only Eeschema in sheet-switch mode")
    runner_path.write_text(runner, encoding="utf-8")


def main() -> int:
    """Apply the test-only patch to the exact KUA revision supplied by CI."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kua_checkout", type=Path)
    args = parser.parse_args()
    patch_checkout(args.kua_checkout)
    print(f"Patched pinned KUA {EXPECTED_KUA_COMMIT} with minimal live sheet-switch acceptance.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
