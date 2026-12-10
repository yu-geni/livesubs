"""The pipe protocol between the engine and a speech-model worker (see asrremote.py).

Request, engine -> worker on stdin: a 4-byte little-endian sample count, then that many
16 kHz mono float32 samples. A count of 0 asks the worker to exit.
Answer, worker -> engine on stdout: one JSON line, {"text": str, "words": [[word, start, end], ...]}
with times in seconds from the start of the audio; "words" may be empty when the model has none.
The first line a worker writes is {"ready": name} once its model is loaded and warmed up.
Anything else the libraries print goes to stderr, never stdout: stdout carries only the protocol.
"""

from __future__ import annotations

import json
import os
import struct
import sys
import traceback


def serve(load, transcribe) -> None:
    """`load()` returns (model, name); `transcribe(model, audio)` returns (text, words)."""
    import numpy as np

    out = os.fdopen(os.dup(sys.stdout.fileno()), "w", buffering=1, encoding="utf-8")
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())  # stray prints from the libraries go to stderr
    inp = sys.stdin.buffer
    model, name = load()
    transcribe(model, np.zeros(16000, dtype=np.float32))  # first call pays the one-off costs
    out.write(json.dumps({"ready": name}) + "\n")
    while True:
        head = inp.read(4)
        if len(head) < 4:
            return
        (n,) = struct.unpack("<I", head)
        if n == 0:
            return
        raw = inp.read(4 * n)
        if len(raw) < 4 * n:
            return
        audio = np.frombuffer(raw, dtype="<f4").copy()
        try:
            text, words = transcribe(model, audio)
            out.write(json.dumps({"text": text, "words": words}, ensure_ascii=False) + "\n")
        except Exception as e:  # one bad request must not take the worker down
            traceback.print_exc()
            out.write(json.dumps({"error": f"{type(e).__name__}: {e}"}) + "\n")
