"""Checks the pipeline's own logic, without the models (and without a GPU).

    uv run tools/pipecheck.py [--vad PCM]

The sentence-end rule, the reset handling, the interim-translation throttle and the audio
backlog are driven with a stub engine. With --vad (a 16 kHz mono s16le file) the incremental
VAD is replayed against a full pass over the whole buffer on real audio, tick by tick: both
must report the same speech edges, since the rest of the pipeline decides everything from them.
"""

from __future__ import annotations

import argparse
import logging
import sys
import threading
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pipeline
from pipeline import KEEP, SR, TICK, Config, Session, _ends_with

fails: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'ok  ' if ok else 'FAIL'} {name}{'  ' + detail if detail else ''}")
    if not ok:
        fails.append(name)


class StubEngine:
    """What Session uses of an Engine: two models that answer instantly."""

    def __init__(self, cfg: Config, spans=None, words=None, refine=None):
        self.cfg = cfg
        self.refiner = refine  # the refining model: a function audio -> text, or None
        self.device = "cpu"
        self.topic_slot = threading.Semaphore(1)
        self.mt: list[str] = []  # every translate() call, in order
        self._spans = spans or (lambda audio: [])
        self._words = words or (lambda audio, prompt: [])

    def translate(self, text: str) -> str:
        self.mt.append(text)
        return f"<{text}>"

    def transcribe(self, audio, prompt):
        return self._words(audio, prompt)

    def refine(self, audio):
        return self.refiner(audio)

    def speech_spans(self, audio):
        return self._spans(audio)

    def hold_topic_proc(self, proc, live: bool) -> None:
        pass


def session(engine: StubEngine) -> tuple[Session, list[dict]]:
    """A session whose own thread has gone, so a test can call _tick() itself."""
    out: list[dict] = []
    s = Session(engine, out.append)
    s._closed = True
    s._wake.set()
    time.sleep(0.05)
    s._closed = False
    s.set_topics(True)  # as the Windows app asks on connecting; see check_topics_asked_for
    return s, out


# --- 5. a word ending in "." is not always the end of a sentence -------------------------------


def check_sentence_ends() -> None:
    END = pipeline.SENT_END
    for word in ("year.", "Tolkien.", "done!", "really?", '"Hello."', "No.5.", "hospital.)"):
        check(f"ends a sentence: {word!r}", _ends_with(word, END))
    for word in (
        " U.S.", "u.s.", "U.S.A.", "e.g.", "i.e.", "a.m.", "J.", " R.", "No.", "Prof.", "Sgt.", "Mt.", "St.",
        "Jan.", "Dec.", "vs.", "etc.", "Dr.", "Mrs.", "sept.", "year...", "(No.", '"St.',
    ):
        check(f"does not end a sentence: {word!r}", not _ends_with(word, END))
    check("May. is still an end (the month is ambiguous)", _ends_with("May.", END))
    check("a comma is still a soft end", _ends_with("later,", pipeline.SENT_END + pipeline.SOFT_END))
    check("an abbreviation is not even a soft end", not _ends_with("No.", pipeline.SENT_END + pipeline.SOFT_END))


# --- 7. two resets in one tick: "new" wins and stays ------------------------------------------


def check_game_words() -> None:
    """The translator's music / theatre / playback / atlas readings put right on a game stream,
    and left alone where the English is about those."""
    g = pipeline.game_words
    for en, ja, want in [
        ("I played it yesterday and it was great.", "昨日それを演奏して、とても良かった。", "昨日それをプレイして、とても良かった。"),
        ("He plays support.", "彼はサポートとして演奏します。", "彼はサポートとしてプレイします。"),
        ("That was a great play.", "それは素晴らしい演劇だった。", "それは素晴らしいプレーだった。"),
        ("We're going to play the new map.", "新しい地図を再生しよう。", "新しいマップをプレイしよう。"),
        ("Who's the best player here?", "ここで一番の演奏者は誰？", "ここで一番のプレイヤーは誰？"),
        ("Let's play a song for chat.", "歌を一曲演奏しましょう。", "歌を一曲演奏しましょう。"),
        ("She plays the piano beautifully.", "彼女はピアノを美しく演奏します。", "彼女はピアノを美しく演奏します。"),
        ("Watch the replay of that clip.", "そのクリップの再生を見て。", "そのクリップの再生を見て。"),
        ("Find the treasure map.", "宝の地図を探して。", "宝の地図を探して。"),
        ("Check the map, the zone is closing.", "地図を確認して。", "マップを確認して。"),
        ("The music is great.", "音楽が最高。", "音楽が最高。"),
        ("He plays the flute.", "彼はフルートを演奏します。", "彼はフルートを演奏します。"),
        ("I play tank, my HP regen is slow.", "私はタンクをプレイし、HP再生が遅い。", "私はタンクをプレイし、HP再生が遅い。"),
    ]:
        got = g(en, ja)
        check(f"game sense: {en}", got == want, f"({got})")


def check_mt_cleanup() -> None:
    """The translation clean-up leaves numbers alone, and topic headings keep their # signs."""
    import topics

    check("a leading minus is not a dialogue dash", pipeline.MT_ARTIFACT.sub("", "-5度です") == "-5度です")
    check("a dialogue dash still goes", pipeline.MT_ARTIFACT.sub("", "- こんにちは") == "こんにちは")
    got = pipeline.MT_LOOP.sub(pipeline._unloop, "10000円、待って待って待って待って待って")
    check("a loop is cut, a number is not", got == "10000円、待って待って", f"({got})")
    got = topics._parse("### C#の基礎\n**要約**: #1の話")
    check("heading keeps C# and #1", got == {"title": "C#の基礎", "summary": "#1の話"}, f"({got})")


def check_sticky_reset() -> None:
    eng = StubEngine(Config())
    s, _ = session(eng)
    s.reset(new_stream=True)
    s.reset()  # the client sends a plain reset on connect, right after switching streams
    check("new_stream survives a plain reset", s._reset_req == "new", f"({s._reset_req})")
    s.reset()
    s.reset(new_stream=True)
    check("a plain reset is upgraded", s._reset_req == "new", f"({s._reset_req})")
    s.seg_id, s._topic_buf = 7, ["something old"]
    s._tick()
    check("the new stream was handled", (s.seg_id, s._topic_buf) == (8, []), f"({s.seg_id}, {s._topic_buf})")
    check("and only once", s._reset_req == "")
    # an outline entry still being written belongs to the stream that was left
    stopped: list = []
    was, pipeline.topics.stop = pipeline.topics.stop, stopped.append
    try:
        s._topic_proc = "worker"
        s.reset(new_stream=True)
        s._tick()
        check("a new stream ends the outline worker", stopped == ["worker"], str(stopped))
        stopped.clear()
        s.reset()
        s._tick()
        check("...a plain reset leaves it alone", stopped == [], str(stopped))
    finally:
        pipeline.topics.stop = was
        s._topic_proc = None
    s.reset()
    s.reset()
    check("two plain resets stay plain", s._reset_req == "soft", f"({s._reset_req})")


# --- 1. a plain reset finalizes the open line, a new stream drops it ---------------------------


def check_soft_reset_finalizes() -> None:
    eng = StubEngine(Config())
    s, out = session(eng)
    s._interim = ("The queue just popped.", "<The queue just popped.>")
    s._mt_done = ("The queue just popped.", time.monotonic())
    s.reset()
    s._tick()
    finals = [ev for ev in out if ev["type"] == "final"]
    check("a plain reset commits the open line", len(finals) == 1 and finals[0]["en"] == "The queue just popped.", str(finals))
    check("...with the translation it already had", finals and finals[0]["ja"] == "<The queue just popped.>" and eng.mt == [])
    check("...and it is gone from the screen state", s._interim is None)
    check("...and the outline heard about it", s._topic_buf == ["The queue just popped."], str(s._topic_buf))

    eng2 = StubEngine(Config())
    s2, out2 = session(eng2)
    s2._interim = ("Half a sentence", "")  # never translated (interim off, say)
    s2._mt_done = ("", 0.0)
    s2.reset()
    s2._tick()
    finals2 = [ev for ev in out2 if ev["type"] == "final"]
    check("a stale interim is translated at the commit", eng2.mt == ["Half a sentence"], str(eng2.mt))
    check("...and committed with the fresh translation", finals2 and finals2[0]["ja"] == "<Half a sentence>")

    eng3 = StubEngine(Config())
    s3, out3 = session(eng3)
    s3._interim = ("Half a sentence", "<Half a sentence>")
    s3._mt_done = ("Half a sentence", time.monotonic())
    s3.reset(new_stream=True)
    s3._tick()
    check("a new stream still drops the open line", not [ev for ev in out3 if ev["type"] == "final"], str(out3))


# --- 3. the unfinished line is not translated again at every step ------------------------------


def check_interim_throttle() -> None:
    eng = StubEngine(Config())
    s, _ = session(eng)
    steps = [
        "Okay,",                                                   # first one: translated
        "Okay, the queue",                                         # +10 chars: kept
        "Okay, the queue just popped,",                            # +23 since the translation: new
        "Okay, the queue just popped, let's",                      # +6: kept
        "Okay, the queue just popped, let's go, wish me luck.",     # +24: new
    ]
    shown = []
    for en in steps:
        ja = s._interim_ja(en, ended=False)
        s._interim = (en, ja)
        shown.append(ja)
    check("only the growth steps were translated", eng.mt == [steps[0], steps[2], steps[4]], str(eng.mt))
    check("in between the Japanese on screen is kept", shown[1] == shown[0] and shown[3] == shown[2])
    check("the commit would translate a kept line afresh", s._mt_done[0] == steps[4])

    s._mt_done = (steps[4], time.monotonic() - pipeline.MT_AGE - 0.1)
    s._interim_ja(steps[4] + ".", ended=False)
    check("a translation older than MT_AGE is redone", eng.mt[-1] == steps[4] + ".", str(eng.mt[-1]))

    s._mt_done = (steps[4], time.monotonic())
    s._interim = (steps[4], "<kept>")
    before = len(eng.mt)
    s._interim_ja(steps[4] + " Right.", ended=True)
    check("a line the speaker has finished is translated at once", len(eng.mt) == before + 1, str(eng.mt[-1]))

    off = StubEngine(Config(interim=False))
    s_off, _ = session(off)
    check("nothing is translated with --no-interim", s_off._interim_ja("Hello there", ended=True) == "" and off.mt == [])


# --- 4. the audio backlog is capped ------------------------------------------------------------


def check_pending_cap(caplog: list[str]) -> None:
    eng = StubEngine(Config())
    s, out = session(eng)
    frame = b"\0" * 3200  # 100 ms
    for _ in range(600):  # a minute of audio for a thread that never wakes
        s.feed(frame)
    held = sum(len(c) for c in s._pending)
    check("the backlog is capped", held <= pipeline.PENDING_MAX, f"({held / (2 * SR):.1f}s held)")
    check("...and it is logged", any("not keeping up" in m for m in caplog), str(caplog[-1:]))
    told = [ev for ev in out if ev.get("type") == "behind"]
    check("...and the client is told", bool(told) and told[0]["dropped_s"] > 0, str(told[:1]))
    check("...once in a while, not per frame", len(told) <= 2, f"({len(told)} times)")


# --- 4. the thread survives a failure it cannot report ----------------------------------------


def check_thread_survives() -> None:
    eng = StubEngine(Config())
    out: list[dict] = []

    def emit(ev):
        raise RuntimeError("event loop is closed")

    s = Session(eng, emit)
    s._tick = lambda: (_ for _ in ()).throw(ValueError("bad chunk"))
    s._wake.set()
    time.sleep(0.2)
    alive = [t for t in threading.enumerate() if t.name.startswith("Thread") and t.is_alive()]
    s.feed(b"\0" * 3200)
    time.sleep(0.2)
    check("the thread is still there after an unreportable error", any(t.is_alive() for t in alive), f"({len(alive)} threads)")
    s._tick = lambda: None
    s.close()


# --- 9. the music escape does not leave a fragment behind -------------------------------------


def check_noise_escape() -> None:
    cfg = Config()
    eng = StubEngine(cfg, spans=lambda audio: [{"start": 0, "end": len(audio)}])  # the VAD hears speech everywhere
    s, out = session(eng)
    s._interim = ("some lyrics", "<some lyrics>")
    s._mt_done = ("some lyrics", time.monotonic())
    s.buf = np.zeros(int(1.6 * cfg.max_s * SR), dtype=np.float32)
    s._tick()
    check("the stale fragment is dropped with the audio", s._interim is None)
    check("...and was not committed as a line", not [ev for ev in out if ev["type"] == "final"], str(out))


# --- 2. one outline worker at a time ----------------------------------------------------------


def check_topic_slot() -> None:
    eng = StubEngine(Config())
    a, _ = session(eng)
    b, _ = session(eng)
    for s in (a, b):
        s._topic_buf = ["x" * pipeline.TOPIC_CHARS]
        s._topic_seg = 0
    started: list[str] = []
    a._topic_job = lambda text, seg, gen: started.append("a")
    b._topic_job = lambda text, seg, gen: started.append("b")
    a._maybe_topic()
    b._maybe_topic()
    time.sleep(0.2)
    check("the second session does not start a worker", started == ["a"], str(started))
    check("...and keeps its text for the next entry", b._topic_buf and not a._topic_buf)
    eng.topic_slot.release()
    b._maybe_topic()
    time.sleep(0.2)
    check("it gets its turn once the slot is free", started == ["a", "b"], str(started))


# --- 7. no outline for a client that has not asked for one -------------------------------------


def check_topics_asked_for() -> None:
    eng = StubEngine(Config())
    s = Session(eng, lambda ev: None)  # as the browser page and tools/feed.py connect: no "config"
    s.close()
    started: list[str] = []
    s._topic_job = lambda text, seg, gen: started.append("x")
    s._note_topic(0, "x" * pipeline.TOPIC_CHARS)
    time.sleep(0.1)
    check("a client that did not ask gets no outline", started == [] and s._topic_buf == [], f"{started} {len(s._topic_buf)}")
    s.set_topics(True)
    s._note_topic(1, "x" * pipeline.TOPIC_CHARS)
    time.sleep(0.2)
    check("...and one that asks does", started == ["x"], str(started))
    eng.topic_slot.release()


# --- 6. the incremental VAD sees what a full pass sees -----------------------------------------


def W(word, start, end):
    from asrremote import Word

    return Word(word, start, end)


def check_fillers() -> None:
    """uh/um go; what they carried (a full stop, a capital) is kept."""
    words = [W(" Um,", 0, .2), W(" maybe", .3, .5), W(" not", .5, .6), W(" because", .6, .8), W(" I", .8, .9), W(" drive,", .9, 1.1),
             W(" uh.", 1.2, 1.3), W(" Uh,", 1.5, 1.6), W(" yes.", 1.7, 1.9), W(" Hmm.", 2.0, 2.2)]
    got = pipeline._text(pipeline.drop_fillers(words))
    check("fillers are dropped", got == "Maybe not because I drive. Yes. Hmm.", f"({got})")
    got = pipeline.drop_fillers_text("I, um, I think so")
    check("...from plain text too", got == "I, I think so", f"({got})")


def check_forced_cut() -> None:
    """A line cut for length ends at a break in the speech, not on "the"."""
    text = "I remember my mom took one of my siblings to like a concert this guy James Blunt and she didn't know that he says bad words in his songs I guess she only heard the radio version"
    words, t = [], 0.0
    for w in text.split():
        gap = 0.45 if w == "concert" else (0.25 if w == "songs" else 0.05)
        words.append(W(" " + w, t, t + 0.3))
        t += 0.3 + gap
    dur = t + 0.2
    settled = [i for i, w in enumerate(words) if w.end <= dur - 0.8]
    i = Session._forced_cut(words, settled, dur)
    check("the cut is at the longest break", words[i].word.strip() == "concert", f"(ends on {words[i].word!r})")
    words2 = [W(" " + w, k * 0.35, k * 0.35 + 0.3) for k, w in enumerate("so then we went to the store and then the guy at the door said no".split())]
    dur2 = len(words2) * 0.35 + 0.2
    i = Session._forced_cut(words2, list(range(len(words2) - 2)), dur2)
    check("with no breaks it does not end on a function word", pipeline._bare(words2[i].word) not in pipeline.DANGLING, f"(ends on {words2[i].word!r})")


def check_merge() -> None:
    """A short piece that carries on an unfinished line is joined to it under that line's id."""
    eng = StubEngine(Config())
    s, out = session(eng)
    now = time.monotonic()

    def line(prev, en, start, seg):
        out.clear()
        s._last_final, s.seg_id = prev, seg
        s._finalize(en, None, start + 0.5, None, start)
        return [ev for ev in out if ev["type"] == "final"]

    fin = line((6, "I love when I sometimes like have sassy", None, now - 1.0), "Gestures.", now, 7)
    check("an unfinished line takes its ending", fin and fin[-1]["id"] == 6 and fin[-1]["en"] == "I love when I sometimes like have sassy Gestures."
          and fin[-1].get("revised"), str(fin))
    check("...and the piece takes no new id", s.seg_id == 7, f"({s.seg_id})")
    fin = line((7, "That's all I remember.", None, now - 0.5), "When I was a kid?", now, 8)
    check("a sentence after a finished line stays its own", fin and fin[-1]["id"] == 8 and not fin[-1].get("revised"), str(fin))
    fin = line((8, "I don't know.", None, now - 0.3), "to stay.", now, 9)
    check("...even a lower-case scrap (lyrics, mostly)", fin and fin[-1]["id"] == 9, str(fin))
    fin = line((9, "na na na I", None, now - pipeline.MERGE_GAP - 1.5), "don't remember it being like this.", now, 10)
    check("a piece that starts long after the line ended stays its own", fin and fin[-1]["id"] == 10, str(fin))
    s._noise_since = True
    fin = line((10, "and then the", None, now - 0.5), "radio version.", now, 11)
    check("...and so does one with music in between", fin and fin[-1]["id"] == 11, str(fin))
    check("stutters are said once to the translator", pipeline.collapse_repeats("I I play, James James Blunt, that that") == "I play, James Blunt, that that",
          pipeline.collapse_repeats("I I play, James James Blunt, that that"))


def check_refine() -> None:
    """A committed line is heard again and rewritten under its own id; a stale rewrite is dropped."""
    heard: list[int] = []

    def refine(audio):
        heard.append(len(audio))
        time.sleep(0.05)
        return "I haven't heard it in 20 years."

    eng = StubEngine(Config(), refine=refine)
    s, out = session(eng)
    audio = np.zeros(SR, dtype=np.float32)
    s._finalize("Heard it in 20 years.", None, time.monotonic(), audio)
    time.sleep(0.4)
    fin = [ev for ev in out if ev["type"] == "final"]
    check("the line is shown at once, then rewritten", len(fin) == 2 and fin[0]["en"] == "Heard it in 20 years." and fin[1]["id"] == fin[0]["id"]
          and fin[1]["en"] == "I haven't heard it in 20 years." and fin[1]["ja"] == "<I haven't heard it in 20 years.>" and fin[1].get("revised"), str(fin))
    out.clear()
    eng.refiner = lambda a: (time.sleep(0.2), "That's how it works")[1]
    s._finalize("That's how this works", None, time.monotonic(), audio)
    time.sleep(0.05)
    s._finalize("okay.", None, time.monotonic(), audio)  # joins the line while its rewrite is under way
    time.sleep(0.8)
    fin = [ev for ev in out if ev["type"] == "final"]
    got = [(ev["en"], bool(ev.get("revised"))) for ev in fin]
    check("a rewrite of a line that has changed since is dropped", got[:2] == [("That's how this works", False), ("That's how this works okay.", True)], str(got))
    out.clear()
    eng.refiner = lambda a: "Thanks for watching, see you next time, bye bye everyone, take care."
    s.seg_id += 5
    s._last_final = None
    s._finalize("Okay.", None, time.monotonic(), audio)
    time.sleep(0.3)
    fin = [ev for ev in out if ev["type"] == "final"]
    check("a rewrite that is far longer than the line is not taken", len(fin) == 1, str(fin))
    out.clear()
    eng.refiner = lambda a: "I know."
    s.seg_id += 5
    s._last_final = None
    s._finalize("I don't know.", None, time.monotonic(), audio)
    time.sleep(0.3)
    fin = [ev for ev in out if ev["type"] == "final"]
    check("a rewrite that drops a \"not\" is not taken", len(fin) == 1, str(fin))
    check("...but one that adds what the live model missed at the start is",
          pipeline._plausible("Heard it in 20 years.", "I haven't heard it in 20 years."))
    check("...and so is one that heard the word differently",
          pipeline._plausible("I don't want to do original music.", "I even want to do original music."))
    plain = StubEngine(Config())
    s2, out2 = session(plain)
    check("without a refining model no audio is kept", s2._audio_upto(SR) is None)


def check_vad(pcm_path: Path) -> None:
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    opts = VadOptions(threshold=0.5, min_speech_duration_ms=150, min_silence_duration_ms=200, speech_pad_ms=0)
    audio = np.frombuffer(pcm_path.read_bytes(), dtype="<i2").astype(np.float32) / 32768.0
    eng = StubEngine(Config(), spans=lambda a: get_speech_timestamps(a, opts))
    s, _ = session(eng)

    def decisions(edges, n):
        """What _tick() makes of the edges: pause (closes a sentence), stop (decode now), extent."""
        if edges is None:
            return None
        start, end = edges
        return (n - end) >= Config.pause_s * SR, (n - end) >= KEEP, (end - start) < 0.3 * SR

    full_samples = inc_samples = ticks = pauses = 0
    edge_diffs, pause_diffs, stop_diffs, shift = [], [], 0, 0
    pos = 0
    while pos < len(audio):
        s.buf = np.concatenate([s.buf, audio[pos : pos + TICK]])
        pos += TICK
        n = len(s.buf)
        spans = get_speech_timestamps(s.buf, opts)  # what the old code did: the whole buffer, every tick
        want = (spans[0]["start"], spans[-1]["end"]) if spans else None
        before = s._vad_scanned
        got = s._speech_edges(n)
        full_samples += n
        inc_samples += n - max(0, before - pipeline.VAD_OVERLAP) // 512 * 512 if n > before else 0
        ticks += 1
        if got != want:
            edge_diffs.append(f"at {n / SR:5.2f}s full={want} incremental={got}")
            if want and got:
                shift = max(shift, abs(want[1] - got[1]))
        d_want, d_got = decisions(want, n), decisions(got, n)
        if d_want != d_got:
            if d_want is None or d_got is None or d_want[0] != d_got[0] or d_want[2] != d_got[2]:
                pause_diffs.append(f"at {n / SR:5.2f}s full={d_want} incremental={d_got}")
            else:
                stop_diffs += 1
        pauses += bool(d_want and d_want[0])
        # the drops the pipeline makes, so both go on from the same buffer
        if want is None:
            s._drop_front(n - KEEP)
        elif (n - want[1]) >= Config.pause_s * SR:  # a pause: the sentence is committed and cut away
            s._drop_front(max(0, want[1] - KEEP))

    check(f"the same sentence cuts on all {ticks} ticks ({pauses} of them a pause)", not pause_diffs,
          "\n     " + "\n     ".join(pause_diffs[:10]) if pause_diffs else "")
    print(f"     {len(edge_diffs)} ticks put the last speech end up to {shift / SR * 1000:.0f} ms elsewhere"
          f" (the VAD's own state starts cold on a partial pass); on {stop_diffs} of them the"
          f" \"speech has just stopped\" hint comes one tick later")
    print(f"     audio through the VAD: {full_samples / SR:.0f}s for the full passes,"
          f" {inc_samples / SR:.0f}s incremental ({100 * inc_samples / full_samples:.0f}%)")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--vad", metavar="PCM", help="also replay the incremental VAD against this 16 kHz s16le file")
    args = p.parse_args()
    caplog: list[str] = []
    # Collected instead of printed: one check makes the pipeline log a failure on purpose.
    pipeline.log.addHandler(type("H", (logging.Handler,), {"emit": lambda self, r: caplog.append(r.getMessage())})())
    pipeline.log.propagate = False
    logging.basicConfig(level=logging.WARNING)

    check_sentence_ends()
    check_game_words()
    check_mt_cleanup()
    check_sticky_reset()
    check_soft_reset_finalizes()
    check_interim_throttle()
    check_pending_cap(caplog)
    check_thread_survives()
    check_noise_escape()
    check_topic_slot()
    check_topics_asked_for()
    check_fillers()
    check_forced_cut()
    check_merge()
    check_refine()
    if args.vad:
        check_vad(Path(args.vad))

    print(f"\n{'all checks passed' if not fails else str(len(fails)) + ' FAILED: ' + ', '.join(fails)}")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
