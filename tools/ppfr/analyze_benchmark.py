"""Summarize completed benchmark CSVs and emit a standalone latency SVG."""
import argparse
import csv
import math
import statistics as stats
from collections import defaultdict
from html import escape
from pathlib import Path
from compare_esp_outputs import read_csv
from spec import require


def summarize(values):
    x=sorted(values)
    return dict(n=len(x),mean=stats.mean(x),median=stats.median(x),
                p95=x[math.ceil(.95*len(x))-1],max=x[-1],stddev=stats.pstdev(x))


def write_csv(path, rows):
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    with path.open("w",newline="",encoding="utf-8") as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def chart(path, rows, origins):
    width=940
    height=max(100,62+28*len(rows))
    maximum=max((r["median"] for r in rows),default=1) or 1
    svg=[f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}">',
         '<rect width="100%" height="100%" fill="white"/>',
         f'<text x="12" y="27" font-family="sans-serif" font-size="18">{escape(origins)} | Median pure compute latency (µs)</text>']
    for i,r in enumerate(rows):
        y=50+28*i
        label=f'{r["run"]} {r["profile"]} {r["phase"]}'
        extent=350*r["median"]/maximum
        svg.append(f'<text x="12" y="{y+13}" font-family="monospace" font-size="11">{escape(label)}</text>')
        svg.append(f'<rect x="475" y="{y}" width="{extent:.2f}" height="17" fill="#245F87"/>')
        svg.append(f'<text x="{485+extent:.2f}" y="{y+13}" font-family="monospace" font-size="12">{r["median"]:.0f}</text>')
    if not rows:
        svg.append('<text x="12" y="63" font-family="sans-serif">No measured samples</text>')
    path.write_text("\n".join([*svg,"</svg>"]),encoding="utf-8")


def analyze(paths, dest):
    dest.mkdir(parents=True,exist_ok=True)
    latency,memory,failures,breakdown,pairs=[],[],[],[],[]
    groups=defaultdict(dict)
    origins=set()
    for i,path in enumerate(paths,1):
        require((path/"DONE.txt").is_file(),f"Incomplete run {path}")
        info,=read_csv(path/"run.csv")
        rows=read_csv(path/"benchmark.csv")
        origin=info["origin"]
        require(origin in ("esp32s3","synthetic_fixture","host_fixture"),"Unknown run origin")
        origins.add(origin)
        identifier=f"{i:02d}-{path.name}"
        base=dict(run=identifier,origin=origin,profile=info["profile"],commit=info["commit"],spec_hash=info["spec_hash"])
        latency.append(dict(base,phase="init",metric="model_init_us",**summarize([int(info["model_init_us"])])))
        evaluated={}
        for phase in ("cold","warmup","measured"):
            batch=[r for r in rows if r["phase"]==phase]
            if not batch:
                continue
            ok=[r for r in batch if r["status"]=="ok"]
            failures.append(dict(base,phase=phase,n=len(batch),valid=len(ok),failures=len(batch)-len(ok),
                                 failure_rate=1-len(ok)/len(batch)))
            for field in batch[0]:
                if (field.endswith("_us") or field.endswith("_bytes")) and ok:
                    z=summarize([int(r[field]) for r in ok])
                    latency.append(dict(base,phase=phase,metric=field,**z))
                    if phase=="measured" and field.endswith("_us") and field not in (
                            "compute_total_us","pipeline_total_us","decode_rotation_total_us"):
                        breakdown.append(dict(base,stage=field,median_us=z["median"],mean_us=z["mean"]))
            if phase=="measured":
                evaluated={(r["sample_id"],r.get("input_crc32","")):int(r["compute_total_us"]) for r in ok}
        snapshots=read_csv(path/"memory.csv")
        for stage in sorted(set(r["stage"] for r in snapshots)):
            group=[r for r in snapshots if r["stage"]==stage]
            for field in group[0]:
                if field.endswith("_B"):
                    values=[int(r[field]) for r in group]
                    memory.append(dict(base,stage=stage,metric=field,min=min(values),**summarize(values)))
        for field in ("binary_B","fp32_alloc_B","fp16_alloc_B","decode_capacity_B"):
            if info.get(field):
                value=int(info[field])
                memory.append(dict(base,stage="init",metric=field,min=value,**summarize([value])))
        if info["profile"] in ("performance_FULL_ON","performance_FULL_OFF") and evaluated:
            tags=("origin","commit","elf_sha256","spec_hash","board","idf","cpu_mhz","psram_B","flash_B","sd_cs","sd_sectors","dataset_hash")
            key=tuple(info.get(k,"") for k in tags)
            mode=info["profile"]
            groups[key].setdefault(mode,[]).append((identifier,evaluated))
    for key,items in groups.items():
        for off_id,off in items.get("performance_FULL_OFF",[]):
            for on_id,on in items.get("performance_FULL_ON",[]):
                common=sorted(off.keys() & on.keys())
                if common:
                    z=summarize([on[s]-off[s] for s in common])
                    pairs.append(dict(origin=key[0],off_run=off_id,on_run=on_id,**{f"delta_{k}":v for k,v in z.items()}))
    for name,data in (("latency",latency),("memory",memory),("failures",failures),("breakdown",breakdown),("pf_comparison",pairs)):
        write_csv(dest/(name+".csv"),data)
    rows=[r for r in latency if r["phase"]=="measured" and r["metric"]=="compute_total_us"]
    origin_label=", ".join(sorted(origins))
    chart(dest/"latency.svg",rows,origin_label)
    lines=["# PPFR benchmark summary","",f"Data origin: **{origin_label}**.",
           "Statistics use successful samples. Failure rates include all attempts in each phase. P95 uses nearest rank. SD and output writes are separate. Heap rows are snapshots and global low-water marks.",
           "", "| Run | Origin | Profile | Measured valid / total | Failure rate |",
           "|---|---|---|---:|---:|"]
    lines += [f'| {r["run"]} | {r["origin"]} | {r["profile"]} | {r["valid"]} / {r["n"]} | {r["failure_rate"]:.1%} |'
              for r in failures if r["phase"]=="measured"]
    lines += ["","![Median pure compute latency](latency.svg)","","## PF ON versus PF OFF",""]
    if pairs:
        lines += [f'- {p["on_run"]} minus {p["off_run"]}: median paired difference {p["delta_median"]:.0f} µs across {p["delta_n"]} common successful samples.' for p in pairs]
    else:
        lines += ["No compatible completed performance pair."]
    lines += ["","See latency.csv, breakdown.csv, memory.csv, failures.csv and pf_comparison.csv for numeric results."]
    (dest/"report.md").write_text("\n".join(lines)+"\n",encoding="utf-8")


def suite_performance_paths(suite):
    root=suite.resolve().parent.parent
    performance_root=root/"runs"/"performance"
    paths=[]
    for row in read_csv(suite/"suite.csv"):
        if not row["profile"].startswith("performance_"):
            continue
        if row["status"]!="completed":
            print(f'Skipping {row["profile"]}: suite status {row["status"]}')
            continue
        path=(root/row["run_path"]).resolve()
        require(path.parent==performance_root,"Performance run path outside suite output")
        info,=read_csv(path/"run.csv")
        require(info["profile"]==row["profile"],"Run profile disagrees with suite")
        paths.append(path)
    require(paths,"No completed performance runs in suite")
    return paths


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    sources=parser.add_mutually_exclusive_group(required=True)
    sources.add_argument("--runs",type=Path,nargs="+")
    sources.add_argument("--suite",type=Path,help="Path to ppfr/suites/<name>; loads completed performance runs")
    parser.add_argument("--out",type=Path,required=True)
    args=parser.parse_args()
    analyze(args.runs or suite_performance_paths(args.suite),args.out)
