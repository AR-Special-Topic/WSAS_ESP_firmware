"""Export only the 500 canonical public selected tensors from a completed ESP32 run."""
import argparse
import csv
import json
import zlib
from pathlib import Path

import numpy as np
from compare_esp_outputs import read_csv, unpack
from spec import REPO, digest, require, tables


def export(run, ref, dest):
    require((run/"DONE.txt").is_file(),"Source run is incomplete")
    info,=read_csv(run/"run.csv")
    spec_hash,_=tables(ref)
    version=json.loads((ref/"specs/preprocessing_spec.json").read_text())["schema_version"]
    require(info["profile"]=="correctness_DCT_ONLY" and info["spec_hash"]==spec_hash
            and info["origin"]=="esp32s3" and version=="2.0.0","Expected an ESP32 DCT_ONLY run with the locked v2 spec")
    require(REPO not in (dest.resolve(),*dest.resolve().parents),"Use a local directory outside the product repo")
    require(not dest.exists(),"Use a new handoff directory")

    reference=ref/"datasets/hardware_reference"
    manifest=reference/"manifest.csv"
    meta=json.loads((reference/"metadata.json").read_text())
    require(digest(manifest.read_bytes())==meta["manifest_sha256"],"Reference manifest checksum mismatch")
    public=sorted(read_csv(manifest),key=lambda r:int(r["hw_index"]))
    require([int(r["hw_index"]) for r in public]==list(range(500))
            and len({r["sample_id"] for r in public})==500,"Expected the 500 unique public hardware samples")
    rgb=np.load(reference/"rgb_uint8.npy",mmap_mode="r",allow_pickle=False)
    fp32=np.load(reference/"fp32_selected_27x14x14.npy",mmap_mode="r",allow_pickle=False)
    shape=(500,27,14,14)
    require(rgb.shape==(500,112,112,3) and rgb.dtype==np.uint8 and fp32.shape==shape and fp32.dtype.str=="<f4"
            and np.isfinite(fp32).all(),"Invalid reference tensors")

    mapping={(r["sample_id"],r["fixed_subset_id"],r["fixed_perm_id"]):r for r in public}
    attempts=read_csv(run/"benchmark.csv")
    chosen={}
    for r in attempts:
        key=r["sample_id"],r["subset"],r["perm"]
        if key not in mapping:
            continue
        idx=int(mapping[key]["hw_index"])
        source=rgb[idx].tobytes()
        require(digest(source)==mapping[key]["rgb_buffer_sha256"] and zlib.crc32(source)==int(r["input_crc32"],16)
                and r["status"]=="ok","Input CRC, hash, or status mismatch")
        require(key not in chosen,"Duplicate canonical result")
        chosen[key]=r["seq"]
    require(len(chosen)==500,"Missing canonical public outputs")

    keys_by_seq={seq:key for key,seq in chosen.items()}
    device={"selected_fp32":np.empty(shape,"<f4"),"selected_fp16":np.empty(shape,"<f2")}
    seen=set()
    for row in read_csv(run/"outputs.csv"):
        seq,stage=row["seq"],row["stage"]
        if seq not in keys_by_seq or stage not in device:
            continue
        key=keys_by_seq[seq]
        require((row["sample_id"],row["subset"],row["perm"])==key and row["spec_hash"]==spec_hash
                and (seq,stage) not in seen,"Invalid tensor metadata")
        device[stage][int(mapping[key]["hw_index"])]=unpack(run,row)
        seen.add((seq,stage))
    require(len(seen)==1000 and all(np.isfinite(a).all() for a in device.values()),"Missing or nonfinite public outputs")
    require(device["selected_fp32"].astype("<f2").tobytes()==device["selected_fp16"].tobytes(),
            "FP16 cast fails its bit-exact contract")

    dest.mkdir(parents=True,exist_ok=False)
    arrays={"python_selected_fp32.npy":fp32,"esp32_selected_fp32.npy":device["selected_fp32"],
            "esp32_selected_fp16.npy":device["selected_fp16"]}
    for name,values in arrays.items():
        np.save(dest/name,np.ascontiguousarray(values),allow_pickle=False)
    with (dest/"samples.csv").open("w",newline="",encoding="utf-8") as f:
        fields=["hw_index","sample_id","fixed_subset_id","fixed_perm_id"]
        writer=csv.DictWriter(f,fieldnames=fields,extrasaction="ignore")
        writer.writeheader()
        writer.writerows(public)
    meta={
        "format_version":1,"source_run":run.name,"source_run_sha256":digest((run/"run.csv").read_bytes()),
        "reference_manifest_schema":meta["schema_version"],"reference_manifest_sha256":meta["manifest_sha256"],
        "preprocessing_version":version,"firmware":info,"shape":list(shape),"layout":"NCHW","byte_order":"little",
        "hashes":{name:digest((dest/name).read_bytes()) for name in ["samples.csv",*arrays]},
        "dtypes":{name:array.dtype.str for name,array in arrays.items()},
    }
    (dest/"handoff.json").write_text(json.dumps(meta,indent=2)+"\n",encoding="utf-8")
    (dest/"README.md").write_text("""# Public Hardware Inference Handoff

The three arrays are contiguous little-endian NCHW with shape (500, 27, 14, 14).
Row i is the fixed subset/permutation listed at hw_index i in samples.csv.
Python and device tensors use locked preprocessing v2.0.0. Apply the model's
documented upsampling wrapper exactly once. Use the same public IDs for pairing.

```python
from pathlib import Path
import numpy as np

root = Path(".")
python = np.load(root / "python_selected_fp32.npy", mmap_mode="r", allow_pickle=False)
device32 = np.load(root / "esp32_selected_fp32.npy", mmap_mode="r", allow_pickle=False)
device16 = np.load(root / "esp32_selected_fp16.npy", mmap_mode="r", allow_pickle=False)
```

Validate SHA-256 hashes against handoff.json. Phase-specific vectors with
noncanonical ranks, synthetic cases, and all homemade data are excluded.
""",encoding="utf-8")


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--run",type=Path,required=True)
    cli.add_argument("--reference",type=Path,default=REPO.parent/"ppfr-experiments")
    cli.add_argument("--out",type=Path,required=True)
    args=cli.parse_args()
    export(args.run,args.reference,args.out)
    print(f"Exported and verified 500 public samples: {args.out}")
