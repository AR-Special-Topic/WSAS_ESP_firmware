"""Compare the compiled C6 kernel against the five AG-4 fixtures and 60 rank mappings."""
import argparse
import csv
import json
from pathlib import Path
import subprocess
import sys
import tempfile

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ppfr"))
from compare_esp_outputs import errors


def metrics(actual, expected):
    return errors(np.ascontiguousarray(actual), np.ascontiguousarray(expected))


def run(executable, ag4):
    root = ag4 / "synthetic_golden_vectors"
    table_dir = ag4 / "shared_specs/c6_tables"
    lut = json.loads((table_dir / "c6_lut_10x6x63.json").read_bytes())
    norm = json.loads((table_dir / "tensor_normalization.json").read_bytes())
    mean = np.asarray(norm["channel_mean"], dtype=np.float32)[:, None, None]
    std = np.asarray(norm["channel_std"], dtype=np.float32)[:, None, None]
    eps = np.float32(norm.get("eps", norm.get("epsilon", 1e-6)))
    cases = json.loads((root / "firmware_c6_golden.json").read_bytes())["cases"]
    results = []
    with np.load(root / "firmware_c6_golden.npz", allow_pickle=False) as gold, tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "rgb.bin"
        output = Path(tmp) / "c6.bin"
        for case in cases:
            name = case["case_name"]
            source.write_bytes(gold[f"{name}_rgb_uint8"].tobytes())
            official_rank = case["subset_id"] * 6 + case["perm_id"]
            for rank in range(60):
                subprocess.run([str(executable), str(source), str(rank), str(output)], check=True)
                raw = output.read_bytes()
                values = np.frombuffer(raw[:-24696], dtype="<f4")
                color = values[:37632].reshape(112,112,3).transpose(2,0,1)
                full = values[37632:75264].reshape(192,14,14)
                selected = values[75264:].reshape(63,14,14)
                half = np.frombuffer(raw[-24696:], dtype="<f2").reshape(63,14,14)
                subset, perm = divmod(rank, 6)
                full_indices = lut["gather_lut_192"][subset][perm]
                pruned_indices = lut["gather_lut_189_pruned"][subset][perm]
                same_input_selected = (full[full_indices]-mean[pruned_indices])/(std[pruned_indices]+eps)
                stages = {"same_full_input_gather_fp32": (selected, same_input_selected),
                          "same_fp32_input_cast": (half, selected.astype("<f2"))}
                if rank == official_rank:
                    pruned = full.reshape(3,64,14,14)[:,1:].reshape(189,14,14)
                    stages.update({
                        "aligned_rgb_fixture_bytes": (np.frombuffer(source.read_bytes(), dtype=np.uint8).reshape(112,112,3), gold[f"{name}_rgb_uint8"]),
                        "shifted_ycbcr": (color, gold[f"{name}_ycbcr_fp32"] - np.float32(128)),
                        "full_dct": (full, gold[f"{name}_dct_192_fp32"]),
                        "pruned": (pruned, gold[f"{name}_pruned_189_fp32"]),
                        "normalized": ((pruned-mean)/(std+eps), gold[f"{name}_norm_189_fp32"]),
                        "selected_fp32": (selected, gold[f"{name}_selected_63_fp32"]),
                        "selected_fp16": (half, gold[f"{name}_selected_63_fp16"]),
                    })
                for stage, (actual, expected) in stages.items():
                    results.append({"fixture": name, "rank": rank, "stage": stage,
                                    "bitwise_equal": actual.tobytes() == expected.tobytes(),
                                    **metrics(actual, expected)})
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("ag4", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    rows = run(args.executable.resolve(), args.ag4)
    with args.output.open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=sorted({key for row in rows for key in row}))
        writer.writeheader()
        writer.writerows(rows)
    for stage in sorted({row["stage"] for row in rows}):
        selected = [row for row in rows if row["stage"] == stage]
        print(stage, len(selected), "strict fail", sum(r["status"] != "PASS" for r in selected),
              "relative fail", sum(r["relative_status"] != "PASS" for r in selected),
              "bitwise", sum(r["bitwise_equal"] for r in selected),
              "max abs", max(r["max_abs"] for r in selected))
