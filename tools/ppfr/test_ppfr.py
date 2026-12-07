"""Host tests. Use PPFR_HOST_DLL to enable C++ numerical replay."""
import ctypes
import json
import os
import tempfile
import unittest
import zlib
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
from analyze_benchmark import analyze, summarize, suite_performance_paths
from analyze_orientation import geometry_ok, stage_counts
from compare_esp_outputs import FORMAT, PF_STAGES, Reference, compare, errors, unpack
from spec import REPO, HEADER, digest, tables

REF = REPO.parent/"ppfr-experiments"


class Tools(unittest.TestCase):
    def test_orientation_geometry_and_rates(self):
        sample=dict(exif_orientation="6",decoded_width="1024",decoded_height="768",
                    corrected_width="768",corrected_height="1024")
        on=dict(sample,rotation_status="applied",exif_status="valid",corrected_stride_B="2304",
                candidates="1",refined="1",status="ok",landmark_us="8000",box_xyxy="20 300 700 1000",
                landmarks_xy="100 350 100 700 400 600 600 350 600 700")
        off=dict(on,rotation_status="disabled",corrected_width="1024",corrected_height="768",
                 corrected_stride_B="3072",candidates="0",refined="0",status="no_face",landmark_us="0",
                 box_xyxy="-1 -1 -1 -1",landmarks_xy="")
        self.assertTrue(geometry_ok(on,sample,True))
        self.assertTrue(geometry_ok(off,sample,False))
        self.assertFalse(geometry_ok(dict(on,corrected_stride_B="3072"),sample,True))
        self.assertFalse(geometry_ok(dict(on,box_xyxy="20 300 900 1000"),sample,True))
        self.assertEqual(stage_counts([off,on])["detection_rate"],.5)
        self.assertEqual(stage_counts([off,on])["mnp_success_rate"],1)

    def test_spec_generation(self):
        _,result=tables(REF)
        self.assertEqual(HEADER.read_text(),result)

    def test_binary_metadata_and_zero_norm(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            raw=np.zeros((27,14,14),"<f2").tobytes()
            (root/"payload.bin").write_bytes(raw)
            row=dict(stage="selected_fp16",path="payload.bin",shape="27x14x14",dtype="f16",layout="CHW",
                     endian="little",bytes=len(raw),crc32=f"{zlib.crc32(raw):08x}")
            x=unpack(root,row)
            self.assertEqual(errors(x,x)["criterion"],"absolute_only")
            self.assertEqual(errors(x,x)["max_ulp"],0)
            self.assertEqual(errors(x,x)["relative_rule"],"max_abs<=5.96046e-08")
            row["shape"]="14x14x27"
            with self.assertRaisesRegex(ValueError,"Shape"):
                unpack(root,row)
            row["shape"]="27x14x14"
            row["dtype"]="f32"
            with self.assertRaisesRegex(ValueError,"Dtype"):
                unpack(root,row)

    def test_separate_numeric_criteria(self):
        ref=np.array([500.,0.],dtype="<f4")
        actual=np.array([500.0002,0.],dtype="<f4")
        result=errors(actual,ref)
        self.assertEqual((result["status"],result["relative_status"]),("FAIL","PASS"))
        a=np.array([1.,0.],dtype="<f2")
        b=np.array([1.,2**-23],dtype="<f2")
        result=errors(a,b)
        self.assertEqual((result["status"],result["relative_status"]),("FAIL","PASS"))
        self.assertEqual((result["ulp_0"],result["ulp_2_4"],result["near_zero_ulp_gt1"]),(1,1,1))

    def test_comparison_cli_data_flow(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            hash_value,_=tables(REF)
            expected=Reference(REF)
            sample,row=next(iter(expected.samples.items()))
            subset,perm=int(row["fixed_subset_id"]),int(row["fixed_perm_id"])
            tensors=expected.expected(sample,"PAYLOAD_ENCODING",subset,perm,{})
            (root/"DONE.txt").write_text("fixture")
            (root/"run.csv").write_text(f"profile,spec_hash,expected\ncorrectness_PAYLOAD_ENCODING,{hash_value},1\n")
            crc=zlib.crc32(tensors["selected_fp32"][0].tobytes())
            (root/"benchmark.csv").write_text(
                f"seq,sample_id,status,mode,subset,perm,input_crc32\n1,{sample},ok,PAYLOAD_ENCODING,{subset},{perm},{crc:08x}\n")
            header="seq,sample_id,stage,path,shape,dtype,layout,endian,bytes,crc32,subset,perm,spec_hash"
            data=[]
            for stage,(value,_) in tensors.items():
                raw=value.tobytes()
                path=stage+".bin"
                (root/path).write_bytes(raw)
                data.append(f"1,{sample},{stage},{path},27x14x14,{FORMAT[stage][1]},CHW,little,{len(raw)},{zlib.crc32(raw):08x},{subset},{perm},{hash_value}")
            (root/"outputs.csv").write_text("\n".join([header,*data])+"\n")
            self.assertEqual(compare(root,REF,root/"comparison.csv"),0)
            (root/"selected_fp16.bin").write_bytes(b"bad")
            self.assertEqual(compare(root,REF,root/"comparison.csv"),1)

    def test_analyzer_preserves_failure_denominator_and_origin(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            for mode in ("FULL_ON","FULL_OFF"):
                d=root/mode
                d.mkdir()
                (d/"DONE.txt").write_text("synthetic fixture")
                (d/"run.csv").write_text(f"origin,profile,commit,spec_hash,model_init_us\nsynthetic_fixture,performance_{mode},x,y,150\n")
                (d/"benchmark.csv").write_text("phase,status,sample_id,compute_total_us,dct_us\nmeasured,ok,s1,10,4\nmeasured,no_face,s2,0,0\n")
                (d/"memory.csv").write_text("seq,stage,internal_free_B\n0,before_init,500\n")
            out=root/"summary"
            analyze([root/"FULL_OFF",root/"FULL_ON"],out)
            self.assertIn("50.0%",(out/"report.md").read_text())
            self.assertIn("synthetic_fixture",(out/"latency.svg").read_text(encoding="utf-8"))
            self.assertIn("s1", (root/"FULL_ON"/"benchmark.csv").read_text())
            self.assertEqual(summarize([1,2,3])["p95"],3)

    def test_suite_selects_completed_performance_runs(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            suite=root/"suites"/"all_test"
            suite.mkdir(parents=True)
            off=root/"runs"/"performance"/"all_test-11"
            off.mkdir(parents=True)
            (off/"run.csv").write_text("profile\nperformance_FULL_OFF\n")
            (suite/"suite.csv").write_text(
                "step,profile,status,run_path\n"
                "1,correctness_DCT_ONLY,completed,runs/correctness/all_test-01\n"
                "11,performance_FULL_OFF,completed,runs/performance/all_test-11\n"
                "12,performance_FULL_ON,interrupted,runs/performance/all_test-12\n")
            self.assertEqual(suite_performance_paths(suite),[off.resolve()])

    @unittest.skipUnless(os.environ.get("PPFR_SD_PACKAGE"),"Set PPFR_SD_PACKAGE to the prepared ppfr directory")
    def test_package_inventory(self):
        root=Path(os.environ["PPFR_SD_PACKAGE"])
        inv=json.loads((root/"inventory.json").read_text(encoding="utf-8"))
        self.assertEqual(len(inv),1601)
        for r in inv:
            data=(root/r["path"]).read_bytes()
            self.assertEqual((len(data),digest(data)),(r["bytes"],r["sha256"]))
        plan=(root/"profiles/correctness_DCT_ONLY.csv").read_text().splitlines()
        self.assertEqual(len(plan)-1,574)
        sid=plan[1].split(",")[0]
        self.assertEqual(len({tuple(x.split(",")[-2:]) for x in plan[1:] if x.startswith(sid+",")}),36)
        self.assertEqual(len((root/"profiles/performance_FULL_ON.csv").read_text().splitlines())-1,97)


@unittest.skipUnless(os.environ.get("PPFR_HOST_DLL"),"Set PPFR_HOST_DLL to the compiled C++ test library")
class Numerical(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        library=ctypes.CDLL(str(Path(os.environ["PPFR_HOST_DLL"]).resolve()))
        cls.pf=library.run_pf
        cls.pf.argtypes=[ctypes.c_void_p,ctypes.c_int,ctypes.c_int,ctypes.c_void_p,ctypes.c_void_p]
        cls.pf.restype=None
        cls.encode=library.encode_half
        cls.encode.argtypes=[ctypes.c_void_p,ctypes.c_size_t,ctypes.c_void_p]
        cls.encode.restype=None
        cls.ref=Reference(REF)

    def test_fp16_encoder(self):
        # All finite binary16 values, rounding midpoints, and random FP32 bit patterns.
        half=np.arange(65536,dtype="<u2").view("<f2")
        finite=half[np.isfinite(half)].astype("<f4")
        positive=np.unique(finite[finite>=0])
        mid=(positive[:-1]+positive[1:])*np.float32(.5)
        random=np.random.default_rng(123).integers(0,2**32,100000,dtype=np.uint32).view("<f4")
        x=np.concatenate([finite,mid,-mid,random[np.isfinite(random)]])
        y=np.empty(x.size,"<u2")
        self.encode(x.ctypes.data,x.size,y.ctypes.data)
        with np.errstate(over="ignore"):
            wanted=x.astype("<f2").view("<u2")
        np.testing.assert_array_equal(y,wanted)

    def test_reference_parity(self):
        failures=Counter()
        by_source=Counter()
        maxima=defaultdict(float)
        max_ulp=0
        cases=[]
        for sid,row in self.ref.samples.items():
            idx=int(row["hw_index"])
            s,p=int(row["fixed_subset_id"]),int(row["fixed_perm_id"])
            cases.append((sid,self.ref.batch["rgb"][idx],s,p))
            if idx<2:
                cases.extend((sid,self.ref.batch["rgb"][idx],a,b) for a in range(6) for b in range(6) if (a,b)!=(s,p))
        for sid,row in self.ref.cases.items():
            cases.append((sid,self.ref.fixture(row["files"]["rgb_u8"]),row["subset_id"],row["perm_id"]))
        sizes=[int(np.prod(FORMAT[k][0])) for k in PF_STAGES]
        work=np.empty(sum(sizes[:-1]),dtype="<f4")
        payload=np.empty(sizes[-1],dtype="<f2")
        conversion_failures=0
        for sid,rgb,subset,perm in cases:
            self.pf(rgb.ctypes.data,subset,perm,work.ctypes.data,payload.ctypes.data)
            expected=self.ref.expected(sid,"DCT_ONLY",subset,perm,{})
            start=0
            for stage,size in zip(PF_STAGES,sizes):
                value=payload if stage=="selected_fp16" else work[start:start+size]
                start+=size
                actual=value.reshape(FORMAT[stage][0])
                m=errors(actual,expected[stage][0])
                maxima[stage]=max(maxima[stage],m["max_abs"])
                failures[stage]+=m["status"]!="PASS"
                if m["status"]!="PASS":
                    by_source[("synthetic" if sid in self.ref.cases else "public",stage)]+=1
                max_ulp=max(max_ulp,m.get("max_ulp",0))
            conversion_failures+=int(np.any(payload.view("<u2")!=work[-sizes[-1]:].astype("<f2").view("<u2")))
        print(f"Host samples: {len(cases)}; max_abs={dict(maxima)}; failures={dict(failures)}; max_fp16_ulp={max_ulp}; encoder_mismatches={conversion_failures}")
        print(f"Failures by source: {dict(by_source)}")
        self.assertEqual(conversion_failures,0)
        self.assertFalse(any(failures.values()),"Antigravity handoff tolerance exceeded")
