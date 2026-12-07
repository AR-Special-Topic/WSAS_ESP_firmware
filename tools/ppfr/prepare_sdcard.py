"""Prepare the PPFR directory on a local staging volume or FAT card."""
import argparse
import csv
import io
import json
import os
import re
import tempfile
import zlib
from pathlib import Path

import numpy as np
from PIL import Image
from spec import REPO, digest, generate, require

MODES = ("DCT_ONLY", "DECODE_DCT", "ALIGN_ONLY", "FULL_OFF", "FULL_ON", "PAYLOAD_ENCODING")


def write(path, data, replace=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        if digest(path.read_bytes()) == digest(data):
            return
        require(replace, f"Existing data differs: {path}. Use a new output directory.")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
        except BaseException:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        require(digest(tmp.read_bytes()) == digest(data), f"Write verification failed: {path}")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def prepare(ref, home, dest, active):
    ref, home, dest = (p.resolve() for p in (ref, home, dest))
    root = dest / "ppfr"
    require(dest != REPO and REPO not in dest.parents, "Place biometric inputs outside the product repository")
    for src in (ref, home):
        require(src != dest and src not in dest.parents and dest not in src.parents, "Input/output overlap")
    if root.exists():
        require((root/"PACKAGE").is_file() and (root/"PACKAGE").read_bytes()==b"PPFR-CX1\n", "Unowned output directory")
    valid = {f"{kind}_{mode}" for kind in ("correctness","performance") for mode in MODES}
    require(active in valid or re.fullmatch(r"all(?:_[A-Za-z0-9_-]{1,28})?",active), "Unknown profile or suite name")
    spec_hash = generate(ref)
    version=json.loads((ref/"specs/preprocessing_spec.json").read_text())["schema_version"]
    write(root/"PACKAGE", b"PPFR-CX1\n")
    manifests = {key: [] for key in valid}
    inventory = []

    def asset(key, sid, data, origin):
        require(re.fullmatch(r"[A-Za-z0-9_-]{1,80}",sid) is not None, f"Unsupported sample ID: {sid}")
        require(0<len(data)<=8*1024*1024, f"Input outside firmware file-size limit: {key}")
        write(root/key, data)
        inventory.append(dict(path=key, sample_id=sid, origin=origin, bytes=len(data), sha256=digest(data)))
        return (sid, key, len(data), f"{zlib.crc32(data):08x}")

    def rows(mode, item, s, p, synthetic=False):
        for kind in ("correctness","performance"):
            if synthetic and kind == "performance":
                continue
            manifests[kind+"_"+mode].append((*item, s, p))

    hw = ref/"datasets/hardware_reference"
    manifest = hw/"manifest.csv"
    require(digest(manifest.read_bytes())==json.loads((hw/"metadata.json").read_text())["manifest_sha256"],"Manifest digest")
    records = list(csv.DictReader(manifest.open(encoding="utf-8-sig")))
    require(len(records)==len({r["sample_id"] for r in records})==500, "Expected 500 unique public rows")
    rgb_batch = np.load(hw/"rgb_uint8.npy", mmap_mode="r", allow_pickle=False)
    sel_batch = np.load(hw/"fp32_selected_27x14x14.npy", mmap_mode="r", allow_pickle=False)
    sel16_batch = np.load(hw/"fp16_selected_27x14x14.npy", mmap_mode="r", allow_pickle=False)
    require(rgb_batch.shape==(500,112,112,3) and rgb_batch.dtype==np.uint8 and
            sel_batch.shape==sel16_batch.shape==(500,27,14,14) and
            sel_batch.dtype.str=="<f4" and sel16_batch.dtype.str=="<f2", "NPY header mismatch")
    if version=="2.0.0":
        # The v2 handoff refreshed the selected arrays while leaving the v1 row digests.
        # Verify the supplied arrays against the v2 reference before packaging their bytes.
        from compare_esp_outputs import Reference
        v2 = Reference(ref)
    for i,r in enumerate(records):
        sid = r["sample_id"]
        s,p = int(r["fixed_subset_id"]),int(r["fixed_perm_id"])
        require(int(r["hw_index"])==i and 0<=s<6 and 0<=p<6,"Invalid manifest mapping")
        rgb_path = hw/r["rgb_buffer_file"]
        if rgb_path.suffix.lower()==".npy":
            arr=np.load(rgb_path,allow_pickle=False)
            require(arr.shape==(112,112,3) and arr.dtype==np.uint8,"Sample NPY layout")
            rgb=arr.tobytes()
        else:
            rgb=rgb_path.read_bytes()
        jpeg=(hw/r["image_file"]).read_bytes()
        with Image.open(io.BytesIO(jpeg)) as im:
            require(im.format=="JPEG" and not im.info.get("progressive") and im.size==(112,112)
                    and im.convert("RGB").tobytes()==rgb,sid+" unsupported JPEG or RGB mismatch")
        require(digest(rgb)==r["rgb_buffer_sha256"] and rgb==rgb_batch[i].tobytes(),sid+" raw mismatch")
        selected=sel_batch[i].tobytes()
        if version=="2.0.0":
            replay=v2.pf.sender_to_payload_27(rgb_batch[i],s,p).numpy()
            require(selected==replay.tobytes() and sel16_batch[i].tobytes()==replay.astype("<f2").tobytes(),
                    sid+" v2 selected NPY does not match v2 Python reference")
        else:
            require(digest(selected)==r["fp32_selected_sha256"] and
                    digest(sel16_batch[i].tobytes())==r["fp16_selected_sha256"],sid+" selected mismatch")
        raw=asset(f"inputs/{i:04d}.bin",sid,rgb,r["rgb_buffer_file"])
        rows("DCT_ONLY",raw,s,p)
        rows("DECODE_DCT",asset(f"inputs/{i:04d}.jpg",sid,jpeg,r["image_file"]),s,p)
        rows("PAYLOAD_ENCODING",asset(f"inputs/{i:04d}.f32",sid,selected,"fp32_selected_27x14x14.npy"),s,p)
        if i<2:
            for a in range(6):
                for b in range(6):
                    if (a,b)!=(s,p):
                        manifests["correctness_DCT_ONLY"].append((*raw,a,b))

    golden=ref/"golden_vectors"
    for i,c in enumerate(json.loads((golden/"manifest.json").read_text())["partialface_cases"]):
        f=c["files"]["rgb_u8"]
        data=(golden/f["path"]).read_bytes()
        require(len(data)==f["bytes"]==37632 and digest(data)==f["sha256"], "Synthetic RGB mismatch")
        rows("DCT_ONLY",asset(f"inputs/g{i}.bin",c["case_id"],data,f["path"]),c["subset_id"],c["perm_id"],True)
    photos=sorted(p for p in home.rglob("*") if p.is_file() and p.suffix.lower() in (".jpeg",".jpg"))
    require(photos,"No homemade JPEGs")
    for i,path in enumerate(photos):
        data=path.read_bytes()
        with Image.open(io.BytesIO(data)) as im:
            require(im.format=="JPEG" and not im.info.get("progressive"),"Expected a baseline JPEG")
            im.load()
        item=asset(f"inputs/h{i:04d}.jpg",f"home_{i:04d}",data,path.relative_to(home).as_posix())
        rows("ALIGN_ONLY",item,0,0)
        rows("FULL_OFF",item,0,0)
        rows("FULL_ON",item,i%36//6,i%6)

    # Each profile header is versioned; FAT paths and manifest rows are plain ASCII.
    for key,records in manifests.items():
        kind,mode=key.split("_",1)
        text = io.StringIO()
        out = csv.writer(text,lineterminator="\n")
        out.writerow([spec_hash,kind,mode,len(records)])
        out.writerows(records)
        write(root/"profiles"/(key+".csv"),text.getvalue().encode("ascii"))
    write(root/"inventory.json",json.dumps(inventory,ensure_ascii=False,indent=1).encode("utf-8"))
    write(root/"active.txt",(active+"\n").encode("ascii"),replace=True)
    print(f"{root}: {len(inventory)} verified inputs, {len(manifests)} profiles, active={active}")


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference",type=Path,default=REPO.parent/"ppfr-experiments")
    parser.add_argument("--homemade",type=Path,default=REPO.parent/"homemadedataset")
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--profile",default="correctness_DCT_ONLY")
    args=parser.parse_args()
    prepare(args.reference,args.homemade,args.output,args.profile)
