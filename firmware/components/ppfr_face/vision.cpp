#include "vision.hpp"
#include "dl_image_process.hpp"
#include "esp_timer.h"
#include <algorithm>
#include <cmath>
#include <new>

bool FrontEnd::init(HumanFaceDetect* product_detector) {
    if (!product_detector)
        owned_pico.reset(new(std::nothrow) HumanFaceDetect(HumanFaceDetect::ESPDET_PICO_224_224_FACE, false));
    pico = product_detector ? product_detector : owned_pico.get();
    if (!pico || !pico->get_raw_model()) return false;
    mnp.reset(new(std::nothrow) human_face_detect::MNP("human_face_detect_mnp_s8_v1.espdl", 0.5f, 0.5f));
    return mnp && mnp->get_raw_model();
}

std::vector<dl::detect::result_t> FrontEnd::detect(const dl::image::img_t &frame) {
    const auto &faces = pico->run(frame);
    return {faces.begin(), faces.end()};
}

const char *FrontEnd::align(const dl::image::img_t &frame, uint8_t *aligned, FaceResult &out) {
    const auto start = esp_timer_get_time();
    const auto faces = detect(frame);
    const auto *chosen = static_cast<const dl::detect::result_t *>(nullptr);
    for (const auto &face : faces) {
        if (face.box.size()!=4 || face.box[2]<=face.box[0] || face.box[3]<=face.box[1]) continue;
        if (!chosen || face.box_area()>chosen->box_area() ||
            (face.box_area()==chosen->box_area() && face.score>chosen->score)) chosen=&face;
    }
    out.count = faces.size();
    out.detect_us = esp_timer_get_time()-start;
    if (!chosen) return faces.empty() ? "no_face" : "invalid_box";
    return align_candidate(frame, *chosen, aligned, out);
}

const char *FrontEnd::align_candidate(const dl::image::img_t &frame, const dl::detect::result_t &face,
                                     uint8_t *aligned, FaceResult &out) {
    if (face.box.size()!=4 || face.box[2]<=face.box[0] || face.box[3]<=face.box[1]) return "invalid_box";
    const auto *chosen = &face;
    std::copy_n(chosen->box.begin(),4,out.box.begin());
    out.confidence=chosen->score;
    // MNP squares and clips its input ROI in place. Keep the original detection for the CSV.
    std::list<dl::detect::result_t> candidate{*chosen};
    auto start=esp_timer_get_time();
    auto &refined=mnp->run(frame,candidate);
    out.landmark_us=esp_timer_get_time()-start;
    out.refined=refined.size();
    if (refined.empty()) return "mnp_rejection";
    out.mnp_confidence=refined.front().score;
    out.landmarks=refined.front().keypoint;
    auto &p=out.landmarks;
    if (p.size()!=10) return "invalid_landmarks";
    for (int i=0;i<5;++i)
        if (p[2*i]<0 || p[2*i]>=frame.width || p[2*i+1]<0 || p[2*i+1]>=frame.height) return "invalid_landmarks";
    // Eye-to-eye and eye-to-mouth axes must span an area.
    int cross=(p[6]-p[0])*(p[3]-p[1])-(p[7]-p[1])*(p[2]-p[0]);
    if (cross<=0) return "invalid_landmarks";
    start=esp_timer_get_time();
    dl::math::Matrix<float> target(5,2), source(5,2);
    // ESP-DL FeatImagePreprocessor order: left eye, left mouth, nose, right eye, right mouth.
    target.set_value(std::vector<float>{38.2946f,51.6963f,41.5493f,92.3655f,56.0252f,71.7366f,
                                        73.5318f,51.5014f,70.7299f,92.2041f});
    source.set_value(p);
    auto inv=dl::math::get_similarity_transform(target,source);
    for (int y=0;y<2;++y)
        for (int x=0;x<3;++x)
            if (!std::isfinite(inv.array[y][x])) return "alignment_failure";
    dl::image::img_t dst{aligned,112,112,dl::image::DL_IMAGE_PIX_TYPE_RGB888};
    dl::image::ImageTransformer warp;
    auto err=warp.set_src_img(frame).set_dst_img(dst).set_warp_affine_matrix(inv,true).transform();
    out.align_us=esp_timer_get_time()-start;
    return err==ESP_OK ? "ok" : "alignment_failure";
}
