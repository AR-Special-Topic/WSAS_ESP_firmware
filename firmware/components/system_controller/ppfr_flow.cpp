#include "system_controller.hpp"

#include <algorithm>
#include <array>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <new>
#include <sys/stat.h>
#include "board_config.hpp"
#include "c6.hpp"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_random.h"
#include "esp_task_wdt.h"
#include "esp_timer.h"
#include "img_converters.h"
#include "jpeg_decode.hpp"

namespace demo {
namespace {
using protocol::ErrorCode;
using protocol::MessageType;
using Bytes = std::unique_ptr<uint8_t, decltype(&heap_caps_free)>;
constexpr int64_t SECOND = 1'000'000;
constexpr uint32_t NA = UINT32_MAX;
constexpr size_t RGB_BYTES = 112 * 112 * 3;
constexpr size_t SOURCE_BYTES = size_t(board::CAMERA_FRAME_WIDTH) * board::CAMERA_FRAME_HEIGHT * 3;
constexpr size_t MAX_FILE_BYTES = 8 * 1024 * 1024;
constexpr char TAG[] = "ppfr";

Bytes psram(size_t length) {
    return {static_cast<uint8_t*>(heap_caps_aligned_alloc(16, length, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT)), heap_caps_free};
}

template<class Fn>
auto timed(uint32_t& duration, Fn function) {
    const int64_t start = esp_timer_get_time();
    auto result = function();
    duration = static_cast<uint32_t>(esp_timer_get_time() - start);
    return result;
}

unsigned uniform(unsigned limit) {
    const uint32_t reject_below = (uint32_t{0} - limit) % limit;
    uint32_t value;
    do { value = esp_random(); } while (value < reject_below);
    return value % limit;
}

void put32(uint8_t* data, uint32_t value) {
    for (int index = 0; index < 4; ++index) data[index] = static_cast<uint8_t>(value >> (8 * index));
}

uint32_t get32(const uint8_t* data) {
    return uint32_t(data[0]) | uint32_t(data[1]) << 8 | uint32_t(data[2]) << 16 | uint32_t(data[3]) << 24;
}

ErrorCode replay(const CaptureRequest& request, uint8_t* rgb, dl::image::img_t& frame,
                 std::array<uint32_t, 10>& times) {
    char path[32];
    std::snprintf(path, sizeof(path), "/sd/PPFR3/%03u.JPG", static_cast<unsigned>(request.ppfr_sample));
    Bytes jpeg(nullptr, heap_caps_free);
    size_t length = 0;
    const auto read = timed(times[0], [&] {
        std::unique_ptr<FILE, decltype(&fclose)> file(fopen(path, "rb"), fclose);
        if (!file || fseek(file.get(), 0, SEEK_END)) return ErrorCode::SdIo;
        const long size = ftell(file.get());
        if (size <= 0 || static_cast<size_t>(size) > MAX_FILE_BYTES || fseek(file.get(), 0, SEEK_SET))
            return ErrorCode::SdIo;
        length = static_cast<size_t>(size);
        jpeg = psram(length);
        if (!jpeg) return ErrorCode::PpfrAllocation;
        return fread(jpeg.get(), 1, length, file.get()) == length ? ErrorCode::None : ErrorCode::SdIo;
    });
    if (read != ErrorCode::None) return read;
    const auto* decode = timed(times[1], [&] {
        return ppfr::decode_jpeg(jpeg.get(), length, rgb, SOURCE_BYTES, false, frame);
    });
    if (std::strcmp(decode, "ok")) {
        ESP_LOGW(TAG, "SD replay decode sample=%u status=%s", request.ppfr_sample, decode);
        return ErrorCode::PpfrDecode;
    }
    const auto oriented = timed(times[2], [&] {
        const auto exif = ppfr::jpeg_orientation(jpeg.get(), length);
        if (exif.status == ppfr::ExifStatus::missing) return ErrorCode::None;
        if (exif.status != ppfr::ExifStatus::valid) return ErrorCode::PpfrOrientation;
        const bool transpose = exif.value >= 5;
        const size_t scratch_size = transpose
            ? ppfr::transpose_workspace_bytes(size_t(frame.width) * frame.height) : 0;
        auto scratch = transpose ? psram(scratch_size) : Bytes(nullptr, heap_caps_free);
        if (transpose && !scratch) return ErrorCode::PpfrAllocation;
        return ppfr::orient_rgb(rgb, frame.width, frame.height, exif.value,
                                scratch.get(), scratch_size) ? ErrorCode::None : ErrorCode::PpfrOrientation;
    });
    return oriented;
}
}

void SystemController::release_ppfr_replay_buffer() {
    heap_caps_free(ppfr_replay_rgb_);
    ppfr_replay_rgb_ = nullptr;
}

void SystemController::process_ppfr(const CaptureRequest& request, uint32_t image) {
    const auto generation = request.ppfr_generation;
    auto send = [&](MessageType type, const uint8_t* data = nullptr, size_t size = 0,
                    uint32_t face = 0) {
        return ble_.send_event(type, request.request_id, image, data, size, 0, face, generation);
    };
    auto error = [&](ErrorCode code, uint32_t face = UINT32_MAX) {
        const auto value = static_cast<uint16_t>(code);
        const uint8_t data[]{static_cast<uint8_t>(value), static_cast<uint8_t>(value >> 8)};
        send(MessageType::PpfrError, data, sizeof(data), face);
    };
    auto complete = [&](unsigned delivered, unsigned failed) {
        const uint8_t data[]{static_cast<uint8_t>(delivered), static_cast<uint8_t>(delivered >> 8),
                             static_cast<uint8_t>(failed), static_cast<uint8_t>(failed >> 8)};
        send(MessageType::PpfrComplete, data, sizeof(data));
    };
    if (send(MessageType::PpfrAccepted) != ESP_OK) return;
    const int64_t start = esp_timer_get_time();
    if (!ppfr_front_ready_) {
        if (!ppfr_front_.init(detector_.native_detector())) { error(ErrorCode::DetectorLoad); return; }
        ppfr_front_ready_ = true;
        ESP_LOGI(TAG, "model_init_us=%lld", esp_timer_get_time() - start);
    }

    std::array<uint32_t, 10> base_times;
    base_times.fill(NA);
    dl::image::img_t frame{};
    FrameLease lease;
    if (request.ppfr_sample) {
        // XGA RGB888 exceeds the PSRAM available while both camera frame buffers are live.
        // The shared trigger task is the only camera owner. Restore lazily on the next live capture.
        camera_.shutdown();
        buffers_.release_storage();
        // Keep the contiguous XGA decode allocation across replay requests because
        // model and JPEG work buffers can split the freed region later.
        if (!ppfr_replay_rgb_) {
            ppfr_replay_rgb_ = psram(SOURCE_BYTES).release();
            if (!ppfr_replay_rgb_) {
                // Once Camera splits the adjacent free regions, TLSF can have an
                // exact-size block at the previous 16-byte aligned address.
                // memalign needs splitting slack, but malloc can reuse that block.
                auto* exact = static_cast<uint8_t*>(heap_caps_malloc(SOURCE_BYTES, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
                if (reinterpret_cast<uintptr_t>(exact) % 16 == 0) ppfr_replay_rgb_ = exact;
                else heap_caps_free(exact);
            }
        }
        if (!ppfr_replay_rgb_) {
            ESP_LOGE(TAG, "replay buffer allocation failed bytes=%u largest=%u",
                     static_cast<unsigned>(SOURCE_BYTES),
                     static_cast<unsigned>(heap_caps_get_largest_free_block(MALLOC_CAP_SPIRAM)));
            error(ErrorCode::PpfrAllocation);
            return;
        }
        const auto status = replay(request, ppfr_replay_rgb_, frame, base_times);
        if (status != ErrorCode::None) { error(status); return; }
    } else {
        release_ppfr_replay_buffer();
        if (camera_.initialize() != ESP_OK) { error(ErrorCode::CameraInit); return; }
        lease = timed(base_times[0], [&] { return camera_.capture(); });
        if (!lease) { error(ErrorCode::CaptureFailed); camera_.reinitialize(); return; }
        frame = {lease->buf, static_cast<uint16_t>(lease->width), static_cast<uint16_t>(lease->height),
                 dl::image::DL_IMAGE_PIX_TYPE_RGB565BE};
    }

    auto faces = timed(base_times[3], [&] { return ppfr_front_.detect(frame); });
    if (faces.empty() && lease && board::FACE_DETECTION_ROTATE_FINAL_FRAME_180) {
        const auto rotate = timed(base_times[2], [&] { return rotate_rgb565_180(*lease.get()); });
        if (rotate != ESP_OK) { error(ErrorCode::PpfrOrientation); return; }
        uint32_t extra;
        faces = timed(extra, [&] { return ppfr_front_.detect(frame); });
        base_times[3] += extra;
    }
    esp_task_wdt_reset();
    if (faces.empty()) { complete(0, 0); return; }

    auto aligned = psram(RGB_BYTES);
    const bool c6 = (request.ppfr_mode & 2) != 0;
    auto work_mem = c6 ? psram(sizeof(ppfr::c6::Workspace)) : Bytes(nullptr, heap_caps_free);
    auto c6_bytes = c6 ? psram(ppfr::c6::payload_size) : Bytes(nullptr, heap_caps_free);
    if (!aligned || (c6 && (!work_mem || !c6_bytes))) {
        ESP_LOGE(TAG, "encoding buffer allocation failed aligned=%d workspace=%d payload=%d",
                 bool(aligned), bool(work_mem), bool(c6_bytes));
        error(ErrorCode::PpfrAllocation);
        return;
    }
    auto* work = c6 ? new (work_mem.get()) ppfr::c6::Workspace : nullptr;
    unsigned delivered = 0, failed = 0;
    const auto nimble_level = esp_log_level_get("NimBLE");
    esp_log_level_set("NimBLE", ESP_LOG_WARN);
    const auto total = static_cast<uint16_t>(faces.size());
    for (uint16_t index = 0; index < total && ble_.connected() && generation == ble_.connection_generation(); ++index) {
        const uint32_t face = (uint32_t(total) << 16) | index;
        FaceResult result;
        auto times = base_times;
        const auto* status = ppfr_front_.align_candidate(frame, faces[index], aligned.get(), result);
        times[4] = result.landmark_us ? result.landmark_us : NA;
        times[5] = result.align_us ? result.align_us : NA;
        if (std::strcmp(status, "ok")) {
            error(std::strcmp(status, "mnp_rejection") ? ErrorCode::PpfrAlignment : ErrorCode::PpfrMnp, face);
            ++failed;
            continue;
        }
        size_t length = 0;
        uint8_t* jpeg_bytes = nullptr;
        std::unique_ptr<uint8_t, decltype(&free)> jpeg(nullptr, free);
        bool encoded;
        if (c6) {
            timed(times[6], [&] { ppfr::c6::convert(aligned.get(), work->color); return 0; });
            timed(times[7], [&] { ppfr::c6::bdct(work->color, work->full); return 0; });
            const auto subset = request.ppfr_correctness ? 0u : uniform(10);
            const auto permutation = request.ppfr_correctness ? 0u : uniform(6);
            timed(times[8], [&] { ppfr::c6::gather(work->full, subset, permutation, work->selected); return 0; });
            encoded = timed(times[9], [&] { return ppfr::c6::encode(work->selected, c6_bytes.get()); });
            length = ppfr::c6::payload_size;
        } else {
            encoded = timed(times[9], [&] {
                // esp32-camera's RGB888 input is BGR at this encoder boundary.
                for (size_t p = 0; p < RGB_BYTES; p += 3) std::swap(aligned.get()[p], aligned.get()[p + 2]);
                const bool success = fmt2jpg(aligned.get(), RGB_BYTES, 112, 112, PIXFORMAT_RGB888,
                                             board::JPEG_QUALITY, &jpeg_bytes, &length);
                for (size_t p = 0; p < RGB_BYTES; p += 3) std::swap(aligned.get()[p], aligned.get()[p + 2]);
                return success;
            });
            jpeg.reset(jpeg_bytes);
        }
        esp_task_wdt_reset();
        if (!encoded) { error(ErrorCode::JpegEncode, face); ++failed; continue; }
        const auto* bytes = c6 ? c6_bytes.get() : jpeg.get();
        if (request.ppfr_correctness) {
            const auto directory = "/sd/PPFR3/DEBUG";
            mkdir(directory, 0775);
            char path[96];
            auto dump = [&](const char* extension, const void* data, size_t count) {
                std::snprintf(path, sizeof(path), "%s/S%03u_R%08lX_F%02u.%s", directory, request.ppfr_sample,
                              static_cast<unsigned long>(request.request_id), index, extension);
                std::unique_ptr<FILE, decltype(&fclose)> output(fopen(path, "wb"), fclose);
                return output && fwrite(data, 1, count, output.get()) == count && fflush(output.get()) == 0;
            };
            const auto debug_start = esp_timer_get_time();
            bool dumped = dump("RGB", aligned.get(), RGB_BYTES);
            dumped &= dump(c6 ? "F16" : "JPG", bytes, length);
            if (c6) dumped &= dump("F32", work->selected, sizeof(work->selected));
            char geometry[256];
            const auto& b = result.box;
            const auto& p = result.landmarks;
            const int chars = std::snprintf(geometry, sizeof(geometry),
                "{\"box\":[%d,%d,%d,%d],\"landmarks\":[%d,%d,%d,%d,%d,%d,%d,%d,%d,%d],\"status\":\"ok\",\"mode_id\":%u}\n",
                b[0], b[1], b[2], b[3], p[0], p[1], p[2], p[3], p[4], p[5], p[6], p[7], p[8], p[9],
                request.ppfr_mode);
            dumped &= chars > 0 && static_cast<size_t>(chars) < sizeof(geometry) && dump("JSON", geometry, chars);
            ESP_LOGI(TAG, "correctness_sample=%u request=%lu face=%u debug_write_us=%lld status=%s",
                     request.ppfr_sample, static_cast<unsigned long>(request.request_id), index,
                     esp_timer_get_time() - debug_start, dumped ? "ok" : "sd_write_failed");
        }
        uint8_t metrics[40];
        for (size_t stage = 0; stage < times.size(); ++stage) put32(metrics + 4 * stage, times[stage]);
        send(MessageType::PpfrMetrics, metrics, sizeof(metrics), face);
        const uint32_t crc = protocol::crc32(bytes, length);
        auto wait = [&](MessageType expected, int64_t timeout_us, int64_t& received_at) {
            const int64_t deadline = esp_timer_get_time() + timeout_us;
            while (ble_.connected() && ble_.connection_generation() == generation && esp_timer_get_time() < deadline) {
                esp_task_wdt_reset();
                RxPacket packet;
                if (xQueueReceive(ppfr_ack_queue_, &packet, pdMS_TO_TICKS(50)) != pdTRUE) continue;
                protocol::PacketHeader header;
                const uint8_t* data = nullptr;
                if (packet.connection_generation != generation ||
                    protocol::decode_packet(packet.data, packet.length, header, data) != protocol::DecodeStatus::Ok ||
                    header.message_type != expected || header.request_id != request.request_id ||
                    header.image_id != image || header.reserved != face) continue;
                if (expected == MessageType::PpfrPayloadAck) {
                    if (header.payload_length != 4 || get32(data) != crc) continue;
                } else if (header.payload_length != 1 || (data[0] != 0 && data[0] != 1 && data[0] != 3)) {
                    continue;
                }
                received_at = packet.received_at_us;
                return expected == MessageType::PpfrDone && data[0] == 3 ? 2 : 1;
            }
            return 0;
        };

        xQueueReset(ppfr_ack_queue_);
        const int64_t tx_start = esp_timer_get_time();
        int64_t last_enqueue = 0, payload_ack = 0, done_ack = 0;
        unsigned attempts = 0;
        for (; attempts < 2 && ble_.connected() && ble_.connection_generation() == generation;) {
            ++attempts;
            const auto sent = ble_.send_image(request.request_id, image, bytes, length, index, total,
                                              c6 ? 2 : 1, generation);
            last_enqueue = esp_timer_get_time();
            esp_task_wdt_reset();
            if (sent == ESP_OK && wait(MessageType::PpfrPayloadAck, 5 * SECOND, payload_ack)) break;
        }
        const int inference = payload_ack && request.ppfr_receiver
            ? wait(MessageType::PpfrDone, 25 * SECOND, done_ack) : 0;
        if (!payload_ack || (request.ppfr_receiver && inference != 1)) {
            const auto code = !payload_ack ? ErrorCode::ImageTimeout
                : (inference == 2 ? ErrorCode::Internal : ErrorCode::RecognitionTimeout);
            error(code, face);
            ++failed;
        } else {
            ++delivered;
        }
        ESP_LOGI(TAG, "request=%lu event=%lu face=%u mode=%u sample=%u bytes=%u attempts=%u mtu=%u "
                      "rx_us=%lld start_us=%lld tx_start_us=%lld last_enqueue_us=%lld payload_ack_us=%lld done_ack_us=%lld "
                      "internal_free=%u internal_min=%u internal_largest=%u psram_free=%u psram_min=%u psram_largest=%u stack_hwm=%u",
                 static_cast<unsigned long>(request.request_id), static_cast<unsigned long>(image), index,
                 request.ppfr_mode, request.ppfr_sample, static_cast<unsigned>(length), attempts, ble_.negotiated_mtu(),
                 request.created_at_us, start, tx_start, last_enqueue, payload_ack, done_ack,
                 static_cast<unsigned>(heap_caps_get_free_size(MALLOC_CAP_INTERNAL)),
                 static_cast<unsigned>(heap_caps_get_minimum_free_size(MALLOC_CAP_INTERNAL)),
                 static_cast<unsigned>(heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL)),
                 static_cast<unsigned>(heap_caps_get_free_size(MALLOC_CAP_SPIRAM)),
                 static_cast<unsigned>(heap_caps_get_minimum_free_size(MALLOC_CAP_SPIRAM)),
                 static_cast<unsigned>(heap_caps_get_largest_free_block(MALLOC_CAP_SPIRAM)),
                 static_cast<unsigned>(uxTaskGetStackHighWaterMark(nullptr)));
    }
    complete(delivered, failed);
    esp_log_level_set("NimBLE", nimble_level);
}
}
