#pragma once
#include <cstddef>
#include <cstdint>

namespace ppfr::c6 {
constexpr int side = 112;
constexpr int blocks = 14 * 14;
constexpr int count = 63 * blocks;
constexpr std::size_t payload_size = count * 2;
struct Workspace {
    float color[side * side * 3];
    float full[192 * blocks];
    float selected[count];
};
void convert(const uint8_t* rgb, float* color);
void bdct(const float* color, float* full);
void gather(const float* full, unsigned subset, unsigned permutation, float* selected);
bool encode(const float* selected, uint8_t* payload);
}
