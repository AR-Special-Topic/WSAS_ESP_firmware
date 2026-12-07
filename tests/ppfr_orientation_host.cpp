#include "../firmware/components/ppfr_face/include/orientation.hpp"

#include <array>
#include <cassert>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <vector>

using ppfr::ExifStatus;
using Bytes=std::vector<uint8_t>;

static Bytes jpeg(uint16_t orientation, bool little) {
    Bytes tiff;
    auto put16=[&](uint16_t n) {
        tiff.push_back(uint8_t(little ? n : n>>8));
        tiff.push_back(uint8_t(little ? n>>8 : n));
    };
    auto put32=[&](uint32_t n) {
        if (little) { put16(uint16_t(n)); put16(uint16_t(n>>16)); }
        else { put16(uint16_t(n>>16)); put16(uint16_t(n)); }
    };
    tiff.insert(tiff.end(),2,little?'I':'M');
    put16(42); put32(8); put16(1);
    put16(0x0112); put16(3); put32(1); put16(orientation); put16(0); put32(0);
    const auto payload_size=2+6+tiff.size();
    // Start with an unrelated APP1 payload before the EXIF segment.
    Bytes result{0xff,0xd8,0xff,0xe1,0,3,'x',0xff,0xff,0xe1,0,uint8_t(payload_size),'E','x','i','f',0,0};
    result.insert(result.end(),tiff.begin(),tiff.end());
    result.insert(result.end(),{0xff,0xd9});
    return result;
}

static void expect(const Bytes &data,ExifStatus status,uint16_t value=0) {
    auto found=ppfr::jpeg_orientation(data.data(),data.size());
    assert(found.status==status && found.value==value);
}

static void parser() {
    expect({0xff,0xd8,0xff,0xd9},ExifStatus::missing);
    expect({0xff,0xd8,0xff,0xda},ExifStatus::missing);
    expect({0xff,0xd8,0xff,0xe1,0,1},ExifStatus::malformed);
    expect({0xff,0xd8,0xff,0xe1,0xff,0xff},ExifStatus::malformed);
    expect({0xff,0xd8,0xff,0xe1,0,3,0x80},ExifStatus::malformed);
    for (uint16_t o=1;o<=8;++o)
        for (bool little:{false,true}) expect(jpeg(o,little),ExifStatus::valid,o);
    expect(jpeg(9,true),ExifStatus::unsupported,9);
    auto invalid=jpeg(3,true);
    const size_t tiff=18;
    invalid[tiff+4]=255; // IFD offset out of bounds.
    expect(invalid,ExifStatus::malformed);
    invalid=jpeg(3,true);
    invalid[tiff+12]=4; // Orientation type is not SHORT.
    expect(invalid,ExifStatus::malformed);
    invalid=jpeg(6,false);
    invalid.resize(invalid.size()-3);
    expect(invalid,ExifStatus::malformed);
}

static void rgb() {
    constexpr std::array<std::array<uint8_t,6>,8> expected{{
        {{1,2,3,4,5,6}}, {{2,1,4,3,6,5}}, {{6,5,4,3,2,1}}, {{5,6,3,4,1,2}},
        {{1,3,5,2,4,6}}, {{5,3,1,6,4,2}}, {{6,4,2,5,3,1}}, {{2,4,6,1,3,5}}
    }};
    Bytes source;
    for (uint8_t pixel=1;pixel<=6;++pixel) source.insert(source.end(),{pixel,uint8_t(pixel+10),uint8_t(pixel+20)});
    for (uint16_t o=1;o<=8;++o) {
        auto data=source;
        uint16_t w=2,h=3;
        uint8_t scratch=0;
        assert(ppfr::orient_rgb(data.data(),w,h,o,&scratch,1));
        assert(w==(o>=5?3:2) && h==(o>=5?2:3));
        for (size_t i=0;i<expected[o-1].size();++i)
            for (uint8_t c=0;c<3;++c) assert(data[i*3+c]==expected[o-1][i]+c*10);
    }
    auto data=source;
    uint16_t w=2,h=3;
    assert(!ppfr::orient_rgb(data.data(),w,h,6,nullptr,0));
    assert(!ppfr::orient_rgb(data.data(),w,h,9,nullptr,0));
    assert(data==source && w==2 && h==3);
}

static void xga() {
    constexpr uint16_t width=1024,height=768;
    const size_t pixels=size_t(width)*height;
    Bytes image(3*pixels), scratch(ppfr::transpose_workspace_bytes(pixels));
    Bytes expected(image.size());
    assert(scratch.size()==98304);
    for (size_t y=0;y<height;++y) {
        for (size_t x=0;x<width;++x) {
            const size_t i=y*width+x;
            const size_t out=x*height+height-1-y;
            for (unsigned c=0;c<3;++c) image[3*i+c]=expected[3*out+c]=uint8_t((i+c*19)^(i>>8)^(i>>16));
        }
    }
    uint16_t w=width,h=height;
    assert(ppfr::orient_rgb(image.data(),w,h,6,scratch.data(),scratch.size()));
    assert(w==height && h==width && image==expected);
}

int main(int argc,char **argv) {
    parser();
    rgb();
    xga();
    if (argc>1) {
        int half_turn=0,quarter_turn=0;
        for (const auto &entry:std::filesystem::directory_iterator(argv[1])) {
            if (entry.path().extension()!=".jpg") continue;
            std::ifstream in(entry.path(),std::ios::binary);
            const Bytes bytes{std::istreambuf_iterator<char>(in),std::istreambuf_iterator<char>()};
            auto orientation=ppfr::jpeg_orientation(bytes.data(),bytes.size());
            assert(orientation.status==ExifStatus::valid);
            const auto encoded=ppfr::baseline_jpeg_size(bytes.data(),bytes.size());
            assert(encoded.width==1024 && encoded.height==768);
            half_turn+=orientation.value==3;
            quarter_turn+=orientation.value==6;
        }
        assert(half_turn==94 && quarter_turn==3);
    }
}
