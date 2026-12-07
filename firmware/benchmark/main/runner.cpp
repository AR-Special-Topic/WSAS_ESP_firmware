#include "orientation.hpp"
#include "pf.hpp"
#include "spec_tables.hpp"
#include "suite.hpp"
#include "vision.hpp"
#include "board_config.h"
#include "board_config.hpp"
#include "driver/sdspi_host.h"
#include "esp_app_desc.h"
#include "esp_flash.h"
#include "esp_heap_caps.h"
#include "esp_image_format.h"
#include "esp_jpeg_dec.h"
#include "esp_partition.h"
#include "esp_psram.h"
#include "esp_random.h"
#include "esp_rom_crc.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "esp_vfs_fat.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include <algorithm>
#include <array>
#include <cerrno>
#include <cstdio>
#include <cstring>
#include <memory>
#include <random>
#include <string>
#include <sys/stat.h>

namespace {
using File = std::unique_ptr<FILE, decltype(&fclose)>;
File open_file(const std::string &path,const char *mode) { return File(fopen(path.c_str(),mode),fclose); }
using Buffer = std::unique_ptr<uint8_t, decltype(&heap_caps_free)>;
Buffer buffer(size_t size) {
    return Buffer(static_cast<uint8_t*>(heap_caps_malloc(size,MALLOC_CAP_SPIRAM|MALLOC_CAP_8BIT)),heap_caps_free);
}
constexpr size_t aligned_rgb_bytes = pf::pixels*3;
constexpr size_t source_rgb_bytes = size_t(board::CAMERA_FRAME_WIDTH)*board::CAMERA_FRAME_HEIGHT*3;

const char *decode_jpeg(uint8_t *input, size_t bytes, uint8_t *output, size_t capacity,
                        bool aligned_input, dl::image::img_t &frame, jpeg_rotate_t rotate=JPEG_ROTATE_0D,
                        ppfr::JpegSize encoded={}) {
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
    if (!info.width || !info.height || (aligned_input && (info.width != pf::side || info.height != pf::side)))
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

constexpr char root[]="/sd/ppfr/";
constexpr const char *timers[]={"sd_read_us","decode_us","exif_parse_us","rotation_us","detection_us","landmark_us","alignment_us",
    "color_conversion_us","dct_us","pruning_us","normalization_us","selection_permutation_us",
    "fp32_encoding_us","fp16_conversion_us","native_decode_rotation_us","output_write_us"};
enum Stage { Read, Decode, Exif, Rotate, Detect, Landmark, Align, Color, Dct, Prune, Norm, Select, F32, F16, Native, Write, Count };
using Times=std::array<int64_t,Count>;
template<class F> void measure(int64_t &counter,F action) {
    int64_t start=esp_timer_get_time(); action(); counter+=esp_timer_get_time()-start;
}
bool directory(const std::string &path) {
    return mkdir(path.c_str(),0775)==0 || errno==EEXIST;
}
bool token(const char *s) {
    return *s && strspn(s,"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-")==strlen(s);
}
bool finish(FILE *f) { return !ferror(f) && fflush(f)==0; }

esp_err_t mount_card(sdmmc_card_t **card) {
    auto pins=board_audio_pins();
    sdmmc_host_t host=SDSPI_HOST_DEFAULT();
    spi_bus_config_t bus{};
    bus.mosi_io_num=pins->sd_mosi; bus.miso_io_num=pins->sd_miso; bus.sclk_io_num=pins->sd_sclk;
    bus.quadwp_io_num=-1; bus.quadhd_io_num=-1; bus.max_transfer_sz=4096;
    auto err=spi_bus_initialize(static_cast<spi_host_device_t>(host.slot),&bus,SDSPI_DEFAULT_DMA);
    if (err!=ESP_OK) return err;
    sdspi_device_config_t slot=SDSPI_DEVICE_CONFIG_DEFAULT();
    slot.gpio_cs=pins->sd_cs; slot.host_id=static_cast<spi_host_device_t>(host.slot);
    esp_vfs_fat_sdmmc_mount_config_t opts{};
    opts.max_files=12; opts.allocation_unit_size=16*1024;
    err=esp_vfs_fat_sdspi_mount("/sd",&host,&slot,&opts,card);
    if (err!=ESP_OK) spi_bus_free(slot.host_id);
    return err;
}
struct Input {
    char id[81]{}, path[80]{};
    size_t bytes{};
    unsigned crc{};
    int subset{}, permutation{};
};
bool parse(const char *line,Input &row) {
    int end=0;
    if (sscanf(line,"%80[^,],%79[^,],%zu,%8x,%d,%d%n",row.id,row.path,&row.bytes,&row.crc,
               &row.subset,&row.permutation,&end)!=6 || line[end+strspn(line+end,"\r\n")]) return false;
    return token(row.id) && strncmp(row.path,"inputs/",7)==0 && !strstr(row.path,"..") &&
        strspn(row.path+7,"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-")==strlen(row.path+7) &&
        row.bytes>0 && row.bytes<=8*1024*1024 && row.subset>=0 && row.subset<6 && row.permutation>=0 && row.permutation<6;
}
struct Snapshot {
    size_t free_i,min_i,largest_i,free_p,min_p,largest_p,stack;
    static Snapshot read() {
        constexpr int i=MALLOC_CAP_INTERNAL|MALLOC_CAP_8BIT,p=MALLOC_CAP_SPIRAM|MALLOC_CAP_8BIT;
        return {heap_caps_get_free_size(i),heap_caps_get_minimum_free_size(i),heap_caps_get_largest_free_block(i),
                heap_caps_get_free_size(p),heap_caps_get_minimum_free_size(p),heap_caps_get_largest_free_block(p),
                uxTaskGetStackHighWaterMark(nullptr)};
    }
    void save(FILE *f,int row,const char *stage) const {
        fprintf(f,"%d,%s,%zu,%zu,%zu,%zu,%zu,%zu,%zu\n",row,stage,free_i,min_i,largest_i,free_p,min_p,largest_p,stack);
    }
};
struct ImageGeometry {
    ppfr::Orientation orientation;
    uint16_t decoded_width=0, decoded_height=0, corrected_width=0, corrected_height=0;
    const char *rotation_status="not_decoded";
    const char *native_status="not_requested";
};

struct Runner {
    std::string mode,kind,dir;
    File metrics{nullptr,fclose},outputs{nullptr,fclose},memory{nullptr,fclose};
    FrontEnd vision;
    Buffer work{nullptr,heap_caps_free},aligned{nullptr,heap_caps_free},fp32{nullptr,heap_caps_free},fp16{nullptr,heap_caps_free};
    Buffer decoded{nullptr,heap_caps_free};
    Buffer rotation_workspace{nullptr,heap_caps_free};
    size_t decode_capacity=0;
    size_t rotation_capacity=0;
    bool orientation_test=false, apply_orientation=false, diagnostic_preview=false;
    bool decoder_probe=false, native_probe=false;
    unsigned previews=0;
    uint32_t seed=esp_random();
    std::mt19937 random{seed};
    int seq=0,failed=0,valid=0,warm_fail=0,cold_fail=0;
    bool logs_ok=true;
    bool front() const { return mode=="FULL_ON" || mode=="FULL_OFF" || mode=="ALIGN_ONLY"; }
    bool transform() const { return mode=="DCT_ONLY" || mode=="DECODE_DCT" || mode=="FULL_ON"; }
    bool encoding() const { return transform() || mode=="PAYLOAD_ENCODING"; }
    bool debug() const { return kind=="correctness"; }
    const char *init() {
        if (front() || mode=="DECODE_DCT") {
            decode_capacity = front() ? source_rgb_bytes : aligned_rgb_bytes;
            // Reserve the largest contiguous block before loading the models.
            decoded.reset(static_cast<uint8_t*>(heap_caps_aligned_alloc(16,decode_capacity,MALLOC_CAP_SPIRAM|MALLOC_CAP_8BIT)));
            if (!decoded) {
                printf("PPFR JPEG buffer OOM capacity=%zu psram_free=%zu psram_largest=%zu\n",decode_capacity,
                       heap_caps_get_free_size(MALLOC_CAP_SPIRAM|MALLOC_CAP_8BIT),
                       heap_caps_get_largest_free_block(MALLOC_CAP_SPIRAM|MALLOC_CAP_8BIT));
                return "decode_buffer_oom";
            }
        }
        if (apply_orientation) {
            rotation_capacity=ppfr::transpose_workspace_bytes(decode_capacity/3);
            rotation_workspace=buffer(rotation_capacity);
            if (!rotation_workspace) return "rotation_workspace_oom";
        }
        if (transform()) {
            work=buffer(sizeof(pf::Workspace));
            if (work) new(work.get()) pf::Workspace;
        }
        if (front()) aligned=buffer(pf::pixels*3);
        if (encoding()) { fp32=buffer(pf::selected_count*4); fp16=buffer(pf::selected_count*2); }
        if ((transform() && !work) || (front() && !aligned) || (encoding() && (!fp32 || !fp16)))
            return "allocation_failure";
        return "ok";
    }

    bool dump(const Input &row,const char *stage,const void *data,size_t n,const char *shape,const char *dtype,
              const char *layout,int64_t &write_us,unsigned width=0,unsigned height=0) {
        bool ok=false;
        measure(write_us,[&] {
            char name[80]; snprintf(name,sizeof(name),"%04d_%s.%s",seq,stage,width?"ppm":"bin");
            auto file=open_file(dir+"/"+name,"wb");
            if (!file) return;
            if (width && fprintf(file.get(),"P6\n%u %u\n255\n",width,height)<0) return;
            if (fwrite(data,1,n,file.get())!=n || fclose(file.release())!=0) return;
            uint32_t crc=esp_rom_crc32_le(0,static_cast<const uint8_t*>(data),n);
            ok=fprintf(outputs.get(),"%d,%s,%s,%s,%s,%s,%s,little,%zu,%08lx,%d,%d,%s\n",seq,row.id,stage,
                       name,shape,dtype,layout,n,(unsigned long)crc,row.subset,row.permutation,spec::hash)>0;
        });
        return ok;
    }

    bool dump_corrected(const Input &row,const ImageGeometry &geometry,int64_t &debug_write_us) {
        const int width=geometry.corrected_width, height=geometry.corrected_height;
        const size_t bytes=size_t(width)*height*3;
        char shape[24];
        snprintf(shape,sizeof(shape),"%dx%dx3",height,width);
        return dump(row,"corrected_rgb",decoded.get(),bytes,shape,"u8","P6",debug_write_us,width,height);
    }

    const char *preview(const Input &row,const ImageGeometry &geometry,const FaceResult &face,int64_t &debug_write_us) {
        ++previews;
        if (!dump_corrected(row,geometry,debug_write_us)) return "preview_write_failure";
        const int width=geometry.corrected_width, height=geometry.corrected_height;
        const size_t bytes=size_t(width)*height*3;
        char shape[24];
        snprintf(shape,sizeof(shape),"%dx%dx3",height,width);
        auto pixels=decoded.get();

        // The unmarked RGB is already saved, and inference has finished for this sample.
        auto paint=[&](int x,int y,const std::array<uint8_t,3> &color) {
            if (x>=0 && x<width && y>=0 && y<height)
                std::memcpy(pixels+(size_t(y)*width+x)*3,color.data(),color.size());
        };
        constexpr std::array<uint8_t,3> green{0,255,0}, red{255,0,0};
        const auto &[left,top,right,bottom]=face.box;
        for (int x=left;x<=right;++x) { paint(x,top,green); paint(x,bottom,green); }
        for (int y=top;y<=bottom;++y) { paint(left,y,green); paint(right,y,green); }
        for (size_t i=0;i+1<face.landmarks.size();i+=2) {
            for (int d=-5;d<=5;++d) {
                paint(face.landmarks[i]+d,face.landmarks[i+1],red);
                paint(face.landmarks[i],face.landmarks[i+1]+d,red);
            }
        }
        return dump(row,"landmark_overlay",pixels,bytes,shape,"u8","P6",debug_write_us,width,height)
            ? "saved" : "preview_write_failure";
    }

    const char *process(Input &row,Times &t,FaceResult &face,ImageGeometry &geometry) {
        if (!debug() && transform()) {
            std::uniform_int_distribution<int> rank(0,5);
            row.subset=rank(random); row.permutation=rank(random);
        }
        auto src=buffer(row.bytes);
        if (!src) return "input_allocation_failure";
        bool read_ok=false;
        measure(t[Read],[&] {
            auto f=open_file(std::string(root)+row.path,"rb");
            read_ok=f && fread(src.get(),1,row.bytes,f.get())==row.bytes && fgetc(f.get())==EOF && !ferror(f.get());
        });
        if (!read_ok) return "sd_read_failure";
        if (esp_rom_crc32_le(0,src.get(),row.bytes)!=row.crc) return "input_crc_failure";
        uint8_t *rgb=src.get();
        if (mode=="DCT_ONLY" && row.bytes!=pf::pixels*3) return "raw_shape_failure";
        if (mode=="PAYLOAD_ENCODING" && row.bytes!=pf::selected_count*4) return "payload_shape_failure";
        if (decoded) {
            dl::image::img_t frame{};
            ppfr::JpegSize encoded{};
            if (orientation_test || apply_orientation)
                measure(t[Exif],[&]{
                    geometry.orientation=ppfr::jpeg_orientation(src.get(),row.bytes);
                    if (decoder_probe) encoded=ppfr::baseline_jpeg_size(src.get(),row.bytes);
                });
            const auto orientation=geometry.orientation.value;
            bool native_ok=false;
            if (native_probe) {
                if (geometry.orientation.status==ppfr::ExifStatus::valid && (orientation==3 || orientation==6) &&
                    encoded.width && encoded.height && !(encoded.width%8) && !(encoded.height%8)) {
                    measure(t[Native],[&] {
                        const auto rotate=orientation==3 ? JPEG_ROTATE_180D : JPEG_ROTATE_90D;
                        geometry.native_status=decode_jpeg(src.get(),row.bytes,decoded.get(),decode_capacity,false,frame,rotate,encoded);
                    });
                    native_ok=!strcmp(geometry.native_status,"ok");
                } else {
                    geometry.native_status="native_ineligible";
                }
            }
            if (!native_ok) {
                const char *decode_status=nullptr;
                measure(t[Decode],[&] {
                    decode_status=decode_jpeg(src.get(),row.bytes,decoded.get(),decode_capacity,mode=="DECODE_DCT",frame);
                });
                if (strcmp(decode_status,"ok")) return decode_status;
            }
            src.reset();
            rgb=decoded.get();
            geometry.decoded_width=native_ok ? encoded.width : frame.width;
            geometry.decoded_height=native_ok ? encoded.height : frame.height;
            geometry.rotation_status=native_ok ? "applied_native" : "disabled";
            if (apply_orientation && !native_ok) {
                if (geometry.orientation.status != ppfr::ExifStatus::valid) {
                    geometry.rotation_status="fallback_unmodified";
                } else if (geometry.orientation.value==1) {
                    geometry.rotation_status="identity";
                } else {
                    bool rotated=false;
                    measure(t[Rotate],[&] {
                        rotated=ppfr::orient_rgb(rgb,frame.width,frame.height,geometry.orientation.value,
                                                  rotation_workspace.get(),rotation_capacity);
                    });
                    geometry.rotation_status=rotated?"applied":"rotation_failure";
                    if (!rotated) return geometry.rotation_status;
                }
            }
            geometry.corrected_width=frame.width;
            geometry.corrected_height=frame.height;
            if (front()) {
                const char *status=vision.align(frame,aligned.get(),face);
                t[Detect]=face.detect_us; t[Landmark]=face.landmark_us; t[Align]=face.align_us;
                if (strcmp(status,"ok")) return status;
                rgb=aligned.get();
                if (debug() && (!dump(row,"aligned_rgb",rgb,37632,"112x112x3","u8","HWC",t[Write]) ||
                    !dump(row,"aligned_image",rgb,37632,"112x112x3","u8","P6",t[Write],112,112))) return "write_failure";
            } else if (debug()) {
                if (!dump(row,"decoded_rgb",rgb,37632,"112x112x3","u8","HWC",t[Write])) return "write_failure";
            }
        }
        if (!encoding()) return "ok";  // aligned RGB is the PF-off baseline.
        const float *selected=nullptr;
        if (transform()) {
            auto &w=*reinterpret_cast<pf::Workspace*>(work.get());
            measure(t[Color],[&]{pf::convert(rgb,w.color);});
            measure(t[Dct],[&]{pf::bdct(w.color,w.full);});
            measure(t[Prune],[&]{pf::prune(w.full,w.pruned);});
            measure(t[Norm],[&]{pf::normalize(w.pruned,w.normalized);});
            measure(t[Select],[&]{pf::select(w.normalized,row.subset,row.permutation,w.selected);});
            selected=w.selected;
            if (debug() && (!dump(row,"shifted_ycbcr",w.color,sizeof(w.color),"112x112x3","f32","HWC",t[Write]) ||
                !dump(row,"full_dct",w.full,sizeof(w.full),"192x14x14","f32","CHW",t[Write]) ||
                !dump(row,"pruned_raw",w.pruned,sizeof(w.pruned),"162x14x14","f32","CHW",t[Write]) ||
                !dump(row,"pruned_norm",w.normalized,sizeof(w.normalized),"162x14x14","f32","CHW",t[Write]))) return "write_failure";
        } else selected=reinterpret_cast<const float*>(src.get());
        measure(t[F32],[&]{pf::encode(selected,pf::selected_count,false,fp32.get());});
        measure(t[F16],[&]{pf::encode(selected,pf::selected_count,true,fp16.get());});
        if (debug() && (!dump(row,"selected_fp32",fp32.get(),21168,"27x14x14","f32","CHW",t[Write]) ||
            !dump(row,"selected_fp16",fp16.get(),10584,"27x14x14","f16","CHW",t[Write]))) return "write_failure";
        return "ok";
    }

    void attempt(Input row,const char *phase,bool parsed) {
        ++seq; Times t{}; FaceResult face; ImageGeometry geometry;
        Snapshot::read().save(memory.get(),seq,"before_processing");
        int64_t start=esp_timer_get_time();
        const char *status=parsed ? process(row,t,face,geometry) : "manifest_error";
        int64_t wall=esp_timer_get_time()-start,sum=0;
        Snapshot::read().save(memory.get(),seq,"after_processing");
        for (int i=Decode;i<Write;++i) sum+=t[i];
        bool ok=strcmp(status,"ok")==0;
        int64_t preview_write_us=0;
        const char *preview_status="not_requested";
        if (decoder_probe && geometry.corrected_width && !strcmp(phase,"measured"))
            preview_status=dump_corrected(row,geometry,preview_write_us) ? "saved" : "preview_write_failure";
        else if (diagnostic_preview && ok && !strcmp(geometry.rotation_status,"applied") && !strcmp(phase,"measured") && previews<3)
            preview_status=preview(row,geometry,face,preview_write_us);
        if (!strcmp(phase,"warmup")) warm_fail+=!ok;
        else if (!strcmp(phase,"cold") && !debug()) cold_fail+=!ok;
        else if (ok) ++valid; else ++failed;
        std::string points;
        for (int v:face.landmarks) { if (!points.empty()) points+=' '; points+=std::to_string(v); }
        fprintf(metrics.get(),"%d,%s,%s,%s,%s,%s,%08x,%d,%d,%d,%d,%d,%.7g,%.7g,%d %d %d %d,%s",seq,
                parsed?row.id:"invalid",phase,mode.c_str(),kind.c_str(),status,row.crc,row.subset,row.permutation,face.count,
                face.refined,face.count>1,face.confidence,face.mnp_confidence,face.box[0],face.box[1],face.box[2],face.box[3],points.c_str());
        for (auto us:t) fprintf(metrics.get(),",%lld",(long long)us);
        fprintf(metrics.get(),",%lld,%lld,%d,%d,%d",(long long)sum,(long long)wall,
                ok && encoding()?21168:0,ok && encoding()?10584:0,ok && mode=="FULL_OFF"?37632:0);
        fprintf(metrics.get(),",%u,%s,%u,%u,%u,%u,%u,%s,%s,%lld,%s,%lld\n",
                unsigned(geometry.orientation.value),ppfr::exif_status_name(geometry.orientation.status),
                unsigned(geometry.decoded_width),unsigned(geometry.decoded_height),
                unsigned(geometry.corrected_width),unsigned(geometry.corrected_height),3u*geometry.corrected_width,
                geometry.rotation_status,preview_status,(long long)preview_write_us,geometry.native_status,
                (long long)(t[Decode]+t[Rotate]+t[Native]));
        logs_ok=finish(metrics.get()) && finish(outputs.get()) && finish(memory.get());
        if (!ok || seq%25==0)
            printf("PPFR sample=%d phase=%s status=%s valid=%d failed=%d warmup_failed=%d cold_failed=%d\n",
                   seq,phase,status,valid,failed,warm_fail,cold_fail);
        vTaskDelay(1);
    }
};

std::string active_profile() {
    auto active=open_file(std::string(root)+"active.txt","r");
    char profile[70]{};
    if (!active || !fgets(profile,sizeof(profile),active.get())) return {};
    profile[strcspn(profile,"\r\n")]=0;
    return token(profile) ? profile : "";
}

std::string elf_hash() {
    const auto &bytes=esp_app_get_description()->app_elf_sha256;
    char hex[sizeof(bytes)*2+1];
    for (std::size_t i=0;i<sizeof(bytes);++i)
        snprintf(hex+2*i,3,"%02x",unsigned(bytes[i]));
    return hex;
}

bool run(sdmmc_card_t *card,const std::string &profile,const std::string &suite_run_id={}) {
    char line[256]{};
    auto plan=open_file(std::string(root)+"profiles/"+profile+".csv","r");
    char hash[65],kind[16],mode[32];
    int expected=0;
    if (!plan || !fgets(line,sizeof(line),plan.get()) || sscanf(line,"%64[^,],%15[^,],%31[^,],%d",hash,kind,mode,&expected)!=4 ||
        strcmp(hash,spec::hash) || expected<=0 || expected>10000) return false;
    Runner r;
    r.kind=kind; r.mode=mode;
    r.decoder_probe=profile=="decoder_rgb" || profile=="decoder_native";
    r.native_probe=profile=="decoder_native";
    r.orientation_test=profile=="orientation_on" || profile=="orientation_off" || r.decoder_probe;
    r.diagnostic_preview=profile=="orientation_on";
    r.apply_orientation=r.front() && profile!="orientation_off";
    if (r.orientation_test ? r.mode!="ALIGN_ONLY" || r.kind!="performance"
                           : ((!r.debug() && r.kind!="performance") || (!r.encoding() && !r.front()) || r.kind+"_"+r.mode!=profile))
        return false;
    std::string parent=std::string(root)+"runs/"+kind;
    if (!directory(std::string(root)+"runs") || !directory(parent)) return false;
    if (!suite_run_id.empty()) {
        r.dir=parent+"/"+suite_run_id;
        if (mkdir(r.dir.c_str(),0775)!=0) return false;
    } else do {
        char id[18]; snprintf(id,sizeof(id),"%08lx%08lx",(unsigned long)esp_random(),(unsigned long)esp_random());
        r.dir=parent+"/"+id;
        if (mkdir(r.dir.c_str(),0775)==0) break;
        if (errno!=EEXIST) return false;
    } while (true);
    printf("PPFR START profile=%s run=%s rows=%d\n",profile.c_str(),r.dir.c_str(),expected);
    r.metrics=open_file(r.dir+"/benchmark.csv","w"); r.memory=open_file(r.dir+"/memory.csv","w");
    r.outputs=open_file(r.dir+"/outputs.csv","w");
    if (!r.metrics || !r.memory || !r.outputs) return false;
    fputs("seq,sample_id,phase,mode,kind,status,input_crc32,subset,perm,candidates,refined,multiple,det_conf,mnp_conf,box_xyxy,landmarks_xy",r.metrics.get());
    for (auto s:timers) fprintf(r.metrics.get(),",%s",s);
    fputs(",compute_total_us,pipeline_total_us,fp32_bytes,fp16_bytes,rgb_bytes"
          ",exif_orientation,exif_status,decoded_width,decoded_height,corrected_width,corrected_height"
          ",corrected_stride_B,rotation_status,preview_status,preview_write_us,native_status,decode_rotation_total_us\n",r.metrics.get());
    fputs("seq,stage,internal_free_B,internal_min_B,internal_largest_B,psram_free_B,psram_min_B,psram_largest_B,stack_hwm_B\n",r.memory.get());
    fputs("seq,sample_id,stage,path,shape,dtype,layout,endian,bytes,crc32,subset,perm,spec_hash\n",r.outputs.get());
    Snapshot::read().save(r.memory.get(),0,"before_init");
    const char *init_status=r.init();
    int64_t model_init=0;
    if (!strcmp(init_status,"ok") && r.front())
        measure(model_init,[&]{if (!r.vision.init()) init_status="model_load_failure";});
    Snapshot::read().save(r.memory.get(),0,"after_init");
    auto info=open_file(r.dir+"/run.csv","w");
    if (!info) return false;
    esp_image_metadata_t meta{};
    auto partition=esp_partition_find_first(ESP_PARTITION_TYPE_APP,ESP_PARTITION_SUBTYPE_APP_FACTORY,nullptr);
    if (!partition) return false;
    esp_partition_pos_t pos{partition->address,partition->size};
    if (esp_image_get_metadata(&pos,&meta)!=ESP_OK) return false;
    uint32_t flash=0; esp_flash_get_size(nullptr,&flash);
    fputs("origin,profile,commit,elf_sha256,spec_hash,idf,board,cpu_mhz,psram_B,flash_B,sd_cs,sd_sectors,seed,reset_reason,binary_B,model_init_us,fp32_alloc_B,fp16_alloc_B,expected,init_status,decode_capacity_B,rotation_workspace_B\n",info.get());
    auto elf=elf_hash();
    fprintf(info.get(),"esp32s3,%s,%s,%s,%s,%s,XIAO-S3-Sense,%d,%zu,%lu,%d,%lu,%lu,%d,%lu,%lld,%zu,%zu,%d,%s,%zu,%zu\n",
            profile.c_str(),PPFR_COMMIT,elf.c_str(),hash,esp_get_idf_version(),CONFIG_ESP_DEFAULT_CPU_FREQ_MHZ,esp_psram_get_size(),
            (unsigned long)flash,int(board_audio_pins()->sd_cs),(unsigned long)card->csd.capacity,(unsigned long)r.seed,
            int(esp_reset_reason()),(unsigned long)meta.image_len,(long long)model_init,
            r.fp32?heap_caps_get_allocated_size(r.fp32.get()):0,r.fp16?heap_caps_get_allocated_size(r.fp16.get()):0,
            expected,init_status,r.decode_capacity,r.rotation_capacity);
    if (!finish(info.get()) || !finish(r.memory.get()) || strcmp(init_status,"ok")) return false;
    int rows=0;
    if (!r.debug()) {
        const long first=ftell(plan.get());
        if (first<0) return false;
        const int warmup=r.decoder_probe ? 2 : 20;
        for (int i=0;i<=warmup;++i) {
            if (!fgets(line,sizeof(line),plan.get())) {
                if (ferror(plan.get()) || fseek(plan.get(),first,SEEK_SET) || !fgets(line,sizeof(line),plan.get()))
                    return false;
            }
            Input row;
            bool parsed=parse(line,row);
            r.attempt(row,i==0?"cold":"warmup",parsed);
            if (!r.logs_ok) return false;
        }
        if (fseek(plan.get(),first,SEEK_SET)) return false;
    }
    while (fgets(line,sizeof(line),plan.get())) {
        Input row;
        bool parsed=parse(line,row);
        r.attempt(row,r.debug() && !rows?"cold":"measured",parsed);
        if (!r.logs_ok) return false;
        ++rows;
    }
    if (ferror(plan.get()) || rows!=expected) return false;
    const auto done_tmp=r.dir+"/DONE.tmp";
    auto done=open_file(done_tmp,"w");
    if (!done) return false;
    const int written=fprintf(done.get(),"rows=%d valid=%d failed=%d warmup_failed=%d cold_failed=%d\n",rows,r.valid,r.failed,r.warm_fail,r.cold_fail);
    if (fclose(done.release())!=0 || written<0 || rename(done_tmp.c_str(),(r.dir+"/DONE.txt").c_str())!=0)
        return false;
    printf("PPFR DONE run=%s rows=%d valid=%d failed=%d warmup_failed=%d\n",r.dir.c_str(),rows,r.valid,r.failed,r.warm_fail);
    return true;
}
} // namespace

extern "C" void app_main() {
    sdmmc_card_t *card=nullptr;
    esp_err_t err=mount_card(&card);
    if (err!=ESP_OK) { printf("PPFR ERROR mount=%s\n",esp_err_to_name(err)); return; }
    std::string profile=active_profile();
    bool reboot=false;
    if (ppfr::is_suite_request(profile)) {
        auto result=ppfr::run_suite(root,profile,elf_hash()+"\n"+spec::hash+"\n",
                                   [card](const char *mode,const std::string &id) { return run(card,mode,id); });
        reboot=result==ppfr::SuiteAction::reboot;
        if (result==ppfr::SuiteAction::error) printf("PPFR SUITE ERROR name=%s; inspect SD and suite state\n",profile.c_str());
    } else if (profile.empty() || !run(card,profile)) {
        printf("PPFR ERROR incomplete run; inspect profile, SD space and initialization logs\n");
    }
    auto unmount_error=esp_vfs_fat_sdcard_unmount("/sd",card);
    sdmmc_host_t host=SDSPI_HOST_DEFAULT();
    spi_bus_free(static_cast<spi_host_device_t>(host.slot));
    if (unmount_error!=ESP_OK) {
        printf("PPFR ERROR unmount=%s\n",esp_err_to_name(unmount_error));
        return;
    }
    if (reboot) {
        printf("PPFR SUITE RESTART name=%s\n",profile.c_str());
        fflush(stdout);
        esp_restart();
    }
}
