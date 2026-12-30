"""Add a trained mlx-lm LoRA adapter to the original Hugging Face weights.

    python experiments/tune/merge.py BASE ADAPTER_DIR OUT [CHECKPOINT]

mlx_lm.fuse writes Qwen3.5 in its own layout, with norm weights shifted by one. llama.cpp's converter
then shifts them again and the model produces nonsense. Here every other weight stays as published.
"""
import json
from pathlib import Path
import shutil
import sys

import mlx.core as mx

base, adapter, out = map(Path, sys.argv[1:4])
scale = json.loads((adapter / "adapter_config.json").read_text())["lora_parameters"]["scale"]
lora = mx.load(str(adapter / (sys.argv[4] if len(sys.argv) > 4 else "adapters.safetensors")))
pairs = {k[:-7]: (v, lora[k[:-7] + ".lora_b"]) for k, v in lora.items() if k.endswith(".lora_a")}
shutil.rmtree(out, ignore_errors=True)
out.mkdir(parents=True)
done = set()
for path in sorted(base.iterdir()):
    if path.suffix != ".safetensors":
        if path.is_file():
            shutil.copy2(path, out / path.name)
        continue
    weights = mx.load(str(path))
    for name, (a, b) in pairs.items():
        key = name.replace("language_model.model.", "model.language_model.", 1) + ".weight"
        if key in weights:
            w = weights[key]
            weights[key] = (w.astype(mx.float32) + (scale * b.T.astype(mx.float32)) @ a.T.astype(mx.float32)).astype(w.dtype)
            done.add(name)
    mx.save_safetensors(str(out / path.name), weights, metadata={"format": "pt"})
if done != set(pairs):
    raise SystemExit("Not merged: " + ", ".join(sorted(set(pairs) - done)[:4]))
print("merged", len(done), "layers")
