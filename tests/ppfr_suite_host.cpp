#include "../firmware/benchmark/main/suite.hpp"

#include <cassert>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <vector>

namespace fs = std::filesystem;
using ppfr::SuiteAction;

static std::string read(const fs::path &path) {
    std::ifstream file(path);
    return {std::istreambuf_iterator<char>(file),std::istreambuf_iterator<char>()};
}

int main(int argc,char **argv) {
    assert(argc==2);
    const fs::path root=argv[1];
    fs::create_directories(root);
    const auto prefix=root.generic_string()+"/";
    const std::string build="elf\npreprocessing-spec\n";
    assert(ppfr::is_suite_request("all") && ppfr::is_suite_request("all_example-02"));
    assert(!ppfr::is_suite_request("all_../example") && !ppfr::is_suite_request("all_"));

    std::vector<std::string> slots;
    auto run=[&](const char *mode,const std::string &id) {
        slots.emplace_back(mode);
        const bool performance=slots.back().find("correctness_")!=0;
        const fs::path output=root/"runs"/(performance ? "performance" : "correctness")/id;
        assert(fs::create_directories(output));
        if (id=="all_batch-04") return false;
        std::ofstream(output/"DONE.txt") << "rows=1 valid=1\n";
        return true;
    };
    for (int n=0;n<12;++n) {
        const auto result=ppfr::run_suite(prefix,"all_batch",build,run);
        assert(result==(n<11 ? SuiteAction::reboot : SuiteAction::finished));
        assert(slots.size()==std::size_t(n+1));
    }
    assert(slots==std::vector<std::string>({
        "correctness_DCT_ONLY","correctness_PAYLOAD_ENCODING","correctness_DECODE_DCT",
        "correctness_ALIGN_ONLY","correctness_FULL_OFF","correctness_FULL_ON",
        "performance_DCT_ONLY","performance_PAYLOAD_ENCODING","performance_DECODE_DCT",
        "performance_ALIGN_ONLY","performance_FULL_OFF","performance_FULL_ON"}));
    const auto summary=read(root/"suites/all_batch/suite.csv");
    assert(summary.find("4,correctness_ALIGN_ONLY,failed,runs/correctness/all_batch-04")!=std::string::npos);
    assert(summary.find("11,performance_FULL_OFF,completed,runs/performance/all_batch-11")!=std::string::npos);
    assert(ppfr::run_suite(prefix,"all_batch",build,run)==SuiteAction::finished && slots.size()==12);
    assert(ppfr::run_suite(prefix,"all_batch","changed build",run)==SuiteAction::error && slots.size()==12);

    assert(fs::create_directories(root/"suites/all_resume/01"));
    assert(fs::create_directories(root/"suites/all_resume/02"));
    assert(fs::create_directories(root/"runs/correctness/all_resume-02"));
    std::ofstream(root/"runs/correctness/all_resume-02/DONE.txt") << "rows=1 valid=1\n";
    assert(ppfr::run_suite(prefix,"all_resume",build,run)==SuiteAction::reboot);
    assert(slots.back()=="correctness_DECODE_DCT");
    assert(read(root/"suites/all_resume/01/status.txt")=="interrupted");
    assert(read(root/"suites/all_resume/02/status.txt")=="completed");
    assert(!ppfr::is_suite_request("orientation_ab_"));
    assert(ppfr::run_suite(prefix,"orientation_ab_trial",build,run)==SuiteAction::reboot);
    assert(slots.back()=="orientation_off");
    assert(ppfr::run_suite(prefix,"orientation_ab_trial",build,run)==SuiteAction::finished);
    assert(slots.back()=="orientation_on");
    const auto ab=read(root/"suites/orientation_ab_trial/suite.csv");
    assert(ab.find("2,orientation_on,completed,runs/performance/orientation_ab_trial-02")!=std::string::npos);
    assert(ppfr::run_suite(prefix,"decoder_ab_trial",build,run)==SuiteAction::reboot);
    assert(slots.back()=="decoder_rgb");
    assert(ppfr::run_suite(prefix,"decoder_ab_trial",build,run)==SuiteAction::finished);
    assert(slots.back()=="decoder_native");
}
