#ifndef KICAD_CLIPPY_OVERLAY_HIT_TEST_HPP
#define KICAD_CLIPPY_OVERLAY_HIT_TEST_HPP

#include <cmath>
#include <cstddef>
#include <limits>

namespace kicad_clippy::native_detail
{
/*
 * Select the smallest diagnostic hit box containing the pointer. Equal-area
 * overlaps resolve by stable diagnostic index, independent of vector order.
 * The sentinel is returned when the pointer is invalid or hits no mark.
 */
template <typename HitRange>
[[nodiscard]] std::size_t best_overlay_hit(const HitRange& hits, double x, double y) noexcept
{
    const std::size_t no_hit = std::numeric_limits<std::size_t>::max();
    if (!std::isfinite(x) || !std::isfinite(y))
        return no_hit;

    std::size_t best = no_hit;
    double best_area = std::numeric_limits<double>::infinity();
    std::size_t best_diagnostic = no_hit;
    for (std::size_t index = 0; index < hits.size(); ++index) {
        const auto& hit = hits[index];
        if (x < hit.left || x > hit.right || y < hit.top || y > hit.bottom)
            continue;
        if (hit.area < best_area ||
            (hit.area == best_area && hit.diagnostic_index < best_diagnostic)) {
            best = index;
            best_area = hit.area;
            best_diagnostic = hit.diagnostic_index;
        }
    }
    return best;
}
} // namespace kicad_clippy::native_detail

#endif // KICAD_CLIPPY_OVERLAY_HIT_TEST_HPP
