"""Replay board intermediate tensors for the four locked synthetic golden cases."""
import argparse
import csv
import json
from pathlib import Path

import numpy as np
from compare_esp_outputs import Reference, read_csv, unpack
from spec import REPO, require, tables


def audit(run, reference, output):
    require((run/"DONE.txt").is_file(),"Incomplete synthetic source run")
    info,=read_csv(run/"run.csv")
    spec_hash,_=tables(reference)
    require(info["spec_hash"]==spec_hash and info["origin"]=="esp32s3","Expected the locked ESP32 run")
    ref=Reference(reference)
    import torch
    from src.preprocessing.color import YCBCR_FROM_RGB_MATRIX,YCBCR_OFFSETS_255
    from src.preprocessing.dct import DCT_LEVEL_SHIFT, _bdct_reorganize_chw, dct_basis_matrix
    spec=json.loads((reference/"specs/preprocessing_spec.json").read_text())
    color=spec["color_conversion"]
    require(np.array_equal(np.float32(color["matrix_3x3_row_major"]),np.float32(YCBCR_FROM_RGB_MATRIX))
            and np.array_equal(np.float32(color["offset_ycbcr"]),np.float32(YCBCR_OFFSETS_255))
            and np.float32(spec["dct"]["level_shift"])==-np.float32(DCT_LEVEL_SHIFT)
            and np.array_equal(np.float32(spec["dct"]["basis_matrix_8x8_C"]),dct_basis_matrix()),
            "Locked FP32 constants differ")
    by_id={}
    for row in read_csv(run/"outputs.csv"):
        if row["sample_id"] in ref.cases:
            require(row["spec_hash"]==spec_hash,"Wrong synthetic metadata hash")
            by_id.setdefault(row["sample_id"],{})[row["stage"]]=row
    require(by_id.keys()==ref.cases.keys(),"Missing synthetic results")

    records=[]
    for name,case in ref.cases.items():
        stages=by_id[name]
        subset,perm=case["subset_id"],case["perm_id"]
        require(all((int(r["subset"]),int(r["perm"]))==(subset,perm) for r in stages.values()),"Wrong synthetic rank")
        a={k:unpack(run,v) for k,v in stages.items()}
        e={k:v[0] for k,v in ref.expected(name,"DCT_ONLY",subset,perm,{}).items()}
        rgb=ref.fixture(case["files"]["rgb_u8"])
        ref_input=ref.color(torch.from_numpy(rgb.copy()).permute(2,0,1).float(),"CHW")-DCT_LEVEL_SHIFT
        board_input=torch.from_numpy(a["shifted_ycbcr"].copy()).permute(2,0,1).contiguous()
        dct_at_ref_input=_bdct_reorganize_chw(ref_input.unsqueeze(0).contiguous())[0].numpy()
        dct_at_board_input=_bdct_reorganize_chw(board_input.unsqueeze(0))[0].numpy()
        prune_at_board_input=ref.prune(torch.from_numpy(a["full_dct"].copy()),ref.pf.kept_indices_64).numpy()
        norm_at_board_input=ref.normalize(torch.from_numpy(a["pruned_raw"].copy()),ref.pf.mean_162,ref.pf.std_162,ref.pf.eps).numpy()
        select_at_board_input=ref.pf.select_27(torch.from_numpy(a["pruned_norm"].copy()),subset,perm).numpy()

        def maximum(left,right):
            return float(np.max(np.abs(left.astype(np.float32)-right.astype(np.float32))))

        records.append(dict(sample_id=name,
                            color_max_abs=maximum(board_input.numpy(),ref_input.numpy()),
                            dct_vs_golden_max_abs=maximum(a["full_dct"],e["full_dct"]),
                            dct_same_board_color_max_abs=maximum(a["full_dct"],dct_at_board_input),
                            color_only_dct_max_abs=maximum(dct_at_ref_input,dct_at_board_input),
                            prune_given_board_dct_max_abs=maximum(a["pruned_raw"],prune_at_board_input),
                            norm_given_board_pruned_max_abs=maximum(a["pruned_norm"],norm_at_board_input),
                            select_given_board_norm_max_abs=maximum(a["selected_fp32"],select_at_board_input),
                            encoder_same_input_bit_exact=a["selected_fp16"].tobytes()==a["selected_fp32"].astype("<f2").tobytes()))
    with output.open("x",newline="",encoding="utf-8") as f:
        writer=csv.DictWriter(f,fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows(records)
    print("Locked FP32 constants agree; audited",len(records),"synthetic cases")


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--run",type=Path,required=True)
    cli.add_argument("--reference",type=Path,default=REPO.parent/"ppfr-experiments")
    cli.add_argument("--out",type=Path,required=True)
    args=cli.parse_args()
    audit(args.run,args.reference,args.out)
