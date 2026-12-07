#include "c6.hpp"
#include "c6_tables.hpp"
#include <array>
#include <fstream>
#include <memory>
#include <string>

int main(int argc, char** argv) {
    if (argc != 4) return 2;
    std::array<uint8_t, 112 * 112 * 3> rgb{};
    std::ifstream input(argv[1], std::ios::binary);
    if (!input.read(reinterpret_cast<char*>(rgb.data()), rgb.size())) return 3;
    const int rank = std::stoi(argv[2]);
    if (rank < 0 || rank >= 60) return 4;
    const auto work = std::make_unique<ppfr::c6::Workspace>();
    ppfr::c6::convert(rgb.data(), work->color);
    ppfr::c6::bdct(work->color, work->full);
    ppfr::c6::gather(work->full, rank / 6, rank % 6, work->selected);
    std::array<uint8_t, ppfr::c6::payload_size> half{};
    if (!ppfr::c6::encode(work->selected, half.data())) return 5;
    std::ofstream out(argv[3], std::ios::binary | std::ios::trunc);
    out.write(reinterpret_cast<const char*>(work.get()), sizeof(*work));
    out.write(reinterpret_cast<const char*>(half.data()), half.size());
    return out.good() ? 0 : 6;
}
