/**
 * @file clippy_ui.cpp
 * @brief Native Eeschema menu and dockable diagnostics panel for KiCad Clippy.
 *
 * The C++/wxWidgets binding owns all visible UI. Python supplies only copied,
 * validated report strings and command events through the editor-scoped KUA API.
 */

#include <kicad_unstable_api/aui_client.hpp>
#include <kicad_unstable_api/editor_client.hpp>
#include <kicad_unstable_api/graphics_client.hpp>
#include <kicad_unstable_api/kua.hpp>
#include <kicad_unstable_api/native_editor.hpp>
#include <kicad_unstable_api/window_client.hpp>
#include "rust_ffi.h"
#include "overlay_hit_test.hpp"
#include "overlay_scope.hpp"
#include "worker_reaper.hpp"
#include <pybind11/pybind11.h>
#include <pybind11/stl.h>

#include <wx/choice.h>
#include <wx/checkbox.h>
#include <wx/button.h>
#include <wx/dialog.h>
#include <wx/event.h>
#include <wx/filedlg.h>
#include <wx/frame.h>
#include <wx/gauge.h>
#include <wx/listctrl.h>
#include <wx/menu.h>
#include <wx/msgdlg.h>
#include <wx/panel.h>
#include <wx/progdlg.h>
#include <wx/window.h>
#include <wx/sizer.h>
#include <wx/stattext.h>
#include <wx/srchctrl.h>
#include <wx/statusbr.h>
#include <wx/string.h>
#include <wx/textctrl.h>
#include <wx/timer.h>
#include <wx/weakref.h>

#include <algorithm>
#include <atomic>
#include <cmath>
#include <cstdlib>
#include <cstdio>
#include <cstring>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <memory>
#include <mutex>
#include <optional>
#include <limits>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

namespace py = pybind11;
using Send = std::function<void(const std::string&, const std::string&)>;
using DiagnosticRows = std::vector<std::vector<std::string>>;
using DiagnosticDetails = std::vector<std::string>;
using DiagnosticMarks = std::vector<std::vector<std::string>>;

namespace
{
using kicad_clippy::native_detail::RustLintJob;
using kicad_clippy::native_detail::retired_worker_threads;

std::string wx_to_utf8(const wxString& value)
{
    const auto buffer = value.ToUTF8();
    if (!buffer.data())
        return {};
    return std::string(buffer.data(), buffer.length());
}

std::string json_quoted(const std::string& value)
{
    constexpr char hex[] = "0123456789abcdef";
    std::string encoded{"\""};
    for (const unsigned char character : value) {
        switch (character) {
        case '"':
            encoded += "\\\"";
            break;
        case '\\':
            encoded += "\\\\";
            break;
        case '\n':
            encoded += "\\n";
            break;
        case '\r':
            encoded += "\\r";
            break;
        case '\t':
            encoded += "\\t";
            break;
        default:
            if (character < 0x20) {
                encoded += "\\u00";
                encoded.push_back(hex[character >> 4]);
                encoded.push_back(hex[character & 0x0f]);
            } else {
                encoded.push_back(static_cast<char>(character));
            }
            break;
        }
    }
    encoded.push_back('"');
    return encoded;
}

bool aui_contains_window(const kua::aui_client& docking, kua::aui_manager_handle manager,
                         kua::window_handle window)
{
    const auto count = docking.pane_count(manager);
    if (!count)
        return false;
    for (std::uint32_t index = 0; index < *count; ++index) {
        const auto pane = docking.pane_window(manager, index);
        if (pane && *pane == window)
            return true;
    }
    return false;
}

class DiagnosticOverlayController final
{
    struct Hit
    {
        std::size_t diagnostic_index{};
        double left{};
        double top{};
        double right{};
        double bottom{};
        double area{};
        std::string severity;
        std::string code;
        std::string message;
        std::string explanation;
        std::string help;
        bool excluded{};
    };

    const KUA_HostApi* host{};
    kua::editor_frame_handle frame;
    std::optional<kua::overlay_handle> markings_overlay;
    std::optional<kua::overlay_handle> tooltip_overlay;
    std::uint64_t input_subscription{};
    std::shared_ptr<DiagnosticMarks> marks = std::make_shared<DiagnosticMarks>();
    std::shared_ptr<std::vector<std::size_t>> visible_indices =
        std::make_shared<std::vector<std::size_t>>();
    std::string document_uuid;
    std::string root_sheet_path;
    std::string drawn_document_uuid;
    std::string drawn_sheet_path;
    std::vector<Hit> hits;
    std::size_t hovered_hit{std::numeric_limits<std::size_t>::max()};
    bool closed{};

    static std::optional<double> number(const std::string& value)
    {
        if (value.empty())
            return std::nullopt;
        char* end = nullptr;
        const double result = std::strtod(value.c_str(), &end);
        if (!end || end != value.c_str() + value.size() || !std::isfinite(result))
            return std::nullopt;
        return result;
    }

    static std::string utf8_prefix(const std::string& value, std::size_t maximum)
    {
        wxString text = wxString::FromUTF8(value.c_str());
        if (text.length() > maximum && maximum > 3)
            text = text.Left(maximum - 3) + "...";
        const wxScopedCharBuffer encoded = text.utf8_str();
        return encoded.data() ? std::string(encoded.data()) : std::string{};
    }

    static bool visible(std::size_t diagnostic, const std::vector<std::size_t>& indices)
    {
        return std::find(indices.begin(), indices.end(), diagnostic) != indices.end();
    }

    static void log_live_scope_transition(
        const char* source, kicad_clippy::native_detail::OverlayScopeAction action,
        const char* sheet_path, std::size_t overlay_count) noexcept
    {
        const char* enabled = std::getenv("KICAD_CLIPPY_LIVE_SCOPE_SMOKE");
        if (!enabled || std::strcmp(enabled, "1") != 0 ||
            action == kicad_clippy::native_detail::OverlayScopeAction::keep)
            return;

        const char* action_name =
            action == kicad_clippy::native_detail::OverlayScopeAction::clear ? "clear" : "rebuild";
        std::fprintf(stderr,
                     "KICAD_CLIPPY_SCOPE|source=%s|action=%s|sheet_path=%s|overlay_marks=%zu\n",
                     source ? source : "unknown", action_name, sheet_path ? sheet_path : "",
                     overlay_count);
        std::fflush(stderr);
    }

    void clear_tooltip()
    {
        if (hovered_hit == std::numeric_limits<std::size_t>::max() || !host || !tooltip_overlay)
            return;
        kua::graphics_client graphics(host);
        (void)graphics.clear_overlay(*tooltip_overlay);
        (void)graphics.refresh(frame);
        hovered_hit = std::numeric_limits<std::size_t>::max();
    }

    void draw_tooltip(const Hit& hit, const KUA_UiCanvasInputEvent& event)
    {
        if (!host || !tooltip_overlay)
            return;
        kua::graphics_client graphics(host);
        (void)graphics.clear_overlay(*tooltip_overlay);

        const auto screen = graphics.screen_size(frame);
        if (!screen || screen->width <= 0 || screen->height <= 0)
            return;

        constexpr std::int32_t tooltip_width = 444;
        constexpr std::int32_t tooltip_height = 128;
        const std::int32_t left =
            std::clamp(event.canvas_x + 16, 0, std::max(0, screen->width - tooltip_width - 4));
        const std::int32_t top =
            std::clamp(event.canvas_y + 18, 0, std::max(0, screen->height - tooltip_height - 4));
        const auto screen_to_world = [&](std::int32_t x, std::int32_t y) {
            return graphics.view_to_world(
                frame, kua::screen_point{static_cast<double>(x), static_cast<double>(y)});
        };

        const auto first = screen_to_world(left, top);
        const auto second = screen_to_world(left + tooltip_width, top + tooltip_height);
        const auto pixel_right = screen_to_world(left + 1, top);
        const auto pixel_down = screen_to_world(left, top + 1);
        if (!first || !second || !pixel_right || !pixel_down)
            return;

        // KUA's bitmap_text glyph dimensions are world-space IU, not pixels.
        // Derive them from one screen pixel at the current GAL zoom to keep
        // the text legible at both close-up and full-sheet scales.
        const double world_units_per_pixel_x =
            std::hypot(pixel_right->x - first->x, pixel_right->y - first->y);
        const double world_units_per_pixel_y =
            std::hypot(pixel_down->x - first->x, pixel_down->y - first->y);
        const double glyph_width_world = world_units_per_pixel_x * 8.0;
        const double glyph_height_world = world_units_per_pixel_y * 14.0;
        if (!std::isfinite(glyph_width_world) || !std::isfinite(glyph_height_world) ||
            glyph_width_world < 1.0 || glyph_height_world < 1.0 ||
            glyph_width_world > static_cast<double>(std::numeric_limits<std::int32_t>::max()) ||
            glyph_height_world > static_cast<double>(std::numeric_limits<std::int32_t>::max()))
            return;
        const auto glyph_width = static_cast<std::int32_t>(std::llround(glyph_width_world));
        const auto glyph_height = static_cast<std::int32_t>(std::llround(glyph_height_world));
        if (glyph_width <= 0 || glyph_height <= 0)
            return;

        const bool error = hit.severity == "ERROR";
        const kua::rgba_color border = error ? kua::rgba_color{1.0, 0.36, 0.32, 1.0}
                                             : kua::rgba_color{0.72, 0.82, 0.94, 1.0};
        const kua::rgba_color background{0.035, 0.045, 0.065, 0.96};
        (void)graphics.set_style(*tooltip_overlay, border, background, 42000.0, true, true);
        (void)graphics.rectangle(*tooltip_overlay, *first, *second);

        const kua::rgba_color text_color{0.96, 0.97, 1.0, 1.0};
        const kua::rgba_color no_fill{0.0, 0.0, 0.0, 0.0};
        (void)graphics.set_style(*tooltip_overlay, text_color, no_fill, 0.0, true, false);
        const auto draw_line = [&](std::int32_t offset_y, const std::string& content, std::size_t limit) {
            if (content.empty())
                return;
            const auto origin = screen_to_world(left + 12, top + offset_y);
            if (!origin || origin->x < std::numeric_limits<std::int32_t>::min() ||
                origin->x > std::numeric_limits<std::int32_t>::max() ||
                origin->y < std::numeric_limits<std::int32_t>::min() ||
                origin->y > std::numeric_limits<std::int32_t>::max())
                return;
            const std::string text = utf8_prefix(content, limit);
            if (!text.empty())
                (void)graphics.bitmap_text(*tooltip_overlay, text.c_str(),
                                           static_cast<std::int32_t>(std::llround(origin->x)),
                                           static_cast<std::int32_t>(std::llround(origin->y)),
                                           0.0, glyph_width, glyph_height);
        };

        draw_line(30, hit.severity + "  " + hit.code + (hit.excluded ? "  [EXCLUDED]" : ""), 64);
        draw_line(66, hit.message, 78);
        draw_line(102, hit.help.empty() ? hit.explanation : hit.help, 78);
        (void)graphics.refresh(frame);
    }

    void clear_markings()
    {
        const bool has_rendered_state = !drawn_document_uuid.empty() || !drawn_sheet_path.empty() ||
                                        !hits.empty() ||
                                        hovered_hit != std::numeric_limits<std::size_t>::max();
        if (!has_rendered_state)
            return;
        if (host) {
            kua::graphics_client graphics(host);
            if (markings_overlay)
                (void)graphics.clear_overlay(*markings_overlay);
            if (tooltip_overlay)
                (void)graphics.clear_overlay(*tooltip_overlay);
            (void)graphics.refresh(frame);
        }
        hits.clear();
        drawn_document_uuid.clear();
        drawn_sheet_path.clear();
        hovered_hit = std::numeric_limits<std::size_t>::max();
    }

    void rebuild()
    {
        if (closed || !host)
            return;
        kua::editor_client editor(host, frame);
        const auto scope = editor.active_scope();
        if (!scope || scope->document_uuid != document_uuid) {
            clear_markings();
            return;
        }

        kua::graphics_client graphics(host);
        if (!markings_overlay)
            markings_overlay = graphics.create_overlay(frame);
        if (!tooltip_overlay)
            tooltip_overlay = graphics.create_overlay(frame);
        if (!markings_overlay || !tooltip_overlay) {
            clear_markings();
            return;
        }

        (void)graphics.clear_overlay(*markings_overlay);
        (void)graphics.clear_overlay(*tooltip_overlay);
        hits.clear();
        hovered_hit = std::numeric_limits<std::size_t>::max();

        // KUA's GAL coordinates and bounds are native editor IU. This controller
        // runs only in Eeschema, whose scale is 10,000 IU/mm (100 nm per IU),
        // not PCBNew's 1,000,000 IU/mm. Keep both report points and overlay
        // dimensions on the same schematic scale.
        constexpr double millimetres_to_iu = 10000.0;
        constexpr double margin = 0.18 * millimetres_to_iu;
        constexpr double marker_radius = 0.14 * millimetres_to_iu;
        constexpr double marker_half_length = 0.22 * millimetres_to_iu;
        constexpr double line_width = 0.062 * millimetres_to_iu;

        for (const auto& mark : *marks) {
            if (mark.size() < 12)
                continue;
            const auto diagnostic_number = number(mark[0]);
            if (!diagnostic_number || *diagnostic_number < 0.0 ||
                *diagnostic_number > static_cast<double>(std::numeric_limits<std::size_t>::max()))
                continue;
            const std::size_t diagnostic_index = static_cast<std::size_t>(*diagnostic_number);
            if (!visible(diagnostic_index, *visible_indices))
                continue;

            const std::string severity = mark[1];
            const std::string& code = mark[2];
            const std::string& message = mark[3];
            const std::string& explanation = mark[4];
            const std::string& help = mark[5];
            const std::string& requested_sheet_path = mark[6];
            const std::string scoped_sheet_path =
                requested_sheet_path.empty() ? root_sheet_path : requested_sheet_path;
            if (scoped_sheet_path.empty() || scoped_sheet_path != scope->sheet_path)
                continue;
            const bool excluded = mark[7] == "1";
            const std::string& uuid = mark[8];
            const auto x_mm = number(mark[9]);
            const auto y_mm = number(mark[10]);
            const auto point = x_mm && y_mm
                                   ? std::optional<kua::world_point>(
                                         kua::world_point{*x_mm * millimetres_to_iu,
                                                          *y_mm * millimetres_to_iu})
                                   : std::nullopt;

            const kua::rgba_color color =
                excluded ? kua::rgba_color{0.62, 0.66, 0.72, 0.75}
                : severity == "ERROR" ? kua::rgba_color{1.0, 0.18, 0.14, 1.0}
                : severity == "WARNING" ? kua::rgba_color{1.0, 0.62, 0.06, 1.0}
                                         : kua::rgba_color{0.12, 0.65, 1.0, 1.0};
            const kua::rgba_color no_fill{0.0, 0.0, 0.0, 0.0};
            (void)graphics.set_style(*markings_overlay, color, no_fill, line_width, true, false);

            std::optional<kua::world_rect> rect;
            if (!uuid.empty()) {
                const kua::item_ref item{*scope, uuid};
                const auto resolved = editor.bounds(item);
                if (resolved && resolved->found && resolved->rect)
                    rect = resolved->rect;
            }

            Hit hit{};
            hit.diagnostic_index = diagnostic_index;
            hit.severity = severity;
            hit.code = code;
            hit.message = message;
            hit.explanation = explanation;
            hit.help = help;
            hit.excluded = excluded;

            if (rect) {
                const double left = std::min(rect->left, rect->right);
                const double right = std::max(rect->left, rect->right);
                const double top = std::min(rect->top, rect->bottom);
                const double bottom = std::max(rect->top, rect->bottom);
                if (!std::isfinite(left) || !std::isfinite(right) || !std::isfinite(top) ||
                    !std::isfinite(bottom))
                    continue;
                (void)graphics.rectangle(*markings_overlay, kua::world_point{left, top},
                                         kua::world_point{right, bottom});
                hit.left = left - margin;
                hit.top = top - margin;
                hit.right = right + margin;
                hit.bottom = bottom + margin;
            } else if (point) {
                if (!std::isfinite(point->x) || !std::isfinite(point->y))
                    continue;
                (void)graphics.circle(*markings_overlay, *point, marker_radius);
                (void)graphics.line(*markings_overlay,
                                    kua::world_point{point->x - marker_half_length, point->y},
                                    kua::world_point{point->x + marker_half_length, point->y});
                (void)graphics.line(*markings_overlay,
                                    kua::world_point{point->x, point->y - marker_half_length},
                                    kua::world_point{point->x, point->y + marker_half_length});
                hit.left = point->x - marker_half_length;
                hit.right = point->x + marker_half_length;
                hit.top = point->y - marker_half_length;
                hit.bottom = point->y + marker_half_length;
            } else {
                continue;
            }

            hit.area = std::max(1.0, (hit.right - hit.left) * (hit.bottom - hit.top));
            hits.push_back(std::move(hit));
        }

        drawn_document_uuid = scope->document_uuid;
        drawn_sheet_path = scope->sheet_path;
        (void)graphics.refresh(frame);
    }

    void handle_event(const KUA_UiCanvasInputEvent& event)
    {
        if (closed)
            return;
        if (event.event_kind == KUA_UI_CANVAS_POINTER_LEAVE) {
            clear_tooltip();
            return;
        }
        if (event.event_kind != KUA_UI_CANVAS_POINTER_MOVE)
            return;

        kua::editor_client editor(host, frame);
        const auto scope = editor.active_scope();
        const auto scope_action = kicad_clippy::native_detail::overlay_scope_action(
            document_uuid, drawn_document_uuid, drawn_sheet_path,
            scope ? std::string_view(scope->document_uuid) : std::string_view{},
            scope ? std::string_view(scope->sheet_path) : std::string_view{}, scope.has_value());
        if (scope_action == kicad_clippy::native_detail::OverlayScopeAction::clear) {
            clear_markings();
            log_live_scope_transition("pointer", scope_action,
                                      scope ? scope->sheet_path.c_str() : "", hits.size());
            return;
        }
        if (scope_action == kicad_clippy::native_detail::OverlayScopeAction::rebuild) {
            rebuild();
            log_live_scope_transition("pointer", scope_action,
                                      scope ? scope->sheet_path.c_str() : "", hits.size());
        }

        const double x = event.world_x;
        const double y = event.world_y;
        if (!std::isfinite(x) || !std::isfinite(y)) {
            clear_tooltip();
            return;
        }

        const std::size_t best = kicad_clippy::native_detail::best_overlay_hit(hits, x, y);

        if (best == std::numeric_limits<std::size_t>::max()) {
            clear_tooltip();
            return;
        }
        // Redraw even when the same diagnostic remains under the pointer so
        // the GAL callout follows pointer movement within that mark.
        hovered_hit = best;
        draw_tooltip(hits[best], event);
    }

    static std::int32_t canvas_input(std::uint64_t, const KUA_UiCanvasInputEvent* event, void* user_data)
    {
        if (!event || !user_data)
            return 0;
        auto* self = static_cast<DiagnosticOverlayController*>(user_data);
        self->handle_event(*event);
        // Never consume native canvas input; KiCad keeps its normal hover/tool/selection behavior.
        return 0;
    }

  public:
    void initialize(const KUA_HostApi* api, kua::editor_frame_handle editor_frame)
    {
        host = api;
        frame = editor_frame;
        kua::graphics_client graphics(host);
        markings_overlay = graphics.create_overlay(frame);
        tooltip_overlay = graphics.create_overlay(frame);
    }

    void activate_input()
    {
        if (closed || input_subscription || !host || !frame || !host->graphics ||
            !host->graphics->ui_canvas_input_subscribe)
            return;
        input_subscription = host->graphics->ui_canvas_input_subscribe(
            frame.value(), &DiagnosticOverlayController::canvas_input, this);
    }

    void set_report(const std::string& root_uuid, const std::shared_ptr<DiagnosticMarks>& report_marks,
                    const std::shared_ptr<std::vector<std::size_t>>& visible)
    {
        document_uuid = root_uuid;
        root_sheet_path.clear();
        kua::editor_client editor(host, frame);
        if (const auto paths = editor.sheet_paths(root_uuid); paths && !paths->empty()) {
            const auto root = std::min_element(
                paths->begin(), paths->end(),
                [](const std::string& left, const std::string& right) { return left.size() < right.size(); });
            if (root != paths->end())
                root_sheet_path = *root;
        }
        marks = report_marks;
        visible_indices = visible;
        rebuild();
    }

    void refresh()
    {
        rebuild();
    }

    [[nodiscard]] std::size_t visible_hit_count() const noexcept
    {
        return hits.size();
    }

    void check_scope()
    {
        if (closed || document_uuid.empty())
            return;
        kua::editor_client editor(host, frame);
        const auto scope = editor.active_scope();
        const auto scope_action = kicad_clippy::native_detail::overlay_scope_action(
            document_uuid, drawn_document_uuid, drawn_sheet_path,
            scope ? std::string_view(scope->document_uuid) : std::string_view{},
            scope ? std::string_view(scope->sheet_path) : std::string_view{}, scope.has_value());
        if (scope_action == kicad_clippy::native_detail::OverlayScopeAction::clear) {
            clear_markings();
            log_live_scope_transition("timer", scope_action,
                                      scope ? scope->sheet_path.c_str() : "", hits.size());
            return;
        }
        if (scope_action == kicad_clippy::native_detail::OverlayScopeAction::rebuild) {
            rebuild();
            log_live_scope_transition("timer", scope_action,
                                      scope ? scope->sheet_path.c_str() : "", hits.size());
        }
    }

    [[nodiscard]] bool needs_scope_poll() const
    {
        return !closed && !marks->empty();
    }

    void close()
    {
        if (closed)
            return;
        closed = true;
        if (host && input_subscription && host->graphics && host->graphics->ui_canvas_input_unsubscribe)
            (void)host->graphics->ui_canvas_input_unsubscribe(input_subscription);
        input_subscription = 0;
        if (host) {
            kua::graphics_client graphics(host);
            if (tooltip_overlay)
                (void)graphics.destroy_overlay(*tooltip_overlay);
            if (markings_overlay)
                (void)graphics.destroy_overlay(*markings_overlay);
        }
        tooltip_overlay.reset();
        markings_overlay.reset();
        hits.clear();
        marks->clear();
        visible_indices->clear();
        root_sheet_path.clear();
    }
};

class Editor final : public wxEvtHandler
{
    wxTimer timer{this};
    wxWeakRef<wxFrame> frame;
    wxWeakRef<wxMenu> menu;
    wxWeakRef<wxPanel> report_panel;
    wxWeakRef<wxStaticText> report_summary;
    wxWeakRef<wxListCtrl> report_rows;
    wxWeakRef<wxTextCtrl> report_detail;
    wxWeakRef<wxSearchCtrl> report_search;
    wxWeakRef<wxChoice> report_severity;
    wxWeakRef<wxStaticText> report_filter_status;
    wxWeakRef<wxGauge> report_progress;
    wxWeakRef<wxProgressDialog> load_progress_dialog;
    Send send;
    const KUA_HostApi* host{};
    kua::editor_frame_handle editor_frame;
    kua::aui_manager_handle report_manager;
    kua::window_handle report_panel_handle;
    std::shared_ptr<DiagnosticRows> report_diagnostic_rows = std::make_shared<DiagnosticRows>();
    std::shared_ptr<DiagnosticDetails> report_details = std::make_shared<DiagnosticDetails>();
    std::shared_ptr<std::vector<std::size_t>> report_visible_indices =
        std::make_shared<std::vector<std::size_t>>();
    std::shared_ptr<DiagnosticMarks> report_marks = std::make_shared<DiagnosticMarks>();
    std::shared_ptr<std::string> report_document_uuid = std::make_shared<std::string>();
    std::shared_ptr<DiagnosticOverlayController> overlay_state =
        std::make_shared<DiagnosticOverlayController>();
    std::shared_ptr<RustLintJob> lint_job;
    std::thread lint_thread;
    std::function<void()> apply_report_filter;
    bool worker_busy{};
    bool closed{};
    bool scheduled_callback_armed{};
    bool option_skip_erc{};
    bool option_strict{};
    std::string option_project;
    std::string option_profile;
    std::string option_policy;
    std::string option_board;
    std::string option_kicad_cli;

    std::string show_lint_options_dialog()
    {
        auto* owner = frame.get();
        if (closed || !owner)
            throw std::runtime_error("The Eeschema editor has closed.");

        wxDialog dialog(owner, wxID_ANY, "KiCad Clippy lint options", wxDefaultPosition,
                        owner->FromDIP(wxSize(760, 500)), wxDEFAULT_DIALOG_STYLE | wxRESIZE_BORDER);
        const int gap = dialog.FromDIP(8);
        auto* layout = new wxBoxSizer(wxVERTICAL);
        auto* intro = new wxStaticText(
            &dialog, wxID_ANY,
            "Configure the existing Rust linter request. Empty optional paths keep their CLI defaults.");
        layout->Add(intro, 0, wxEXPAND | wxALL, gap);

        auto* skip_erc = new wxCheckBox(&dialog, wxID_ANY,
                                       "Skip KiCad ERC (Rust schematic rules still run)");
        skip_erc->SetValue(option_skip_erc);
        layout->Add(skip_erc, 0, wxLEFT | wxRIGHT | wxBOTTOM, gap);

        auto* fields = new wxFlexGridSizer(3, gap, gap);
        fields->AddGrowableCol(1, 1);
        const auto add_path_field = [&](const wxString& label, const std::string& initial,
                                        const wxString& title, const wxString& wildcard) {
            fields->Add(new wxStaticText(&dialog, wxID_ANY, label), 0, wxALIGN_CENTER_VERTICAL);
            auto* field = new wxTextCtrl(&dialog, wxID_ANY, wxString::FromUTF8(initial.c_str()));
            fields->Add(field, 1, wxEXPAND);
            auto* browse = new wxButton(&dialog, wxID_ANY, "Browse…");
            browse->Bind(wxEVT_BUTTON,
                         [&dialog, field, title, wildcard](wxCommandEvent&) {
                             wxFileDialog picker(&dialog, title, wxString(), field->GetValue(), wildcard,
                                                 wxFD_OPEN | wxFD_FILE_MUST_EXIST);
                             if (picker.ShowModal() == wxID_OK)
                                 field->ChangeValue(picker.GetPath());
                         });
            fields->Add(browse, 0, wxALIGN_CENTER_VERTICAL);
            return field;
        };

        auto* project = add_path_field(
            "KiCad project (.kicad_pro)", option_project, "Select KiCad project",
            "KiCad project (*.kicad_pro)|*.kicad_pro|All files (*.*)|*.*");
        auto* profile = add_path_field(
            "Component-intent profile (.json)", option_profile, "Select component-intent profile",
            "JSON profile (*.json)|*.json|All files (*.*)|*.*");
        auto* policy = add_path_field(
            "Rule policy (.toml)", option_policy, "Select Clippy rule policy",
            "TOML policy (*.toml)|*.toml|All files (*.*)|*.*");
        auto* board = add_path_field(
            "KiCad board (.kicad_pcb)", option_board, "Select KiCad board",
            "KiCad board (*.kicad_pcb)|*.kicad_pcb|All files (*.*)|*.*");
        auto* kicad_cli = add_path_field(
            "kicad-cli path or command", option_kicad_cli, "Select KiCad CLI executable",
            "Executable or command path (*.*)|*.*");
        layout->Add(fields, 0, wxEXPAND | wxLEFT | wxRIGHT | wxBOTTOM, gap);

        auto* strict = new wxCheckBox(&dialog, wxID_ANY,
                                      "Strict profile validation (requires a component-intent profile)");
        strict->SetValue(option_strict);
        layout->Add(strict, 0, wxLEFT | wxRIGHT | wxBOTTOM, gap);
        auto* hint = new wxStaticText(
            &dialog, wxID_ANY,
            "Board checks and strict validation require a profile. The kicad-cli field may be a command name "
            "resolved through PATH or an explicit executable path.");
        layout->Add(hint, 0, wxEXPAND | wxLEFT | wxRIGHT | wxBOTTOM, gap);

        auto* buttons = new wxStdDialogButtonSizer();
        buttons->AddButton(new wxButton(&dialog, wxID_OK));
        buttons->AddButton(new wxButton(&dialog, wxID_CANCEL));
        buttons->Realize();
        layout->Add(buttons, 0, wxEXPAND | wxALL, gap);

        dialog.SetSizer(layout);
        dialog.SetMinSize(owner->FromDIP(wxSize(650, 430)));
        dialog.SetSize(owner->FromDIP(wxSize(760, 500)));
        dialog.Layout();
        dialog.CentreOnParent();

        while (dialog.ShowModal() == wxID_OK) {
            const std::string project_path = wx_to_utf8(project->GetValue());
            const std::string profile_path = wx_to_utf8(profile->GetValue());
            const std::string policy_path = wx_to_utf8(policy->GetValue());
            const std::string board_path = wx_to_utf8(board->GetValue());
            const std::string cli_path = wx_to_utf8(kicad_cli->GetValue());
            const bool strict_enabled = strict->GetValue();

            if ((strict_enabled || !board_path.empty()) && profile_path.empty()) {
                wxMessageBox("A component-intent profile is required for strict validation and board checks.",
                             "KiCad Clippy", wxOK | wxICON_WARNING, &dialog);
                continue;
            }

            option_skip_erc = skip_erc->GetValue();
            option_strict = strict_enabled;
            option_project = project_path;
            option_profile = profile_path;
            option_policy = policy_path;
            option_board = board_path;
            option_kicad_cli = cli_path;

            return std::string("{\"skip_erc\":") + (option_skip_erc ? "true" : "false") +
                   ",\"strict\":" + (option_strict ? "true" : "false") +
                   ",\"project\":" + json_quoted(option_project) +
                   ",\"profile\":" + json_quoted(option_profile) +
                   ",\"policy\":" + json_quoted(option_policy) +
                   ",\"board\":" + json_quoted(option_board) +
                   ",\"kicad_cli\":" + json_quoted(option_kicad_cli) + "}";
        }
        return {};
    }

    void create_report_pane()
    {
        auto* owner = frame.get();
        if (!owner || !host)
            throw std::runtime_error("The Eeschema editor has closed.");

        kua::window_client windows(host);
        kua::aui_client docking(host);
        const auto manager = docking.manager_for(editor_frame);
        if (!manager)
            throw std::runtime_error("The Eeschema editor does not expose a native AUI docking manager.");

        const auto panel_handle =
            windows.create(editor_frame, KUA_UI_WINDOW_PANEL, wxID_ANY, "KiCad Clippy diagnostics", wxTAB_TRAVERSAL);
        if (!panel_handle)
            throw std::runtime_error("KUA could not create the KiCad Clippy diagnostics panel.");

        auto* panel = wxDynamicCast(kua::borrowed_wx_window(host, panel_handle->value()).get(), wxPanel);
        if (!panel) {
            (void)windows.destroy(*panel_handle);
            throw std::runtime_error("KUA could not resolve the KiCad Clippy diagnostics panel.");
        }

        panel->SetName("kicad.clippy.diagnostics");
        panel->SetLabel("KiCad Clippy diagnostics");
        const int gap = panel->FromDIP(8);

        auto* layout = new wxBoxSizer(wxVERTICAL);
        auto* summary = new wxStaticText(panel, wxID_ANY, "Run KiCad Clippy to populate diagnostics.");
        summary->SetName("kicad.clippy.diagnostics.summary");
        layout->Add(summary, 0, wxEXPAND | wxALL, gap);

        auto* progress = new wxGauge(panel, wxID_ANY, 100, wxDefaultPosition,
                                     panel->FromDIP(wxSize(-1, 12)), wxGA_HORIZONTAL);
        progress->SetName("kicad.clippy.diagnostics.progress");
        progress->SetToolTip("KiCad Clippy is running in a background worker.");
        progress->Hide();
        layout->Add(progress, 0, wxEXPAND | wxLEFT | wxRIGHT | wxBOTTOM, gap);

        auto* filter_layout = new wxBoxSizer(wxHORIZONTAL);
        auto* search = new wxSearchCtrl(panel, wxID_ANY);
        search->SetName("kicad.clippy.diagnostics.search");
        search->SetDescriptiveText("Search diagnostics");
        search->SetToolTip("Search severity, rule, message, sheet and exclusion state.");
        filter_layout->Add(search, 1, wxEXPAND | wxRIGHT, gap);

        auto* severity = new wxChoice(panel, wxID_ANY);
        severity->SetName("kicad.clippy.diagnostics.severity");
        severity->Append("All severities");
        severity->SetSelection(0);
        filter_layout->Add(severity, 0, wxALIGN_CENTER_VERTICAL);
        layout->Add(filter_layout, 0, wxEXPAND | wxLEFT | wxRIGHT | wxBOTTOM, gap);

        auto* filter_status = new wxStaticText(panel, wxID_ANY, "No diagnostics available yet.");
        filter_status->SetName("kicad.clippy.diagnostics.filter-status");
        layout->Add(filter_status, 0, wxLEFT | wxRIGHT | wxBOTTOM, gap);

        auto* list = new wxListCtrl(panel, wxID_ANY, wxDefaultPosition, wxDefaultSize,
                                    wxLC_REPORT | wxLC_SINGLE_SEL | wxLC_HRULES | wxLC_VRULES);
        list->SetName("kicad.clippy.diagnostics.rows");
        list->InsertColumn(0, "Severity", wxLIST_FORMAT_LEFT, panel->FromDIP(88));
        list->InsertColumn(1, "Rule", wxLIST_FORMAT_LEFT, panel->FromDIP(92));
        list->InsertColumn(2, "Diagnostic", wxLIST_FORMAT_LEFT, panel->FromDIP(480));
        list->InsertColumn(3, "Sheet", wxLIST_FORMAT_LEFT, panel->FromDIP(190));
        list->InsertColumn(4, "Excluded", wxLIST_FORMAT_LEFT, panel->FromDIP(75));
        layout->Add(list, 1, wxEXPAND | wxLEFT | wxRIGHT | wxBOTTOM, gap);

        auto* detail = new wxTextCtrl(panel, wxID_ANY, {}, wxDefaultPosition, panel->FromDIP(wxSize(-1, 150)),
                                      wxTE_MULTILINE | wxTE_READONLY | wxTE_BESTWRAP | wxTE_RICH2);
        detail->SetName("kicad.clippy.diagnostics.detail");
        detail->SetMargins(panel->FromDIP(8), panel->FromDIP(6));
        layout->Add(detail, 0, wxEXPAND | wxLEFT | wxRIGHT | wxBOTTOM, gap);

        panel->SetSizer(layout);
        panel->SetMinSize(panel->FromDIP(wxSize(560, 260)));

        // Child-control callbacks capture weak windows and copied report snapshots,
        // never the Editor instance. Visible row indices map filtered rows back to
        // their original diagnostic/detail entries.
        const wxWeakRef<wxListCtrl> rows_weak(list);
        const wxWeakRef<wxTextCtrl> detail_weak(detail);
        const wxWeakRef<wxSearchCtrl> search_weak(search);
        const wxWeakRef<wxChoice> severity_weak(severity);
        const wxWeakRef<wxStaticText> filter_status_weak(filter_status);
        const auto overlay_snapshot = overlay_state;
        const auto rows_snapshot = report_diagnostic_rows;
        const auto details_snapshot = report_details;
        const auto visible_snapshot = report_visible_indices;
        apply_report_filter = [rows_weak, detail_weak, search_weak, severity_weak,
                               filter_status_weak, rows_snapshot, details_snapshot,
                               visible_snapshot, overlay_snapshot]() {
            auto* list_control = rows_weak.get();
            auto* search_control = search_weak.get();
            auto* severity_control = severity_weak.get();
            if (!list_control || !search_control || !severity_control)
                return;

            const wxString needle = search_control->GetValue().Lower();
            const std::string selected_severity =
                severity_control->GetStringSelection().ToStdString(wxConvUTF8);
            const std::size_t total = rows_snapshot->size();
            visible_snapshot->clear();
            list_control->Freeze();
            list_control->DeleteAllItems();

            for (std::size_t source_index = 0; source_index < total; ++source_index) {
                const auto& cells = (*rows_snapshot)[source_index];
                if (selected_severity != "All severities" &&
                    (cells.empty() || cells.front() != selected_severity))
                    continue;

                bool matches = needle.empty();
                if (!matches) {
                    for (const auto& value : cells) {
                        if (wxString::FromUTF8(value.c_str()).Lower().Find(needle) != wxNOT_FOUND) {
                            matches = true;
                            break;
                        }
                    }
                }
                if (!matches)
                    continue;

                visible_snapshot->push_back(source_index);
                const auto cell = [&](std::size_t column) -> wxString {
                    return column < cells.size() ? wxString::FromUTF8(cells[column].c_str()) : wxString{};
                };
                const long index = list_control->InsertItem(list_control->GetItemCount(), cell(0));
                list_control->SetItem(index, 1, cell(1));
                list_control->SetItem(index, 2, cell(2));
                list_control->SetItem(index, 3, cell(3));
                list_control->SetItem(index, 4, cell(4));
            }
            list_control->Thaw();

            const std::size_t visible_count = visible_snapshot->size();
            if (auto* status = filter_status_weak.get()) {
                std::string message;
                if (total == 0)
                    message = "No diagnostics reported.";
                else if (visible_count == 0)
                    message = "No diagnostics match the current filters.";
                else
                    message = std::to_string(visible_count) + " of " + std::to_string(total) +
                              " diagnostics shown.";
                status->SetLabel(wxString::FromUTF8(message.c_str()));
            }

            if (auto* control = detail_weak.get()) {
                if (total == 0)
                    control->ChangeValue("No diagnostics were reported for this schematic.");
                else if (visible_count == 0)
                    control->ChangeValue("No diagnostics match the current filters.");
                else
                    control->ChangeValue("Select a diagnostic row to see its explanation, suggested help, source span and related items.");
            }
            overlay_snapshot->refresh();
        };

        list->Bind(wxEVT_LIST_ITEM_SELECTED,
                   [detail_weak, details_snapshot, visible_snapshot](wxListEvent& event) {
            auto* control = detail_weak.get();
            if (!control)
                return;
            const long index = event.GetIndex();
            const auto& visible = *visible_snapshot;
            const auto& details = *details_snapshot;
            if (index >= 0 && static_cast<std::size_t>(index) < visible.size()) {
                const std::size_t source_index = visible[static_cast<std::size_t>(index)];
                if (source_index < details.size())
                    control->ChangeValue(wxString::FromUTF8(details[source_index].c_str()));
            }
        });

        search->Bind(wxEVT_TEXT, [filter = apply_report_filter](wxCommandEvent&) { filter(); });
        severity->Bind(wxEVT_CHOICE, [filter = apply_report_filter](wxCommandEvent&) { filter(); });

        KUA_AuiPaneOptions options{};
        options.name = "kicad_clippy.diagnostics";
        options.caption = "KiCad Clippy diagnostics";
        options.direction = KUA_AUI_BOTTOM;
        options.layer = 0;
        options.row = 0;
        options.position = 0;
        options.best_width = owner->FromDIP(900);
        options.best_height = owner->FromDIP(340);
        options.min_width = owner->FromDIP(560);
        options.min_height = owner->FromDIP(260);
        options.flags = KUA_AUI_CLOSE_BUTTON | KUA_AUI_PIN_BUTTON | KUA_AUI_CAPTION_VISIBLE |
                        KUA_AUI_PANE_BORDER | KUA_AUI_MOVABLE | KUA_AUI_RESIZABLE | KUA_AUI_FLOATABLE |
                        KUA_AUI_DOCKABLE | KUA_AUI_TOP_DOCKABLE | KUA_AUI_BOTTOM_DOCKABLE |
                        KUA_AUI_LEFT_DOCKABLE | KUA_AUI_RIGHT_DOCKABLE;

        if (docking.add_pane(*manager, *panel_handle, options) != kua::aui_operation_result::applied) {
            (void)windows.destroy(*panel_handle);
            throw std::runtime_error("KiCad rejected the KiCad Clippy diagnostics pane.");
        }
        if (docking.update(*manager) != kua::aui_operation_result::applied) {
            const auto detached = docking.detach_pane(*manager, *panel_handle);
            if (detached == kua::aui_operation_result::applied ||
                !aui_contains_window(docking, *manager, *panel_handle))
                (void)windows.destroy(*panel_handle);
            throw std::runtime_error("KiCad could not apply the diagnostics pane docking layout.");
        }

        report_manager = *manager;
        report_panel_handle = *panel_handle;
        report_panel = panel;
        report_summary = summary;
        report_rows = list;
        report_detail = detail;
        report_search = search;
        report_severity = severity;
        report_filter_status = filter_status;
        report_progress = progress;
    }

    void show_report_pane()
    {
        if (closed)
            return;
        if (!report_panel)
            create_report_pane();

        kua::aui_client docking(host);
        if (docking.show_pane(report_manager, report_panel_handle, true) == kua::aui_operation_result::error)
            throw std::runtime_error("KiCad could not show the diagnostics pane.");
        if (docking.update(report_manager) != kua::aui_operation_result::applied)
            throw std::runtime_error("KiCad could not update the diagnostics pane layout.");
        if (report_panel)
            if (auto* top = wxGetTopLevelParent(report_panel.get()))
                top->Raise();
    }

    void destroy_report_pane()
    {
        if (!host || !report_panel_handle)
            return;
        kua::aui_client docking(host);
        kua::window_client windows(host);
        const auto detached = docking.detach_pane(report_manager, report_panel_handle);
        if (detached == kua::aui_operation_result::applied)
            (void)docking.update(report_manager);
        else if (detached == kua::aui_operation_result::error &&
                 aui_contains_window(docking, report_manager, report_panel_handle)) {
            // Do not destroy a wxWindow while the native manager still owns a pane reference.
            report_panel_handle = {};
            report_manager = {};
            return;
        }
        (void)windows.destroy(report_panel_handle);
        report_panel_handle = {};
        report_manager = {};
    }

    bool ensure_menu()
    {
        auto* owner = frame.get();
        auto* bar = owner ? owner->GetMenuBar() : nullptr;
        if (!bar)
            return false;
        if (menu && menu->GetMenuBar() == bar)
            return true;

        auto owned = std::make_unique<wxMenu>();
        auto* lint = owned->Append(wxID_ANY, "Lint active schematic…",
                                   "Run kicad-clippy on the saved active schematic");
        owned->Bind(wxEVT_MENU,
                    [this](wxCommandEvent&) {
                        try {
                            const std::string options = show_lint_options_dialog();
                            if (!options.empty() && send)
                                send("lint", options);
                        } catch (const std::exception& error) {
                            notify(error.what(), true);
                        }
                    },
                    lint->GetId());
        owned->AppendSeparator();
        auto* show = owned->Append(wxID_ANY, "Show diagnostics…",
                                   "Open the KiCad Clippy diagnostics pane");
        owned->Bind(wxEVT_MENU,
                    [this](wxCommandEvent&) {
                        try {
                            show_report_pane();
                        } catch (const std::exception& error) {
                            notify(error.what(), true);
                        }
                    },
                    show->GetId());
        if (!bar->Append(owned.get(), "&Clippy"))
            return false;
        menu = owned.release();
        return true;
    }

    void on_idle(wxIdleEvent& event)
    {
        event.Skip();
        if (frame && !frame->IsBeingDeleted())
            (void)ensure_menu();
    }

  public:
    explicit Editor(const py::function& callback)
        : send(kua::embedded_python::native_editor::callback(callback))
    {
        const auto current = kua::embedded_python::native_editor::current();
        host = current.host;
        editor_frame = current.frame;
        auto* window = kua::borrowed_wx_window(host, editor_frame.value()).get();
        frame = wxDynamicCast(window, wxFrame);
        if (!frame || !frame->GetMenuBar())
            throw std::runtime_error("KiCad Clippy requires an Eeschema editor menu bar.");
        if (!ensure_menu())
            throw std::runtime_error("KiCad Clippy could not attach its native menu.");

        overlay_state->initialize(host, editor_frame);

        Bind(wxEVT_TIMER, [this](wxTimerEvent&) {
            if (closed)
                return;
            if (scheduled_callback_armed) {
                scheduled_callback_armed = false;
                if (send)
                    send("scheduled", "");
            }
            if (auto* progress = report_progress.get(); progress && progress->IsShown())
                progress->Pulse();

            const auto job = lint_job;
            overlay_state->check_scope();
            if (!job) {
                if (overlay_state->needs_scope_poll())
                    timer.StartOnce(250);
                return;
            }
            if (!job->complete.load(std::memory_order_acquire)) {
                timer.StartOnce(100);
                return;
            }

            std::string response;
            {
                std::lock_guard<std::mutex> lock(job->mutex);
                response = job->response;
            }
            if (lint_thread.joinable())
                lint_thread.join();
            if (lint_job == job)
                lint_job.reset();
            set_busy(false);
            if (send)
                send("lint_complete", response);
        });
        frame->Bind(wxEVT_IDLE, &Editor::on_idle, this);
    }

    ~Editor() { close(); }

    void activate_canvas_input()
    {
        if (!closed)
            overlay_state->activate_input();
    }

    void clear_load_progress_observer()
    {
        if (auto* progress = load_progress_dialog.get())
            progress->Unbind(wxEVT_DESTROY, &Editor::on_load_progress_destroy, this);
        load_progress_dialog = nullptr;
    }

    void on_load_progress_destroy(wxWindowDestroyEvent& event)
    {
        event.Skip();
        load_progress_dialog = nullptr;
        if (closed)
            return;
        scheduled_callback_armed = true;
        timer.StartOnce(1);
    }

    bool defer_until_load_progress_closed()
    {
        if (closed)
            return false;

        // KiCad may hide and re-show this progress dialog during the bus migration
        // and connectivity passes. Wait for destruction rather than treating a hide as completion.
        if (load_progress_dialog.get())
            return true;

        for (wxWindowList::compatibility_iterator node = wxTopLevelWindows.GetFirst(); node;
             node = node->GetNext()) {
            auto* window = node->GetData();
            auto* progress = wxDynamicCast(window, wxProgressDialog);
            if (!progress || !progress->IsShown())
                continue;
            load_progress_dialog = progress;
            progress->Bind(wxEVT_DESTROY, &Editor::on_load_progress_destroy, this);
            return true;
        }
        return false;
    }

    void schedule(int milliseconds)
    {
        if (closed)
            return;
        scheduled_callback_armed = true;
        timer.StartOnce(std::max(1, milliseconds));
    }

    std::string root_schematic_path() const
    {
        if (closed || !host || !editor_frame)
            return {};
        kua::editor_client editor(host, editor_frame);
        const auto path = editor.root_schematic_path();
        return path.value_or(std::string{});
    }

    void start_lint(const std::string& request_json)
    {
        if (closed)
            throw std::runtime_error("The Eeschema editor has closed.");
        if (lint_job)
            throw std::runtime_error("KiCad Clippy is already linting this schematic.");
        if (request_json.empty() || request_json.size() > 1024 * 1024)
            throw std::runtime_error("The Rust lint request must contain between 1 byte and 1 MiB of JSON.");

        auto* const worker_registry = &retired_worker_threads();
        auto job = std::make_shared<RustLintJob>();
        lint_job = job;
        set_busy(true);
        timer.StartOnce(100);

        try {
            lint_thread = std::thread([job, request = request_json, worker_registry]() {
                std::string response;
                try {
                    const auto* bytes = reinterpret_cast<const std::uint8_t*>(request.data());
                    char* raw = kicad_clippy_lint_json(bytes, request.size());
                    if (raw) {
                        response.assign(raw);
                        kicad_clippy_free_string(raw);
                    } else {
                        response = R"({"ok":false,"error":"Rust FFI response allocation failed"})";
                    }
                } catch (...) {
                    response = R"({"ok":false,"error":"Native worker failed while calling the Rust lint library"})";
                }

                {
                    std::lock_guard<std::mutex> lock(job->mutex);
                    job->response = std::move(response);
                }
                job->complete.store(true, std::memory_order_release);
                worker_registry->notify_completion();
            });
        } catch (...) {
            timer.Stop();
            if (lint_job == job)
                lint_job.reset();
            set_busy(false);
            throw;
        }
    }

    void status(const std::string& message)
    {
        if (closed || !frame)
            return;
        if (auto* bar = frame->GetStatusBar())
            bar->SetStatusText(wxString::FromUTF8(message.c_str()));
    }

    void set_busy(bool busy)
    {
        if (closed || worker_busy == busy)
            return;
        worker_busy = busy;
        if (busy && !report_panel) {
            try {
                create_report_pane();
            } catch (const std::exception& error) {
                notify(std::string("Could not create the KiCad Clippy progress pane: ") + error.what(), true);
                return;
            }
        }
        if (busy) {
            try {
                show_report_pane();
            } catch (const std::exception& error) {
                notify(std::string("Could not show the KiCad Clippy progress pane: ") + error.what(), true);
            }
        }
        if (auto* progress = report_progress.get()) {
            progress->Show(busy);
            if (busy)
                progress->Pulse();
            else
                progress->SetValue(0);
        }
        if (auto* panel = report_panel.get())
            panel->Layout();
    }

    void notify(const std::string& message, bool error)
    {
        if (closed)
            return;
        const auto style = wxOK | (error ? wxICON_ERROR : wxICON_INFORMATION);
        wxMessageBox(wxString::FromUTF8(message), "KiCad Clippy", style, frame.get());
    }

    std::size_t render_report(const std::string& summary, const DiagnosticRows& rows,
                              const DiagnosticDetails& details, const std::string& document_uuid,
                              const DiagnosticMarks& marks)
    {
        if (closed)
            return 0;
        if (!report_panel)
            create_report_pane();

        *report_diagnostic_rows = rows;
        *report_details = details;
        *report_marks = marks;
        *report_document_uuid = document_uuid;
        report_visible_indices->clear();
        if (auto* control = report_summary.get())
            control->SetLabel(wxString::FromUTF8(summary.c_str()));

        if (auto* search = report_search.get())
            search->ChangeValue(wxString{});
        if (auto* severity = report_severity.get()) {
            std::vector<std::string> available_severities;
            for (const auto& row : rows) {
                if (!row.empty() &&
                    std::find(available_severities.begin(), available_severities.end(), row.front()) ==
                        available_severities.end())
                    available_severities.push_back(row.front());
            }
            std::sort(available_severities.begin(), available_severities.end());

            severity->Freeze();
            severity->Clear();
            severity->Append("All severities");
            for (const auto& value : available_severities)
                severity->Append(wxString::FromUTF8(value.c_str()));
            severity->SetSelection(0);
            severity->Thaw();
        }

        if (apply_report_filter)
            apply_report_filter();
        overlay_state->set_report(document_uuid, report_marks, report_visible_indices);
        if (overlay_state->needs_scope_poll())
            timer.StartOnce(250);
        show_report_pane();
        return overlay_state->visible_hit_count();
    }

    void close()
    {
        if (closed)
            return;
        closed = true;
        worker_busy = false;
        scheduled_callback_armed = false;
        timer.Stop();
        clear_load_progress_observer();
        if (lint_thread.joinable()) {
            try {
                retired_worker_threads().retain(std::move(lint_thread), lint_job);
            } catch (...) {
                // Allocation failure must not let a joinable thread escape its owning module.
                if (lint_thread.joinable())
                    lint_thread.join();
            }
        }
        lint_job.reset();
        if (frame) {
            frame->Unbind(wxEVT_IDLE, &Editor::on_idle, this);
            auto* bar = frame->GetMenuBar();
            if (bar && menu) {
                for (std::size_t index = 0; index < bar->GetMenuCount(); ++index) {
                    if (bar->GetMenu(index) == menu.get()) {
                        delete bar->Remove(index);
                        break;
                    }
                }
            }
        }
        if (overlay_state)
            overlay_state->close();
        destroy_report_pane();
        apply_report_filter = {};
        report_diagnostic_rows->clear();
        report_marks->clear();
        report_details->clear();
        report_visible_indices->clear();
        menu = nullptr;
        report_panel = nullptr;
        report_summary = nullptr;
        report_rows = nullptr;
        report_detail = nullptr;
        report_search = nullptr;
        report_severity = nullptr;
        report_filter_status = nullptr;
        report_progress = nullptr;
        report_document_uuid->clear();
        frame = nullptr;
        send = {};
    }
};
} // namespace

void kua_bind_plugin(py::module_& module)
{
    py::class_<Editor>(module, "Editor")
        .def(py::init<const py::function&>())
        .def("schedule", &Editor::schedule, py::arg("milliseconds"))
        .def("defer_until_load_progress_closed", &Editor::defer_until_load_progress_closed)
        .def("activate_canvas_input", &Editor::activate_canvas_input)
        .def("status", &Editor::status, py::arg("message"))
        .def("root_schematic_path", &Editor::root_schematic_path)
        .def("start_lint", &Editor::start_lint, py::arg("request_json"))
        .def("set_busy", &Editor::set_busy, py::arg("busy"))
        .def("notify", &Editor::notify, py::arg("message"), py::arg("error") = false)
        .def("render_report", &Editor::render_report, py::arg("summary"), py::arg("rows"), py::arg("details"),
             py::arg("document_uuid"), py::arg("marks"))
        .def("close", &Editor::close);
}
