"""Check a completed PPFR correctness run against versioned reference data."""
import argparse
import csv
import json
import sys
import zlib
from pathlib import Path

import numpy as np
from spec import REPO, digest, require, tables

FORMAT = {
    "decoded_rgb": ((112,112,3),"u8","HWC","u1"),
    "aligned_rgb": ((112,112,3),"u8","HWC","u1"),
    "shifted_ycbcr": ((112,112,3),"f32","HWC","<f4"),
    "full_dct": ((192,14,14),"f32","CHW","<f4"),
    "pruned_raw": ((162,14,14),"f32","CHW","<f4"),
    "pruned_norm": ((162,14,14),"f32","CHW","<f4"),
    "selected_fp32": ((27,14,14),"f32","CHW","<f4"),
    "selected_fp16": ((27,14,14),"f16","CHW","<f2"),
}
PF_STAGES = list(FORMAT)[2:]
RELATIVE_NORM_FLOOR = 1e-12
NEAR_ZERO_COEFFICIENT = 1e-4
ULP_BUCKETS = ("0", "1", "2_4", "5_16", "17_64", "65_256", "257_plus")
REVIEW_FIELDS = ["relative_status", "relative_rule", "reference_norm", "elements", "near_zero_elements",
                 "near_zero_max_abs", "near_zero_mean_abs", "near_zero_rmse", "near_zero_max_ulp",
                 "near_zero_ulp_gt1", "fp16_conversion_bit_mismatch", *["ulp_"+b for b in ULP_BUCKETS]]
GOLDEN = dict(zip(PF_STAGES[1:], ("dct_full_f32", "dct_pruned_raw_f32", "dct_pruned_norm_f32", "selected_f32", "selected_f16")))
PHASES = {
    "DCT_ONLY": PF_STAGES, "DECODE_DCT": ["decoded_rgb", *PF_STAGES],
    "FULL_ON": ["aligned_rgb", *PF_STAGES], "ALIGN_ONLY": ["aligned_rgb"],
    "FULL_OFF": ["aligned_rgb"], "PAYLOAD_ENCODING": PF_STAGES[-2:],
}


def read_csv(path):
    with path.open(newline="",encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def unpack(run, row):
    shape, tag, layout, dtype = FORMAT[row["stage"]]
    require(row["dtype"]==tag and row["layout"]==layout and row["endian"]=="little", "Dtype/layout/byte order mismatch")
    require(tuple(map(int,row["shape"].split("x")))==shape, "Shape mismatch")
    path=(run/row["path"]).resolve()
    require(path.parent==run.resolve(), "Tensor path outside run")
    raw=path.read_bytes()
    require(len(raw)==int(row["bytes"])==np.prod(shape)*np.dtype(dtype).itemsize,"Tensor length mismatch")
    require(zlib.crc32(raw)==int(row["crc32"],16),"Tensor CRC mismatch")
    return np.frombuffer(raw,dtype).reshape(shape)


def errors(actual, expected):
    require(actual.shape==expected.shape,"Expected shape mismatch")
    require(actual.dtype==expected.dtype,"Expected dtype mismatch")
    nonfinite=int(np.count_nonzero(~np.isfinite(actual)))
    require(np.isfinite(expected).all(),"Reference contains NaN/Inf")
    if nonfinite:
        return dict(nan_inf=nonfinite,status="FAIL",relative_status="FAIL")
    delta=actual.astype(np.float64)-expected.astype(np.float64)
    abs_error=np.abs(delta)
    refnorm=float(np.linalg.norm(expected.astype(np.float64).ravel()))
    maximum=float(abs_error.max())
    row=dict(max_abs=maximum,mean_abs=float(abs_error.mean()),rmse=float(np.sqrt(np.mean(delta**2))),
             relative_l2=float(np.linalg.norm(delta.ravel())/refnorm) if refnorm>RELATIVE_NORM_FLOOR else "",
             criterion="relative_l2_reported" if refnorm>RELATIVE_NORM_FLOOR else "absolute_only",nan_inf=0)
    limit=1e-4
    ok=maximum<=limit
    if actual.dtype==np.float16:
        def ordered(a):
            b=a.view("<u2").astype(np.int32)
            mag=b & 0x7fff
            return np.where(b & 0x8000,32768-mag,32768+mag)
        ulp=np.abs(ordered(actual)-ordered(expected))
        row.update(max_ulp=int(ulp.max()),bit_mismatch=int(np.count_nonzero(actual.view("<u2")!=expected.view("<u2"))))
        ok=row["max_ulp"]<=1
        counts=np.histogram(ulp,bins=[0,1,2,5,17,65,257,65537])[0]
        row.update(("ulp_"+b,int(n)) for b,n in zip(ULP_BUCKETS,counts))
    fp16=actual.dtype==np.float16
    fallback=2**-24 if fp16 else 1e-4
    gate=1e-3 if fp16 else 1e-5
    relative=refnorm>RELATIVE_NORM_FLOOR
    relative_ok=row["relative_l2"]<=gate if relative else maximum<=fallback
    row.update(reference_norm=refnorm, relative_status="PASS" if relative_ok else "FAIL",
               relative_rule=f"relative_l2<={gate:g}" if relative else f"max_abs<={fallback:g}")
    near=np.abs(expected)<=NEAR_ZERO_COEFFICIENT
    near_delta=abs_error[near]
    row.update(elements=delta.size,near_zero_elements=near_delta.size,
               near_zero_max_abs=float(near_delta.max()) if near_delta.size else "",
               near_zero_mean_abs=float(near_delta.mean()) if near_delta.size else "",
               near_zero_rmse=float(np.sqrt(np.mean(near_delta**2))) if near_delta.size else "")
    if fp16 and near_delta.size:
        row.update(near_zero_max_ulp=int(ulp[near].max()),near_zero_ulp_gt1=int(np.count_nonzero(ulp[near]>1)))
    row["status"]="PASS" if ok else "FAIL"
    return row


class Reference:
    def __init__(self,path):
        self.root=path.resolve()
        sys.path.insert(0,str(self.root))
        import torch
        from src.preprocessing.dct import modified_partialface_dct
        from src.preprocessing.color import rgb_to_ycbcr
        from src.preprocessing.partialface import ModifiedPartialFaceTransform, prune_frequency_channels, normalize_pruned_dct
        torch.set_num_threads(1)
        self.dct,self.color,self.prune,self.normalize=modified_partialface_dct,rgb_to_ycbcr,prune_frequency_channels,normalize_pruned_dct
        self.pf=ModifiedPartialFaceTransform.from_specs_dir(self.root/"specs")
        self.version=json.loads((self.root/"specs/preprocessing_spec.json").read_text())["schema_version"]
        self.hw=self.root/"datasets/hardware_reference"
        self.samples={r["sample_id"]:r for r in read_csv(self.hw/"manifest.csv")}
        self.batch={k:np.load(self.hw/(filename+".npy"),mmap_mode="r",allow_pickle=False)
                    for k,filename in (("rgb","rgb_uint8"),("full_dct","fp32_dct_192x14x14"),
                                       ("selected_fp32","fp32_selected_27x14x14"),("selected_fp16","fp16_selected_27x14x14"))}
        self.golden=self.root/"golden_vectors"
        self.cases={c["case_id"]:c for c in json.loads((self.golden/"manifest.json").read_text())["partialface_cases"]}

    def fixture(self, f):
        raw=(self.golden/f["path"]).read_bytes()
        require(len(raw)==f["bytes"] and digest(raw)==f["sha256"],"Synthetic golden digest mismatch")
        dtype={"uint8":"u1","float32_le":"<f4","float16_le":"<f2"}[f["dtype"]]
        return np.frombuffer(raw,dtype).reshape(f["shape"])

    def expected(self, sample, mode, subset, perm, actual):
        sources={}
        public=self.samples.get(sample)
        case=self.cases.get(sample)
        idx=int(public["hw_index"]) if public else None
        if mode=="PAYLOAD_ENCODING":
            require(public and (subset,perm)==(int(public["fixed_subset_id"]),int(public["fixed_perm_id"])),
                    "Encoding fixture ID/rank mismatch")
            return {k:(self.batch[k][idx],"stored_npy") for k in PF_STAGES[-2:]}
        if mode in ("ALIGN_ONLY","FULL_OFF","FULL_ON"):
            rgb=actual["aligned_rgb"]
            sources["aligned_rgb"]=(None,"alignment_fixture_missing")
        elif mode=="DECODE_DCT":
            require(public is not None,"JPEG sample missing from reference")
            rgb=actual["decoded_rgb"]
            sources["decoded_rgb"]=(self.batch["rgb"][idx],"decoder_difference")
        elif public:
            rgb=self.batch["rgb"][idx]
        else:
            require(case is not None,"Sample missing from reference")
            require((subset,perm)==(case["subset_id"],case["perm_id"]),"Synthetic rank mismatch")
            rgb=self.fixture(case["files"]["rgb_u8"])
        if mode in ("ALIGN_ONLY","FULL_OFF"):
            return sources
        full=self.dct(rgb)
        raw=self.prune(full,self.pf.kept_indices_64)
        norm=self.normalize(raw,self.pf.mean_162,self.pf.std_162,self.pf.eps)
        selected=self.pf.select_27(norm,subset,perm).numpy()
        values=[self.color(rgb.astype(np.float32),"HWC")+np.float32(-128),full.numpy(),raw.numpy(),
                norm.numpy(),selected,selected.astype("<f2")]
        sources.update({k:(v,"reference_replay_same_pixels") for k,v in zip(PF_STAGES,values)})
        if public and np.array_equal(rgb,self.batch["rgb"][idx]):
            sources["full_dct"]=(self.batch["full_dct"][idx],"stored_npy")
            if (subset,perm)==(int(public["fixed_subset_id"]),int(public["fixed_perm_id"])):
                for k in PF_STAGES[-2:]:
                    sources[k]=(self.batch[k][idx],"stored_npy")
            # The first five public inputs also have stored intermediate fixtures.
            if idx<5:
                files={"shifted_ycbcr":"ycbcr_shifted_hwc_f32","pruned_raw":"pruned162_raw_chw_f32",
                       "pruned_norm":"pruned162_norm_chw_f32"}
                for k,suffix in files.items():
                    if k=="pruned_norm" and self.version!="1.0.0":
                        continue  # The original public stage files precede v2.
                    shape,_,_,dtype=FORMAT[k]
                    file=self.hw/"golden_vectors"/f"golden_{idx:02d}_{sample}.{suffix}.bin"
                    sources[k]=(np.fromfile(file,dtype=dtype).reshape(shape),"stored_real_golden")
        if case:
            for k,f in GOLDEN.items():
                sources[k]=(self.fixture(case["files"][f]),"stored_synthetic_golden")
        return sources

    def check_source(self, sample, mode, crc):
        public=self.samples.get(sample)
        if public:
            idx=int(public["hw_index"])
            if mode=="DECODE_DCT":
                data=(self.hw/public["image_file"]).read_bytes()
            else:
                key="selected_fp32" if mode=="PAYLOAD_ENCODING" else "rgb"
                data=self.batch[key][idx].tobytes()
        elif sample in self.cases:
            data=self.fixture(self.cases[sample]["files"]["rgb_u8"]).tobytes()
        else:
            return  # Homemade pixels are established by the device output.
        require(zlib.crc32(data)==int(crc,16),"Source CRC disagrees with reference")


FIELDS = ["seq","sample_id","stage","reference","status","max_abs","mean_abs","rmse","relative_l2","criterion","nan_inf",
          "max_ulp","bit_mismatch","fp16_conversion_max_abs","fp16_conversion_max_ulp","detail",*REVIEW_FIELDS]


def compare(run, ref, output):
    require((run/"DONE.txt").is_file(),"Incomplete run")
    info,=read_csv(run/"run.csv")
    require(info["profile"].startswith("correctness_"),"Select a correctness run")
    spec_hash,_=tables(ref)
    require(info["spec_hash"]==spec_hash,"Run specification hash mismatch")
    reference=Reference(ref)
    by_seq={}
    metrics=read_csv(run/"benchmark.csv")
    require(len(metrics)==int(info["expected"]),"Unexpected number of sample records")
    require(len({r["seq"] for r in metrics})==len(metrics),"Duplicate sample sequence")
    metric_ids={r["seq"] for r in metrics}
    for row in read_csv(run/"outputs.csv"):
        require(row["seq"] in metric_ids,"Output has no sample record")
        if row["stage"]=="aligned_image":
            continue
        seq=by_seq.setdefault(row["seq"],{})
        require(row["stage"] not in seq,"Duplicate output")
        seq[row["stage"]]=row
    results=[]
    for m in metrics:
        base={"seq":m["seq"],"sample_id":m["sample_id"]}
        if m["status"]!="ok":
            results.append(dict(base,status="FAIL",detail=m["status"]))
            continue
        rows=by_seq.get(m["seq"],{})
        mode=m["mode"]
        try:
            require(set(rows)==set(PHASES[mode]),"Missing or unexpected stages")
            reference.check_source(m["sample_id"],mode,m["input_crc32"])
            for row in rows.values():
                require(all(row[k]==m[k] for k in ("sample_id","subset","perm")) and row["spec_hash"]==spec_hash,
                        "Tensor metadata disagrees with sample record")
            actual={k:unpack(run,rows[k]) for k in rows}
            expected=reference.expected(m["sample_id"],mode,int(m["subset"]),int(m["perm"]),actual)
            for stage,(arr,source) in expected.items():
                if arr is None:
                    stats={"status":"NOT RUN","detail":"No paired alignment ground truth"}
                else:
                    stats=errors(actual[stage],arr)
                    if source=="decoder_difference" and stats["status"]=="FAIL":
                        stats["status"]="DIAGNOSTIC"
                        stats["relative_status"]="DIAGNOSTIC"
                    if stage=="selected_fp16":
                        conversion=errors(actual[stage],actual["selected_fp32"].astype("<f2"))
                        stats["fp16_conversion_max_ulp"]=conversion.get("max_ulp","")
                        stats["fp16_conversion_max_abs"]=conversion.get("max_abs","")
                        stats["fp16_conversion_bit_mismatch"]=conversion.get("bit_mismatch","")
                        if conversion["status"]!="PASS":
                            stats["status"]="FAIL"
                results.append(dict(base,stage=stage,reference=source,**stats))
        except (ValueError, OSError, KeyError) as error:
            results.append(dict(base,status="FAIL",detail=str(error)))
    with output.open("w",newline="",encoding="utf-8") as f:
        writer=csv.DictWriter(f,fieldnames=FIELDS);writer.writeheader();writer.writerows(results)
    failed=sum(r["status"]=="FAIL" for r in results)
    print(f"{len(results)} checks, {failed} failures: {output}")
    return int(failed!=0)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run",type=Path,required=True)
    parser.add_argument("--reference",type=Path,default=REPO.parent/"ppfr-experiments")
    parser.add_argument("--out",type=Path,required=True)
    args=parser.parse_args()
    raise SystemExit(compare(args.run,args.reference,args.out))
