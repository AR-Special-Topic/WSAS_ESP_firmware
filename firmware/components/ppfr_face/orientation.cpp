#include "orientation.hpp"

#include <algorithm>
#include <cstring>

namespace ppfr {
namespace {
// Visit length-bearing JPEG segments before the first scan; stop on a visitor match.
template<class Visitor>
bool scan_jpeg(const uint8_t *jpeg,std::size_t bytes,Visitor visit) {
    if (!jpeg || bytes<2 || jpeg[0]!=0xff || jpeg[1]!=0xd8) return false;
    std::size_t cursor=2;
    while (cursor<bytes) {
        if (jpeg[cursor++]!=0xff) return false;
        while (cursor<bytes && jpeg[cursor]==0xff) ++cursor;
        if (cursor==bytes) return false;
        const auto marker=jpeg[cursor++];
        if (marker==0xd9 || marker==0xda) return true;
        if (marker==0x01) continue;
        if (marker==0 || marker==0xd8 || (marker>=0xd0 && marker<=0xd7) || bytes-cursor<2)
            return false;
        const std::size_t length=(jpeg[cursor]<<8)|jpeg[cursor+1];
        if (length<2 || length>bytes-cursor) return false;
        if (visit(marker,jpeg+cursor+2,length-2)) return true;
        cursor+=length;
    }
    return false;
}

Orientation tiff_orientation(const uint8_t *tiff, std::size_t bytes) {
    constexpr Orientation malformed{ExifStatus::malformed, 0};
    if (bytes < 8) return malformed;
    const bool little = tiff[0]=='I' && tiff[1]=='I';
    if (!little && (tiff[0]!='M' || tiff[1]!='M')) return malformed;
    auto read16 = [little](const uint8_t *p) {
        return uint16_t(little ? (p[1]<<8)|p[0] : (p[0]<<8)|p[1]);
    };
    auto read32 = [little,read16](const uint8_t *p) {
        return little ? (uint32_t(read16(p+2))<<16)|read16(p) : (uint32_t(read16(p))<<16)|read16(p+2);
    };
    if (read16(tiff+2)!=42) return malformed;
    const std::size_t ifd=read32(tiff+4);
    if (ifd<8 || ifd>bytes-6) return malformed;
    const auto entries=read16(tiff+ifd);
    constexpr std::size_t entry_bytes=12;
    if (entries>(bytes-ifd-6)/entry_bytes) return malformed;
    const uint8_t *entry=tiff+ifd+2;
    Orientation result{ExifStatus::missing, 0};
    for (unsigned i=0; i<entries; ++i, entry+=entry_bytes) {
        if (read16(entry)!=0x0112) continue;
        if (result.status!=ExifStatus::missing || read16(entry+2)!=3 || read32(entry+4)!=1)
            return malformed;
        const auto value=read16(entry+8);
        result={value>=1 && value<=8 ? ExifStatus::valid : ExifStatus::unsupported, value};
    }
    return result;
}

void swap_pixel(uint8_t *rgb, std::size_t a, std::size_t b) {
    for (unsigned c=0;c<3;++c) std::swap(rgb[3*a+c],rgb[3*b+c]);
}

void transpose_rgb(uint8_t *rgb, std::size_t width, std::size_t height, uint8_t *visited) {
    const auto count=width*height;
    std::memset(visited,0,transpose_workspace_bytes(count));
    for (std::size_t start=0;start<count;++start) {
        if (visited[start/8] & (1u<<(start%8))) continue;
        auto src=start;
        uint8_t carry[3]{rgb[3*src],rgb[3*src+1],rgb[3*src+2]};
        do {
            visited[src/8]|=uint8_t(1u<<(src%8));
            const auto dst=(src%width)*height+src/width;
            for (unsigned c=0;c<3;++c) std::swap(carry[c],rgb[3*dst+c]);
            src=dst;
        } while (src!=start);
    }
}
} // namespace

Orientation jpeg_orientation(const uint8_t *jpeg, std::size_t bytes) {
    Orientation result{ExifStatus::missing,0};
    if (!scan_jpeg(jpeg,bytes,[&](uint8_t marker,const uint8_t *payload,std::size_t length) {
        constexpr char exif[]={'E','x','i','f',0,0};
        if (marker!=0xe1 || length<sizeof(exif) || std::memcmp(payload,exif,sizeof(exif))!=0) return false;
        result=tiff_orientation(payload+sizeof(exif),length-sizeof(exif));
        return true;
    })) return {ExifStatus::malformed,0};
    return result;
}

JpegSize baseline_jpeg_size(const uint8_t *jpeg, std::size_t bytes) {
    JpegSize result;
    scan_jpeg(jpeg,bytes,[&](uint8_t marker,const uint8_t *payload,std::size_t length) {
        if (marker!=0xc0) return false;
        if (length>=6 && payload[0]==8)
            result={uint16_t((payload[3]<<8)|payload[4]),uint16_t((payload[1]<<8)|payload[2])};
        return true;
    });
    return result;
}

const char *exif_status_name(ExifStatus status) {
    switch (status) {
    case ExifStatus::not_read: return "not_read";
    case ExifStatus::missing: return "missing";
    case ExifStatus::malformed: return "malformed";
    case ExifStatus::unsupported: return "unsupported";
    case ExifStatus::valid: return "valid";
    }
    return "malformed";
}

bool orient_rgb(uint8_t *rgb, uint16_t &width, uint16_t &height, uint16_t orientation,
                uint8_t *scratch, std::size_t scratch_bytes) {
    if (!rgb || !width || !height || orientation<1 || orientation>8) return false;
    const auto count=std::size_t(width)*height;
    if (orientation>=5) {
        if (!scratch || scratch_bytes<transpose_workspace_bytes(count)) return false;
        transpose_rgb(rgb,width,height,scratch);
        std::swap(width,height);
    }
    if (orientation==3 || orientation==7) {
        for (std::size_t i=0;i<count/2;++i) swap_pixel(rgb,i,count-1-i);
    } else if (orientation==2 || orientation==6) {
        for (std::size_t y=0;y<height;++y)
            for (std::size_t x=0;x<width/2;++x) swap_pixel(rgb,y*width+x,y*width+width-1-x);
    } else if (orientation==4 || orientation==8) {
        for (std::size_t y=0;y<height/2;++y)
            for (std::size_t x=0;x<width;++x) swap_pixel(rgb,y*width+x,(height-1-y)*width+x);
    }
    return true;
}
} // namespace ppfr
