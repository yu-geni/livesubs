# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "torch>=2.8",
#     "nemo_toolkit[asr]>=2.5",
#     "numpy",
# ]
# [tool.uv]
# index-strategy = "unsafe-best-match"
# [[tool.uv.index]]
# url = "https://download.pytorch.org/whl/cu128"
# ///
"""Speech worker for NVIDIA's Parakeet models (NeMo): words with times, for the live line.

    uv run --script workers/nemo_asr.py nvidia/parakeet-tdt-0.6b-v3

Started by the engine (asrremote.py), which talks to it over stdin/stdout (workers/proto.py).
"""

from __future__ import annotations

import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from proto import serve  # noqa: E402

MODEL = sys.argv[1] if len(sys.argv) > 1 else "nvidia/parakeet-tdt-0.6b-v3"


def load():
    logging.getLogger("nemo_logger").setLevel(logging.ERROR)
    import torch
    import nemo.collections.asr as nemo_asr

    model = nemo_asr.models.ASRModel.from_pretrained(model_name=MODEL)
    model = model.to("cuda" if torch.cuda.is_available() else "cpu").eval()
    return model, MODEL.split("/")[-1]


def transcribe(model, audio):
    import torch

    with torch.inference_mode():
        out = model.transcribe([audio], batch_size=1, timestamps=True, verbose=False)
    hyp = out[0][0] if isinstance(out, tuple) else out[0]  # older NeMo returns (best, all)
    text = hyp.text if hasattr(hyp, "text") else str(hyp)
    words = []
    for w in ((getattr(hyp, "timestamp", None) or {}).get("word") or []):
        word = w.get("word") or w.get("segment") or ""
        if word:
            words.append([word, float(w["start"]), float(w["end"])])
    return text, words


if __name__ == "__main__":
    serve(load, transcribe)
