#include "overlay_hit_test.hpp"

#include <array>
#include <cassert>
#include <cstddef>
#include <limits>

struct Hit
{
    double left;
    double top;
    double right;
    double bottom;
    double area;
    std::size_t diagnostic_index;
};

int main()
{
    using kicad_clippy::native_detail::best_overlay_hit;
    const std::array<Hit, 4> hits{{
        {0.0, 0.0, 10.0, 10.0, 100.0, 2},
        {2.0, 2.0, 6.0, 6.0, 16.0, 7},
        {2.0, 2.0, 6.0, 6.0, 16.0, 3},
        {20.0, 20.0, 30.0, 30.0, 1.0, 1},
    }};

    // The tightest overlapping box wins; equal areas use diagnostic order,
    // not the order in which the geometry happened to be appended.
    assert(best_overlay_hit(hits, 3.0, 3.0) == std::size_t{2});
    assert(best_overlay_hit(hits, 15.0, 15.0) == std::numeric_limits<std::size_t>::max());
    assert(best_overlay_hit(hits, std::numeric_limits<double>::quiet_NaN(), 3.0) ==
           std::numeric_limits<std::size_t>::max());
    return 0;
}
