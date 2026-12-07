#pragma once
#include <cmath>
#include <cstdint>
namespace ppfr::kernel {
constexpr int side = 112, pixels = side * side, blocks = 14 * 14;
inline void convert(const uint8_t *rgb, float *color, const float (&matrix)[3][3], const float (&offset)[3], float shift) {
    for (int p = 0; p < pixels; ++p) {
        for (int c = 0; c < 3; ++c) {
            // Match the rounding of the reference's three-channel dot product.
            float rg = matrix[c][0]*float(rgb[p*3]) + matrix[c][1]*float(rgb[p*3+1]);
            float dot = std::fma(matrix[c][2], float(rgb[p*3+2]), rg);
            color[p*3+c] = (dot + offset[c]) + shift;
        }
    }
}

inline void bdct(const float *color, float *full, const float (&basis)[8][8]) {
    for (int c = 0; c < 3; ++c) {
        for (int by = 0; by < 14; ++by) {
            for (int bx = 0; bx < 14; ++bx) {
                float tmp[8][8];
                for (int u = 0; u < 8; ++u) {
                    for (int x = 0; x < 8; ++x) {
                        float sum = 0;
                        for (int y = 0; y < 8; ++y) {
                            int pixel = (by*8+y)*side + bx*8+x;
                            sum = std::fma(basis[u][y], color[pixel*3+c], sum);
                        }
                        tmp[u][x] = sum;
                    }
                }
                for (int u = 0; u < 8; ++u) {
                    for (int v = 0; v < 8; ++v) {
                        float sum = 0;
                        for (int x = 0; x < 8; ++x)
                            sum = std::fma(tmp[u][x], basis[v][x], sum);
                        full[(64*c+8*u+v)*blocks+by*14+bx] = sum;
                    }
                }
            }
        }
    }
}

}
