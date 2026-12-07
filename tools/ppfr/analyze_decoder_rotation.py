"""Compare the matched six-image decoder A/B without changing the default backend."""
import argparse
import json
import zlib
from pathlib import Path

import numpy as np
from PIL import Image
from analyze_benchmark import summarize, write_csv
from analyze_orientation import measured
from compare_esp_outputs import read_csv
from spec import require


def corrected_images(run):
    images={}
    for row in read_csv(run/"outputs.csv"):
        if row["stage"]!="corrected_rgb":
            continue
        path=(run/row["path"]).resolve()
        require(path.parent==run.resolve() and row["seq"] not in images and row["layout"]=="P6",
                "Invalid or duplicate corrected output")
        with Image.open(path) as im:
            require(im.format=="PPM" and im.mode=="RGB","Expected PPM RGB888")
            arr=np.asarray(im).copy()
        require("x".join(map(str,arr.shape))==row["shape"]
                and arr.nbytes==int(row["bytes"]) and zlib.crc32(arr.tobytes())==int(row["crc32"],16),
                "Corrected preview shape, size or CRC mismatch")
        images[row["seq"]]=(row["sample_id"],arr)
    return images


def compare(rgb, native, expected_csv, output):
    expected=read_csv(expected_csv)
    require(sorted(r["exif_orientation"] for r in expected)==["3"]*3+["6"]*3,"Expected three images per angle")
    info_a,a=measured(rgb,"decoder_rgb",expected)
    info_b,b=measured(native,"decoder_native",expected)
    invariants=("elf_sha256","spec_hash","idf","board","cpu_mhz","psram_B","flash_B","sd_cs","sd_sectors",
                "decode_capacity_B","rotation_workspace_B")
    require(all(info_a[k]==info_b[k] for k in invariants),"Build or hardware mismatch")
    a_images,b_images=corrected_images(rgb),corrected_images(native)
    rows=[]
    for sample,x,y in zip(expected,a,b):
        tag=sample["exif_orientation"]
        sid=sample["sample_id"]
        width,height=int(sample["corrected_width"]),int(sample["corrected_height"])
        dims=(str(width),str(height),str(3*width))
        geometry=lambda r:tuple(r[k] for k in ("corrected_width","corrected_height","corrected_stride_B"))
        row=dict(sample_id=sid,exif_orientation=tag,expected_width=width,expected_height=height,
                 rgb_status=x["status"],native_status=y["status"],native_result=y["native_status"],
                 rgb_rotation=x["rotation_status"],native_rotation=y["rotation_status"],
                 rgb_width=x["corrected_width"],rgb_height=x["corrected_height"],rgb_stride_B=x["corrected_stride_B"],
                 native_width=y["corrected_width"],native_height=y["corrected_height"],native_stride_B=y["corrected_stride_B"],
                 geometry_ok=geometry(x)==dims and geometry(y)==dims,
                 rgb_decode_plus_rotation_us=int(x["decode_rotation_total_us"]),
                 native_decode_plus_rotation_us=int(y["decode_rotation_total_us"]),
                 rgb_candidates=x["candidates"],native_candidates=y["candidates"],
                 rgb_landmarks=x["landmarks_xy"],native_landmarks=y["landmarks_xy"],
                 same_box_and_landmarks=all(x[k]==y[k] for k in ("box_xyxy","landmarks_xy")),
                 pixel_max_abs="",pixel_mean_abs="",different_elements="",comparison="unavailable")
        if row["geometry_ok"] and x["seq"] in a_images and y["seq"] in b_images:
            a_id,a_rgb=a_images[x["seq"]]
            b_id,b_rgb=b_images[y["seq"]]
            require(a_id==b_id==sid and a_rgb.shape==b_rgb.shape==(height,width,3),"Preview sample/dimension mismatch")
            delta=np.abs(a_rgb.astype(np.int16)-b_rgb.astype(np.int16))
            row.update(pixel_max_abs=int(delta.max()),pixel_mean_abs=float(delta.mean()),
                       different_elements=int(np.count_nonzero(delta)),
                       comparison="native" if y["rotation_status"]=="applied_native" else "fallback")
        rows.append(row)
    memory={}
    for arm,run in (("rgb",rgb),("native",native)):
        snapshots=read_csv(run/"memory.csv")
        memory[arm]={f:min(int(r[f]) for r in snapshots if r["stage"]=="after_processing")
                     for f in ("internal_min_B","psram_min_B","psram_largest_B")}
    timing={}
    for tag in ("3","6"):
        real=[r for r in rows if r["exif_orientation"]==tag and r["comparison"]=="native"]
        if real:
            timing[tag]={key:summarize([r[key] for r in real])
                         for key in ("rgb_decode_plus_rotation_us","native_decode_plus_rotation_us")}
    output.mkdir(parents=True,exist_ok=False)
    write_csv(output/"samples.csv",rows)
    (output/"summary.json").write_text(json.dumps(dict(timing=timing,memory=memory,rgb_run=info_a,native_run=info_b),
                                                   indent=2)+"\n",encoding="utf-8")
    return rows


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--suite",type=Path,required=True)
    cli.add_argument("--audit",type=Path,required=True)
    cli.add_argument("--out",type=Path,required=True)
    args=cli.parse_args()
    root=args.suite.resolve().parent.parent
    entries=read_csv(args.suite/"suite.csv")
    require([(r["profile"],r["status"]) for r in entries]==[("decoder_rgb","completed"),("decoder_native","completed")],
            "Both decoder probes must have completed")
    paths=[(root/r["run_path"]).resolve() for r in entries]
    require(all(path.parent==root/"runs/performance" for path in paths),"Unexpected run path")
    report=compare(*paths,args.audit,args.out)
    print("Native RGB pairs available:",sum(r["comparison"]=="native" for r in report),"/",len(report))
