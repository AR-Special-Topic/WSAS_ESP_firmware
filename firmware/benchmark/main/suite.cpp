#include "suite.hpp"

#include <array>
#include <cerrno>
#include <cstdio>
#include <sys/stat.h>
#ifdef _WIN32
#include <direct.h>
#endif

namespace ppfr {
namespace {
constexpr std::array profiles{
    "correctness_DCT_ONLY",
    "correctness_PAYLOAD_ENCODING",
    "correctness_DECODE_DCT",
    "correctness_ALIGN_ONLY",
    "correctness_FULL_OFF",
    "correctness_FULL_ON",
    "performance_DCT_ONLY",
    "performance_PAYLOAD_ENCODING",
    "performance_DECODE_DCT",
    "performance_ALIGN_ONLY",
    "performance_FULL_OFF",
    "performance_FULL_ON",
};
constexpr std::array orientation_profiles{"orientation_off","orientation_on"};
constexpr std::array decoder_profiles{"decoder_rgb","decoder_native"};
constexpr std::string_view orientation_suite="orientation_ab";
constexpr std::string_view decoder_suite="decoder_ab";

int make_dir(const std::string &path) {
#ifdef _WIN32
    return _mkdir(path.c_str());
#else
    return mkdir(path.c_str(),0775);
#endif
}
bool ensure_dir(const std::string &path) {
    if (make_dir(path)==0) return true;
    struct stat info{};
    return errno==EEXIST && stat(path.c_str(),&info)==0 && (info.st_mode&S_IFMT)==S_IFDIR;
}
bool exists(const std::string &path) {
    struct stat info{};
    return stat(path.c_str(),&info)==0;
}
std::string read_record(const std::string &path) {
    FILE *f=fopen(path.c_str(),"rb");
    if (!f) return {};
    char text[160];
    size_t n=fread(text,1,sizeof(text),f);
    bool ok=feof(f) && !ferror(f);
    fclose(f);
    return ok ? std::string(text,n) : std::string{};
}
bool write_record(const std::string &path,std::string_view text) {
    const auto tmp=path+".tmp";
    FILE *f=fopen(tmp.c_str(),"wb");
    if (!f) return false;
    bool ok=fwrite(text.data(),1,text.size(),f)==text.size();
    if (fclose(f)!=0 || !ok) return false;
    return rename(tmp.c_str(),path.c_str())==0;
}

struct Slot {
    std::string checkpoint;
    std::string id;
    std::string path;
    Slot(std::size_t i, const std::string &dir, const std::string &suite, std::string_view profile) {
        char number[3];
        number[0]=char('0'+(i+1)/10);
        number[1]=char('0'+(i+1)%10);
        number[2]='\0';
        checkpoint=dir+"/"+number;
        id=suite+"-"+number;
        path=std::string(profile.substr(0,12)=="correctness_" ? "runs/correctness/" : "runs/performance/")+id;
    }
};

bool valid_status(std::string_view state) {
    return state=="completed" || state=="failed" || state=="interrupted";
}
} // namespace

bool is_suite_request(std::string_view name) {
    if (name=="all" || name==orientation_suite || name==decoder_suite) return true;
    const bool tagged = (name.size()>4 && name.substr(0,4)=="all_") ||
        (name.size()>15 && name.substr(0,15)=="orientation_ab_") ||
        (name.size()>11 && name.substr(0,11)=="decoder_ab_");
    return tagged && name.size()<=32 &&
        name.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")==std::string_view::npos;
}

SuiteAction run_suite(const std::string &root,const std::string &name,const std::string &build,
                      const std::function<bool(const char *,const std::string &)> &run_profile) {
    if (!is_suite_request(name)) return SuiteAction::error;
    const bool orientation=name.compare(0,orientation_suite.size(),orientation_suite)==0;
    const bool decoder=name.compare(0,decoder_suite.size(),decoder_suite)==0;
    const auto *selected=decoder?decoder_profiles.data():orientation?orientation_profiles.data():profiles.data();
    const auto count=decoder?decoder_profiles.size():orientation?orientation_profiles.size():profiles.size();
    const auto parent=root+"suites", dir=parent+"/"+name;
    if (!ensure_dir(parent) || !ensure_dir(dir)) return SuiteAction::error;
    const auto key_file=dir+"/build.txt";
    if (!exists(key_file) && !write_record(key_file,build)) return SuiteAction::error;
    if (read_record(key_file)!=build) {
        printf("PPFR SUITE ERROR name=%s belongs to a different build; use a new suite name\n",name.c_str());
        return SuiteAction::error;
    }

    std::string summary="step,profile,status,run_path\n";
    unsigned completed=0;
    for (std::size_t i=0;i<count;++i) {
        Slot slot(i,dir,name,selected[i]);
        const auto state_file=slot.checkpoint+"/status.txt";
        auto state=read_record(state_file);
        if (state.empty()) {
            if (exists(state_file)) return SuiteAction::error;
            if (make_dir(slot.checkpoint)==0) {
                printf("PPFR SUITE STEP name=%s step=%zu/%zu profile=%s\n",name.c_str(),i+1,count,selected[i]);
                state=run_profile(selected[i],slot.id) ? "completed" : "failed";
                if (!write_record(state_file,state)) return SuiteAction::error;
                if (i+1<count) return SuiteAction::reboot;
            } else {
                if (errno!=EEXIST) return SuiteAction::error;
                // A reboot interrupted the slot or landed between closing DONE and committing status.
                state=exists(root+slot.path+"/DONE.txt") ? "completed" : "interrupted";
                if (!write_record(state_file,state)) return SuiteAction::error;
                printf("PPFR SUITE RECOVERY name=%s profile=%s status=%s\n",name.c_str(),selected[i],state.c_str());
            }
        }
        if (!valid_status(state)) return SuiteAction::error;
        if (state=="completed") ++completed;
        summary+=std::to_string(i+1)+","+selected[i]+","+state+","+slot.path+"\n";
    }
    const auto summary_file=dir+"/suite.csv";
    if (!exists(summary_file) && !write_record(summary_file,summary)) return SuiteAction::error;
    printf("PPFR SUITE DONE name=%s completed=%u incomplete=%zu summary=%s\n",
           name.c_str(),completed,count-completed,summary_file.c_str());
    return SuiteAction::finished;
}
} // namespace ppfr
