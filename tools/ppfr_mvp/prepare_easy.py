"""Create a local, numbered CX-3 SD replay package from the 28 original easy JPEGs."""
import argparse
import csv
import hashlib
from pathlib import Path
import shutil
import zlib

from PIL import Image

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("dataset", type=Path)
parser.add_argument("destination", type=Path)
args = parser.parse_args()
images = sorted((args.dataset / "easy").glob("*.jpg"))
if len(images) != 28:
    parser.error(f"expected 28 easy JPEGs, found {len(images)}")
target = args.destination / "PPFR3"
target.mkdir(parents=True)
rows = []
for index, image in enumerate(images, 1):
    raw = image.read_bytes()
    with Image.open(image) as jpeg:
        width, height = jpeg.size
        orientation = jpeg.getexif().get(274)
        jpeg.verify()
    name = f"{index:03}.JPG"
    shutil.copyfile(image, target / name)
    rows.append(dict(sample_id=index, relative_path=image.relative_to(args.dataset).as_posix(),
                     sd_path=f"PPFR3/{name}", sha256=hashlib.sha256(raw).hexdigest(),
                     crc32=f"{zlib.crc32(raw):08x}", width=width, height=height,
                     exif_orientation=orientation, identity_label="", expected_face_count=""))
with (args.destination / "easy_manifest.csv").open("x", newline="", encoding="utf-8") as output:
    writer = csv.DictWriter(output, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
print(f"Prepared {len(rows)} images in {target}")
