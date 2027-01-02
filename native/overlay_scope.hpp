#ifndef KICAD_CLIPPY_OVERLAY_SCOPE_HPP
#define KICAD_CLIPPY_OVERLAY_SCOPE_HPP

#include <string_view>

namespace kicad_clippy::native_detail
{
enum class OverlayScopeAction
{
    keep,
    clear,
    rebuild,
};

/*
 * Decide how the diagnostic overlays react to KUA's currently active scope.
 * Only the exact root document may display marks. A sheet-instance change
 * inside that document rebuilds geometry; a missing or different document
 * clears the old drawing. Empty root identity means no report is active.
 */
[[nodiscard]] inline OverlayScopeAction overlay_scope_action(
    std::string_view root_document_uuid, std::string_view drawn_document_uuid,
    std::string_view drawn_sheet_path, std::string_view active_document_uuid,
    std::string_view active_sheet_path, bool active_scope_available) noexcept
{
    if (root_document_uuid.empty())
        return OverlayScopeAction::keep;

    if (!active_scope_available || active_document_uuid != root_document_uuid)
        return OverlayScopeAction::clear;

    if (drawn_document_uuid != active_document_uuid || drawn_sheet_path != active_sheet_path)
        return OverlayScopeAction::rebuild;

    return OverlayScopeAction::keep;
}
} // namespace kicad_clippy::native_detail

#endif // KICAD_CLIPPY_OVERLAY_SCOPE_HPP
