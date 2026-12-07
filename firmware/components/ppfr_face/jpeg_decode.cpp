#include "jpeg_decode.hpp"
#include <memory>
namespace ppfr {
const char *decode_jpeg(uint8_t *input, size_t bytes, uint8_t *output, size_t capacity,
                        bool aligned_input, dl::image::img_t &frame, jpeg_rotate_t rotate,
                        JpegSize encoded) {
    jpeg_dec_config_t config{};
    config.output_type = JPEG_PIXEL_FORMAT_RGB888;
    config.rotate = rotate;
    jpeg_dec_handle_t handle = nullptr;
    auto error = jpeg_dec_open(&config,&handle);
    if (error != JPEG_ERR_OK)
        return error == JPEG_ERR_NO_MEM ? "decode_workspace_oom" : "decode_open_failure";
    std::unique_ptr<void, decltype(&jpeg_dec_close)> decoder(handle,jpeg_dec_close);
    jpeg_dec_io_t io{};
    io.inbuf = input;
    io.inbuf_len = static_cast<int>(bytes);  // The manifest reader bounds the file size to 8 MiB.
    jpeg_dec_header_info_t info{};
    error = jpeg_dec_parse_header(decoder.get(),&io,&info);
    if (error != JPEG_ERR_OK)
        return error == JPEG_ERR_NO_MEM ? "decode_workspace_oom" : "decode_header_failure";
    if (rotate!=JPEG_ROTATE_0D) {
        // The JPEG SOF describes the encoded frame. For the rotated output,
        // accept either header convention but always pass the output geometry.
        const bool quarter=rotate==JPEG_ROTATE_90D;
        const uint16_t width=quarter?encoded.height:encoded.width;
        const uint16_t height=quarter?encoded.width:encoded.height;
        if (!((info.width==encoded.width && info.height==encoded.height) ||
              (info.width==width && info.height==height))) return "native_header_shape_failure";
        info.width=width;
        info.height=height;
    }
    if (!info.width || !info.height || (aligned_input && (info.width != 112 || info.height != 112)))
        return "decoded_shape_failure";
    const size_t pixels = size_t(info.width)*info.height;
    if (pixels > capacity/3) return "decode_image_too_large";
    int required_bytes = 0;
    if (jpeg_dec_get_outbuf_len(decoder.get(),&required_bytes) != JPEG_ERR_OK || required_bytes <= 0)
        return "decoded_shape_failure";
    if (static_cast<size_t>(required_bytes) > capacity) return "decode_image_too_large";
    if (static_cast<size_t>(required_bytes) != pixels*3) return "decoded_shape_failure";
    io.outbuf = output;
    error = jpeg_dec_process(decoder.get(),&io);
    if (error != JPEG_ERR_OK)
        return error == JPEG_ERR_NO_MEM ? "decode_workspace_oom" : "decode_failure";
    frame = {output,info.width,info.height,dl::image::DL_IMAGE_PIX_TYPE_RGB888};
    return "ok";
}

}
