#include "pf.hpp"
#include "spec_tables.hpp"
#include "../../components/ppfr_face/include/dct_kernel.hpp"
#include "../../components/ppfr_face/include/half.hpp"
#include <cmath>
#include <cstring>
#include <limits>

namespace pf {
static_assert(sizeof(float) == 4 && std::numeric_limits<float>::is_iec559);
void convert(const uint8_t *rgb, float *color) {
    ppfr::kernel::convert(rgb, color, spec::matrix, spec::offset, spec::shift);
}
void bdct(const float *color, float *full) {
    ppfr::kernel::bdct(color, full, spec::basis);
}
void prune(const float *full, float *pruned) {
    for (int c = 0; c < 3; ++c)
        for (int j = 0; j < 54; ++j)
            std::memcpy(pruned+(c*54+j)*blocks, full+(c*64+spec::kept[j])*blocks, blocks*sizeof(float));
}
void normalize(const float *pruned, float *normalized) {
    for (int j = 0; j < 162; ++j)
        for (int k = 0; k < blocks; ++k)
            normalized[j*blocks+k] = (pruned[j*blocks+k]-spec::mean[j])/(spec::stddev[j]+spec::eps);
}
void select(const float *normalized, int subset, int permutation, float *selected) {
    for (int c = 0; c < 3; ++c)
        for (int k = 0; k < 9; ++k) {
            int j = spec::subsets[subset][spec::perms[permutation][k]];
            std::memcpy(selected+(c*9+k)*blocks, normalized+(c*54+j)*blocks, blocks*sizeof(float));
        }
}

uint16_t half(float value) { return ppfr::kernel::half(value); }
void encode(const float *src, size_t count, bool fp16, uint8_t *dst) {
    const int width = fp16 ? 2 : 4;
    for (size_t i = 0; i < count; ++i) {
        uint32_t bits;
        if (fp16) bits = half(src[i]);
        else std::memcpy(&bits, src+i, 4);
        for (int j=0; j<width; ++j) dst[i*width+j] = uint8_t(bits>>(8*j));
    }
}
}
