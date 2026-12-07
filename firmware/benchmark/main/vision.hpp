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
    std::unique_ptr<HumanFaceDetect> pico;
    std::unique_ptr<human_face_detect::MNP> mnp;
public:
    bool init();
    const char *align(const dl::image::img_t &frame, uint8_t *aligned, FaceResult &out);
};
