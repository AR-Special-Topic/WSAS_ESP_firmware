#include "../firmware/benchmark/main/pf.hpp"
#ifdef _WIN32
#define API extern "C" __declspec(dllexport)
#else
#define API extern "C"
#endif

API void run_pf(const uint8_t *rgb, int subset, int perm, pf::Workspace *w, uint8_t *packed) {
    pf::convert(rgb,w->color);
    pf::bdct(w->color,w->full);
    pf::prune(w->full,w->pruned);
    pf::normalize(w->pruned,w->normalized);
    pf::select(w->normalized,subset,perm,w->selected);
    pf::encode(w->selected,pf::selected_count,true,packed);
}
API void encode_half(const float *src,size_t count,uint8_t *out) { pf::encode(src,count,true,out); }
