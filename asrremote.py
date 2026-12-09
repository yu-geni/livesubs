"""Speech models that live in a worker process of their own (workers/*.py).

NeMo (Parakeet) and Cohere Transcribe each want their own PyTorch and transformers versions,
which do not fit beside each other or beside faster-whisper's CTranslate2. So each runs in its
own environment, made by `uv run --script` from the dependency list at the top of its file (the
first start downloads it: a few GB, minutes), or by a Python interpreter given on the command
line. The worker loads the model once and then answers one decode at a time over a pipe; a
round trip costs about a millisecond on top of the model's own time.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import struct
import subprocess
import threading
from pathlib import Path

import numpy as np

log = logging.getLogger("rvt")
WORKERS = Path(__file__).parent / "workers"

# --asr / --refine key -> (worker file, model id on Hugging Face)
REMOTE_MODELS = {
    "parakeet-tdt": ("nemo_asr.py", "nvidia/parakeet-tdt-0.6b-v3"),
    "parakeet-unified": ("nemo_asr.py", "nvidia/parakeet-unified-en-0.6b"),
    "cohere": ("cohere_asr.py", "CohereLabs/cohere-transcribe-2.0"),
    "cohere-nano": ("cohere_asr.py", "CohereLabs/cohere-transcribe-2.0-nano"),
}


class Word:
    """What the pipeline reads from a faster-whisper Word: .word with its leading space, .start, .end."""

    __slots__ = ("word", "start", "end")

    def __init__(self, word: str, start: float, end: float):
        self.word, self.start, self.end = word, start, end

    def __repr__(self) -> str:
        return f"Word({self.word!r}, {self.start:.2f}, {self.end:.2f})"


class Worker:
    """One model in a child process. Calls are serialized by the caller (or by its own lock)."""

    def __init__(self, key: str, python: str = ""):
        script, self.model_id = REMOTE_MODELS[key]
        self.key, self.name = key, self.model_id.split("/")[-1]
        path = str(WORKERS / script)
        if python:
            self.cmd = [python, path, self.model_id]
        else:
            uv = shutil.which("uv") or os.path.expanduser("~/.local/bin/uv")
            self.cmd = [uv, "run", "--quiet", "--script", path, self.model_id]
        self.lock = threading.Lock()
        self.proc: subprocess.Popen | None = None
        self._start()

    def _start(self) -> None:
        log.info("starting the %s worker (the first start sets up its environment and can take minutes)", self.key)
        self.proc = subprocess.Popen(self.cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=None)
        line = self.proc.stdout.readline()
        try:
            ready = json.loads(line)["ready"]
        except Exception:
            self.close()
            raise RuntimeError(f"the {self.key} worker did not start (see the log above): {line[:200]!r}")
        log.info("worker %s ready", ready)

    def transcribe(self, audio: np.ndarray) -> tuple[str, list[Word]]:
        """(text, words); the words carry a leading space like faster-whisper's."""
        with self.lock:
            for attempt in (1, 2):
                try:
                    if self.proc is None or self.proc.poll() is not None:
                        self._start()
                    a = np.ascontiguousarray(audio, dtype="<f4")
                    self.proc.stdin.write(struct.pack("<I", len(a)) + a.tobytes())
                    self.proc.stdin.flush()
                    line = self.proc.stdout.readline()
                    if not line:
                        raise RuntimeError("the worker ended")
                    res = json.loads(line)
                    break
                except (OSError, ValueError, RuntimeError) as e:
                    log.warning("%s worker failed (%s)%s", self.key, e, "; restarting it" if attempt == 1 else "")
                    self.close()
                    if attempt == 2:
                        raise
        if "error" in res:
            raise RuntimeError(f"{self.key}: {res['error']}")
        words = [Word(" " + w.strip(), float(s), float(e)) for w, s, e in res.get("words") or [] if w.strip()]
        return res.get("text", "").strip(), words

    def close(self) -> None:
        proc, self.proc = self.proc, None
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.stdin.write(struct.pack("<I", 0))
                proc.stdin.flush()
                proc.wait(timeout=5)
        except Exception:
            proc.kill()
