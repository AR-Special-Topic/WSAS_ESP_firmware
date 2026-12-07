#pragma once
#include "human_face_detect.hpp"
#include <array>
#include <memory>

struct FaceResult {
    int count = 0, refined = 0;
    float confidence = -1, mnp_confidence = -1;
    std::array<int,4> box{-1,-1,-1,-1};
    std::vector<int> landmarks;
    int64_t detect_us = 0, landmark_us = 0, align_us = 0;
};

class FrontEnd {
    std::unique_ptr<HumanFaceDetect> owned_pico;
    HumanFaceDetect* pico = nullptr;
    std::unique_ptr<human_face_detect::MNP> mnp;
public:
    bool init(HumanFaceDetect* product_detector = nullptr);
    std::vector<dl::detect::result_t> detect(const dl::image::img_t &frame);
    const char *align_candidate(const dl::image::img_t &frame, const dl::detect::result_t &face,
                                uint8_t *aligned, FaceResult &out);
    const char *align(const dl::image::img_t &frame, uint8_t *aligned, FaceResult &out);
};
