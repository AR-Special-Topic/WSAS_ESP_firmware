#pragma once
#include <cstdint>
#include <cstring>
#include <limits>
namespace ppfr::kernel {
static_assert(sizeof(float) == 4 && std::numeric_limits<float>::is_iec559);
// Round the discarded mantissa bits to nearest, ties to even.
inline uint32_t rounded(uint32_t bits, unsigned shift) {
    uint32_t kept = bits >> shift, halfway = 1u << (shift-1);
    uint32_t tail = bits & ((halfway<<1)-1);
    return kept + (tail > halfway || (tail == halfway && (kept & 1)));
}
inline uint16_t half(float value) {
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
}
