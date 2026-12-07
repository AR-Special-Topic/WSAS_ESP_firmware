#pragma once
#include <cstddef>
#include <cstdint>

namespace pf {
constexpr int side = 112, pixels = side * side, blocks = 14 * 14;
constexpr int selected_count = 27 * blocks;
struct Workspace {
    float color[pixels * 3], full[192 * blocks], pruned[162 * blocks];
    float normalized[162 * blocks], selected[selected_count];
};
void convert(const uint8_t *rgb, float *color);
void bdct(const float *color, float *full);
void prune(const float *full, float *pruned);
void normalize(const float *pruned, float *normalized);
void select(const float *normalized, int subset, int permutation, float *selected);
uint16_t half(float value);
void encode(const float *src, size_t count, bool fp16, uint8_t *dst);
}
