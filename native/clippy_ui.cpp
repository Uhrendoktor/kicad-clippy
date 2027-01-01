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

#include <wx/event.h>
#include <wx/frame.h>
#include <wx/listctrl.h>
#include <wx/menu.h>
#include <wx/msgdlg.h>
#include <wx/panel.h>
#include <wx/sizer.h>
#include <wx/stattext.h>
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
    Send send;
    const KUA_HostApi* host{};
    kua::editor_frame_handle editor_frame;
    kua::aui_manager_handle report_manager;
    kua::window_handle report_panel_handle;
    std::shared_ptr<DiagnosticDetails> report_details = std::make_shared<DiagnosticDetails>();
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

        // The native child control owns this event binding. Capture a weak control
        // reference and shared copied strings, never the Editor instance.
        const wxWeakRef<wxTextCtrl> detail_weak(detail);
        const auto detail_snapshot = report_details;
        list->Bind(wxEVT_LIST_ITEM_SELECTED, [detail_weak, detail_snapshot](wxListEvent& event) {
            auto* control = detail_weak.get();
            if (!control)
                return;
            const long index = event.GetIndex();
            const auto& details = *detail_snapshot;
            if (index >= 0 && static_cast<std::size_t>(index) < details.size())
                control->ChangeValue(wxString::FromUTF8(details[static_cast<std::size_t>(index)].c_str()));
        });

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

        *report_details = details;
        if (auto* control = report_summary.get())
            control->SetLabel(wxString::FromUTF8(summary.c_str()));
        auto* list = report_rows.get();
        if (list) {
            list->Freeze();
            list->DeleteAllItems();
            for (std::size_t row = 0; row < rows.size(); ++row) {
                const auto& cells = rows[row];
                const auto cell = [&](std::size_t column) -> wxString {
                    return column < cells.size() ? wxString::FromUTF8(cells[column].c_str()) : wxString{};
                };
                const long index = list->InsertItem(list->GetItemCount(), cell(0));
                list->SetItem(index, 1, cell(1));
                list->SetItem(index, 2, cell(2));
                list->SetItem(index, 3, cell(3));
                list->SetItem(index, 4, cell(4));
                list->SetItemData(index, static_cast<long>(row));
            }
            list->Thaw();
        }
        if (auto* detail = report_detail.get()) {
            if (rows.empty())
                detail->ChangeValue("No diagnostics were reported for this schematic.");
            else
                detail->ChangeValue("Select a diagnostic row to see its explanation, suggested help, source span and related items.");
        }
        show_report_pane();
    }

    void close()
    {
        if (closed)
            return;
        closed = true;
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
        menu = nullptr;
        report_panel = nullptr;
        report_summary = nullptr;
        report_rows = nullptr;
        report_detail = nullptr;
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
        .def("notify", &Editor::notify, py::arg("message"), py::arg("error") = false)
        .def("render_report", &Editor::render_report, py::arg("summary"), py::arg("rows"), py::arg("details"))
        .def("close", &Editor::close);
}
