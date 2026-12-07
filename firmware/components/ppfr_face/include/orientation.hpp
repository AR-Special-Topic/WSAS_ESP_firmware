#pragma once

#include <cstddef>
#include <cstdint>

namespace ppfr {
enum class ExifStatus { not_read, missing, malformed, unsupported, valid };
struct Orientation {
    ExifStatus status = ExifStatus::not_read;
    uint16_t value = 0;
};
struct JpegSize {
    uint16_t width = 0, height = 0;
};

Orientation jpeg_orientation(const uint8_t *jpeg, std::size_t bytes);
JpegSize baseline_jpeg_size(const uint8_t *jpeg, std::size_t bytes);
const char *exif_status_name(ExifStatus status);
constexpr std::size_t transpose_workspace_bytes(std::size_t pixels) {
    return pixels / 8 + (pixels % 8 != 0);
}

// Operate on packed RGB888. Quarter turns and diagonal reflections use
// one scratch bit per pixel. Width and height change only on success.
bool orient_rgb(uint8_t *rgb, uint16_t &width, uint16_t &height, uint16_t orientation,
                uint8_t *scratch, std::size_t scratch_bytes);
} // namespace ppfr
