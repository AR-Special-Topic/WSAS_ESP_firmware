"""Stage the paired ALIGN_ONLY profiles from the verified CX-1 SD package."""
import argparse
import csv
import io
import json
import re
import zlib
from pathlib import Path

from PIL import Image
from prepare_sdcard import write
from spec import REPO, digest, require, tables


def prepare(source, originals, reference, output, baseline=None):
    source, originals, output = (p.resolve() for p in (source, originals, output))
    root=output/"ppfr"
    require(output!=REPO and REPO not in output.parents,"Place the package outside the product repository")
    for other in (source,originals,reference.resolve()):
        require(root!=other and other not in root.parents and root not in other.parents,"Input/output overlap")
    profile=(source/"profiles/performance_ALIGN_ONLY.csv").read_bytes()
    setup,*rows=csv.reader(io.StringIO(profile.decode("ascii")))
    spec_hash,_=tables(reference)
    require(setup==[spec_hash,"performance","ALIGN_ONLY","97"] and len(rows)==97,"Expected 97 CX-1 ALIGN_ONLY samples")
    require(len({row[0] for row in rows})==97,"Duplicate sample ID")
    inventory={item["path"]:item for item in json.loads((source/"inventory.json").read_text(encoding="utf-8"))}

    if baseline:
        with baseline.open(newline="",encoding="utf-8-sig") as handle:
            baseline_rows=[r for r in csv.DictReader(handle) if r["phase"] in ("cold","measured")]
        require([(r["sample_id"],r["input_crc32"]) for r in baseline_rows]==[(r[0],r[3]) for r in rows],
                "Board baseline sample IDs or CRCs disagree")

    expected=[]
    assets=[]
    for sid,path,size,crc,_,_ in rows:
        require(re.fullmatch(r"inputs/h[0-9]{4}\.jpg",path) is not None,"Unexpected staged JPEG path")
        entry=inventory[path]
        require(sid==entry["sample_id"],"Staged ID disagrees with inventory")
        original=(originals/entry["origin"]).resolve()
        require(originals in original.parents,"Original path outside homemade dataset")
        data=original.read_bytes()
        require(data==(source/path).read_bytes() and digest(data)==entry["sha256"] and len(data)==int(size)
                and f"{zlib.crc32(data):08x}"==crc,f"Source mismatch {sid}")
        with Image.open(io.BytesIO(data)) as image:
            require(image.format=="JPEG" and not image.info.get("progressive"),"Expected baseline JPEG")
            image.load()
            width,height=image.size
            require(width*height<=1024*768,"JPEG exceeds benchmark decode capacity")
            orientation=image.getexif().get(274,0)
        corrected=(height,width) if orientation in (5,6,7,8) else (width,height)
        expected.append(dict(sample_id=sid, category=Path(entry["origin"]).parts[0], input_crc32=crc, bytes=len(data),
                             sha256=entry["sha256"], decoded_width=width, decoded_height=height,
                             exif_orientation=orientation, corrected_width=corrected[0], corrected_height=corrected[1]))
        assets.append((path,data))

    for path,data in assets:
        write(root/path,data)
    for name in ("orientation_off","orientation_on"):
        write(root/"profiles"/(name+".csv"),profile)
    text=io.StringIO()
    writer=csv.DictWriter(text,fieldnames=list(expected[0]),lineterminator="\n")
    writer.writeheader()
    writer.writerows(expected)
    write(root/"orientation_expected.csv",text.getvalue().encode("utf-8"))
    write(root/"active.txt",b"orientation_ab_cx2a\n")
    print(f"{root}: {len(expected)} byte-identical JPEGs, two profiles, manifest SHA-256={digest(profile)}")


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--source",type=Path,default=REPO.parent/"sdcard_ready/ppfr")
    cli.add_argument("--originals",type=Path,default=REPO.parent/"homemadedataset")
    cli.add_argument("--reference",type=Path,default=REPO.parent/"ppfr-experiments")
    cli.add_argument("--output",type=Path,required=True)
    cli.add_argument("--baseline",type=Path,help="Original correctness_ALIGN_ONLY benchmark.csv")
    args=cli.parse_args()
    prepare(args.source,args.originals,args.reference,args.output,args.baseline)
