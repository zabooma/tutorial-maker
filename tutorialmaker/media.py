"""Media files: probing, preview proxies, waveform peaks and thumbnail strips."""
import array
import hashlib
import json
import math
import os
import subprocess

from . import oscompat

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
PEAKS_PER_SEC = 50
THUMB_H = 54


class MediaError(Exception):
    pass


def media_id_for(path):
    st = os.stat(path)
    h = hashlib.sha1(f"{os.path.abspath(path)}|{st.st_size}|{int(st.st_mtime)}".encode()).hexdigest()
    return "m_" + h[:10]


def probe(path):
    """Return a media entry for a file (without id)."""
    path = os.path.abspath(os.path.expanduser(path))
    if not os.path.isfile(path):
        raise MediaError(f"file not found: {path}")
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path],
            capture_output=True, text=True, encoding="utf-8", errors="replace", check=True).stdout
    except subprocess.CalledProcessError as e:
        raise MediaError(f"ffprobe could not read {os.path.basename(path)}: {e.stderr.strip()[:200]}")
    info = json.loads(out)
    streams = info.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video"
              and not s.get("disposition", {}).get("attached_pic")), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    ext = os.path.splitext(path)[1].lower()
    dur = float(info.get("format", {}).get("duration") or 0)
    entry = {"path": path, "name": os.path.basename(path), "hasAudio": a is not None}
    if v and (ext in IMAGE_EXT or dur == 0):
        entry.update(kind="image", duration=0.0, width=v.get("width"), height=v.get("height"), hasAudio=False)
    elif v:
        fps = v.get("avg_frame_rate", "0/1").split("/")
        entry.update(kind="video", duration=round(dur, 4), width=v.get("width"), height=v.get("height"),
                     codec=v.get("codec_name"),
                     fps=round(float(fps[0]) / float(fps[1]), 3) if len(fps) == 2 and float(fps[1]) else None)
    elif a:
        entry.update(kind="audio", duration=round(dur, 4))
    else:
        raise MediaError(f"{os.path.basename(path)} has no audio or video")
    if entry["kind"] != "image" and entry["duration"] <= 0:
        raise MediaError(f"could not tell how long {os.path.basename(path)} is")
    return entry


def cache_paths(cache_dir, media_id):
    return {
        "proxy": os.path.join(cache_dir, f"{media_id}.proxy.mp4"),
        "peaks": os.path.join(cache_dir, f"{media_id}.peaks.json"),
        "thumbs": os.path.join(cache_dir, f"{media_id}.thumbs.jpg"),
    }


def source_stamp(path):
    """Size and modification time of a media file, or None when it is missing.
    It changes when the file is replaced (a retake, a re-export)."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return f"{st.st_size}-{st.st_mtime_ns}"


def cache_fresh(cache_path, source_path):
    """True when a preview file exists and was made after its source last changed."""
    try:
        return os.path.getmtime(cache_path) >= os.path.getmtime(source_path)
    except OSError:
        return False


def mark_made_from(cache_path, source_path):
    """Date a finished preview file no earlier than its source, so cache_fresh
    holds even when the source carries a time ahead of this clock."""
    src_ns = os.stat(source_path).st_mtime_ns
    if os.stat(cache_path).st_mtime_ns < src_ns:
        os.utime(cache_path, ns=(src_ns, src_ns))


def make_proxy(entry, out, on_progress=None):
    """Small H.264 copy with frequent keyframes so the browser preview seeks fast."""
    tmp = out + ".part.mp4"
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", entry["path"],
           "-vf", "scale=-2:'min(720,ih)',format=yuv420p", "-c:v", "libx264", "-preset", "veryfast",
           "-crf", "26", "-g", "15", "-keyint_min", "15"]
    cmd += ["-c:a", "aac", "-b:a", "128k"] if entry.get("hasAudio") else ["-an"]
    cmd += ["-movflags", "+faststart", "-progress", "pipe:1", "-nostats", tmp]
    _run_with_progress(cmd, entry["duration"], on_progress)
    oscompat.replace(tmp, out)


def make_peaks(entry, out):
    """Waveform: max amplitude per 1/PEAKS_PER_SEC s, as 0-100 ints."""
    rate = PEAKS_PER_SEC * 20
    proc = subprocess.run(["ffmpeg", "-v", "error", "-i", entry["path"], "-vn", "-ac", "1", "-ar", str(rate),
                           "-f", "f32le", "-"], capture_output=True, check=True)
    samples = array.array("f")
    samples.frombytes(proc.stdout[: len(proc.stdout) // 4 * 4])
    step = 20
    peaks = []
    for i in range(0, len(samples), step):
        chunk = samples[i:i + step]
        peaks.append(min(100, int(max(abs(min(chunk)), abs(max(chunk))) * 100 + 0.5)))
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"rate": PEAKS_PER_SEC, "peaks": peaks}, f, separators=(",", ":"))


def thumb_count(entry):
    return max(1, min(120, math.ceil(entry["duration"] / 2)))


def make_thumbs(entry, out):
    """A horizontal sprite of evenly spaced frames, THUMB_H pixels tall."""
    if entry["kind"] == "image":
        vf = f"scale=-2:{THUMB_H}"
        cmd = ["ffmpeg", "-y", "-v", "error", "-i", entry["path"], "-vf", vf, "-frames:v", "1", out]
    else:
        n = thumb_count(entry)
        vf = f"fps={n}/{entry['duration']:.4f},scale=-2:{THUMB_H},tile={n}x1"
        cmd = ["ffmpeg", "-y", "-v", "error", "-i", entry["path"], "-an", "-vf", vf, "-frames:v", "1",
               "-q:v", "5", out]
    subprocess.run(cmd, capture_output=True, check=True)


def _run_with_progress(cmd, total, on_progress):
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    for line in proc.stdout:
        if line.startswith("out_time_us=") and on_progress and total:
            try:
                on_progress(min(1.0, int(line.split("=")[1]) / 1e6 / total))
            except ValueError:
                pass
    err = proc.stderr.read()
    if proc.wait() != 0:
        raise MediaError(err.strip()[-400:] or "ffmpeg failed")
