"""Compare the paired CX-2A runs, using one row per measured input."""
import argparse
import json
from collections import Counter
from pathlib import Path

from analyze_benchmark import summarize, write_csv
from compare_esp_outputs import read_csv
from spec import require


def measured(path, profile, expected):
    require((path/"DONE.txt").is_file(),f"Incomplete run: {path}")
    info,=read_csv(path/"run.csv")
    require(info["profile"]==profile and info["origin"]=="esp32s3" and info["init_status"]=="ok",
            f"Wrong profile, origin or initialization: {path}")
    rows=[r for r in read_csv(path/"benchmark.csv") if r["phase"]=="measured"]
    keys=lambda rs:[(r["sample_id"],r["input_crc32"]) for r in rs]
    require(keys(rows)==keys(expected) and int(info["expected"])==len(expected),
            f"Measured order, count, sample ID or CRC mismatch: {path}")
    return info,rows


def stage_counts(rows):
    n=len(rows)
    detected=sum(int(r["candidates"])>0 for r in rows)
    mnp_attempted=sum(int(r["landmark_us"])>0 for r in rows)
    mnp_ok=sum(int(r["refined"])>0 for r in rows)
    aligned=sum(r["status"]=="ok" for r in rows)
    return dict(samples=n,detected=detected,detection_rate=detected/n,mnp_attempted=mnp_attempted,mnp_ok=mnp_ok,
                mnp_success_rate=mnp_ok/mnp_attempted if mnp_attempted else None,
                aligned=aligned,alignment_rate=aligned/n,
                candidates=sum(int(r["candidates"]) for r in rows),
                candidate_counts=dict(Counter(r["candidates"] for r in rows)),
                failures=dict(Counter(r["status"] for r in rows if r["status"]!="ok")))


def geometry_ok(row, sample, correction):
    if row["rotation_status"]=="not_decoded":
        return row["status"]!="ok"
    if (row["exif_orientation"],row["decoded_width"],row["decoded_height"]) != (
            sample["exif_orientation"],sample["decoded_width"],sample["decoded_height"]):
        return False
    tag=int(sample["exif_orientation"])
    status="disabled" if not correction else "identity" if tag==1 else "applied" if 2<=tag<=8 else "fallback_unmodified"
    if 1<=tag<=8 and row["exif_status"]!="valid":
        return False
    prefix="corrected" if correction else "decoded"
    w,h=int(sample[prefix+"_width"]),int(sample[prefix+"_height"])
    if (row["rotation_status"],int(row["corrected_width"]),int(row["corrected_height"]),int(row["corrected_stride_B"]))!=(
            status,w,h,3*w):
        return False
    points=list(map(int,row["landmarks_xy"].split()))
    box=list(map(int,row["box_xyxy"].split()))
    if int(row["refined"]) and len(points)!=10:
        return False
    if int(row["candidates"]) and row["status"]!="invalid_box":
        if len(box)!=4 or not all(0<=v<(w if i%2==0 else h) for i,v in enumerate(box)):
            return False
    return all(0<=v<(w if i%2==0 else h) for i,v in enumerate(points))


def analyze(off, on, audit, output):
    expected=read_csv(audit)
    require(expected and len({r["sample_id"] for r in expected})==len(expected),"Invalid audit")
    left_info,left=measured(off,"orientation_off",expected)
    right_info,right=measured(on,"orientation_on",expected)
    invariants=("commit","elf_sha256","spec_hash","idf","board","cpu_mhz","psram_B","flash_B","sd_cs","sd_sectors","decode_capacity_B")
    require(all(left_info[k]==right_info[k] for k in invariants),"Build or hardware mismatch")
    results={"provenance":{"off":left_info,"on":right_info}}
    details=[]
    for sample,a,b in zip(expected,left,right):
        details.append(dict(sample_id=sample["sample_id"],category=sample["category"],input_crc32=sample["input_crc32"],
                       off_status=a["status"],on_status=b["status"],off_candidates=a["candidates"],on_candidates=b["candidates"],
                       off_mnp_refined=a["refined"],on_mnp_refined=b["refined"],off_geometry_ok=geometry_ok(a,sample,False),
                       on_geometry_ok=geometry_ok(b,sample,True),exif_orientation=b["exif_orientation"],
                       rotation_status=b["rotation_status"],rotation_us=b["rotation_us"]))
    results["samples"]=len(details)
    results["geometry_issues"]=sum(not r["off_geometry_ok"] or not r["on_geometry_ok"] for r in details)
    results["paired_detection"]={
        "gained":sum(int(r["off_candidates"])==0 and int(r["on_candidates"])>0 for r in details),
        "lost":sum(int(r["off_candidates"])>0 and int(r["on_candidates"])==0 for r in details),
    }
    categories=sorted({r["category"] for r in expected})
    memory=[]
    for name,path,rows in (("off",off,left),("on",on,right)):
        results[name]=stage_counts(rows)
        results[name]["by_category"]={cat:stage_counts([r for r,sample in zip(rows,expected) if sample["category"]==cat])
                                      for cat in categories}
        results[name]["rotation_us_by_tag"]={}
        for tag in sorted({r["exif_orientation"] for r in rows}):
            values=[int(r["rotation_us"]) for r in rows if r["rotation_status"]=="applied" and r["exif_orientation"]==tag]
            if values:
                results[name]["rotation_us_by_tag"][tag]=summarize(values)
        samples={r["seq"] for r in rows}
        snapshots=read_csv(path/"memory.csv")
        for stage in ("before_init","after_init","before_processing","after_processing"):
            picked=[r for r in snapshots if r["stage"]==stage and (r["seq"]=="0" or r["seq"] in samples)]
            require(picked,f"Missing memory snapshots: {path} ({stage})")
            for field in ("internal_free_B","internal_min_B","internal_largest_B","psram_free_B","psram_min_B","psram_largest_B","stack_hwm_B"):
                values=[int(r[field]) for r in picked]
                memory.append(dict(profile=name,stage=stage,metric=field,min=min(values),**summarize(values)))
    output.mkdir(parents=True,exist_ok=False)
    write_csv(output/"pair_samples.csv",details)
    write_csv(output/"memory.csv",memory)
    (output/"summary.json").write_text(json.dumps(results,indent=2)+"\n",encoding="utf-8")
    return results


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--suite",type=Path,required=True,help="Path to completed orientation_ab suite directory")
    cli.add_argument("--audit",type=Path,required=True,help="orientation_expected.csv from the SD package")
    cli.add_argument("--out",type=Path,required=True,help="New directory for the comparison")
    args=cli.parse_args()
    root=args.suite.resolve().parent.parent
    entries=read_csv(args.suite/"suite.csv")
    require([(r["profile"],r["status"]) for r in entries]==[("orientation_off","completed"),("orientation_on","completed")],
            "Both A/B profiles must have completed")
    paths=[(root/r["run_path"]).resolve() for r in entries]
    require(all(path.parent==root/"runs/performance" for path in paths),"Unexpected run path")
    report=analyze(*paths,args.audit,args.out)
    print(f'{report["samples"]} pairs, {report["geometry_issues"]} geometry issues, detected '
          f'{report["off"]["detected"]} -> {report["on"]["detected"]}')
    raise SystemExit(int(report["geometry_issues"]!=0))
