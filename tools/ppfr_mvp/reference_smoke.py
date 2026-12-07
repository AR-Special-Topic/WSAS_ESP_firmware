"""Run AG-4 inference-only payload models, using synthetic golden inputs for offline checks."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import sys
from time import perf_counter_ns

import numpy as np
from PIL import Image
import torch


class Reference:
    def __init__(self, experiment):
        self.root = Path(experiment).resolve()
        self.manifest = json.loads((self.root / "export/model_manifest.json").read_bytes())
        sys.path.insert(0, str(self.root))
        from src.export.inference_wrappers import build_inference_wrapper
        from src.models.slerpface_protection import enroll_protected_template, match_protected_template
        self.build = build_inference_wrapper
        self.enroll = enroll_protected_template
        self.match = match_protected_template
        self.models = {}
        torch.set_num_threads(min(4, torch.get_num_threads()))

    def forward(self, mode, inputs):
        load_ms = None
        if mode not in self.models:
            start = perf_counter_ns()
            info = self.manifest["models"][mode]["pytorch_inference"]
            artifact = self.root / info["path"]
            with artifact.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != info["sha256"]:
                    raise ValueError(f"Model SHA-256 mismatch: {artifact.name}")
            source = torch.load(artifact, map_location="cpu", weights_only=True)
            if source["mode"] != mode:
                raise ValueError("Model mode mismatch")
            model = self.build(mode)
            model.load_state_dict(source["model_state_dict"], strict=True)
            self.models[mode] = model.eval()
            load_ms = (perf_counter_ns() - start) / 1e6
        start = perf_counter_ns()
        with torch.inference_mode():
            predictions = self.models[mode](torch.from_numpy(inputs))
        milliseconds = (perf_counter_ns() - start) / 1e6
        if mode[1] == "0":
            predictions = (predictions,)
        arrays = tuple(value.numpy() for value in predictions)
        if not all(np.isfinite(value).all() for value in arrays):
            raise ValueError("Non-finite model output")
        return arrays, {"inference_ms": milliseconds, "model_load_ms": load_ms}

    def infer(self, mode, payload):
        start = perf_counter_ns()
        if mode[0] == "0":
            with Image.open(io.BytesIO(payload)) as jpeg:
                if jpeg.format != "JPEG" or jpeg.size != (112, 112):
                    raise ValueError("Expected aligned JPEG 112x112")
                pixels = np.asarray(jpeg.convert("RGB"), dtype=np.float32)
            inputs = np.ascontiguousarray(((pixels - 127.5) / 127.5).transpose(2,0,1)[None])
        else:
            if len(payload) != 24696:
                raise ValueError("Expected exactly 24696 C6 bytes")
            inputs = np.frombuffer(payload, dtype="<f2").astype(np.float32).reshape(1,63,14,14)
            if not np.isfinite(inputs).all():
                raise ValueError("Non-finite C6")
        decode_ms = (perf_counter_ns() - start) / 1e6
        outputs, stats = self.forward(mode, inputs)
        start = perf_counter_ns()
        if mode[1] == "0":
            score = float(np.dot(outputs[0][0], outputs[0][0]))
        else:
            features, weights = (x[0] for x in outputs)
            template = self.enroll(features, weights)
            score = self.match(template, features, weights)
        return dict(**stats, tensor_decode_ms=decode_ms, diagnostic_self_score=score,
                    pairing="same-input diagnostic; identity labels unavailable",
                    matching_ms=(perf_counter_ns() - start) / 1e6)


def run(root):
    reference = Reference(root)
    vectors = root / "handoff/ag4/synthetic_golden_vectors/coreml_golden_vectors.npz"
    result = {}
    with np.load(vectors, allow_pickle=False) as gold:
        for mode in ("00", "10", "01", "11"):
            inputs = gold["c6_inputs_fp16_rt" if mode[0] == "1" else "rgb_inputs"]
            outputs, stats = reference.forward(mode, np.asarray(inputs, dtype=np.float32))
            prefix = f"exp{mode}_"
            if mode[1] == "0":
                expected = gold[prefix + "embedding"]
                differences = {"embedding_max_abs": float(np.max(np.abs(outputs[0] - expected))),
                               "embedding_cosine_min": float(np.min(np.sum(outputs[0] * expected, axis=1)))}
            else:
                differences = {"group_features_max_abs": float(np.max(np.abs(outputs[0] - gold[prefix + "group_features"]))),
                               "group_weights_max_abs": float(np.max(np.abs(outputs[1] - gold[prefix + "group_weights"])))}
                template = reference.enroll(outputs[0][0], outputs[1][0], key=gold["slerp_explicit_key"],
                                            keep_mask=gold["slerp_explicit_keep_mask"])
                scores = [reference.match(template, feature, weight) for feature, weight in zip(*outputs)]
                differences["protected_score_max_abs"] = float(np.max(np.abs(scores-gold[prefix + "protected_scores_vs_0"])))
            result[mode] = {"status": "PASS_FINITE_FORWARD", "fixtures": len(inputs), **stats, **differences}
    return {"environment": str(torch.__version__), "fixture": str(vectors),
            "fixture_sha256": hashlib.sha256(vectors.read_bytes()).hexdigest(),
            "identity_accuracy": "NOT AVAILABLE", "modes": result}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("experiment", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = json.dumps(run(args.experiment), indent=2)
    args.output.write_text(result + "\n", encoding="utf-8")
    print(result)
