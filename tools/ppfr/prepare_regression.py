"""Generate the CX-2C SD tree and six-image decoder A/B in a new local directory."""
import argparse
import csv
import io
from pathlib import Path

from compare_esp_outputs import read_csv
from prepare_sdcard import prepare, write
from spec import REPO, digest, require


def regression(reference, home, audited, output, active):
    require(not output.exists(),"Use a new regression directory to preserve historical manifests")
    base=audited/"ppfr"
    original_profile=(base/"profiles/orientation_on.csv").read_bytes()
    require(original_profile==(base/"profiles/orientation_off.csv").read_bytes(),"A/B source manifests differ")
    audit=read_csv(base/"orientation_expected.csv")
    half_turns=[next(r for r in audit if r["exif_orientation"]=="3" and r["category"]==category)
                for category in ("easy","hard","multiple")]
    selected=half_turns+[r for r in audit if r["exif_orientation"]=="6"]
    require(len(audit)==97 and len(selected)==6 and len({r["sample_id"] for r in selected})==6,"Unexpected EXIF sample inventory")

    prepare(reference,home,output,active)
    target=output/"ppfr"
    require((target/"profiles/performance_ALIGN_ONLY.csv").read_bytes()==original_profile,"CX-2A JPEG plan changed")
    header,*rows=csv.reader(io.StringIO(original_profile.decode("ascii")))
    by_id={r[0]:r for r in rows}
    for r in audit:
        sid=r["sample_id"]
        require(digest((target/by_id[sid][1]).read_bytes())==r["sha256"],f"Input hash mismatch {sid}")

    for profile in ("orientation_off","orientation_on"):
        write(target/"profiles"/(profile+".csv"),original_profile)
    write(target/"orientation_expected.csv",(base/"orientation_expected.csv").read_bytes())
    payload=io.StringIO()
    writer=csv.writer(payload,lineterminator="\n")
    writer.writerow([*header[:3],len(selected)])
    writer.writerows(by_id[r["sample_id"]] for r in selected)
    for profile in ("decoder_rgb","decoder_native"):
        write(target/"profiles"/(profile+".csv"),payload.getvalue().encode("ascii"))
    details=io.StringIO()
    writer=csv.DictWriter(details,fieldnames=list(selected[0]),lineterminator="\n")
    writer.writeheader()
    writer.writerows(selected)
    write(target/"decoder_probe_expected.csv",details.getvalue().encode("utf-8"))
    print("Added two historical-orientation and two decoder diagnostic profiles")


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--reference",type=Path,default=REPO.parent/"ppfr-experiments")
    cli.add_argument("--home",type=Path,default=REPO.parent/"homemadedataset")
    cli.add_argument("--audited",type=Path,default=REPO.parent/"sdcard_orientation_ready")
    cli.add_argument("--output",type=Path,required=True)
    cli.add_argument("--active",default="all_cx2c")
    args=cli.parse_args()
    regression(args.reference,args.home,args.audited,args.output,args.active)
