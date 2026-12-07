"""Validate the sender contract and render the sole C++ configuration table."""
import hashlib
import json
import math
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
HEADER = REPO / "firmware/benchmark/main/spec_tables.hpp"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def tables(ref):
    base = ref / "specs"
    payload = (base / "preprocessing_spec.json").read_bytes()
    contract = json.loads(payload)
    norm = contract["pruning_and_normalization"]
    selection = contract["subset_and_permutation"]

    def linked(section, name):
        path = Path(section[name + "_spec_file"])
        require(path.parent == Path("specs"), "Invalid spec path")
        data = (ref / path).read_bytes()
        require(digest(data) == section[name + "_spec_sha256"], "Spec hash mismatch: " + str(path))
        return json.loads(data)

    pruning = linked(norm, "pruning")
    stats = linked(norm, "normalization")
    subsets = linked(selection, "subsets")["subsets_kept_index_space"]
    perms = linked(selection, "permutations")["permutations"]
    kept = pruning["kept_indices_64"]
    dct = contract["dct"]
    require(contract["schema_version"] in ("1.0.0", "2.0.0") and contract["input_contract"]["shape_hwc"] == [112,112,3]
            and dct["block_size"] == 8 and not dct["pre_dct_upsampling"]
            and dct["frequency_ordering"].startswith("row_major_u_times_8_plus_v")
            and norm["normalization_applied_before_subset_and_permutation"]
            and contract["binary_transport_contract"]["endianness"] == "little-endian", "Unsupported PF contract")
    require(len(kept) == 54 and sorted(kept + pruning["pruned_indices_64_sorted"]) == list(range(64)), "Pruning table")
    require(len(subsets) == 6 and all(len(s)==9 for s in subsets) and sorted(sum(subsets, [])) == list(range(54)), "Subsets")
    require(len(perms)==6 and all(sorted(p)==list(range(9)) for p in perms), "Permutations")
    require(len(stats["channel_mean_162"])==len(stats["channel_std_162"])==162 and stats["eps"]>0
            and min(stats["channel_std_162"])>=0, "Normalization")
    lines = ['// Generated from Antigravity specifications by tools/ppfr/spec.py.',
             '#pragma once', 'namespace spec {', f'inline constexpr char hash[] = "{digest(payload)}";']

    def literal(x, kind):
        if isinstance(x, list):
            sep = ",\n    " if isinstance(x[0], list) else ", "
            return "{" + sep.join(literal(y,kind) for y in x) + "}"
        if kind == "int":
            return str(int(x))
        require(math.isfinite(x), "Non-finite coefficient")
        return repr(float(x)) + "f"

    color = contract["color_conversion"]
    if contract["schema_version"] == "2.0.0":
        index = json.loads((base / "spec_v2_manifest.json").read_text())
        require(index["spec_version"] == "2.0.0", "Unexpected handoff manifest version")
        for name, entry in index["specs"].items():
            require(Path(name).name == name and digest((base / name).read_bytes()) == entry["v2_sha256"],
                    "v2 handoff digest mismatch: " + name)
        require(digest((ref / "golden_vectors/manifest.json").read_bytes()) == index["golden_vectors_manifest_sha256"],
                "v2 golden manifest digest mismatch")
    for name, shape, values, kind in [
        ("matrix","[3][3]",color["matrix_3x3_row_major"],"float"),
        ("offset","[3]",color["offset_ycbcr"],"float"), ("shift","",dct["level_shift"],"float"),
        ("basis","[8][8]",dct["basis_matrix_8x8_C"],"float"), ("kept","[54]",kept,"int"),
        ("mean","[162]",stats["channel_mean_162"],"float"), ("stddev","[162]",stats["channel_std_162"],"float"),
        ("eps","",stats["eps"],"float"), ("subsets","[6][9]",subsets,"int"), ("perms","[6][9]",perms,"int")]:
        lines.append(f"inline constexpr {kind} {name}{shape} = {literal(values,kind)};")
    return digest(payload), "\n".join(lines+["}", ""])


def generate(ref):
    h, source = tables(ref)
    if not HEADER.exists() or HEADER.read_text() != source:
        HEADER.write_text(source, encoding="utf-8", newline="\n")
    return h


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--reference", type=Path, required=True)
    print(generate(parser.parse_args().reference.resolve()))
