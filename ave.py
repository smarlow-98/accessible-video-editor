#!/usr/bin/env python3
"""
Accessible Video Editor (AVE)
A simple, keyboard-driven, screen-reader-friendly video editor for Windows,
in the spirit of iMovie. Built with wxPython (native Windows controls that
NVDA, JAWS and Narrator can read) and FFmpeg (does the actual video work).

Requirements:  pip install wxPython accessible_output2 imageio-ffmpeg
Run:           python ave.py  [optional project file]

Press F1 inside the program for the full list of keyboard commands.
"""

import copy
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

try:
    import wx
    import wx.media
except ImportError:
    if __name__ == "__main__":
        sys.exit("Accessible Video Editor needs wxPython.\n"
                 "Install it with:  pip install wxPython accessible_output2 imageio-ffmpeg")
    raise

APP_NAME = "Accessible Video Editor"
APP_VERSION = "1.2.0"
PROJECT_EXT = ".avep"
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp", ".tif", ".tiff", ".heic"}
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

COLOURS = [
    ("Black", "#000000"), ("White", "#FFFFFF"), ("Dark blue", "#0B1F4D"),
    ("Blue", "#1E5BD8"), ("Red", "#C62828"), ("Yellow", "#FFD600"),
    ("Green", "#2E7D32"), ("Gray", "#555555"), ("Purple", "#5E35B1"),
    ("Orange", "#EF6C00"),
]
TITLE_SIZES = [("Small", 0.06), ("Medium", 0.09), ("Large", 0.12), ("Huge", 0.16)]
CAPTION_POSITIONS = ["Bottom", "Middle", "Top"]

RESOLUTIONS = [
    ("Same as the first video clip", None),
    ("480p (854 by 480)", (854, 480)),
    ("720p HD (1280 by 720)", (1280, 720)),
    ("1080p Full HD (1920 by 1080)", (1920, 1080)),
    ("Vertical 1080 by 1920 (phone, Reels, TikTok)", (1080, 1920)),
    ("Square 1080 by 1080", (1080, 1080)),
    ("4K (3840 by 2160)", (3840, 2160)),
]
FRAME_RATES = [24, 25, 30, 50, 60]
QUALITIES = [("High quality, bigger file", 18), ("Good quality (recommended)", 22),
             ("Smaller file", 27)]


# --------------------------------------------------------------------------
# Time helpers
# --------------------------------------------------------------------------

def parse_time(text):
    """Accepts 90, 90.5, 1:30, 1:30.5, 0:01:30.25 and returns seconds."""
    text = str(text).strip().replace(",", ".")
    if not text:
        raise ValueError("empty time")
    value = 0.0
    parts = text.split(":")
    if len(parts) > 3:
        raise ValueError("too many colons")
    for p in parts:
        p = p.strip()
        if p == "":
            p = "0"
        value = value * 60 + float(p)
    if value < 0:
        raise ValueError("negative time")
    return value


def fmt_time(t):
    """Short written form, e.g. 1:05.2 or 1:02:05.2"""
    t = max(0.0, round(float(t), 1))
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = t - h * 3600 - m * 60
    if h:
        return f"{h}:{m:02d}:{s:04.1f}"
    return f"{m}:{s:04.1f}"


def say_precise(t):
    """Spoken form to the millisecond, e.g. '7.033 seconds' or '1 minute 7.033 seconds'."""
    t = max(0.0, round(float(t), 3))
    m = int(t // 60)
    s = round(t - m * 60, 3)
    s_txt = f"{s:.3f}".rstrip("0").rstrip(".") if s else "0"
    out = f"{s_txt} seconds"
    if m:
        out = f"{m} minute{'s' if m != 1 else ''} " + out
    return out


def fmt_precise(t):
    """Written form to the millisecond, e.g. 0:07.033"""
    t = max(0.0, round(float(t), 3))
    m = int(t // 60)
    return f"{m}:{t - m * 60:06.3f}"


def say_time(t):
    """Spoken form, e.g. '1 minute 5.2 seconds'."""
    t = max(0.0, round(float(t), 1))
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = round(t - h * 3600 - m * 60, 1)
    bits = []
    if h:
        bits.append(f"{h} hour" + ("s" if h != 1 else ""))
    if m:
        bits.append(f"{m} minute" + ("s" if m != 1 else ""))
    if s or not bits:
        s_txt = f"{s:g}"
        bits.append(f"{s_txt} second" + ("" if s == 1 else "s"))
    return " ".join(bits)


# --------------------------------------------------------------------------
# FFmpeg helpers (no wx needed below this line until the GUI section)
# --------------------------------------------------------------------------

def app_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def find_ffmpeg():
    exe = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    local = os.path.join(app_dir(), exe)
    if os.path.isfile(local):
        return local
    try:
        import imageio_ffmpeg
        path = imageio_ffmpeg.get_ffmpeg_exe()
        if path and os.path.isfile(path):
            return path
    except Exception:
        pass
    return shutil.which("ffmpeg")


def _popen_kwargs():
    kw = {}
    if os.name == "nt":
        kw["creationflags"] = CREATE_NO_WINDOW
    return kw


_VERSION_CACHE = {}


def ffmpeg_version(ffmpeg):
    """Returns FFmpeg's version as a tuple such as (8, 0). Unknown builds count as new."""
    if ffmpeg in _VERSION_CACHE:
        return _VERSION_CACHE[ffmpeg]
    ver = (99, 0)
    try:
        r = subprocess.run([ffmpeg, "-hide_banner", "-version"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", **_popen_kwargs())
        m = re.search(r"ffmpeg version n?(\d+)\.(\d+)", r.stdout or "")
        if m:
            ver = (int(m.group(1)), int(m.group(2)))
    except Exception:
        pass
    _VERSION_CACHE[ffmpeg] = ver
    return ver


def probe_media(ffmpeg, path):
    """Reads duration, streams and size using 'ffmpeg -i' (no ffprobe needed)."""
    ext = os.path.splitext(path)[1].lower()
    info = {"duration": 0.0, "has_video": False, "has_audio": False,
            "width": 0, "height": 0, "fps": 30.0, "is_image": ext in IMAGE_EXTS}
    r = subprocess.run([ffmpeg, "-hide_banner", "-i", path], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", **_popen_kwargs())
    err = r.stderr or ""
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", err)
    if m:
        info["duration"] = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    for line in err.splitlines():
        if re.search(r"Stream #\d+:\d+.*?: Video:", line):
            if "attached pic" in line:
                continue  # album art inside an MP3 or M4A is not real video
            info["has_video"] = True
            if not info["width"]:
                m2 = re.search(r"\b(\d{2,5})x(\d{2,5})\b", line)
                if m2:
                    info["width"], info["height"] = int(m2.group(1)), int(m2.group(2))
                m3 = re.search(r"([\d.]+) fps", line) or re.search(r"([\d.]+) tbr", line)
                if m3:
                    try:
                        fps = float(m3.group(1))
                        if 1 <= fps <= 240:
                            info["fps"] = fps
                    except ValueError:
                        pass
        elif re.search(r"Stream #\d+:\d+.*?: Audio:", line):
            info["has_audio"] = True
    if re.search(r"rotation of -?(90|270)(\.0+)? degrees", err):
        info["width"], info["height"] = info["height"], info["width"]
    if info["is_image"]:
        info["has_audio"] = False
    if not (info["has_video"] or info["has_audio"]):
        raise ValueError("FFmpeg could not find any video or sound in this file.")
    if not info["is_image"] and info["duration"] <= 0:
        raise ValueError("FFmpeg could not work out how long this file is.")
    return info


def list_microphones(ffmpeg):
    """Windows only: lists DirectShow audio capture devices."""
    if os.name != "nt":
        return []
    r = subprocess.run([ffmpeg, "-hide_banner", "-list_devices", "true", "-f", "dshow",
                        "-i", "dummy"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", **_popen_kwargs())
    err = r.stderr or ""
    names = re.findall(r'"([^"]+)"\s*\(audio\)', err)
    if not names:  # older FFmpeg layout
        in_audio = False
        for line in err.splitlines():
            if "DirectShow audio devices" in line:
                in_audio = True
                continue
            if "DirectShow video devices" in line:
                in_audio = False
            if in_audio and "Alternative name" not in line:
                m = re.search(r'"([^"]+)"', line)
                if m:
                    names.append(m.group(1))
    seen, out = set(), []
    for n in names:
        if n not in seen:
            seen.add(n)
            out.append(n)
    return out


# --------------------------------------------------------------------------
# Project model
# --------------------------------------------------------------------------

def new_project():
    return {"version": 1, "clips": [], "audio": [],
            "export": {"resolution": 0, "fps": 30, "quality": 1, "last_path": ""}}


def clip_len(c):
    return max(0.0, float(c["out"]) - float(c["in"]))


def project_length(project):
    return sum(clip_len(c) for c in project["clips"])


def clip_starts(project):
    starts, t = [], 0.0
    for c in project["clips"]:
        starts.append(t)
        t += clip_len(c)
    return starts


def _base_clip():
    return {"volume": 100, "mute": False, "fade_in": 0.0, "fade_out": 0.0,
            "caption": "", "caption_pos": "Bottom"}


def make_video_clip(path, info):
    c = _base_clip()
    c.update({"type": "video", "path": path, "in": 0.0, "out": info["duration"],
              "source_duration": info["duration"], "has_audio": info["has_audio"],
              "width": info["width"], "height": info["height"],
              "fps": info.get("fps", 30.0)})
    return c


def make_image_clip(path, info, seconds=5.0):
    c = _base_clip()
    c.update({"type": "image", "path": path, "in": 0.0, "out": seconds,
              "has_audio": False, "width": info.get("width", 0),
              "height": info.get("height", 0)})
    return c


def make_title_clip(text, seconds=4.0):
    c = _base_clip()
    c.update({"type": "title", "path": "", "text": text, "in": 0.0, "out": seconds,
              "has_audio": False, "size": "Large", "fg": "White", "bg": "Black"})
    return c


def make_audio_item(path, info, start):
    return {"path": path, "in": 0.0, "out": info["duration"],
            "source_duration": info["duration"], "start": start, "volume": 100,
            "fade_in": 0.0, "fade_out": 0.0, "loop": False}


def colour_hex(name):
    for n, h in COLOURS:
        if n == name:
            return h
    return name if str(name).startswith("#") else "#000000"


def even(n):
    n = int(n)
    return n if n % 2 == 0 else n + 1


def output_size(project, settings_index):
    size = RESOLUTIONS[settings_index][1] if 0 <= settings_index < len(RESOLUTIONS) else None
    if size:
        return size
    for c in project["clips"]:
        if c["type"] in ("video", "image") and c.get("width") and c.get("height"):
            w, h = c["width"], c["height"]
            if w > 3840 or h > 3840:  # keep huge photos sensible
                scale = 3840 / max(w, h)
                w, h = w * scale, h * scale
            return even(w), even(h)
    return 1920, 1080


def audio_item_parts(a, total):
    """Input arguments and filter chain for one audio-track item, or None if it falls
    outside the video. The chain starts with {IN}, which is replaced by the input label."""
    start = float(a.get("start", 0))
    if start >= total - 0.05:
        return None
    avail = total - start
    if a.get("loop"):
        inp = ["-stream_loop", "-1", "-i", a["path"]]
        L = avail
    else:
        L = min(clip_len(a), avail)
        if L < 0.05:
            return None
        inp = ["-ss", f"{a['in']:.3f}", "-t", f"{L:.3f}", "-i", a["path"]]
    vol = max(0, int(a.get("volume", 100))) / 100.0
    ch = ("{IN}aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
          f"volume={vol:.3f},atrim=0:{L:.3f},asetpts=PTS-STARTPTS")
    fi = min(float(a.get("fade_in", 0) or 0), L / 2)
    fo = min(float(a.get("fade_out", 0) or 0), L / 2)
    if fi > 0:
        ch += f",afade=t=in:st=0:d={fi:.3f}"
    if fo > 0:
        ch += f",afade=t=out:st={L - fo:.3f}:d={fo:.3f}"
    if start > 0:
        ch += f",adelay=delays={int(round(start * 1000))}:all=1"
    return inp, ch


def graph_args(ffmpeg, graph, base_args, script_dir, script_name):
    """Passes the filter graph on the command line, or in a file when it would
    go past the Windows command-line limit (32,767 characters). FFmpeg 7.1 and
    newer read the file with "-/filter_complex"; older versions use
    "-filter_complex_script", which FFmpeg 8 removed."""
    cmd_len = sum(len(a) + 3 for a in base_args) + len(graph)
    if cmd_len > 24000 and script_dir:
        script = os.path.join(script_dir, script_name)
        with open(script, "w", encoding="utf-8") as f:
            f.write(graph)
        if ffmpeg_version(ffmpeg) >= (7, 1):
            return ["-/filter_complex", script]
        return ["-filter_complex_script", script]
    return ["-filter_complex", graph]


def build_render_command(ffmpeg, project, out_path, width, height, fps, crf,
                         preset, render_png, script_dir=None, include_audio_track=True,
                         intermediate=False, script_name="filter_graph.txt"):
    """Builds the FFmpeg command for the whole project.

    render_png(kind, clip, W, H) must return the path of a PNG for 'title'
    and 'caption' pictures. Returns (args, total_seconds)."""
    W, H = even(width), even(height)
    clips = project["clips"]
    if not clips:
        raise ValueError("The video timeline is empty. Import a video, picture or title first.")

    inputs, filters, concat = [], [], []
    count = [0]

    def add_input(args):
        inputs.extend(args)
        count[0] += 1
        return count[0] - 1

    total = 0.0
    seg = 0
    for i, c in enumerate(clips):
        if clip_len(c) < 0.05:
            raise ValueError(f"Clip {i + 1} is too short (less than a twentieth of a second).")
        # Every clip is a whole number of frames, and its sound is cut to exactly that
        # length, so picture and sound never drift apart however many clips there are.
        L = max(1, round(clip_len(c) * fps)) / fps
        Lin = L + 0.25  # read a little extra so the last frame is always there
        asrc = None
        if c["type"] == "video":
            vi = add_input(["-ss", f"{c['in']:.3f}", "-t", f"{Lin:.3f}", "-i", c["path"]])
            if c.get("has_audio"):
                asrc = f"[{vi}:a]"
        elif c["type"] == "image":
            vi = add_input(["-loop", "1", "-framerate", str(fps), "-t", f"{Lin:.3f}", "-i", c["path"]])
        elif c["type"] == "title":
            png = render_png("title", c, W, H)
            vi = add_input(["-loop", "1", "-framerate", str(fps), "-t", f"{Lin:.3f}", "-i", png])
        else:
            raise ValueError(f"Unknown clip type in clip {i + 1}")

        chain = (f"[{vi}:v]scale={W}:{H}:force_original_aspect_ratio=decrease,"
                 f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,fps={fps},"
                 f"trim=duration={L:.3f},setpts=PTS-STARTPTS")
        if c["type"] != "title" and c.get("caption", "").strip():
            png = render_png("caption", c, W, H)
            if png:
                ci = add_input(["-loop", "1", "-framerate", str(fps), "-t", f"{Lin:.3f}", "-i", png])
                filters.append(chain + f"[vb{seg}]")
                chain = f"[vb{seg}][{ci}:v]overlay=0:0:shortest=1"
        chain += ",format=yuv420p"
        fi = min(float(c.get("fade_in", 0) or 0), L / 2)
        fo = min(float(c.get("fade_out", 0) or 0), L / 2)
        if fi > 0:
            chain += f",fade=t=in:st=0:d={fi:.3f}"
        if fo > 0:
            chain += f",fade=t=out:st={L - fo:.3f}:d={fo:.3f}"
        filters.append(chain + f"[v{seg}]")

        vol = 0.0 if c.get("mute") else max(0, int(c.get("volume", 100))) / 100.0
        if asrc and vol > 0:
            a = (f"{asrc}aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                 f"volume={vol:.3f},apad,atrim=0:{L:.3f},asetpts=PTS-STARTPTS")
            if fi > 0:
                a += f",afade=t=in:st=0:d={fi:.3f}"
            if fo > 0:
                a += f",afade=t=out:st={L - fo:.3f}:d={fo:.3f}"
        else:
            a = (f"anullsrc=r=48000:cl=stereo,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                 f"atrim=0:{L:.3f},asetpts=PTS-STARTPTS")
        filters.append(a + f"[a{seg}]")
        concat.append(f"[v{seg}][a{seg}]")
        total += L
        seg += 1

    filters.append("".join(concat) + f"concat=n={seg}:v=1:a=1[vout][acat]")

    mix = ["[acat]"]
    for j, a in enumerate(project["audio"] if include_audio_track else []):
        parts = audio_item_parts(a, total)
        if not parts:
            continue
        ai = add_input(parts[0])
        filters.append(parts[1].replace("{IN}", f"[{ai}:a]") + f"[b{j}]")
        mix.append(f"[b{j}]")

    if len(mix) > 1:
        filters.append("".join(mix) + f"amix=inputs={len(mix)}:duration=first:"
                       "dropout_transition=0:normalize=0[aout]")
        aout = "[aout]"
    else:
        aout = "[acat]"

    graph = ";".join(filters)
    args = [ffmpeg, "-y", "-hide_banner", "-nostdin"] + inputs
    args += graph_args(ffmpeg, graph, args, script_dir, script_name)
    args += ["-map", "[vout]", "-map", aout,
             "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p"]
    if intermediate:
        # Parts of a big project: uncompressed sound so the joins are seamless.
        args += ["-c:a", "pcm_s16le"]
    else:
        args += ["-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart"]
    args += ["-t", f"{total:.3f}", "-progress", "pipe:1", "-nostats", out_path]
    return args, total


# Projects bigger than this are made in parts, so any number of clips and sounds
# works: FFmpeg only ever has a few files open at once.
CLIPS_PER_PART = 30
SOUNDS_PER_PART = 20


def build_audio_mix_command(ffmpeg, items, total, out_wav, script_dir, script_name):
    """Mixes a group of audio-track items into one full-length sound file."""
    inputs, filters, mix = [], [f"anullsrc=r=48000:cl=stereo,aformat=sample_fmts=fltp:"
                                f"channel_layouts=stereo,atrim=0:{total:.3f}[base]"], ["[base]"]
    n = 0
    for j, a in enumerate(items):
        parts = audio_item_parts(a, total)
        if not parts:
            continue
        inputs += parts[0]
        filters.append(parts[1].replace("{IN}", f"[{n}:a]") + f"[b{j}]")
        mix.append(f"[b{j}]")
        n += 1
    if n == 0:
        return None
    filters.append("".join(mix) + f"amix=inputs={len(mix)}:duration=first:"
                   "dropout_transition=0:normalize=0[aout]")
    args = [ffmpeg, "-y", "-hide_banner", "-nostdin"] + inputs
    args += graph_args(ffmpeg, ";".join(filters), args, script_dir, script_name)
    args += ["-map", "[aout]", "-c:a", "pcm_f32le", "-t", f"{total:.3f}",
             "-progress", "pipe:1", "-nostats", out_wav]
    return args


def plan_render(ffmpeg, project, out_path, width, height, fps, crf, preset, render_png,
                work_dir):
    """Returns (steps, total, temp_files). Each step is (args, seconds_of_media, weight, label).
    Small projects are one step. Big ones are made in parts, then joined."""
    clips, sounds = project["clips"], project["audio"]
    if len(clips) <= CLIPS_PER_PART + 10 and len(sounds) <= SOUNDS_PER_PART:
        args, total = build_render_command(ffmpeg, project, out_path, width, height, fps, crf,
                                           preset, render_png, work_dir)
        return [(args, total, total, "")], total, []
    if not clips:
        raise ValueError("The video timeline is empty. Import a video, picture or title first.")
    steps, temps = [], []
    groups = [clips[i:i + CLIPS_PER_PART] for i in range(0, len(clips), CLIPS_PER_PART)]
    total = 0.0
    seg_paths = []
    for n, group in enumerate(groups):
        seg = os.path.join(work_dir, f"part_{n:04d}.mkv")
        args, length = build_render_command(
            ffmpeg, {"clips": group, "audio": []}, seg, width, height, fps, crf, preset,
            render_png, work_dir, include_audio_track=False, intermediate=True,
            script_name=f"graph_part_{n:04d}.txt")
        steps.append((args, length, length, f"video part {n + 1} of {len(groups)}"))
        seg_paths.append(seg)
        temps.append(seg)
        total += length
    mixes = []
    sgroups = [sounds[i:i + SOUNDS_PER_PART] for i in range(0, len(sounds), SOUNDS_PER_PART)]
    for n, group in enumerate(sgroups):
        wav = os.path.join(work_dir, f"sound_{n:04d}.wav")
        args = build_audio_mix_command(ffmpeg, group, total, wav, work_dir,
                                       f"graph_sound_{n:04d}.txt")
        if args:
            steps.append((args, total, total * 0.05, f"sound part {n + 1} of {len(sgroups)}"))
            mixes.append(wav)
            temps.append(wav)
    lst = os.path.join(work_dir, "parts.txt")
    with open(lst, "w", encoding="utf-8") as f:
        for p in seg_paths:
            f.write("file '" + p.replace("\\", "/").replace("'", "'\\''") + "'\n")
    temps.append(lst)
    args = [ffmpeg, "-y", "-hide_banner", "-nostdin", "-f", "concat", "-safe", "0", "-i", lst]
    for w in mixes:
        args += ["-i", w]
    if mixes:
        labels = "".join(f"[{i}:a]" for i in range(len(mixes) + 1))
        args += ["-filter_complex", labels + f"amix=inputs={len(mixes) + 1}:duration=first:"
                 "dropout_transition=0:normalize=0[aout]", "-map", "0:v", "-map", "[aout]"]
    else:
        args += ["-map", "0:v", "-map", "0:a"]
    args += ["-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
             "-t", f"{total:.3f}", "-progress", "pipe:1", "-nostats", out_path]
    steps.append((args, total, total * 0.05, "joining the parts"))
    return steps, total, temps


class RenderJob(threading.Thread):
    """Runs FFmpeg in the background and tracks progress."""

    def __init__(self, steps, log_path, total=None):
        super().__init__(daemon=True)
        if steps and isinstance(steps[0], str):  # a single command
            steps = [(steps, total, total, "")]
        self.steps, self.log_path = steps, log_path
        self.weights = sum(max(w, 0.01) for _, _, w, _ in steps)
        self.label = ""
        self.progress = 0.0
        self.done = False
        self.ok = False
        self.cancelled = False
        self.error = ""
        self.proc = None

    def run(self):
        try:
            done_w, rc = 0.0, 0
            for args, seconds, weight, label in self.steps:
                if self.cancelled:
                    break
                self.label = label
                weight, seconds = max(weight, 0.01), max(seconds or 0.01, 0.01)
                with open(self.log_path, "w", encoding="utf-8", errors="replace") as log:
                    self.proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=log,
                                                 stdin=subprocess.DEVNULL, text=True,
                                                 encoding="utf-8", errors="replace",
                                                 **_popen_kwargs())
                    for line in self.proc.stdout:
                        line = line.strip()
                        if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                            try:
                                part = min(1.0, int(line.split("=", 1)[1]) / 1e6 / seconds)
                                self.progress = (done_w + part * weight) / self.weights
                            except ValueError:
                                pass
                    rc = self.proc.wait()
                if rc != 0:
                    break
                done_w += weight
                self.progress = done_w / self.weights
            self.ok = (rc == 0 and not self.cancelled)
            if not self.ok and not self.cancelled:
                try:
                    with open(self.log_path, encoding="utf-8", errors="replace") as f:
                        lines = [l for l in f.read().splitlines() if l.strip()]
                    self.error = "\n".join(lines[-12:])
                except OSError:
                    self.error = f"FFmpeg stopped with error code {rc}."
        except Exception as e:  # noqa
            self.error = str(e)
        finally:
            self.done = True

    def cancel(self):
        self.cancelled = True
        try:
            if self.proc and self.proc.poll() is None:
                self.proc.terminate()
        except Exception:
            pass


# --------------------------------------------------------------------------
# Speech
# --------------------------------------------------------------------------

class Speaker:
    """Speaks through the running screen reader (NVDA, JAWS, Narrator, SAPI)."""

    def __init__(self):
        self.out = None
        try:
            from accessible_output2.outputs.auto import Auto
            self.out = Auto()
        except Exception:
            self.out = None

    def speak(self, text, interrupt=True):
        if self.out:
            try:
                self.out.speak(text, interrupt=interrupt)
                return True
            except Exception:
                pass
        return False


# --------------------------------------------------------------------------
# Dialogs
# --------------------------------------------------------------------------

class FormDialog(wx.Dialog):
    """A simple labelled form. Each label is created just before its control so
    screen readers announce it. fields: list of dicts with keys
    key, label, kind (time|number|int|text|multiline|check|choice), value, choices, min, max."""

    def __init__(self, parent, title, fields, intro=None):
        super().__init__(parent, title=title, style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
        self.fields = fields
        self.controls = {}
        panel = self
        outer = wx.BoxSizer(wx.VERTICAL)
        if intro:
            st = wx.StaticText(panel, label=intro)
            st.Wrap(460)
            outer.Add(st, 0, wx.ALL, 10)
        grid = wx.FlexGridSizer(cols=2, vgap=8, hgap=10)
        grid.AddGrowableCol(1, 1)
        for f in fields:
            kind = f["kind"]
            if kind == "check":
                grid.Add((0, 0))
                ctrl = wx.CheckBox(panel, label=f["label"])
                ctrl.SetValue(bool(f.get("value")))
                grid.Add(ctrl, 0)
            else:
                grid.Add(wx.StaticText(panel, label=f["label"]), 0, wx.ALIGN_CENTER_VERTICAL)
                if kind == "choice":
                    ctrl = wx.Choice(panel, choices=f["choices"])
                    val = f.get("value")
                    if isinstance(val, int):
                        ctrl.SetSelection(val)
                    else:
                        idx = f["choices"].index(val) if val in f["choices"] else 0
                        ctrl.SetSelection(idx)
                    ctrl.SetName(f["label"])
                elif kind == "multiline":
                    ctrl = wx.TextCtrl(panel, value=str(f.get("value", "")),
                                       style=wx.TE_MULTILINE, size=(320, 90))
                    ctrl.SetName(f["label"])
                else:
                    v = f.get("value", "")
                    if kind == "time":
                        v = fmt_time(v) if v != "" else ""
                    elif kind == "number":
                        v = f"{float(v):g}"
                    ctrl = wx.TextCtrl(panel, value=str(v), size=(320, -1))
                    ctrl.SetName(f["label"])
                grid.Add(ctrl, 1, wx.EXPAND)
            self.controls[f["key"]] = ctrl
        outer.Add(grid, 1, wx.EXPAND | wx.ALL, 10)
        btns = self.CreateStdDialogButtonSizer(wx.OK | wx.CANCEL)
        outer.Add(btns, 0, wx.EXPAND | wx.ALL, 10)
        self.SetSizerAndFit(outer)
        self.Bind(wx.EVT_BUTTON, self.on_ok, id=wx.ID_OK)
        self.values = {}
        if fields:
            self.controls[fields[0]["key"]].SetFocus()
        self.CentreOnParent()

    def on_ok(self, evt):
        values = {}
        for f in self.fields:
            ctrl, kind = self.controls[f["key"]], f["kind"]
            try:
                if kind == "check":
                    values[f["key"]] = ctrl.GetValue()
                elif kind == "choice":
                    values[f["key"]] = f["choices"][ctrl.GetSelection()]
                elif kind in ("text", "multiline"):
                    values[f["key"]] = ctrl.GetValue()
                elif kind == "time":
                    values[f["key"]] = parse_time(ctrl.GetValue())
                elif kind == "number":
                    values[f["key"]] = float(ctrl.GetValue().replace(",", ".") or 0)
                elif kind == "int":
                    values[f["key"]] = int(float(ctrl.GetValue() or 0))
                lo, hi = f.get("min"), f.get("max")
                v = values[f["key"]]
                if lo is not None and v < lo or hi is not None and v > hi:
                    raise ValueError("out of range")
            except (ValueError, TypeError):
                hint = {"time": "Type a time such as 12.5, 1:05 or 1:05.5.",
                        "number": "Type a number such as 0, 1 or 2.5.",
                        "int": "Type a whole number."}.get(kind, "")
                rng = ""
                if f.get("min") is not None and f.get("max") is not None:
                    rng = f" It must be between {f['min']} and {f['max']}."
                wx.MessageBox(f"The value for '{f['label']}' is not valid. {hint}{rng}",
                              "Check this value", wx.OK | wx.ICON_WARNING, self)
                ctrl.SetFocus()
                return
        self.values = values
        self.EndModal(wx.ID_OK)


class ExportDialog(wx.Dialog):
    def __init__(self, parent, settings, default_path):
        super().__init__(parent, title="Export video")
        s = wx.BoxSizer(wx.VERTICAL)
        grid = wx.FlexGridSizer(cols=2, vgap=8, hgap=10)
        grid.AddGrowableCol(1, 1)
        grid.Add(wx.StaticText(self, label="Save video as:"), 0, wx.ALIGN_CENTER_VERTICAL)
        row = wx.BoxSizer(wx.HORIZONTAL)
        self.path = wx.TextCtrl(self, value=default_path, size=(360, -1))
        self.path.SetName("Save video as")
        browse = wx.Button(self, label="&Browse...")
        row.Add(self.path, 1, wx.EXPAND)
        row.Add(browse, 0, wx.LEFT, 6)
        grid.Add(row, 1, wx.EXPAND)
        grid.Add(wx.StaticText(self, label="Picture size:"), 0, wx.ALIGN_CENTER_VERTICAL)
        self.res = wx.Choice(self, choices=[r[0] for r in RESOLUTIONS])
        self.res.SetSelection(settings.get("resolution", 0))
        self.res.SetName("Picture size")
        grid.Add(self.res, 1, wx.EXPAND)
        grid.Add(wx.StaticText(self, label="Frames per second:"), 0, wx.ALIGN_CENTER_VERTICAL)
        self.fps = wx.Choice(self, choices=[str(f) for f in FRAME_RATES])
        fps = settings.get("fps", 30)
        self.fps.SetSelection(FRAME_RATES.index(fps) if fps in FRAME_RATES else 2)
        self.fps.SetName("Frames per second")
        grid.Add(self.fps, 1, wx.EXPAND)
        grid.Add(wx.StaticText(self, label="Quality:"), 0, wx.ALIGN_CENTER_VERTICAL)
        self.quality = wx.Choice(self, choices=[q[0] for q in QUALITIES])
        self.quality.SetSelection(settings.get("quality", 1))
        self.quality.SetName("Quality")
        grid.Add(self.quality, 1, wx.EXPAND)
        s.Add(grid, 1, wx.EXPAND | wx.ALL, 10)
        btns = wx.StdDialogButtonSizer()
        ok = wx.Button(self, wx.ID_OK, "&Export")
        ok.SetDefault()
        btns.AddButton(ok)
        btns.AddButton(wx.Button(self, wx.ID_CANCEL))
        btns.Realize()
        s.Add(btns, 0, wx.EXPAND | wx.ALL, 10)
        self.SetSizerAndFit(s)
        browse.Bind(wx.EVT_BUTTON, self.on_browse)
        self.Bind(wx.EVT_BUTTON, self.on_ok, id=wx.ID_OK)
        self.path.SetFocus()
        self.CentreOnParent()

    def on_browse(self, evt):
        cur = self.path.GetValue()
        with wx.FileDialog(self, "Save video as", defaultDir=os.path.dirname(cur),
                           defaultFile=os.path.basename(cur), wildcard="MP4 video (*.mp4)|*.mp4",
                           style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT) as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                p = dlg.GetPath()
                if not p.lower().endswith(".mp4"):
                    p += ".mp4"
                self.path.SetValue(p)
        self.path.SetFocus()

    def on_ok(self, evt):
        p = self.path.GetValue().strip()
        if not p:
            wx.MessageBox("Please choose where to save the video.", APP_NAME, wx.OK, self)
            self.path.SetFocus()
            return
        if not p.lower().endswith(".mp4"):
            p += ".mp4"
            self.path.SetValue(p)
        folder = os.path.dirname(p)
        if folder and not os.path.isdir(folder):
            wx.MessageBox("That folder does not exist.", APP_NAME, wx.OK | wx.ICON_WARNING, self)
            self.path.SetFocus()
            return
        self.EndModal(wx.ID_OK)

    def result(self):
        return {"path": self.path.GetValue().strip(), "resolution": self.res.GetSelection(),
                "fps": FRAME_RATES[self.fps.GetSelection()], "quality": self.quality.GetSelection()}


class RecordDialog(wx.Dialog):
    """Records narration from a microphone, optionally while the project plays."""

    def __init__(self, frame, mics, start_at):
        super().__init__(frame, title="Record narration")
        self.frame = frame
        self.proc = None
        self.out_path = None
        self.rec_started_at = None
        self.play_started_at = None
        self.result_item = None
        s = wx.BoxSizer(wx.VERTICAL)
        grid = wx.FlexGridSizer(cols=2, vgap=8, hgap=10)
        grid.Add(wx.StaticText(self, label="Microphone:"), 0, wx.ALIGN_CENTER_VERTICAL)
        self.mic = wx.Choice(self, choices=mics)
        self.mic.SetSelection(0)
        self.mic.SetName("Microphone")
        grid.Add(self.mic, 1, wx.EXPAND)
        grid.Add(wx.StaticText(self, label="Place narration at timeline time:"), 0,
                 wx.ALIGN_CENTER_VERTICAL)
        self.start = wx.TextCtrl(self, value=fmt_time(start_at))
        self.start.SetName("Place narration at timeline time")
        grid.Add(self.start, 1, wx.EXPAND)
        s.Add(grid, 0, wx.EXPAND | wx.ALL, 10)
        self.play_along = wx.CheckBox(self, label="&Play the project while I record (use headphones)")
        self.play_along.SetValue(True)
        s.Add(self.play_along, 0, wx.LEFT | wx.RIGHT, 10)
        row = wx.BoxSizer(wx.HORIZONTAL)
        self.btn_start = wx.Button(self, label="&Start recording")
        self.btn_stop = wx.Button(self, label="S&top recording")
        self.btn_close = wx.Button(self, wx.ID_CANCEL, "&Close")
        self.btn_stop.Disable()
        for b in (self.btn_start, self.btn_stop, self.btn_close):
            row.Add(b, 0, wx.ALL, 5)
        s.Add(row, 0, wx.ALL, 5)
        self.SetSizerAndFit(s)
        self.btn_start.Bind(wx.EVT_BUTTON, self.on_start)
        self.btn_stop.Bind(wx.EVT_BUTTON, self.on_stop)
        self.Bind(wx.EVT_CLOSE, self.on_close)
        self.btn_close.Bind(wx.EVT_BUTTON, self.on_close)
        self.mic.SetFocus()
        self.CentreOnParent()

    def on_start(self, evt):
        try:
            self.start_at = parse_time(self.start.GetValue())
        except ValueError:
            wx.MessageBox("Type a timeline time such as 0, 12.5 or 1:05.", APP_NAME, wx.OK, self)
            self.start.SetFocus()
            return
        if self.play_along.GetValue() and self.frame.project["clips"]:
            self.frame.ensure_preview(self._begin)
        else:
            self._begin(None)

    def _begin(self, preview_path):
        folder = os.path.join(os.path.expanduser("~"), "Documents", APP_NAME, "Narration")
        os.makedirs(folder, exist_ok=True)
        self.out_path = os.path.join(folder, time.strftime("narration_%Y%m%d_%H%M%S.wav"))
        mic = self.mic.GetStringSelection()
        args = [self.frame.ffmpeg, "-hide_banner", "-y", "-f", "dshow", "-i", f"audio={mic}",
                "-ac", "1", "-ar", "48000", self.out_path]
        try:
            self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL, **_popen_kwargs())
        except Exception as e:
            wx.MessageBox(f"Could not start recording: {e}", APP_NAME, wx.OK | wx.ICON_ERROR, self)
            return
        # Wait until audio is actually arriving, so playback lines up with the recording.
        deadline = time.time() + 4
        while time.time() < deadline:
            if os.path.exists(self.out_path) and os.path.getsize(self.out_path) > 4096:
                break
            if self.proc.poll() is not None:
                break
            time.sleep(0.03)
        if self.proc.poll() is not None:
            wx.MessageBox("The microphone could not be opened. Check that it is plugged in and "
                          "that Windows privacy settings allow desktop apps to use it.",
                          APP_NAME, wx.OK | wx.ICON_ERROR, self)
            self.proc = None
            return
        # About 4096 bytes of mono 16-bit 48 kHz audio is roughly 0.04 s; note the time now.
        self.rec_started_at = time.time()
        self.play_started_at = None
        self.btn_start.Disable()
        self.btn_stop.Enable()
        self.btn_stop.SetFocus()
        if preview_path:
            self.frame.last_play_started = None
            self.frame.play_preview(self.start_at)
            self.play_along_used = True
        else:
            self.play_along_used = False
        self.frame.say("Recording. Press Enter on Stop recording when you are done.")

    def on_stop(self, evt):
        if not self.proc:
            return
        try:
            self.proc.stdin.write(b"q")
            self.proc.stdin.flush()
        except Exception:
            pass
        try:
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.terminate()
        self.proc = None
        self.frame.stop_playback(silent=True)
        lead_in = 0.0
        started = self.frame.last_play_started if getattr(self, "play_along_used", False) else None
        if started and self.rec_started_at:
            # Trim the bit recorded before the video actually started playing.
            lead_in = max(0.0, started - self.rec_started_at)
        try:
            info = probe_media(self.frame.ffmpeg, self.out_path)
            item = make_audio_item(self.out_path, info, self.start_at)
            item["in"] = min(lead_in, max(0.0, info["duration"] - 0.1))
            self.result_item = item
            self.frame.say(f"Recorded {say_time(clip_len(item))}. Added to the audio track.")
            self.EndModal(wx.ID_OK)
        except Exception as e:
            wx.MessageBox(f"The recording could not be read: {e}", APP_NAME,
                          wx.OK | wx.ICON_ERROR, self)
            self.btn_start.Enable()
            self.btn_stop.Disable()

    def on_close(self, evt):
        if self.proc:
            self.on_stop(None)
            return
        self.EndModal(wx.ID_CANCEL)


# --------------------------------------------------------------------------
# Main window
# --------------------------------------------------------------------------

HELP_TEXT = f"""{APP_NAME} {APP_VERSION} - keyboard commands

The window has two lists. Tab moves between them.
  Video timeline: your clips, pictures and titles, played one after another.
  Audio track: music and narration that play on top of the video.

Adding things
  Ctrl+I        Import videos or pictures (sound-only files go to the audio track)
  Ctrl+Shift+I  Add music or a sound file to the audio track
  Ctrl+T        Add a title card (text on a coloured background)
  Ctrl+R        Record narration from your microphone

Listening and trimming (in either list)
  Space         Play or pause the selected item
  Escape        Stop
  Left / Right  Back or forward 1 second
  Shift+Left / Shift+Right   5 seconds
  Ctrl+Left / Ctrl+Right     a tenth of a second (fine adjust)
  [             Jump to the start of the item
  ]             Jump to 3 seconds before the end
  Comma / Period   Step one frame back or forward (pauses; says the exact time and frame)
  Shift+Space   Listen to 1 second from here, then come back to the same spot
  Ctrl+G        Go to an exact time you type, such as 7 or 0:07.250
  Ctrl+K        Remove a section in one step, for example from 7 to 9 seconds
  P             Say the exact position (time in the original file, frame number, timeline time)
  I             Set the start (in point) to the current position
  O             Set the end (out point) to the current position
  S             Split the clip in two at the current position
  D             Describe the selected item in full
  L             Say the total length of the project

Arranging
  Enter or Alt+Enter   Properties: exact times, volume, fades, caption text
  Delete        Remove
  Ctrl+Up / Ctrl+Down  Move the item earlier or later
  Ctrl+D        Duplicate
  Ctrl+X, Ctrl+C, Ctrl+V   Cut, copy, paste (pastes after the selected item)
  Ctrl+Z / Ctrl+Y      Undo / redo

Previewing and exporting
  F5            Preview the whole project from the selected clip
                (while previewing, Space pauses, arrows move, Escape ends the preview)
  Ctrl+F5       Preview from the very beginning
  G             While previewing: select the clip that is playing
  Ctrl+E        Export the finished video as MP4

Files
  Ctrl+N new project, Ctrl+O open, Ctrl+S save, Ctrl+Shift+S save as.

Times can be typed as seconds (75 or 75.5) or minutes and seconds (1:15.5),
down to the millisecond (0:07.033). While you work on a clip, positions are times in the
original video file, so 9 seconds stays 9 seconds even after you split.

Splitting example: to cut out 7 to 9 seconds, go to 7 and press S, go to 9 and press S,
then press Up Arrow to the middle part and press Delete. Or just press Ctrl+K and type 7 and 9.
"""


class MainFrame(wx.Frame):
    def __init__(self, ffmpeg, open_path=None):
        super().__init__(None, title=APP_NAME, size=(900, 650))
        self.ffmpeg = ffmpeg
        self.speaker = Speaker()
        self.project = new_project()
        self.path = None
        self.modified = False
        self.undo_stack, self.redo_stack = [], []
        self.clipboard = None  # ("clip"|"audio", item)
        self.tmpdir = tempfile.mkdtemp(prefix="ave_")
        self.preview_path, self.preview_hash = None, None
        self.ctx = None  # what the player is on: dict(kind, index, path, lo, hi)
        self.pending = None
        self.loaded_path = None
        self.last_list = "clip"
        self.job = None
        self._last_spoken_pct = -1
        self.last_play_started = None
        self._load_path = None
        self.snippet = None  # (return_to, stop_at) while a short listen plays

        panel = wx.Panel(self)
        vs = wx.BoxSizer(wx.VERTICAL)
        vs.Add(wx.StaticText(panel, label="&Video timeline:"), 0, wx.LEFT | wx.TOP, 8)
        self.clip_list = wx.ListBox(panel, style=wx.LB_SINGLE)
        self.clip_list.SetName("Video timeline")
        vs.Add(self.clip_list, 3, wx.EXPAND | wx.ALL, 8)
        vs.Add(wx.StaticText(panel, label="&Audio track (music and narration):"), 0, wx.LEFT, 8)
        self.audio_list = wx.ListBox(panel, style=wx.LB_SINGLE)
        self.audio_list.SetName("Audio track")
        vs.Add(self.audio_list, 2, wx.EXPAND | wx.ALL, 8)
        self.player = None
        try:
            backend = wx.media.MEDIABACKEND_WMP10 if os.name == "nt" else ""
            self.player = wx.media.MediaCtrl(panel, size=(320, 180), szBackend=backend)
            self.player.SetName("Preview player")
            vs.Add(self.player, 0, wx.ALL | wx.ALIGN_CENTER_HORIZONTAL, 8)
            self.player.Bind(wx.media.EVT_MEDIA_LOADED, self.on_media_loaded)
            self.player.Bind(wx.media.EVT_MEDIA_FINISHED, self.on_media_finished)
        except Exception:
            self.player = None
        panel.SetSizer(vs)
        self.CreateStatusBar()

        for lst in (self.clip_list, self.audio_list):
            lst.Bind(wx.EVT_KEY_DOWN, self.on_list_key)
            lst.Bind(wx.EVT_LISTBOX, self.on_list_select)
            lst.Bind(wx.EVT_SET_FOCUS, self.on_list_focus)
            lst.Bind(wx.EVT_LISTBOX_DCLICK, lambda e: self.edit_item())

        self.build_menus()
        self.timer = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, self.on_timer, self.timer)
        self.timer.Start(100)
        self.Bind(wx.EVT_CLOSE, self.on_close)

        self.refresh_lists()
        if open_path:
            self.load_project(open_path)
        self.clip_list.SetFocus()
        if not self.player:
            wx.CallLater(800, lambda: wx.MessageBox(
                "The preview player could not start, so playback is not available. "
                "You can still edit and export.", APP_NAME, wx.OK | wx.ICON_WARNING, self))

    # ----- menus -------------------------------------------------------
    def build_menus(self):
        mb = wx.MenuBar()

        def add(menu, label, handler, help_text=""):
            item = menu.Append(wx.ID_ANY, label, help_text)
            self.Bind(wx.EVT_MENU, handler, item)
            return item

        m = wx.Menu()
        add(m, "&New project\tCtrl+N", lambda e: self.new_project())
        add(m, "&Open project...\tCtrl+O", lambda e: self.open_project())
        add(m, "&Save project\tCtrl+S", lambda e: self.save_project())
        add(m, "Save project &as...\tCtrl+Shift+S", lambda e: self.save_project(as_new=True))
        m.AppendSeparator()
        add(m, "&Export video...\tCtrl+E", lambda e: self.export_video())
        m.AppendSeparator()
        add(m, "E&xit\tAlt+F4", lambda e: self.Close())
        mb.Append(m, "&File")

        m = wx.Menu()
        add(m, "&Undo\tCtrl+Z", lambda e: self.undo())
        add(m, "&Redo\tCtrl+Y", lambda e: self.redo())
        m.AppendSeparator()
        add(m, "Cu&t\tCtrl+X", lambda e: self.cut_item())
        add(m, "&Copy\tCtrl+C", lambda e: self.copy_item())
        add(m, "&Paste\tCtrl+V", lambda e: self.paste_item())
        add(m, "D&uplicate\tCtrl+D", lambda e: self.duplicate_item())
        add(m, "&Delete\tDel", lambda e: self.delete_item())
        m.AppendSeparator()
        add(m, "Move &earlier\tCtrl+Up", lambda e: self.move_item(-1))
        add(m, "Move &later\tCtrl+Down", lambda e: self.move_item(1))
        m.AppendSeparator()
        add(m, "Propert&ies...\tAlt+Enter", lambda e: self.edit_item())
        mb.Append(m, "&Edit")

        m = wx.Menu()
        add(m, "&Import videos or pictures...\tCtrl+I", lambda e: self.import_media())
        add(m, "Add &music or sound to audio track...\tCtrl+Shift+I", lambda e: self.import_audio())
        add(m, "Add &title card...\tCtrl+T", lambda e: self.add_title())
        rec = add(m, "&Record narration...\tCtrl+R", lambda e: self.record_narration())
        rec.Enable(os.name == "nt")
        mb.Append(m, "&Add")

        m = wx.Menu()
        add(m, "&Play or pause (Space)", lambda e: self.toggle_play())
        add(m, "&Stop (Escape)", lambda e: self.stop_playback())
        add(m, "Say p&osition (P)", lambda e: self.speak_position())
        add(m, "Set &in point here (I)", lambda e: self.mark_in())
        add(m, "Set o&ut point here (O)", lambda e: self.mark_out())
        add(m, "Spli&t clip here (S)", lambda e: self.split_clip())
        add(m, "Step one frame back (comma)", lambda e: self.step_frame(self.last_list, -1))
        add(m, "Step one frame forward (period)", lambda e: self.step_frame(self.last_list, 1))
        add(m, "Listen to 1 second from here (Shift+Space)", lambda e: self.play_snippet(self.last_list))
        add(m, "&Go to exact time...\tCtrl+G", lambda e: self.go_to_time())
        add(m, "&Remove a section (for example 7 to 9 seconds)...\tCtrl+K", lambda e: self.remove_section())
        m.AppendSeparator()
        add(m, "Preview project from selected &clip\tF5", lambda e: self.preview_from_selected())
        add(m, "Preview project from &beginning\tCtrl+F5", lambda e: self.preview_from(0.0))
        add(m, "Say project &length (L)", lambda e: self.speak_length())
        mb.Append(m, "&Playback")

        m = wx.Menu()
        add(m, "&Keyboard commands\tF1", lambda e: self.show_help())
        add(m, "&About", lambda e: wx.MessageBox(
            f"{APP_NAME} {APP_VERSION}\nA screen-reader-friendly video editor.\n"
            f"Uses FFmpeg at:\n{self.ffmpeg}", "About", wx.OK, self))
        mb.Append(m, "&Help")
        self.SetMenuBar(mb)

    # ----- speech ----------------------------------------------------
    def say(self, text, interrupt=True):
        self.SetStatusText(text)
        self.speaker.speak(text, interrupt)

    # ----- lists -----------------------------------------------------
    def describe_clip(self, i, c, start, full=False):
        L = clip_len(c)
        if c["type"] == "video":
            name = os.path.basename(c["path"])
            text = f"{i + 1}. {name}, {say_time(L)}, at {fmt_time(start)}"
            fi = fmt_time if all(abs(x * 10 - round(x * 10)) < 0.01 for x in (c["in"], c["out"])) else fmt_precise
            text += f", source {fi(c['in'])} to {fi(c['out'])}"
        elif c["type"] == "image":
            text = f"{i + 1}. Picture {os.path.basename(c['path'])}, {say_time(L)}, at {fmt_time(start)}"
        else:
            first = (c.get("text") or "").strip().splitlines()
            first = first[0] if first else "(no text)"
            text = f"{i + 1}. Title: {first}, {say_time(L)}, at {fmt_time(start)}"
        extras = []
        if c["type"] == "video":
            if not c.get("has_audio"):
                extras.append("no sound")
            elif c.get("mute"):
                extras.append("muted")
            elif int(c.get("volume", 100)) != 100:
                extras.append(f"volume {c['volume']}%")
        if c.get("fade_in"):
            extras.append(f"fade in {c['fade_in']:g}s")
        if c.get("fade_out"):
            extras.append(f"fade out {c['fade_out']:g}s")
        if c.get("caption", "").strip() and c["type"] != "title":
            extras.append(f"caption: {c['caption'].strip()}" if full else "caption")
        if full and c["type"] == "title":
            extras.append(f"{c.get('size', 'Large')} {c.get('fg', 'White')} text on "
                          f"{c.get('bg', 'Black')}")
            extras.append("full text: " + (c.get("text") or "").replace("\n", " / "))
        if full and c.get("path"):
            extras.append(f"file {c['path']}")
        if extras:
            text += ", " + ", ".join(extras)
        return text

    def describe_audio(self, j, a, full=False):
        L = clip_len(a)
        text = f"{j + 1}. {os.path.basename(a['path'])}, starts at {fmt_time(a['start'])}"
        if a.get("loop"):
            text += ", loops until the video ends"
        else:
            text += f", {say_time(L)}"
        extras = []
        if int(a.get("volume", 100)) != 100:
            extras.append(f"volume {a['volume']}%")
        if a.get("fade_in"):
            extras.append(f"fade in {a['fade_in']:g}s")
        if a.get("fade_out"):
            extras.append(f"fade out {a['fade_out']:g}s")
        if full:
            extras.append(f"source {fmt_time(a['in'])} to {fmt_time(a['out'])}")
            extras.append(f"file {a['path']}")
        if extras:
            text += ", " + ", ".join(extras)
        return text

    def refresh_lists(self, clip_sel=None, audio_sel=None):
        if clip_sel is None:
            clip_sel = self.clip_list.GetSelection()
        if audio_sel is None:
            audio_sel = self.audio_list.GetSelection()
        clips = self.project["clips"]
        if clips:
            starts = clip_starts(self.project)
            self.clip_list.Set([self.describe_clip(i, c, starts[i]) for i, c in enumerate(clips)])
            self.clip_list.SetSelection(max(0, min(clip_sel, len(clips) - 1)))
        else:
            self.clip_list.Set(["Empty. Press Ctrl+I to import videos or pictures, or Ctrl+T for a title."])
            self.clip_list.SetSelection(0)
        aud = self.project["audio"]
        if aud:
            self.audio_list.Set([self.describe_audio(j, a) for j, a in enumerate(aud)])
            self.audio_list.SetSelection(max(0, min(audio_sel, len(aud) - 1)))
        else:
            self.audio_list.Set(["Empty. Press Ctrl+Shift+I to add music, or Ctrl+R to record narration."])
            self.audio_list.SetSelection(0)
        self.update_title()

    def update_title(self):
        name = os.path.basename(self.path) if self.path else "Untitled"
        star = "*" if self.modified else ""
        self.SetTitle(f"{star}{name} - {APP_NAME}")
        self.SetStatusText(f"{len(self.project['clips'])} clips, total length "
                           f"{fmt_time(project_length(self.project))}")

    def on_list_focus(self, evt):
        self.last_list = "audio" if evt.GetEventObject() is self.audio_list else "clip"
        evt.Skip()

    def on_list_select(self, evt):
        kind = "audio" if evt.GetEventObject() is self.audio_list else "clip"
        if self.ctx and self.ctx["kind"] == kind and self.ctx["index"] != evt.GetSelection():
            self.pause_player()
            self.ctx = None
        evt.Skip()

    def items(self, kind):
        return self.project["clips"] if kind == "clip" else self.project["audio"]

    def selected(self, kind=None):
        """Returns (kind, index) or (kind, None) if the list is empty."""
        kind = kind or self.last_list
        lst = self.clip_list if kind == "clip" else self.audio_list
        idx = lst.GetSelection()
        if not self.items(kind) or idx == wx.NOT_FOUND:
            return kind, None
        return kind, idx

    # ----- undo ------------------------------------------------------
    def snapshot(self):
        self.undo_stack.append(json.dumps(self.project))
        if len(self.undo_stack) > 200:
            self.undo_stack.pop(0)
        self.redo_stack.clear()
        self.modified = True

    def undo(self):
        if not self.undo_stack:
            self.say("Nothing to undo.")
            return
        self.redo_stack.append(json.dumps(self.project))
        self.project = json.loads(self.undo_stack.pop())
        self.modified = True
        self.ctx = None
        self.pause_player()
        self.refresh_lists()
        self.say("Undone.")

    def redo(self):
        if not self.redo_stack:
            self.say("Nothing to redo.")
            return
        self.undo_stack.append(json.dumps(self.project))
        self.project = json.loads(self.redo_stack.pop())
        self.modified = True
        self.ctx = None
        self.pause_player()
        self.refresh_lists()
        self.say("Redone.")

    # ----- keyboard ----------------------------------------------------
    def on_list_key(self, evt):
        lst = evt.GetEventObject()
        kind = "audio" if lst is self.audio_list else "clip"
        self.last_list = kind
        key = evt.GetKeyCode()
        ctrl, shift, alt = evt.ControlDown(), evt.ShiftDown(), evt.AltDown()
        if alt:
            evt.Skip()
            return
        if key == wx.WXK_SPACE and shift and not ctrl:
            self.play_snippet(kind)
            return
        if key == wx.WXK_SPACE and not ctrl:
            self.toggle_play(kind)
            return
        if key in (44, 46, wx.WXK_NUMPAD_DECIMAL) and not ctrl:  # comma / period
            self.step_frame(kind, -1 if key == 44 else 1)
            return
        if key == wx.WXK_ESCAPE:
            self.stop_playback()
            return
        if key in (wx.WXK_LEFT, wx.WXK_RIGHT):
            step = 0.1 if ctrl else (5.0 if shift else 1.0)
            self.nudge(kind, -step if key == wx.WXK_LEFT else step)
            return
        if key in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER) and not ctrl:
            self.edit_item(kind)
            return
        if not ctrl and 32 < key < 127:
            ch = chr(key).upper()
            handlers = {"I": self.mark_in, "O": self.mark_out, "P": self.speak_position,
                        "S": self.split_clip, "D": self.describe_selected,
                        "L": self.speak_length, "G": self.go_to_playing_clip,
                        "[": self.jump_start, "]": self.jump_end}
            if key == 91:
                ch = "["
            elif key == 93:
                ch = "]"
            if ch in handlers:
                handlers[ch]()
                return
        evt.Skip()

    # ----- player ------------------------------------------------------
    def player_ready(self):
        if not self.player:
            self.say("The preview player is not available on this computer.")
            return False
        return True

    def is_playing(self):
        return bool(self.player) and self.player.GetState() == wx.media.MEDIASTATE_PLAYING

    def pause_player(self):
        if self.player and self.is_playing():
            self.player.Pause()

    def player_pos(self):
        if not self.player or not self.ctx:
            return 0.0
        if self.pending or self.loaded_path != self.ctx["path"]:
            return self.pending[0] if self.pending else self.ctx["lo"]
        return max(0.0, self.player.Tell() / 1000.0)

    def load_ctx(self, ctx, seek_to, play):
        self.ctx = ctx
        if self.loaded_path == ctx["path"] and not self.pending:
            self.player.Seek(int(seek_to * 1000))
            if play:
                self.player.Play()
                self.last_play_started = time.time()
            return
        self.pending = (seek_to, play)
        self.loaded_path = None
        self._load_path = ctx["path"]
        if not self.player.Load(ctx["path"]):
            self.pending = None
            self.say("This file could not be opened by the Windows preview player. "
                     "It may still export fine.")
            return

    def on_media_loaded(self, evt):
        self.loaded_path = getattr(self, "_load_path", None)
        if self.pending:
            seek_to, play = self.pending
            self.pending = None
            self.player.Seek(int(seek_to * 1000))
            if play:
                self.player.Play()
                self.last_play_started = time.time()

    def on_media_finished(self, evt):
        if self.ctx and self.ctx["kind"] == "preview":
            self.say("End of preview.")

    def on_timer(self, evt):
        if self.job is not None:
            return
        if self.snippet and self.ctx and self.is_playing():
            if self.player.Tell() / 1000.0 >= self.snippet[1]:
                self.player.Pause()
                self.player.Seek(int(self.snippet[0] * 1000))
                self.snippet = None
                return
        if self.ctx and self.is_playing() and self.ctx.get("hi") is not None:
            pos = self.player.Tell() / 1000.0
            if pos >= self.ctx["hi"] - 0.03:
                self.player.Pause()
                self.player.Seek(int(self.ctx["hi"] * 1000))
                self.say("End.")

    def ctx_for(self, kind, idx):
        if kind == "clip":
            c = self.project["clips"][idx]
            if c["type"] != "video":
                return None
            return {"kind": "clip", "index": idx, "path": c["path"], "lo": c["in"], "hi": c["out"]}
        a = self.project["audio"][idx]
        hi = a.get("source_duration", a["out"]) if a.get("loop") else a["out"]
        return {"kind": "audio", "index": idx, "path": a["path"], "lo": a["in"], "hi": hi}

    def ensure_ctx(self, kind=None):
        """Makes sure the player is on the selected item. Returns True if it already was."""
        kind, idx = self.selected(kind)
        if idx is None:
            self.say("The list is empty.")
            return None
        if self.ctx and self.ctx["kind"] == "preview":
            return True
        if self.ctx and self.ctx["kind"] == kind and self.ctx["index"] == idx:
            return True
        ctx = self.ctx_for(kind, idx)
        if ctx is None:
            c = self.project["clips"][idx]
            what = "a picture" if c["type"] == "image" else "a title card"
            self.say(f"This is {what} with no sound to play. It lasts {say_time(clip_len(c))}. "
                     "Press Enter to change how long it shows.")
            return None
        return ctx

    def toggle_play(self, kind=None):
        if not self.player_ready():
            return
        r = self.ensure_ctx(kind)
        if r is None:
            return
        if r is True:
            if self.is_playing():
                self.player.Pause()
                self.say("Paused at " + self.position_text(short=True))
            else:
                pos = self.player_pos()
                if self.ctx.get("hi") is not None and pos >= self.ctx["hi"] - 0.05:
                    pos = self.ctx["lo"]
                self.load_ctx(self.ctx, pos, True)
            return
        self.load_ctx(r, r["lo"], True)

    def stop_playback(self, silent=False):
        if self.player:
            self.player.Stop()
        if self.ctx:
            self.ctx = None
        self.pending = None
        if not silent:
            self.say("Stopped.")

    def nudge(self, kind, delta):
        if not self.player_ready():
            return
        r = self.ensure_ctx(kind)
        if r is None:
            return
        if r is not True:
            self.load_ctx(r, r["lo"] + max(0, delta), False)
            self.say(self.position_text(short=True, override=r["lo"] + max(0, delta)))
            return
        pos = self.player_pos() + delta
        lo, hi = self.ctx["lo"], self.ctx.get("hi")
        pos = max(lo, pos)
        if hi is not None:
            pos = min(pos, hi)
        playing = self.is_playing()
        self.player.Seek(int(pos * 1000))
        if not playing:
            self.say(self.position_text(short=True, override=pos))

    def jump_start(self):
        if not self.player_ready():
            return
        r = self.ensure_ctx()
        if r is None:
            return
        ctx = self.ctx if r is True else r
        self.load_ctx(ctx, ctx["lo"], self.is_playing())
        self.say("Start.")

    def jump_end(self):
        if not self.player_ready():
            return
        r = self.ensure_ctx()
        if r is None:
            return
        ctx = self.ctx if r is True else r
        hi = ctx.get("hi") or ctx["lo"]
        self.load_ctx(ctx, max(ctx["lo"], hi - 3), True)
        self.say("3 seconds before the end.")

    def frame_length(self, kind):
        if kind == "clip" and self.ctx and self.ctx["kind"] == "clip":
            fps = self.project["clips"][self.ctx["index"]].get("fps", 30.0) or 30.0
            return 1.0 / fps
        return 0.05

    def step_frame(self, kind, direction):
        """Moves exactly one frame (or 50 ms for sound) and pauses."""
        if not self.player_ready():
            return
        r = self.ensure_ctx(kind)
        if r is None:
            return
        if r is not True:
            self.load_ctx(r, r["lo"], False)
            self.say(f"Ready at {say_precise(r['lo'])}. Press period to step forward.")
            return
        if self.ctx["kind"] == "preview":
            step = 1 / 30.0
        else:
            step = self.frame_length(self.ctx["kind"])
        self.pause_player()
        pos = self.player_pos() + direction * step
        lo, hi = self.ctx["lo"], self.ctx.get("hi")
        pos = max(lo, pos if hi is None else min(pos, hi))
        # snap to the frame grid so repeated steps don't drift
        pos = round(pos / step) * step
        self.player.Seek(int(round(pos * 1000)))
        self._precise_pos = pos
        if self.ctx["kind"] == "clip":
            fps = 1.0 / step
            self.say(f"{say_precise(pos)}, frame {int(round(pos * fps))}")
        else:
            self.say(say_precise(pos))

    def play_snippet(self, kind):
        """Plays 1 second from the current spot, then goes back to it."""
        if not self.player_ready():
            return
        r = self.ensure_ctx(kind)
        if r is None:
            return
        ctx = self.ctx if r is True else r
        pos = self.player_pos() if r is True else ctx["lo"]
        end = pos + 1.0
        if ctx.get("hi") is not None:
            end = min(end, ctx["hi"])
        self.snippet = (pos, end)
        self.load_ctx(ctx, pos, True)

    def go_to_time(self):
        kind, idx = self.selected()
        if idx is None:
            self.say("The list is empty.")
            return
        if not self.player_ready():
            return
        r = self.ensure_ctx(kind)
        if r is None:
            return
        ctx = self.ctx if r is True else r
        if ctx["kind"] == "preview":
            label = "Go to timeline time (seconds or m:ss.sss):"
        else:
            label = "Go to this time in the original file (seconds or m:ss.sss):"
        cur = self.player_pos() if r is True else ctx["lo"]
        dlg = FormDialog(self, "Go to time", [{"key": "t", "label": label, "kind": "time",
                                               "value": cur}])
        dlg.controls["t"].SetValue(fmt_precise(cur))
        dlg.controls["t"].SelectAll()
        ok = dlg.ShowModal() == wx.ID_OK
        t = dlg.values.get("t") if ok else None
        dlg.Destroy()
        self.focus_list(kind)
        if t is None:
            return
        lo, hi = ctx["lo"], ctx.get("hi")
        if t < lo - 0.0005 or (hi is not None and t > hi + 0.0005):
            self.say(f"That time is outside this item, which runs from {say_precise(lo)} to "
                     f"{say_precise(hi if hi is not None else lo)}.")
            return
        self.pause_player()
        self.load_ctx(ctx, t, False)
        self.say(f"At {say_precise(t)}. Press S to split here, or Shift+Space to listen.")

    def remove_section(self):
        """Cuts out a stretch of a clip (for example 7 to 9 seconds) in one step."""
        kind, idx = self.selected()
        if idx is None:
            self.say("The list is empty.")
            return
        items = self.items(kind)
        item = items[idx]
        if kind == "clip" and item["type"] != "video":
            self.say("Remove section works on video clips and sounds. For pictures and titles, "
                     "press Enter to change how long they show.")
            return
        self.pause_player()
        start_default = item["in"]
        if self.ctx and self.ctx["kind"] == kind and self.ctx["index"] == idx:
            start_default = self.player_pos()
        fields = [
            {"key": "a", "label": "Remove from (time in the original file):", "kind": "time",
             "value": start_default},
            {"key": "b", "label": "Remove up to (time in the original file):", "kind": "time",
             "value": min(item["out"], start_default + 1)},
        ]
        intro = (f"This item uses the original file from {fmt_precise(item['in'])} to "
                 f"{fmt_precise(item['out'])}. Type the stretch to cut out. "
                 "Times like 7, 9.5 or 1:07.250 all work.")
        dlg = FormDialog(self, "Remove a section", fields, intro)
        for k in ("a", "b"):
            dlg.controls[k].SetValue(fmt_precise(fields[0 if k == "a" else 1]["value"]))
        ok = dlg.ShowModal() == wx.ID_OK
        v = dlg.values if ok else None
        dlg.Destroy()
        self.focus_list(kind)
        if not v:
            return
        a, b = max(v["a"], item["in"]), min(v["b"], item["out"])
        if b - a < 0.001:
            self.say("The end must be after the start, and inside this item.")
            return
        if a <= item["in"] + 0.001 and b >= item["out"] - 0.001:
            self.say("That is the whole item. Press Delete if you want to remove all of it.")
            return
        self.snapshot()
        self.ctx = None
        if a <= item["in"] + 0.001:
            item["in"] = round(b, 3)
            msg = f"Removed the start. Item {idx + 1} now begins at {fmt_precise(b)}."
            sel = idx
        elif b >= item["out"] - 0.001:
            item["out"] = round(a, 3)
            msg = f"Removed the end. Item {idx + 1} now ends at {fmt_precise(a)}."
            sel = idx
        else:
            second = copy.deepcopy(item)
            item["out"] = round(a, 3)
            second["in"] = round(b, 3)
            item["fade_out"] = 0.0
            second["fade_in"] = 0.0
            if kind == "audio":
                item["loop"] = second["loop"] = False
                second["start"] = round(item["start"] + clip_len(item), 3)
            items.insert(idx + 1, second)
            msg = (f"Removed {fmt_precise(a)} to {fmt_precise(b)}. Item {idx + 1} is now "
                   f"{say_time(clip_len(item))}, and item {idx + 2} is {say_time(clip_len(second))}.")
            sel = idx + 1
        if kind == "clip":
            self.refresh_lists(clip_sel=sel)
        else:
            self.refresh_lists(audio_sel=sel)
        self.say(msg)

    def position_text(self, short=False, override=None):
        if not self.ctx:
            return "Nothing is playing."
        pos = self.player_pos() if override is None else override
        if self.ctx["kind"] == "preview":
            total = project_length(self.project)
            clip_no = self.clip_at(pos)
            extra = f", clip {clip_no + 1}" if clip_no is not None else ""
            return f"{say_time(pos)} of {say_time(total)}{extra}"
        into = pos - self.ctx["lo"]
        if short:
            return say_time(pos)
        if self.ctx["kind"] == "clip":
            start = clip_starts(self.project)[self.ctx["index"]]
            c = self.project["clips"][self.ctx["index"]]
            frame = int(round(pos * c.get("fps", 30.0)))
            return (f"{say_precise(pos)} in the video file, frame {frame}. "
                    f"{say_time(into)} into this clip. Timeline {fmt_time(start + into)}.")
        a = self.project["audio"][self.ctx["index"]]
        return (f"{say_precise(pos)} in the sound file. {say_time(into)} into this item. "
                f"Timeline {fmt_time(a['start'] + into)}.")

    def speak_position(self):
        self.say(self.position_text())

    def clip_at(self, t):
        starts = clip_starts(self.project)
        for i, s in enumerate(starts):
            if s <= t < s + clip_len(self.project["clips"][i]):
                return i
        return None

    def go_to_playing_clip(self):
        if not self.ctx or self.ctx["kind"] != "preview":
            self.say("G works while a project preview is playing.")
            return
        i = self.clip_at(self.player_pos())
        if i is None:
            return
        self.player.Pause()
        self.ctx = None
        self.clip_list.SetSelection(i)
        self.clip_list.SetFocus()
        self.say(self.clip_list.GetString(i))

    # ----- trimming ----------------------------------------------------
    def need_ctx_on_selection(self):
        kind, idx = self.selected()
        if idx is None:
            self.say("The list is empty.")
            return None
        if not self.ctx or self.ctx["kind"] != kind or self.ctx["index"] != idx:
            if self.ctx and self.ctx["kind"] == "preview":
                self.say("This works on single clips. Press G to select the clip "
                         "that is playing, then play it with Space.")
            else:
                self.say("Play the item with Space first, then press this key at the right moment.")
            return None
        return kind, idx

    def mark_in(self):
        r = self.need_ctx_on_selection()
        if not r:
            return
        kind, idx = r
        item = self.items(kind)[idx]
        pos = self.player_pos()
        if pos >= item["out"] - 0.1:
            self.say("That is at or after the end point. Move back first.")
            return
        self.snapshot()
        item["in"] = round(pos, 3)
        self.ctx["lo"] = item["in"]
        self.refresh_lists()
        self.say(f"Start set at {say_precise(pos)}. Now {say_time(clip_len(item))} long.")

    def mark_out(self):
        r = self.need_ctx_on_selection()
        if not r:
            return
        kind, idx = r
        item = self.items(kind)[idx]
        pos = self.player_pos()
        if pos <= item["in"] + 0.1:
            self.say("That is at or before the start point. Move forward first.")
            return
        self.snapshot()
        item["out"] = round(pos, 3)
        if kind == "audio" and item.get("loop"):
            item["loop"] = False
        self.ctx["hi"] = item["out"]
        self.pause_player()
        self.refresh_lists()
        self.say(f"End set at {say_precise(pos)}. Now {say_time(clip_len(item))} long.")

    def split_clip(self):
        r = self.need_ctx_on_selection()
        if not r:
            return
        kind, idx = r
        items = self.items(kind)
        item = items[idx]
        pos = self.player_pos()
        if not (item["in"] + 0.1 < pos < item["out"] - 0.1):
            self.say("Move a little further from the start or end before splitting.")
            return
        self.snapshot()
        second = copy.deepcopy(item)
        item["out"] = round(pos, 3)
        second["in"] = round(pos, 3)
        item["fade_out"] = 0.0
        second["fade_in"] = 0.0
        if kind == "audio":
            if item.get("loop"):
                item["loop"] = second["loop"] = False
            second["start"] = round(item["start"] + clip_len(item), 3)
        items.insert(idx + 1, second)
        self.pause_player()
        self.ctx = self.ctx_for(kind, idx + 1)
        if kind == "clip":
            self.refresh_lists(clip_sel=idx + 1)
        else:
            self.refresh_lists(audio_sel=idx + 1)
        self.say(f"Split at {say_precise(pos)}. Item {idx + 1} is {say_time(clip_len(item))}. Now on item {idx + 2}, "
                 f"{say_time(clip_len(second))}. Press Space to keep playing.")

    # ----- preview -----------------------------------------------------
    def project_hash(self):
        data = json.dumps([self.project["clips"], self.project["audio"]], sort_keys=True)
        return hashlib.md5(data.encode("utf-8")).hexdigest()

    def ensure_preview(self, on_ready):
        if not self.project["clips"]:
            self.say("Add some clips first.")
            return
        h = self.project_hash()
        if self.preview_path and self.preview_hash == h and os.path.exists(self.preview_path):
            on_ready(self.preview_path)
            return
        out = os.path.join(self.tmpdir, f"preview_{int(time.time())}.mp4")
        w, h_ = output_size(self.project, self.project["export"].get("resolution", 0))
        scale = 480 / max(1, min(w, h_))
        pw, ph = even(w * scale), even(h_ * scale)

        def done(ok):
            if ok:
                if self.preview_path and os.path.exists(self.preview_path):
                    try:
                        os.remove(self.preview_path)
                    except OSError:
                        pass
                self.preview_path, self.preview_hash = out, h
                on_ready(out)

        self.run_render(out, pw, ph, 30, 30, "ultrafast", "Making a preview", done, quiet=True)

    def play_preview(self, start):
        if not self.player_ready():
            return
        total = project_length(self.project)
        ctx = {"kind": "preview", "index": -1, "path": self.preview_path, "lo": 0.0, "hi": None}
        if self.loaded_path == self.preview_path:
            self.ctx = ctx
            self.player.Seek(int(start * 1000))
            self.player.Play()
            self.last_play_started = time.time()
        else:
            self.load_ctx(ctx, min(start, max(0, total - 0.1)), True)

    def preview_from(self, start):
        self.ensure_preview(lambda p: self.play_preview(start))

    def preview_from_selected(self):
        kind, idx = self.selected("clip")
        start = clip_starts(self.project)[idx] if idx is not None else 0.0
        self.preview_from(start)

    # ----- rendering ---------------------------------------------------
    def render_png(self, kind, clip, W, H):
        name = f"{kind}_{hashlib.md5(json.dumps(clip, sort_keys=True).encode()).hexdigest()}_{W}x{H}.png"
        path = os.path.join(self.tmpdir, name)
        if os.path.exists(path):
            return path
        img = wx.Image(W, H)
        img.InitAlpha()
        if kind == "caption":
            img.SetAlpha(bytearray(W * H))  # fully transparent
        gc = wx.GraphicsContext.Create(img)
        if gc is None:
            if kind == "caption":
                return None
            raise RuntimeError("Could not draw the title.")
        if kind == "title":
            gc.SetPen(wx.TRANSPARENT_PEN)
            gc.SetBrush(wx.Brush(wx.Colour(colour_hex(clip.get("bg", "Black")))))
            gc.DrawRectangle(0, 0, W, H)
            frac = dict(TITLE_SIZES).get(clip.get("size", "Large"), 0.12)
            text = clip.get("text", "")
            colour = wx.Colour(colour_hex(clip.get("fg", "White")))
        else:
            frac = 0.055
            text = clip.get("caption", "")
            colour = wx.Colour(255, 255, 255)
        px = max(10, int(min(W, H) * frac))
        try:
            font = wx.Font(wx.FontInfo(wx.Size(0, px)).Bold().FaceName("Segoe UI"))
        except Exception:
            font = wx.Font(int(px * 0.75), wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD)
        gc.SetFont(font, colour)
        max_w = W * 0.88
        lines = []
        for para in text.splitlines() or [""]:
            words, cur = para.split(), ""
            for w in words:
                trial = (cur + " " + w).strip()
                if gc.GetTextExtent(trial)[0] <= max_w or not cur:
                    cur = trial
                else:
                    lines.append(cur)
                    cur = w
            lines.append(cur)
        line_h = gc.GetTextExtent("Ag")[1] * 1.15
        block_h = line_h * len(lines)
        if kind == "title":
            y = (H - block_h) / 2
        else:
            pos = clip.get("caption_pos", "Bottom")
            margin = H * 0.06
            y = {"Top": margin, "Middle": (H - block_h) / 2}.get(pos, H - margin - block_h)
            widest = max([gc.GetTextExtent(l)[0] for l in lines] + [1])
            pad = px * 0.4
            gc.SetPen(wx.TRANSPARENT_PEN)
            gc.SetBrush(wx.Brush(wx.Colour(0, 0, 0, 165)))
            gc.DrawRoundedRectangle((W - widest) / 2 - pad, y - pad / 2, widest + 2 * pad,
                                    block_h + pad, pad / 2)
        for line in lines:
            tw = gc.GetTextExtent(line)[0]
            gc.DrawText(line, (W - tw) / 2, y)
            y += line_h
        del gc
        img.SaveFile(path, wx.BITMAP_TYPE_PNG)
        return path

    def run_render(self, out_path, w, h, fps, crf, preset, label, on_done, quiet=False):
        if self.job is not None:
            self.say("Already working on a video. Please wait.")
            return
        self.pause_player()
        if self.player and self.loaded_path == out_path:
            self.player.Stop()
        work = tempfile.mkdtemp(prefix="render_", dir=self.tmpdir)
        try:
            with wx.BusyCursor():
                steps, total, temps = plan_render(self.ffmpeg, self.project, out_path, w, h, fps,
                                                  crf, preset, self.render_png, work)
        except Exception as e:
            shutil.rmtree(work, ignore_errors=True)
            wx.MessageBox(str(e), APP_NAME, wx.OK | wx.ICON_WARNING, self)
            return
        log = os.path.join(self.tmpdir, "ffmpeg_log.txt")
        self.job = RenderJob(steps, log)
        self._render_work = work
        self.job.start()
        self._last_spoken_pct = -1
        dlg = wx.ProgressDialog(label, f"{label}, 0 percent", 100, self,
                                wx.PD_APP_MODAL | wx.PD_CAN_ABORT | wx.PD_ELAPSED_TIME |
                                wx.PD_ESTIMATED_TIME | wx.PD_REMAINING_TIME)
        self.say(f"{label}. Press Escape to cancel.")
        while not self.job.done:
            pct = int(self.job.progress * 100)
            part = f", {self.job.label}" if self.job.label else ""
            keep_going, _ = dlg.Update(min(pct, 99), f"{label}, {pct} percent{part}")
            if not keep_going:
                self.job.cancel()
            if not quiet and pct // 10 != self._last_spoken_pct // 10 and pct > 0:
                self._last_spoken_pct = pct
                self.speaker.speak(f"{pct} percent", interrupt=False)
            wx.MilliSleep(150)
            wx.GetApp().Yield(True)
        dlg.Destroy()
        job, self.job = self.job, None
        shutil.rmtree(getattr(self, "_render_work", ""), ignore_errors=True)
        if job.cancelled:
            self.say("Cancelled.")
            try:
                os.remove(out_path)
            except OSError:
                pass
            on_done(False)
            return
        if not job.ok:
            dlg = wx.MessageDialog(self, "FFmpeg reported a problem. Details:\n\n" + job.error,
                                   "Export failed", wx.OK | wx.ICON_ERROR)
            dlg.ShowModal()
            dlg.Destroy()
            on_done(False)
            return
        on_done(True)

    def export_video(self):
        if not self.project["clips"]:
            self.say("The video timeline is empty.")
            return
        settings = self.project["export"]
        default = settings.get("last_path") or ""
        if not default:
            base = os.path.splitext(os.path.basename(self.path))[0] if self.path else "My video"
            folder = os.path.join(os.path.expanduser("~"), "Videos")
            if not os.path.isdir(folder):
                folder = os.path.expanduser("~")
            default = os.path.join(folder, base + ".mp4")
        dlg = ExportDialog(self, settings, default)
        if dlg.ShowModal() != wx.ID_OK:
            dlg.Destroy()
            return
        r = dlg.result()
        dlg.Destroy()
        settings.update({"resolution": r["resolution"], "fps": r["fps"],
                         "quality": r["quality"], "last_path": r["path"]})
        self.modified = True
        w, h = output_size(self.project, r["resolution"])
        crf = QUALITIES[r["quality"]][1]
        out = r["path"]

        def done(ok):
            if ok:
                self.say(f"Export finished. Saved as {os.path.basename(out)}.")
                if wx.MessageBox(f"Your video is ready:\n{out}\n\nOpen the folder that contains it?",
                                 "Export finished", wx.YES_NO | wx.ICON_INFORMATION, self) == wx.YES:
                    if os.name == "nt":
                        subprocess.Popen(["explorer", "/select,", out])
        self.run_render(out, w, h, r["fps"], crf, "veryfast", "Exporting video", done)

    # ----- adding --------------------------------------------------
    def insert_index(self, kind):
        k, idx = self.selected(kind)
        return len(self.items(kind)) if idx is None else idx + 1

    def import_media(self):
        wildcard = ("Videos and pictures|*.mp4;*.mov;*.m4v;*.mkv;*.avi;*.wmv;*.webm;*.mts;*.m2ts;"
                    "*.3gp;*.mpg;*.mpeg;*.png;*.jpg;*.jpeg;*.bmp;*.gif;*.webp;*.tif;*.tiff;*.heic|"
                    "All files|*.*")
        with wx.FileDialog(self, "Import videos or pictures", wildcard=wildcard,
                           style=wx.FD_OPEN | wx.FD_MULTIPLE | wx.FD_FILE_MUST_EXIST) as dlg:
            if dlg.ShowModal() != wx.ID_OK:
                return
            paths = dlg.GetPaths()
        self.add_files(paths)

    def add_files(self, paths):
        added_v, added_a, failed = 0, 0, []
        pos = self.insert_index("clip")
        snap = False
        with wx.BusyCursor():
            for p in paths:
                try:
                    info = probe_media(self.ffmpeg, p)
                except Exception as e:
                    failed.append(f"{os.path.basename(p)}: {e}")
                    continue
                if not snap:
                    self.snapshot()
                    snap = True
                if info["is_image"]:
                    self.project["clips"].insert(pos, make_image_clip(p, info))
                    pos += 1
                    added_v += 1
                elif info["has_video"]:
                    self.project["clips"].insert(pos, make_video_clip(p, info))
                    pos += 1
                    added_v += 1
                else:
                    self.project["audio"].append(make_audio_item(p, info, self.next_audio_start()))
                    added_a += 1
        self.refresh_lists(clip_sel=pos - 1 if added_v else None,
                           audio_sel=len(self.project["audio"]) - 1 if added_a else None)
        msg = []
        if added_v:
            msg.append(f"Added {added_v} item{'s' if added_v != 1 else ''} to the video timeline.")
        if added_a:
            msg.append(f"Added {added_a} sound file{'s' if added_a != 1 else ''} to the audio track.")
        if msg:
            self.say(" ".join(msg) + f" Project is now {say_time(project_length(self.project))}.")
        if failed:
            wx.MessageBox("These files could not be added:\n\n" + "\n".join(failed),
                          APP_NAME, wx.OK | wx.ICON_WARNING, self)

    def next_audio_start(self):
        if not self.project["audio"]:
            return 0.0
        return max(a["start"] + clip_len(a) for a in self.project["audio"] if not a.get("loop")) \
            if any(not a.get("loop") for a in self.project["audio"]) else 0.0

    def import_audio(self):
        wildcard = ("Sound files|*.mp3;*.wav;*.m4a;*.aac;*.flac;*.ogg;*.opus;*.wma;*.mp4;*.mov;*.mkv|"
                    "All files|*.*")
        with wx.FileDialog(self, "Add music or sound", wildcard=wildcard,
                           style=wx.FD_OPEN | wx.FD_MULTIPLE | wx.FD_FILE_MUST_EXIST) as dlg:
            if dlg.ShowModal() != wx.ID_OK:
                return
            paths = dlg.GetPaths()
        failed, added = [], 0
        with wx.BusyCursor():
            for p in paths:
                try:
                    info = probe_media(self.ffmpeg, p)
                    if not info["has_audio"]:
                        raise ValueError("this file has no sound")
                except Exception as e:
                    failed.append(f"{os.path.basename(p)}: {e}")
                    continue
                if not added:
                    self.snapshot()
                self.project["audio"].append(make_audio_item(p, info, self.next_audio_start()))
                added += 1
        if added:
            self.refresh_lists(audio_sel=len(self.project["audio"]) - 1)
            self.audio_list.SetFocus()
            a = self.project["audio"][-1]
            self.say(f"Added to the audio track, starting at {fmt_time(a['start'])}. "
                     "Press Enter to change start time, volume or looping.")
        if failed:
            wx.MessageBox("These files could not be added:\n\n" + "\n".join(failed),
                          APP_NAME, wx.OK | wx.ICON_WARNING, self)

    def title_fields(self, c):
        return [
            {"key": "text", "label": "Title text (Enter makes a new line):", "kind": "multiline",
             "value": c.get("text", "")},
            {"key": "duration", "label": "Show for (seconds or m:ss):", "kind": "time",
             "value": clip_len(c)},
            {"key": "size", "label": "Text size:", "kind": "choice",
             "choices": [s[0] for s in TITLE_SIZES], "value": c.get("size", "Large")},
            {"key": "fg", "label": "Text colour:", "kind": "choice",
             "choices": [n for n, _ in COLOURS], "value": c.get("fg", "White")},
            {"key": "bg", "label": "Background colour:", "kind": "choice",
             "choices": [n for n, _ in COLOURS], "value": c.get("bg", "Black")},
            {"key": "fade_in", "label": "Fade in from black (seconds):", "kind": "number",
             "value": c.get("fade_in", 0), "min": 0, "max": 30},
            {"key": "fade_out", "label": "Fade out to black (seconds):", "kind": "number",
             "value": c.get("fade_out", 0), "min": 0, "max": 30},
        ]

    def add_title(self):
        c = make_title_clip("")
        c["fade_in"] = c["fade_out"] = 0.5
        dlg = FormDialog(self, "Add title card", self.title_fields(c))
        if dlg.ShowModal() == wx.ID_OK:
            v = dlg.values
            if v["duration"] < 0.1:
                v["duration"] = 0.1
            self.snapshot()
            c.update({k: v[k] for k in ("text", "size", "fg", "bg", "fade_in", "fade_out")})
            c["out"] = v["duration"]
            pos = self.insert_index("clip")
            self.project["clips"].insert(pos, c)
            self.refresh_lists(clip_sel=pos)
            self.clip_list.SetFocus()
            self.say(f"Title added as clip {pos + 1}.")
        dlg.Destroy()

    def record_narration(self):
        mics = list_microphones(self.ffmpeg)
        if not mics:
            wx.MessageBox("No microphone was found. Plug one in, and check Windows Settings, "
                          "Privacy and security, Microphone, and allow desktop apps.",
                          APP_NAME, wx.OK | wx.ICON_WARNING, self)
            return
        start = 0.0
        if self.ctx and self.ctx["kind"] == "clip":
            start = clip_starts(self.project)[self.ctx["index"]] + self.player_pos() - self.ctx["lo"]
        elif self.ctx and self.ctx["kind"] == "preview":
            start = self.player_pos()
        else:
            k, idx = self.selected("clip")
            if idx is not None:
                start = clip_starts(self.project)[idx]
        self.pause_player()
        dlg = RecordDialog(self, mics, start)
        if dlg.ShowModal() == wx.ID_OK and dlg.result_item:
            self.snapshot()
            self.project["audio"].append(dlg.result_item)
            self.refresh_lists(audio_sel=len(self.project["audio"]) - 1)
            self.audio_list.SetFocus()
        dlg.Destroy()

    # ----- editing -------------------------------------------------
    def edit_item(self, kind=None):
        kind, idx = self.selected(kind)
        if idx is None:
            self.say("The list is empty.")
            return
        item = self.items(kind)[idx]
        self.pause_player()
        if kind == "audio":
            fields = [
                {"key": "start", "label": "Starts at timeline time:", "kind": "time", "value": item["start"]},
                {"key": "in", "label": "Start from this point in the sound file:", "kind": "time",
                 "value": item["in"]},
                {"key": "out", "label": "End at this point in the sound file:", "kind": "time",
                 "value": item["out"]},
                {"key": "volume", "label": "Volume percent (100 is normal, 0 to 400):", "kind": "int",
                 "value": item.get("volume", 100), "min": 0, "max": 400},
                {"key": "fade_in", "label": "Fade in (seconds):", "kind": "number",
                 "value": item.get("fade_in", 0), "min": 0, "max": 60},
                {"key": "fade_out", "label": "Fade out (seconds):", "kind": "number",
                 "value": item.get("fade_out", 0), "min": 0, "max": 60},
                {"key": "loop", "label": "Loop the whole file until the video ends", "kind": "check",
                 "value": item.get("loop", False)},
            ]
            title = f"Sound {idx + 1} properties"
            intro = f"The sound file is {say_time(item.get('source_duration', item['out']))} long."
        elif item["type"] == "video":
            fields = [
                {"key": "in", "label": "Start from (time in the source video):", "kind": "time", "value": item["in"]},
                {"key": "out", "label": "End at (time in the source video):", "kind": "time", "value": item["out"]},
                {"key": "volume", "label": "Volume percent (100 is normal, 0 to 400):", "kind": "int",
                 "value": item.get("volume", 100), "min": 0, "max": 400},
                {"key": "mute", "label": "Mute this clip's own sound", "kind": "check",
                 "value": item.get("mute", False)},
                {"key": "fade_in", "label": "Fade in from black (seconds):", "kind": "number",
                 "value": item.get("fade_in", 0), "min": 0, "max": 30},
                {"key": "fade_out", "label": "Fade out to black (seconds):", "kind": "number",
                 "value": item.get("fade_out", 0), "min": 0, "max": 30},
                {"key": "caption", "label": "Caption text shown over the clip (leave empty for none):",
                 "kind": "text", "value": item.get("caption", "")},
                {"key": "caption_pos", "label": "Caption position:", "kind": "choice",
                 "choices": CAPTION_POSITIONS, "value": item.get("caption_pos", "Bottom")},
            ]
            title = f"Clip {idx + 1} properties"
            intro = (f"{os.path.basename(item['path'])}. The whole source video is "
                     f"{say_time(item.get('source_duration', item['out']))} long.")
        elif item["type"] == "image":
            fields = [
                {"key": "duration", "label": "Show for (seconds or m:ss):", "kind": "time",
                 "value": clip_len(item)},
                {"key": "fade_in", "label": "Fade in from black (seconds):", "kind": "number",
                 "value": item.get("fade_in", 0), "min": 0, "max": 30},
                {"key": "fade_out", "label": "Fade out to black (seconds):", "kind": "number",
                 "value": item.get("fade_out", 0), "min": 0, "max": 30},
                {"key": "caption", "label": "Caption text shown over the picture (leave empty for none):",
                 "kind": "text", "value": item.get("caption", "")},
                {"key": "caption_pos", "label": "Caption position:", "kind": "choice",
                 "choices": CAPTION_POSITIONS, "value": item.get("caption_pos", "Bottom")},
            ]
            title = f"Picture {idx + 1} properties"
            intro = os.path.basename(item["path"])
        else:
            fields = self.title_fields(item)
            title = f"Title {idx + 1} properties"
            intro = None
        dlg = FormDialog(self, title, fields, intro)
        if dlg.ShowModal() != wx.ID_OK:
            dlg.Destroy()
            self.focus_list(kind)
            return
        v = dlg.values
        dlg.Destroy()
        if "in" in v:
            src = item.get("source_duration", 10 ** 9)
            if v["out"] > src + 0.05:
                v["out"] = src
            if v["out"] - v["in"] < 0.1:
                wx.MessageBox("The end must be after the start.", APP_NAME, wx.OK | wx.ICON_WARNING, self)
                self.focus_list(kind)
                return
        self.snapshot()
        if "duration" in v:
            item["in"], item["out"] = 0.0, max(0.1, v.pop("duration"))
        item.update(v)
        if self.ctx and self.ctx["kind"] == kind and self.ctx["index"] == idx:
            self.ctx = None
        if kind == "clip":
            self.refresh_lists(clip_sel=idx)
        else:
            self.refresh_lists(audio_sel=idx)
        self.focus_list(kind)
        self.say("Updated. " + (self.describe_audio(idx, item) if kind == "audio"
                                else self.describe_clip(idx, item, clip_starts(self.project)[idx])))

    def focus_list(self, kind):
        (self.clip_list if kind == "clip" else self.audio_list).SetFocus()

    def delete_item(self, kind=None, cut=False):
        kind, idx = self.selected(kind)
        if idx is None:
            self.say("The list is empty.")
            return
        self.stop_playback(silent=True)
        self.snapshot()
        item = self.items(kind).pop(idx)
        if kind == "clip":
            self.refresh_lists(clip_sel=idx)
        else:
            self.refresh_lists(audio_sel=idx)
        what = os.path.basename(item["path"]) if item.get("path") else "Title"
        self.say(f"{'Cut' if cut else 'Deleted'} {what}.")

    def copy_item(self):
        kind, idx = self.selected()
        if idx is None:
            self.say("Nothing to copy.")
            return
        self.clipboard = (kind, copy.deepcopy(self.items(kind)[idx]))
        self.say("Copied.")

    def cut_item(self):
        kind, idx = self.selected()
        if idx is None:
            self.say("Nothing to cut.")
            return
        self.clipboard = (kind, copy.deepcopy(self.items(kind)[idx]))
        self.delete_item(kind, cut=True)

    def paste_item(self):
        if not self.clipboard:
            self.say("The clipboard is empty.")
            return
        ckind, item = self.clipboard
        kind = self.last_list
        if ckind != kind:
            self.say("That was copied from the other list. Move to the "
                     f"{'video timeline' if ckind == 'clip' else 'audio track'} to paste it.")
            return
        self.snapshot()
        pos = self.insert_index(kind)
        self.items(kind).insert(pos, copy.deepcopy(item))
        if kind == "clip":
            self.refresh_lists(clip_sel=pos)
        else:
            self.refresh_lists(audio_sel=pos)
        self.say(f"Pasted as item {pos + 1}.")

    def duplicate_item(self):
        kind, idx = self.selected()
        if idx is None:
            self.say("Nothing to duplicate.")
            return
        self.snapshot()
        items = self.items(kind)
        items.insert(idx + 1, copy.deepcopy(items[idx]))
        if kind == "clip":
            self.refresh_lists(clip_sel=idx + 1)
        else:
            self.refresh_lists(audio_sel=idx + 1)
        self.say(f"Duplicated. Now on item {idx + 2}.")

    def move_item(self, delta):
        kind, idx = self.selected()
        if idx is None:
            return
        items = self.items(kind)
        new = idx + delta
        if not 0 <= new < len(items):
            self.say("Already at the " + ("top." if delta < 0 else "bottom."))
            return
        self.stop_playback(silent=True)
        self.snapshot()
        items[idx], items[new] = items[new], items[idx]
        if kind == "clip":
            self.refresh_lists(clip_sel=new)
            self.say(f"Moved to position {new + 1}. Now starts at "
                     f"{fmt_time(clip_starts(self.project)[new])}.")
        else:
            self.refresh_lists(audio_sel=new)
            self.say(f"Moved to position {new + 1}. List order only; use Enter to change "
                     "when it plays.")

    def describe_selected(self):
        kind, idx = self.selected()
        if idx is None:
            self.say("The list is empty.")
            return
        if kind == "clip":
            self.say(self.describe_clip(idx, self.project["clips"][idx],
                                        clip_starts(self.project)[idx], full=True))
        else:
            self.say(self.describe_audio(idx, self.project["audio"][idx], full=True))

    def speak_length(self):
        p = self.project
        self.say(f"Project length {say_time(project_length(p))}. {len(p['clips'])} items on the "
                 f"video timeline, {len(p['audio'])} on the audio track.")

    def show_help(self):
        dlg = wx.Dialog(self, title="Keyboard commands", size=(640, 560),
                        style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
        s = wx.BoxSizer(wx.VERTICAL)
        txt = wx.TextCtrl(dlg, value=HELP_TEXT, style=wx.TE_MULTILINE | wx.TE_READONLY)
        txt.SetName("Keyboard commands")
        s.Add(txt, 1, wx.EXPAND | wx.ALL, 8)
        btn = wx.Button(dlg, wx.ID_CANCEL, "&Close")
        s.Add(btn, 0, wx.ALIGN_RIGHT | wx.ALL, 8)
        dlg.SetSizer(s)
        txt.SetFocus()
        txt.SetInsertionPoint(0)
        dlg.ShowModal()
        dlg.Destroy()

    # ----- files ---------------------------------------------------
    def confirm_discard(self):
        if not self.modified:
            return True
        r = wx.MessageBox("Save changes to this project first?", APP_NAME,
                          wx.YES_NO | wx.CANCEL | wx.ICON_QUESTION, self)
        if r == wx.CANCEL:
            return False
        if r == wx.YES:
            return self.save_project()
        return True

    def new_project(self):
        if not self.confirm_discard():
            return
        self.stop_playback(silent=True)
        self.project = new_project()
        self.path = None
        self.modified = False
        self.undo_stack.clear()
        self.redo_stack.clear()
        self.refresh_lists(0, 0)
        self.say("New project.")

    def open_project(self):
        if not self.confirm_discard():
            return
        with wx.FileDialog(self, "Open project", wildcard=f"Video projects (*{PROJECT_EXT})|*{PROJECT_EXT}",
                           style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST) as dlg:
            if dlg.ShowModal() != wx.ID_OK:
                return
            self.load_project(dlg.GetPath())

    def load_project(self, path):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            proj = new_project()
            proj.update(data)
            proj["export"] = {**new_project()["export"], **data.get("export", {})}
        except Exception as e:
            wx.MessageBox(f"Could not open the project: {e}", APP_NAME, wx.OK | wx.ICON_ERROR, self)
            return
        self.stop_playback(silent=True)
        self.project, self.path, self.modified = proj, path, False
        self.undo_stack.clear()
        self.redo_stack.clear()
        self.refresh_lists(0, 0)
        missing = [it["path"] for it in proj["clips"] + proj["audio"]
                   if it.get("path") and not os.path.exists(it["path"])]
        self.say(f"Opened {os.path.basename(path)}. {len(proj['clips'])} clips, "
                 f"{say_time(project_length(proj))}.")
        if missing:
            wx.MessageBox("These files used by the project could not be found:\n\n" +
                          "\n".join(missing[:15]), APP_NAME, wx.OK | wx.ICON_WARNING, self)

    def save_project(self, as_new=False):
        path = self.path
        if as_new or not path:
            with wx.FileDialog(self, "Save project", wildcard=f"Video projects (*{PROJECT_EXT})|*{PROJECT_EXT}",
                               defaultFile="My video project" + PROJECT_EXT,
                               style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT) as dlg:
                if dlg.ShowModal() != wx.ID_OK:
                    return False
                path = dlg.GetPath()
                if not path.lower().endswith(PROJECT_EXT):
                    path += PROJECT_EXT
        try:
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.project, f, indent=2)
            os.replace(tmp, path)
        except Exception as e:
            wx.MessageBox(f"Could not save: {e}", APP_NAME, wx.OK | wx.ICON_ERROR, self)
            return False
        self.path, self.modified = path, False
        self.update_title()
        self.say(f"Saved {os.path.basename(path)}.")
        return True

    def on_close(self, evt):
        if self.job is not None:
            self.say("Please wait for the export to finish or cancel it first.")
            evt.Veto()
            return
        if evt.CanVeto() and not self.confirm_discard():
            evt.Veto()
            return
        self.timer.Stop()
        if self.player:
            self.player.Stop()
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        self.Destroy()


def main():
    app = wx.App()
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        wx.MessageBox("FFmpeg was not found. Install it with 'pip install imageio-ffmpeg', or put "
                      "ffmpeg.exe in the same folder as this program.", APP_NAME,
                      wx.OK | wx.ICON_ERROR)
        return
    open_path = sys.argv[1] if len(sys.argv) > 1 and os.path.isfile(sys.argv[1]) else None
    frame = MainFrame(ffmpeg, open_path)
    frame.Show()
    app.MainLoop()


if __name__ == "__main__":
    main()
