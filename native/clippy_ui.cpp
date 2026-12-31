/**
 * @file clippy_ui.cpp
 * @brief Minimal native Eeschema menu and message surface for KiCad Clippy.
 *
 * The menu and dialogs are owned by C++/wxWidgets. Python receives only action
 * names and copied strings through the editor-scoped KUA callback.
 */

#include <kicad_unstable_api/kua.hpp>
#include <kicad_unstable_api/native_editor.hpp>
#include <pybind11/pybind11.h>

#include <wx/event.h>
#include <wx/frame.h>
#include <wx/menu.h>
#include <wx/msgdlg.h>
#include <wx/string.h>
#include <wx/statusbr.h>
#include <wx/timer.h>
#include <wx/weakref.h>

#include <algorithm>
#include <cstddef>
#include <functional>
#include <memory>
#include <stdexcept>
#include <string>

namespace py = pybind11;
using Send = std::function<void(const std::string&, const std::string&)>;

namespace
{
class Editor final : public wxEvtHandler
{
    wxTimer timer{this};
    wxWeakRef<wxFrame> frame;
    wxWeakRef<wxMenu> menu;
    Send send;
    bool closed{};

    bool ensure_menu()
    {
        auto* owner = frame.get();
        auto* bar = owner ? owner->GetMenuBar() : nullptr;
        if (!bar)
            return false;
        if (menu && menu->GetMenuBar() == bar)
            return true;

        auto owned = std::make_unique<wxMenu>();
        auto* item = owned->Append(wxID_ANY, "Lint active schematic…",
                                   "Run kicad-clippy on the saved active schematic");
        owned->Bind(wxEVT_MENU,
                    [emit = send](wxCommandEvent&) {
                        if (emit)
                            emit("lint", "");
                    },
                    item->GetId());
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
        auto* window = kua::borrowed_wx_window(current.host, current.frame.value()).get();
        frame = wxDynamicCast(window, wxFrame);
        if (!frame || !frame->GetMenuBar())
            throw std::runtime_error("KiCad Clippy requires an Eeschema editor menu bar");
        if (!ensure_menu())
            throw std::runtime_error("KiCad Clippy could not attach its native menu");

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

    void notify(const std::string& message, bool error)
    {
        if (closed)
            return;
        const auto style = wxOK | (error ? wxICON_ERROR : wxICON_INFORMATION);
        wxMessageBox(wxString::FromUTF8(message.c_str()), "KiCad Clippy", style, frame.get());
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
        menu = nullptr;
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
        .def("notify", &Editor::notify, py::arg("message"), py::arg("error") = false)
        .def("close", &Editor::close);
}
