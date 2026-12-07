#include "pf.hpp"
#include "spec_tables.hpp"
#include <cmath>
#include <cstring>
#include <limits>

namespace pf {
static_assert(sizeof(float) == 4 && std::numeric_limits<float>::is_iec559);
void convert(const uint8_t *rgb, float *color) {
    for (int p = 0; p < pixels; ++p) {
        for (int c = 0; c < 3; ++c) {
            // Match the rounding of the reference's three-channel dot product.
            float rg = spec::matrix[c][0]*float(rgb[p*3]) + spec::matrix[c][1]*float(rgb[p*3+1]);
            float dot = std::fma(spec::matrix[c][2], float(rgb[p*3+2]), rg);
            color[p*3+c] = (dot + spec::offset[c]) + spec::shift;
        }
    }
}

void bdct(const float *color, float *full) {
    for (int c = 0; c < 3; ++c) {
        for (int by = 0; by < 14; ++by) {
            for (int bx = 0; bx < 14; ++bx) {
                float tmp[8][8];
                for (int u = 0; u < 8; ++u) {
                    for (int x = 0; x < 8; ++x) {
                        float sum = 0;
                        for (int y = 0; y < 8; ++y) {
                            int pixel = (by*8+y)*side + bx*8+x;
                            sum = std::fma(spec::basis[u][y], color[pixel*3+c], sum);
                        }
                        tmp[u][x] = sum;
                    }
                }
                for (int u = 0; u < 8; ++u) {
                    for (int v = 0; v < 8; ++v) {
                        float sum = 0;
                        for (int x = 0; x < 8; ++x)
                            sum = std::fma(tmp[u][x], spec::basis[v][x], sum);
                        full[(64*c+8*u+v)*blocks+by*14+bx] = sum;
                    }
                }
            }
        }
    }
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

// Round the discarded mantissa bits to nearest, ties to even.
static uint32_t rounded(uint32_t bits, unsigned shift) {
    uint32_t kept = bits >> shift, halfway = 1u << (shift-1);
    uint32_t tail = bits & ((halfway<<1)-1);
    return kept + (tail > halfway || (tail == halfway && (kept & 1)));
}
uint16_t half(float value) {
    uint32_t bits;
    std::memcpy(&bits, &value, 4);
    uint16_t sign = (bits >> 16) & 0x8000;
    int exp = int((bits >> 23) & 255) - 127;
    uint32_t frac = bits & 0x7fffff;
    if (exp == 128) return sign | (frac ? 0x7e00 : 0x7c00);
    if (exp > 15) return sign | 0x7c00;
    if (exp < -25) return sign;
    if (exp < -14) return sign | rounded(frac | 0x800000, unsigned(-exp-1));
    return sign | (((exp+15)<<10) + rounded(frac,13));
}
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
