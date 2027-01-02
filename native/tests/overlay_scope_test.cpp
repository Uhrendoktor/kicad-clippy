#include "overlay_scope.hpp"

#include <cassert>
#include <string_view>

using kicad_clippy::native_detail::OverlayScopeAction;
using kicad_clippy::native_detail::overlay_scope_action;

int main()
{
    constexpr std::string_view root = "root-document";
    constexpr std::string_view root_sheet = "/root";
    constexpr std::string_view first_child = "/root/first-child";
    constexpr std::string_view second_child = "/root/second-child";

    // A report drawn for the exact active document and sheet remains visible.
    assert(overlay_scope_action(root, root, first_child, root, first_child, true) ==
           OverlayScopeAction::keep);

    // A sibling sheet is a distinct instance even though its document UUID is shared.
    assert(overlay_scope_action(root, root, first_child, root, second_child, true) ==
           OverlayScopeAction::rebuild);

    // Switching to the root sheet rebuilds the root-scoped marks.
    assert(overlay_scope_action(root, root, second_child, root, root_sheet, true) ==
           OverlayScopeAction::rebuild);

    // Switching to another document, or losing the active scope, clears stale marks.
    assert(overlay_scope_action(root, root, first_child, "other-document", "/other", true) ==
           OverlayScopeAction::clear);
    assert(overlay_scope_action(root, root, first_child, {}, {}, false) ==
           OverlayScopeAction::clear);

    // After clearing for another document, returning to the root rebuilds from scratch.
    assert(overlay_scope_action(root, {}, {}, root, second_child, true) ==
           OverlayScopeAction::rebuild);

    // Before a report has an owning root UUID, scope polling has nothing to change.
    assert(overlay_scope_action({}, {}, {}, root, second_child, true) ==
           OverlayScopeAction::keep);
    return 0;
}
