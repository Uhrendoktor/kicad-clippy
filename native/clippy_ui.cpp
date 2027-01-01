/**
 * @file clippy_ui.cpp
 * @brief Native Eeschema menu and dockable diagnostics panel for KiCad Clippy.
 *
 * The C++/wxWidgets binding owns all visible UI. Python supplies only copied,
 * validated report strings and command events through the editor-scoped KUA API.
 */

#include <kicad_unstable_api/aui_client.hpp>
#include <kicad_unstable_api/kua.hpp>
#include <kicad_unstable_api/native_editor.hpp>
#include <kicad_unstable_api/window_client.hpp>
#include <pybind11/pybind11.h>
#include <pybind11/stl.h>

#include <wx/choice.h>
#include <wx/event.h>
#include <wx/frame.h>
#include <wx/gauge.h>
#include <wx/listctrl.h>
#include <wx/menu.h>
#include <wx/msgdlg.h>
#include <wx/panel.h>
#include <wx/sizer.h>
#include <wx/stattext.h>
#include <wx/searchctrl.h>
#include <wx/statusbr.h>
#include <wx/string.h>
#include <wx/textctrl.h>
#include <wx/timer.h>
#include <wx/weakref.h>

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <memory>
#include <stdexcept>
#include <string>
#include <vector>

namespace py = pybind11;
using Send = std::function<void(const std::string&, const std::string&)>;
using DiagnosticRows = std::vector<std::vector<std::string>>;
using DiagnosticDetails = std::vector<std::string>;

namespace
{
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
    Send send;
    const KUA_HostApi* host{};
    kua::editor_frame_handle editor_frame;
    kua::aui_manager_handle report_manager;
    kua::window_handle report_panel_handle;
    std::shared_ptr<DiagnosticRows> report_diagnostic_rows = std::make_shared<DiagnosticRows>();
    std::shared_ptr<DiagnosticDetails> report_details = std::make_shared<DiagnosticDetails>();
    std::shared_ptr<std::vector<std::size_t>> report_visible_indices =
        std::make_shared<std::vector<std::size_t>>();
    std::function<void()> apply_report_filter;
    bool worker_busy{};
    bool closed{};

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
        const auto rows_snapshot = report_diagnostic_rows;
        const auto details_snapshot = report_details;
        const auto visible_snapshot = report_visible_indices;

        apply_report_filter = [rows_weak, detail_weak, search_weak, severity_weak,
                               filter_status_weak, rows_snapshot, details_snapshot,
                               visible_snapshot]() {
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
            (void)details_snapshot;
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
                    [emit = send](wxCommandEvent&) {
                        if (emit)
                            emit("lint", "");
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

        Bind(wxEVT_TIMER, [this](wxTimerEvent&) {
            if (auto* progress = report_progress.get(); progress && progress->IsShown())
                progress->Pulse();
            if (send)
                send("tick", "");
        });
        frame->Bind(wxEVT_IDLE, &Editor::on_idle, this);
    }

    ~Editor() { close(); }

    void schedule(int milliseconds)
    {
        if (closed)
            return;
        timer.StartOnce(std::max(1, milliseconds));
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

    void render_report(const std::string& summary, const DiagnosticRows& rows, const DiagnosticDetails& details)
    {
        if (closed)
            return;
        if (!report_panel)
            create_report_pane();

        *report_diagnostic_rows = rows;
        *report_details = details;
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
        show_report_pane();
    }

    void close()
    {
        if (closed)
            return;
        closed = true;
        worker_busy = false;
        timer.Stop();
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
        destroy_report_pane();
        apply_report_filter = {};
        report_diagnostic_rows->clear();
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
        .def("status", &Editor::status, py::arg("message"))
        .def("set_busy", &Editor::set_busy, py::arg("busy"))
        .def("notify", &Editor::notify, py::arg("message"), py::arg("error") = false)
        .def("render_report", &Editor::render_report, py::arg("summary"), py::arg("rows"), py::arg("details"))
        .def("close", &Editor::close);
}
