#pragma once
#include "dl_image_define.hpp"
#include "esp_jpeg_dec.h"
#include "orientation.hpp"
namespace ppfr {
const char *decode_jpeg(uint8_t *input, size_t bytes, uint8_t *output, size_t capacity,
                       bool aligned_input, dl::image::img_t &frame,
                       jpeg_rotate_t rotate=JPEG_ROTATE_0D, JpegSize encoded={});
}
