"""Turn a project into an ffmpeg command and run it.

The layering matches the browser preview: the video track (later clips on
top) over black, then text overlays; all audio-bearing clips are mixed, and
the music track is ducked while voiceover clips play.
"""
import functools
import os
import re
import subprocess
import tempfile

from . import oscompat, textimg

SR = 48000
DUCK_RAMP = 0.3
PRE_ROLL = 10.0   # seconds read before a video clip's in-point (see build)


class RenderError(Exception):
    pass


def _f(x):
    return f"{x:.4f}"


def _window(clip, t0, t1):
    """Part of the clip inside [t0, t1): (start, skip, duration) relative to t0, or None."""
    s, e = clip["start"], clip["start"] + clip["duration"]
    a, b = max(s, t0), min(e, t1)
    if b - a <= 1e-4:
        return None
    return a - t0, a - s, b - a


def _fades(c, skip, rel, fade, extra, setpts="setpts", fps=None):
    """Fade filters for a clip, possibly cut so it starts `skip` s into the clip.

    Timestamps are first set to the clip's own time (so a fade that is already
    under way is at the right level), then shifted to `rel` on the output.
    For video (fps given, time base 1/fps) offsets are whole frames: a
    fractional offset like 14.6333/TB gets truncated to the frame before, which
    shifts the clip one frame early and leaves a black frame at its end.
    """
    def off(x):
        return str(round(x * fps)) if fps else f"{_f(x)}/TB"
    out = f",{setpts}=PTS-STARTPTS+{off(skip)}"
    if c.get("fadeIn"):
        out += f",{fade}=t=in:st=0:d={_f(c['fadeIn'])}{extra}"
    if c.get("fadeOut"):
        out += f",{fade}=t=out:st={_f(max(0, c['duration'] - c['fadeOut']))}:d={_f(c['fadeOut'])}{extra}"
    return out + f",{setpts}=PTS-STARTPTS+{off(rel)}"


def voice_intervals(data):
    voice = next(t for t in data["tracks"] if t["id"] == "voice")
    if voice["muted"]:
        return []
    return [(c["start"], c["start"] + c["duration"]) for c in voice["clips"] if c.get("mediaId")]


def duck_expr(intervals, level, t0=0.0):
    if not intervals:
        return None
    r = DUCK_RAMP
    terms = []
    for a, b in intervals:
        a, b = a - t0, b - t0
        terms.append(f"min(clip((t-{_f(a - r)})/{r},0,1),clip(({_f(b + r)}-t)/{r},0,1))")
    m = terms[0]
    for term in terms[1:]:
        m = f"max({m},{term})"
    return f"1-{1 - level:.3f}*{m}"


def build(project, out, t0=0.0, t1=None, still=False):
    """Return the ffmpeg argument list. With still=True, output one JPEG frame at t0."""
    data = project.data
    W, H, fps = data["width"], data["height"], data["fps"]
    total_end = project.duration()
    if t1 is None:
        t1 = total_end
    if still:
        t1 = t0 + 1.0 / fps
    T = t1 - t0
    if T <= 0:
        raise RenderError("the timeline is empty")
    media = data["media"]
    tracks = {t["id"]: t for t in data["tracks"]}
    text_dir = project.subdir("cache")

    args = ["ffmpeg", "-y", "-v", "error", "-nostdin"]
    filters = [f"color=c=black:s={W}x{H}:r={fps}:d={_f(T)},format=yuv420p[base]"]
    audio = []
    n_in = 0
    vlast = "base"

    def enable(rel, dur):
        # Frames [rel, rel+dur), with half a frame of slack against rounding.
        h = 0.5 / fps
        return f"between(t,{_f(rel - h)},{_f(rel + dur - h)})"

    def add_input(extra):
        nonlocal n_in
        args.extend(extra)
        n_in += 1
        return n_in - 1

    # Video track.
    for c in tracks["video"]["clips"]:
        w = _window(c, t0, t1)
        m = media.get(c.get("mediaId"))
        if not w or not m:
            continue
        rel, skip, dur = w
        if m["kind"] == "image":
            k = add_input(["-loop", "1", "-framerate", str(fps), "-t", _f(dur), "-i", m["path"]])
        else:
            # Screen recordings stop writing frames when nothing on screen changes, so
            # the video can end before the file does. Start reading a little early and
            # hold the last frame, so a clip in that tail shows the final frame, not black.
            pos = c["in"] + skip
            pre = min(pos, PRE_ROLL)
            k = add_input(["-ss", _f(pos - pre), "-t", _f(pre + dur), "-i", m["path"]])
        chain = (f"[{k}:v]scale={W}:{H}:force_original_aspect_ratio=decrease,"
                 f"pad={W}:{H}:-1:-1:color=black,setsar=1,fps={fps},settb=1/{fps},format=yuv420p")
        if m["kind"] == "video":
            chain += (f",setpts=PTS-STARTPTS,tpad=stop_mode=clone:stop_duration={_f(pre + dur)}"
                      f",trim=start={_f(pre)}:duration={_f(dur)}")
        chain += _fades(c, skip, rel, "fade", "", fps=fps)
        chain += f"[v{k}]"
        filters.append(chain)
        filters.append(f"[{vlast}][v{k}]overlay=eof_action=pass:enable='{enable(rel, dur)}'[o{k}]")
        vlast = f"o{k}"
        if m.get("hasAudio") and m["kind"] == "video" and not tracks["video"]["muted"] and not still:
            ka = add_input(["-ss", _f(c["in"] + skip), "-t", _f(dur), "-i", m["path"]])
            audio.append((ka, c, rel, skip, dur, tracks["video"]))

    # Text overlays.
    if not tracks["text"]["muted"]:
        for c in tracks["text"]["clips"]:
            w = _window(c, t0, t1)
            if not w:
                continue
            rel, skip, dur = w
            png, iw, ih = textimg.render(c, W, H, text_dir)
            x, y = textimg.position(c, iw, ih, W, H)
            k = add_input(["-loop", "1", "-framerate", str(fps), "-t", _f(dur), "-i", png])
            chain = f"[{k}:v]format=rgba,fps={fps},settb=1/{fps}"
            chain += _fades(c, skip, rel, "fade", ":alpha=1", fps=fps)
            chain += f"[t{k}]"
            filters.append(chain)
            filters.append(f"[{vlast}][t{k}]overlay=x={x}:y={y}:eof_action=pass:"
                           f"enable='{enable(rel, dur)}'[o{k}]")
            vlast = f"o{k}"

    if still:
        graph = ";".join(filters)
        return _finish(args, graph, f"[{vlast}]", None, out, still=True)

    # Audio tracks.
    for tid in ("voice", "audio", "music"):
        t = tracks[tid]
        if t["muted"]:
            continue
        for c in t["clips"]:
            w = _window(c, t0, t1)
            m = media.get(c.get("mediaId"))
            if not w or not m or not m.get("hasAudio", True):
                continue
            rel, skip, dur = w
            k = add_input(["-ss", _f(c.get("in", 0) + skip), "-t", _f(dur), "-i", m["path"]])
            audio.append((k, c, rel, skip, dur, t))

    duck = None
    music = tracks["music"]
    if music.get("duck"):
        duck = duck_expr(voice_intervals(data), music.get("duckLevel", 0.35), t0)

    filters.append(f"anullsrc=r={SR}:cl=stereo,atrim=0:{_f(T)}[abase]")
    labels = ["[abase]"]
    for k, c, rel, skip, dur, t in audio:
        vol = c.get("volume", 1.0) * t.get("volume", 1.0)
        chain = f"[{k}:a]aresample={SR},aformat=sample_fmts=fltp:channel_layouts=stereo,volume={vol:.4f}"
        chain += _fades(c, skip, 0, "afade", "", "asetpts")
        chain += f",adelay={int(round(rel * 1000))}:all=1"
        if t["id"] == "music" and duck:
            chain += f",volume='{duck}':eval=frame"
        chain += f"[a{k}]"
        filters.append(chain)
        labels.append(f"[a{k}]")
    filters.append(f"{''.join(labels)}amix=inputs={len(labels)}:normalize=0:duration=first:dropout_transition=0,"
                   f"alimiter=limit=0.97:level=0[aout]")
    graph = ";".join(filters)
    return _finish(args, graph, f"[{vlast}]", "[aout]", out, T=T)


@functools.lru_cache(maxsize=None)
def _graph_option():
    """The option that reads the filter graph from a file; ffmpeg 7 renamed it."""
    out = subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True, encoding="utf-8",
                         errors="replace").stdout
    m = re.match(r"ffmpeg version n?(\d+)\.", out)
    return "-filter_complex_script" if m and int(m[1]) < 7 else "-/filter_complex"


def _finish(args, graph, vlabel, alabel, out, still=False, T=None):
    fd, script = tempfile.mkstemp(prefix="tm_graph_", suffix=".txt")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(graph)
    args += [_graph_option(), script, "-map", vlabel]
    if still:
        args += ["-frames:v", "1", "-q:v", "3", out]
    else:
        args += ["-map", alabel, "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p",
                 "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "-t", _f(T),
                 "-progress", "pipe:1", "-nostats", out]
    return args, script


def run(project, out, on_progress=None, cancel=None, t0=0.0, t1=None):
    args, script = build(project, out, t0, t1)
    total = (t1 if t1 is not None else project.duration()) - t0
    tmp_out = out + ".part.mp4"
    args[-1] = tmp_out
    try:
        proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
        if cancel is not None:
            cancel.append(proc)
        for line in proc.stdout:
            if line.startswith("out_time_us=") and on_progress:
                try:
                    on_progress(min(1.0, int(line.split("=")[1]) / 1e6 / total))
                except ValueError:
                    pass
        err = proc.stderr.read()
        code = proc.wait()
        if code != 0:
            if os.path.exists(tmp_out):
                oscompat.remove(tmp_out)
            raise RenderError("cancelled" if code < 0 or getattr(proc, "cancelled", False) else (err.strip()[-600:] or "ffmpeg failed"))
        oscompat.replace(tmp_out, out)
        return out
    finally:
        oscompat.remove(script)


def still(project, t, out):
    args, script = build(project, out, t0=t, still=True)
    try:
        p = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if p.returncode != 0:
            raise RenderError(p.stderr.strip()[-600:] or "ffmpeg failed")
        return out
    finally:
        oscompat.remove(script)
