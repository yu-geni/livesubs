# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "torch>=2.8",
#     "torchaudio>=2.8",
#     "transformers[torch,audio] @ git+https://github.com/huggingface/transformers",
#     "numpy",
# ]
# [tool.uv.sources]
# torch = { index = "pytorch-cu128" }
# torchaudio = { index = "pytorch-cu128" }  # else PyPI's CUDA 13 build comes next to a cu128 torch
# [[tool.uv.index]]
# name = "pytorch-cu128"
# url = "https://download.pytorch.org/whl/cu128"
# explicit = true
# ///
"""Speech worker for Cohere Transcribe 2: the most accurate English text, for committed lines.

    uv run --script workers/cohere_asr.py CohereLabs/cohere-transcribe-2.0

Its word times are not used: they drift on longer audio (a word 3 s in was put at 13 s), and
the engine cuts lines by the live model's times anyway. It only rewrites a line's text.
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from proto import serve  # noqa: E402

MODEL = sys.argv[1] if len(sys.argv) > 1 else "CohereLabs/cohere-transcribe-2.0"


def load():
    import torch
    from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor

    processor = AutoProcessor.from_pretrained(MODEL)
    model = AutoModelForSpeechSeq2Seq.from_pretrained(MODEL, device_map="cuda" if torch.cuda.is_available() else "cpu")
    model.eval()
    return (processor, model), MODEL.split("/")[-1]


def transcribe(pm, audio):
    import torch

    processor, model = pm
    inputs = processor.apply_transcription_request(audio, language="en").to(model.device, dtype=model.dtype)
    with torch.inference_mode():
        outputs = model.generate(**inputs)
    text = processor.decode(outputs, skip_special_tokens=True, audio_chunk_index=inputs["audio_chunk_index"])[0]
    return " ".join(text.split()), []


if __name__ == "__main__":
    serve(load, transcribe)
