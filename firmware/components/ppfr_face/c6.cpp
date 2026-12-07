#include "c6.hpp"
#include "c6_tables.hpp"
#include "dct_kernel.hpp"
#include "half.hpp"

namespace ppfr::c6 {
void convert(const uint8_t* rgb, float* color) {
    kernel::convert(rgb, color, c6_tables::matrix, c6_tables::offset, c6_tables::shift);
}

void bdct(const float* color, float* full) {
    kernel::bdct(color, full, c6_tables::basis);
}

void gather(const float* full, unsigned subset, unsigned permutation, float* selected) {
    const auto& full_index = c6_tables::full[subset][permutation];
    const auto& pruned_index = c6_tables::pruned[subset][permutation];
    for (int channel = 0; channel < 63; ++channel) {
        const auto index = pruned_index[channel];
        const float mean = c6_tables::mean[index];
        const float divisor = c6_tables::stddev[index] + c6_tables::eps;
        for (int block = 0; block < blocks; ++block) {
            selected[channel * blocks + block] =
                (full[full_index[channel] * blocks + block] - mean) / divisor;
        }
    }
}

bool encode(const float* selected, uint8_t* payload) {
    for (int index = 0; index < count; ++index) {
        const uint16_t half = kernel::half(selected[index]);
        if ((half & 0x7c00) == 0x7c00) return false;
        payload[2 * index] = static_cast<uint8_t>(half);
        payload[2 * index + 1] = static_cast<uint8_t>(half >> 8);
    }
    return true;
}
}
