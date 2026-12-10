# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "torch>=2.8",
#     "torchaudio>=2.8",
#     "nemo_toolkit[asr]>=3.0",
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


def _extracted(nemo_path: str) -> str:
    """The .nemo archive unpacked once into ~/.cache/livesubs/nemo/: 4.5 s of every start otherwise."""
    import tarfile
    from pathlib import Path

    st = os.stat(nemo_path)
    d = Path.home() / ".cache" / "livesubs" / "nemo" / f"{Path(nemo_path).stem}-{st.st_size}"
    if (d / "complete").is_file():
        return str(d)
    tmp = d.with_name(d.name + ".tmp")
    if tmp.exists():
        import shutil

        shutil.rmtree(tmp)
    tmp.mkdir(parents=True)
    with tarfile.open(nemo_path) as tar:
        tar.extractall(tmp, filter="data")
    (tmp / "complete").write_text("")
    if d.exists():
        import shutil

        shutil.rmtree(d)
    tmp.rename(d)
    return str(d)


def load():
    logging.getLogger("nemo_logger").setLevel(logging.ERROR)
    import torch
    import nemo.collections.asr as nemo_asr

    model = None
    try:
        # The cached archive, unpacked once, instead of asking the Hub and unpacking 2.5 GB again.
        from huggingface_hub import hf_hub_download
        from nemo.core.connectors.save_restore_connector import SaveRestoreConnector

        name = MODEL.split("/")[-1]
        try:
            path = hf_hub_download(MODEL, f"{name}.nemo", local_files_only=True)
        except Exception:
            path = hf_hub_download(MODEL, f"{name}.nemo")
        conn = SaveRestoreConnector()
        conn.model_extracted_dir = _extracted(path)
        model = nemo_asr.models.ASRModel.restore_from(path, save_restore_connector=conn)
    except Exception as e:
        print(f"nemo worker: quick load failed ({e}); loading the usual way", file=sys.stderr)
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
