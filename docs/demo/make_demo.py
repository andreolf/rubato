#!/usr/bin/env python3
"""Build the Rubato demo clip (docs/demo/rubato-demo.mp4 and .gif).

Runs the real tool on the sample talk that ships with the web app
(space/static/sample.m4a), then draws one frame per 1/30 s showing the speed
rubato chose for the passage being played, the words being said, and the whole
talk as a waveform coloured by speed. The audio is rubato's own output, so
what you hear and the number on screen are the same plan.

The rendered talk is 44 s, so the clip plays two excerpts of it (the opening
and the end) and marks the part it skips on the timeline.

    uv run --with pillow docs/demo/make_demo.py
    # or, in any environment that can run rubato.py:
    pip install pillow && python docs/demo/make_demo.py

Needs ffmpeg on PATH (or --ffmpeg), Pillow, and whatever rubato.py needs to
transcribe (faster-whisper). Pass --workdir DIR to keep the intermediate files;
a plan already in DIR is reused instead of being recomputed.
"""
from __future__ import annotations

import argparse
import array
import json
import os
import shutil
import subprocess
import sys
import tempfile

from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
SAMPLE = os.path.join(REPO, "space", "static", "sample.m4a")
RUBATO = os.path.join(REPO, "skills", "rubato", "scripts", "rubato.py")

W, H, FPS = 1280, 720, 30
SS = 2                      # draw at 2x, let ffmpeg scale down: clean edges
END_CARD = 3.0              # seconds
URL = "tryrubato.com"

# Parts of the source talk to play, in source seconds (None = to the end).
# Bounds snap to the nearest plan boundary, so a cut never lands mid-passage.
EXCERPTS = [(0.0, 9.4), (36.1, None)]

BG, INK, MUTED, FAINT, LINE, CARD = "#faf8f4", "#171512", "#6b665e", "#b9b2a6", "#e7e2d9", "#ffffff"
ACCENT = "#ff5a2b"
# role -> (fill, text colour on that fill)
ROLE = {
    "slow":    ("#ff5a2b", INK),
    "base":    ("#cfc8bb", INK),
    "fast":    ("#7aa7ff", INK),
    "silence": ("#2f5fd0", "#ffffff"),
}
REASON = {  # plan reason -> (title, what happens to it)
    "content:takeaway": ("Key takeaway", "plays at normal speed"),
    "content:list":     ("Key list", "plays at normal speed"),
    "content:number":   ("Key number", "plays at normal speed"),
    "content:filler":   ("Filler", "sped up"),
    "pause":            ("Silence", "raced through"),
    "base":             ("Ordinary talk", "baseline speed"),
}
LEGEND = [("slow", "key point"), ("base", "ordinary"), ("fast", "filler"), ("silence", "silence")]

FONTS = {
    True: [("/System/Library/Fonts/Supplemental/Arial Bold.ttf", 0),
           ("/System/Library/Fonts/Helvetica.ttc", 1),
           ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 0),
           ("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf", 0),
           ("C:/Windows/Fonts/arialbd.ttf", 0)],
    False: [("/System/Library/Fonts/Supplemental/Arial.ttf", 0),
            ("/System/Library/Fonts/Helvetica.ttc", 0),
            ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 0),
            ("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf", 0),
            ("C:/Windows/Fonts/arial.ttf", 0)],
}
_font_cache: dict = {}
_font_override: dict = {}


def font(size: float, bold: bool = False) -> ImageFont.FreeTypeFont:
    key = (round(size * SS), bold)
    if key not in _font_cache:
        cands = ([(_font_override[bold], 0)] if bold in _font_override else []) + FONTS[bold]
        for path, index in cands:
            if os.path.exists(path):
                _font_cache[key] = ImageFont.truetype(path, key[0], index=index)
                break
        else:
            sys.exit("make_demo: no usable font found; pass --font-bold and --font-regular")
    return _font_cache[key]


def px(*v):
    return tuple(round(x * SS) for x in v) if len(v) > 1 else round(v[0] * SS)


def text(d: ImageDraw.ImageDraw, xy, s: str, size: float, fill: str, bold=False, anchor="la"):
    d.text(px(*xy), s, font=font(size, bold), fill=fill, anchor=anchor)


def text_w(s: str, size: float, bold=False) -> float:
    return font(size, bold).getlength(s) / SS


def mmss(sec: float) -> str:
    # rubato's own summary truncates to whole seconds; do the same.
    return f"{int(sec) // 60}:{int(sec) % 60:02d}"


# --------------------------------------------------------------------------
# the real tool
# --------------------------------------------------------------------------

def run_rubato(workdir: str, ffmpeg: str | None) -> tuple[dict, dict, str]:
    src = os.path.join(workdir, "sample.m4a")
    out = os.path.join(workdir, "sample.rubato.m4a")
    plan_p = os.path.join(workdir, "sample.rubato.plan.json")
    tr_p = os.path.join(workdir, "sample.transcript.json")
    if not (os.path.exists(out) and os.path.exists(plan_p) and os.path.exists(tr_p)):
        shutil.copy(SAMPLE, src)
        cmd = [sys.executable, RUBATO] + (["--ffmpeg", ffmpeg] if ffmpeg else []) \
            + ["auto", src, "-o", out]
        subprocess.run(cmd, check=True)
    with open(plan_p) as f:
        plan = json.load(f)
    with open(tr_p) as f:
        transcript = json.load(f)
    return plan, transcript, out


def role_of(speed: float, settings: dict) -> str:
    return min(("slow", "base", "fast", "silence"), key=lambda r: abs(settings[r] - speed))


def waveform(ffmpeg: str, src: str, bins: int, duration: float) -> list[float]:
    sr = 4000
    raw = subprocess.run([ffmpeg, "-v", "error", "-i", src, "-ac", "1", "-ar", str(sr),
                          "-f", "s16le", "-"], check=True, stdout=subprocess.PIPE).stdout
    pcm = array.array("h")
    pcm.frombytes(raw[: len(raw) // 2 * 2])
    per = duration * sr / bins
    peaks = []
    for i in range(bins):
        chunk = pcm[int(i * per): int((i + 1) * per)]
        peaks.append(max((abs(v) for v in chunk), default=0))
    top = sorted(peaks)[int(len(peaks) * 0.97)] or 1
    return [min(1.0, p / top) for p in peaks]


# --------------------------------------------------------------------------
# captions
# --------------------------------------------------------------------------

def caption_lines(transcript: dict, max_w: float, size: float) -> list[list[dict]]:
    """Whisper words grouped into single lines that fit max_w."""
    lines = []
    for seg in transcript["segments"]:
        cur: list[dict] = []
        for w in seg.get("words") or []:
            word = {"start": w["start"], "end": w["end"], "word": w["word"].strip()}
            if cur and text_w(" ".join(x["word"] for x in cur + [word]), size, True) > max_w:
                lines.append(cur)
                cur = []
            cur.append(word)
            if word["word"].endswith((".", "?", "!")):
                lines.append(cur)
                cur = []
        if cur:
            lines.append(cur)
    return lines


# --------------------------------------------------------------------------
# drawing
# --------------------------------------------------------------------------

PAD = 80
BAR = (PAD, 548, W - PAD, 628)      # x0, y0, x1, y1
CAP_Y, CAP_SIZE = 432, 44


def bar_x(t: float, duration: float) -> float:
    return BAR[0] + (BAR[2] - BAR[0]) * t / duration


def base_frame(plan: dict, peaks: list[float], excerpts: list[tuple[float, float]]) -> Image.Image:
    """Everything that does not move."""
    dur, settings, stats = plan["duration"], plan["settings"], plan["stats"]
    img = Image.new("RGB", (W * SS, H * SS), BG)
    d = ImageDraw.Draw(img, "RGBA")

    text(d, (PAD, 40), "rubato", 38, INK, bold=True)
    d.ellipse(px(PAD + text_w("rubato", 38, True) + 8, 62, PAD + text_w("rubato", 38, True) + 20, 74),
              fill=ACCENT)
    head = f"Same talk, {mmss(stats['source_seconds'])} \u2192 {mmss(stats['output_seconds'])}. Nothing cut."
    text(d, (W - PAD, 48), head, 28, MUTED, anchor="ra")

    # timeline: tinted by speed, waveform on top
    x0, y0, x1, y1 = BAR
    d.rounded_rectangle(px(x0 - 2, y0 - 2, x1 + 2, y1 + 2), radius=px(12), fill=CARD, outline=LINE,
                        width=px(2))
    mid, half = (y0 + y1) / 2, (y1 - y0) / 2 - 8
    for s in plan["segments"]:
        fill = ROLE[role_of(s["speed"], settings)][0]
        d.rectangle(px(bar_x(s["start"], dur), y0, bar_x(s["end"], dur), y1), fill=fill + "38")
    step = (x1 - x0) / len(peaks)
    for i, p in enumerate(peaks):
        t = (i + 0.5) * dur / len(peaks)
        seg = next(s for s in plan["segments"] if s["start"] <= t < s["end"] or s is plan["segments"][-1])
        fill = ROLE[role_of(seg["speed"], settings)][0]
        h = max(1.5, p * half)
        d.rounded_rectangle(px(x0 + i * step + 1, mid - h, x0 + (i + 1) * step - 1, mid + h),
                            radius=px(1), fill=fill)
    # the stretch this clip does not play
    gaps, prev = [], 0.0
    for a, b in excerpts:
        if a - prev > 0.05:
            gaps.append((prev, a))
        prev = b
    if dur - prev > 0.05:
        gaps.append((prev, dur))
    for a, b in gaps:
        d.rectangle(px(bar_x(a, dur), y0, bar_x(b, dur), y1), fill=BG + "c8")
        if bar_x(b, dur) - bar_x(a, dur) > 260:
            text(d, ((bar_x(a, dur) + bar_x(b, dur)) / 2, mid), "not shown in this clip", 22, MUTED,
                 bold=True, anchor="mm")
    return img


def draw_legend(d, settings: dict, active: str):
    x, y = PAD, 664
    for role, label in LEGEND:
        on = role == active
        d.rounded_rectangle(px(x, y - 12, x + 24, y + 12), radius=px(6), fill=ROLE[role][0])
        s = f"{settings[role]:.1f}x {label}"
        text(d, (x + 36, y), s, 26, INK if on else MUTED, bold=on, anchor="lm")
        x += 36 + text_w(s, 26, True) + 44


def draw_frame(base: Image.Image, plan: dict, lines: list, t: float) -> Image.Image:
    """The frame for source time t."""
    dur, settings = plan["duration"], plan["settings"]
    seg = next((s for s in plan["segments"] if s["start"] <= t < s["end"]), plan["segments"][-1])
    role = role_of(seg["speed"], settings)
    fill, on_fill = ROLE[role]
    img = base.copy()
    d = ImageDraw.Draw(img, "RGBA")

    # the speed, large
    box = (PAD, 124, PAD + 470, 124 + 252)
    d.rounded_rectangle(px(*box), radius=px(28), fill=fill)
    text(d, ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2 - 4), f"{seg['speed']:.1f}x", 176, on_fill,
         bold=True, anchor="mm")
    title, what = REASON.get(seg["reason"], (seg["reason"].split(":")[-1].capitalize(), ""))
    text(d, (box[2] + 48, 196), title, 72, INK, bold=True, anchor="ls")
    text(d, (box[2] + 50, 262), what, 36, MUTED, anchor="ls")

    # the words
    cur = None
    for ln in lines:
        if ln[0]["start"] <= t + 0.12:
            cur = ln
    nxt = next((ln for ln in lines if ln[0]["start"] > t + 0.12), None)
    if cur and t > cur[-1]["end"] + 0.3 and (nxt is None or seg["reason"] == "pause"):
        cur = None
    if cur is None:
        if seg["reason"] == "pause":
            text(d, (PAD, CAP_Y), "(pause)", CAP_SIZE, FAINT, bold=True)
    else:
        x = PAD
        for w in cur:
            text(d, (x, CAP_Y), w["word"], CAP_SIZE, INK if w["start"] <= t + 0.05 else FAINT, bold=True)
            x += text_w(w["word"] + " ", CAP_SIZE, True)

    # playhead
    x = bar_x(min(t, dur), dur)
    d.rounded_rectangle(px(x - 3, BAR[1] - 14, x + 3, BAR[3] + 14), radius=px(3), fill=INK)
    d.ellipse(px(x - 9, BAR[1] - 26, x + 9, BAR[1] - 8), fill=INK)
    draw_legend(d, settings, role)
    return img


def end_card() -> Image.Image:
    img = Image.new("RGB", (W * SS, H * SS), BG)
    d = ImageDraw.Draw(img)
    lead, size = "Try it on your own talk: ", 58
    total = text_w(lead, size, True) + text_w(URL, size, True)
    x = (W - total) / 2
    text(d, (x, H / 2), lead, size, INK, bold=True, anchor="lm")
    text(d, (x + text_w(lead, size, True), H / 2), URL, size, ACCENT, bold=True, anchor="lm")
    return img


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-o", "--outdir", default=HERE)
    ap.add_argument("--workdir", help="keep intermediates here; reuse a plan already in it")
    ap.add_argument("--ffmpeg", default=os.environ.get("RUBATO_FFMPEG") or shutil.which("ffmpeg"))
    ap.add_argument("--font-bold")
    ap.add_argument("--font-regular")
    ap.add_argument("--gif-width", type=int, default=720)
    ap.add_argument("--gif-fps", type=int, default=12)
    a = ap.parse_args()
    if not a.ffmpeg:
        sys.exit("make_demo: ffmpeg not found; pass --ffmpeg")
    if a.font_bold:
        _font_override[True] = a.font_bold
    if a.font_regular:
        _font_override[False] = a.font_regular

    tmp = None
    if a.workdir:
        os.makedirs(a.workdir, exist_ok=True)
        work = a.workdir
    else:
        tmp = tempfile.TemporaryDirectory(prefix="rubato-demo-")
        work = tmp.name

    plan, transcript, rubato_audio = run_rubato(work, a.ffmpeg)
    segs, dur = plan["segments"], plan["duration"]

    # source time <-> output time, straight from the plan
    out_edges = [0.0]
    for s in segs:
        out_edges.append(out_edges[-1] + (s["end"] - s["start"]) / s["speed"])

    def to_out(t: float) -> float:
        for s, o in zip(segs, out_edges):
            if t <= s["end"]:
                return o + (max(t, s["start"]) - s["start"]) / s["speed"]
        return out_edges[-1]

    def to_src(o: float) -> float:
        for s, o0, o1 in zip(segs, out_edges, out_edges[1:]):
            if o < o1:
                return s["start"] + (o - o0) * s["speed"]
        return dur

    edges = [segs[0]["start"]] + [s["end"] for s in segs]
    snap = lambda t: min(edges, key=lambda e: abs(e - t))
    excerpts = [(snap(x), snap(dur if y is None else y)) for x, y in EXCERPTS]
    parts = [(to_out(x), to_out(y)) for x, y in excerpts]      # in output time
    talk_len = sum(o1 - o0 for o0, o1 in parts)
    n_talk = round(talk_len * FPS)
    n_total = n_talk + round(END_CARD * FPS)

    def src_time(frame: int) -> float:
        o = frame / FPS
        for o0, o1 in parts:
            if o < o1 - o0:
                return to_src(o0 + o)
            o -= o1 - o0
        return excerpts[-1][1] - 1e-3

    bins = (BAR[2] - BAR[0]) // 4
    base = base_frame(plan, waveform(a.ffmpeg, SAMPLE, bins, dur), excerpts)
    lines = caption_lines(transcript, W - 2 * PAD, CAP_SIZE)
    card = end_card()

    # audio: the same excerpts out of rubato's own render
    fc, labels = [], []
    for i, (o0, o1) in enumerate(parts):
        n = o1 - o0
        fc.append(f"[1:a]atrim=start={o0:.4f}:end={o1:.4f},asetpts=PTS-STARTPTS,"
                  f"afade=t=in:d=0.03,afade=t=out:st={n - 0.03:.4f}:d=0.03[a{i}]")
        labels.append(f"[a{i}]")
    fc.append("".join(labels) + f"concat=n={len(parts)}:v=0:a=1,apad=whole_dur={n_total / FPS:.4f}[a]")
    fc.append(f"[0:v]scale={W}:{H}:flags=lanczos,format=yuv420p[v]")

    os.makedirs(a.outdir, exist_ok=True)
    mp4 = os.path.join(a.outdir, "rubato-demo.mp4")
    gif = os.path.join(a.outdir, "rubato-demo.gif")
    enc = subprocess.Popen(
        [a.ffmpeg, "-v", "error", "-y",
         "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W * SS}x{H * SS}", "-r", str(FPS), "-i", "-",
         "-i", rubato_audio, "-filter_complex", ";".join(fc), "-map", "[v]", "-map", "[a]",
         "-c:v", "libx264", "-preset", "slow", "-crf", "20", "-profile:v", "high",
         "-c:a", "aac", "-b:a", "96k", "-ac", "1", "-movflags", "+faststart",
         "-t", f"{n_total / FPS:.4f}", mp4],
        stdin=subprocess.PIPE)
    fade = round(0.35 * FPS)
    shown = []
    for f in range(n_total):
        if f < n_talk:
            t = src_time(f)
            img = draw_frame(base, plan, lines, t)
            seg = next((s for s in segs if s["start"] <= t < s["end"]), segs[-1])
            if not shown or shown[-1][1] is not seg:
                shown.append((f / FPS, seg))
        else:
            k = f - n_talk
            img = card if k >= fade else Image.blend(draw_frame(base, plan, lines, src_time(n_talk - 1)),
                                                     card, (k + 1) / (fade + 1))
        enc.stdin.write(img.tobytes())
        if f % 60 == 0:
            print(f"\rmake_demo: frame {f}/{n_total}", end="", file=sys.stderr)
    enc.stdin.close()
    if enc.wait() != 0:
        sys.exit("\nmake_demo: ffmpeg failed while encoding the mp4")
    print("", file=sys.stderr)

    subprocess.run(
        [a.ffmpeg, "-v", "error", "-y", "-i", mp4, "-filter_complex",
         f"fps={a.gif_fps},scale={a.gif_width}:-2:flags=lanczos,split[x][y];"
         "[x]palettegen=max_colors=64:stats_mode=diff[p];[y][p]paletteuse=dither=none:diff_mode=rectangle",
         "-loop", "0", gif], check=True)

    # the plan the clip was drawn from, kept next to it so the speeds can be checked
    record = dict(plan, source="space/static/sample.m4a")
    with open(os.path.join(a.outdir, "sample-plan.json"), "w") as f:
        json.dump(record, f, indent=1)
        f.write("\n")

    print("clip time  speed  reason            source seconds")
    for at, s in shown:
        print(f"  {at:6.2f}s  {s['speed']:.1f}x  {s['reason']:<17} {s['start']:.2f}-{s['end']:.2f}")
    print(f"  {n_talk / FPS:6.2f}s  end card")
    for p in (mp4, gif):
        print(f"{os.path.relpath(p)}  {os.path.getsize(p) / 1e6:.2f} MB")
    if tmp:
        tmp.cleanup()


if __name__ == "__main__":
    main()
