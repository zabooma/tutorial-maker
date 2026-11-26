"""Import a CapCut desktop draft as a new Tutorial Maker project.

    tutorial-maker import-capcut "~/Movies/CapCut/User Data/Projects/com.lveditor.draft/<folder>"

What carries over: video clips (source file, in-point, length, position),
title texts (as overlays), CapCut text-to-speech clips (regenerated with
Kokoro from the same script, starting at the same time), and music/audio
clips with their volume and fades. CapCut's draft format is undocumented, so
anything this importer doesn't understand is listed as a warning instead of
being guessed at. The CapCut draft itself is only read, never changed.
"""
import json
import os

from . import media as mediamod
from . import tts
from .editor import default_root, slug
from .model import Project

US = 1_000_000          # CapCut stores times in microseconds
SIZE_TO_PX = 5.0        # rough match of CapCut's font_size to pixels at 1080p


class ImportError_(Exception):
    pass


def _t(us):
    return round(us / US, 4)


def _hex(rgb):
    return "#" + "".join(f"{max(0, min(255, round(c * 255))):02x}" for c in rgb[:3])


def load_draft(folder):
    folder = os.path.expanduser(folder)
    for name in ("draft_info.json", "draft_content.json"):
        p = os.path.join(folder, name)
        if os.path.isfile(p):
            with open(p, encoding="utf-8") as f:
                return json.load(f), folder
    raise ImportError_(f"no draft_info.json or draft_content.json in {folder}")


def draft_name(folder):
    try:
        with open(os.path.join(folder, "draft_meta_info.json"), encoding="utf-8") as f:
            return json.load(f).get("draft_name") or os.path.basename(folder.rstrip("/"))
    except (OSError, ValueError):
        return os.path.basename(folder.rstrip("/"))


def _resolve(path, folder):
    """CapCut writes '##_draftpath_placeholder_<id>_##' for files inside the draft folder."""
    if path.startswith("##_draftpath_placeholder_"):
        path = os.path.join(folder, path.split("_##", 1)[1].lstrip("/"))
    return path


def convert(folder, name=None, voice=None, speed=1.0, root=None, log=print):
    d, folder = load_draft(folder)
    voice = voice or tts.DEFAULT_VOICE
    if voice not in tts.voices():
        raise ImportError_(f"unknown voice {voice!r}; see `voiceover --list`")
    warnings = []
    mats = d.get("materials", {})
    byid = {m["id"]: (kind, m) for kind, lst in mats.items() if isinstance(lst, list)
            for m in lst if isinstance(m, dict) and "id" in m}

    canvas = d.get("canvas_config") or {}
    width = int(canvas.get("width") or 1920) // 2 * 2
    height = int(canvas.get("height") or 1080) // 2 * 2
    fps = int(round(d.get("fps") or 30))

    name = name or f"{draft_name(folder)} (from CapCut)"
    root = root or default_root()
    base, n = slug(name), 2
    target = os.path.join(root, base)
    while os.path.exists(target):
        target, n = os.path.join(root, f"{base}-{n}"), n + 1
    p = Project.create(target, name, width=width, height=height, fps=fps)
    log(f"project: {target}")

    media_ids = {}

    def media_for(path):
        path = os.path.abspath(path)
        if path in media_ids:
            return media_ids[path]
        entry = mediamod.probe(path)
        entry["id"] = mediamod.media_id_for(path)
        p.add_media(entry)
        media_ids[path] = entry["id"]
        return entry["id"]

    def fades(seg):
        fi = fo = 0.0
        for r in seg.get("extra_material_refs", []):
            kind, m = byid.get(r, (None, None))
            if kind == "audio_fades":
                fi, fo = _t(m.get("fade_in_duration", 0)), _t(m.get("fade_out_duration", 0))
        return fi, fo

    def check_seg(seg, where):
        if abs(seg.get("speed", 1.0) - 1.0) > 1e-3:
            warnings.append(f"{where}: speed {seg['speed']}x is not supported; imported at normal speed")
        clip = seg.get("clip") or {}
        sc = (clip.get("scale") or {}).get("x", 1)
        tr = clip.get("transform") or {}
        if abs(sc - 1) > 1e-3 or abs(tr.get("x", 0)) > 1e-3 or abs(tr.get("y", 0)) > 1e-3:
            if seg.get("_kind") == "video":
                warnings.append(f"{where}: zoom/position (scale {sc:.2f}) is not supported; shown full frame")
        if seg.get("common_keyframes"):
            warnings.append(f"{where}: keyframes are not supported and were dropped")

    voices_made = []
    speech_text_ids = {m.get("text_id") for m in mats.get("audios", []) if m.get("type") == "text_to_audio"}
    music_end = 0.0

    for ti, track in enumerate(d.get("tracks", [])):
        kind = track.get("type")
        for si, seg in enumerate(track.get("segments", [])):
            if seg.get("visible") is False:
                continue
            mk, m = byid.get(seg.get("material_id"), (None, None))
            if m is None:
                warnings.append(f"track {ti} clip {si}: material not found; skipped")
                continue
            tgt = seg["target_timerange"]
            start, dur = _t(tgt["start"]), _t(tgt["duration"])
            where = f"{kind} track {ti}, clip at {start:.2f} s"
            seg["_kind"] = kind

            if kind == "video":
                check_seg(seg, where)
                path = _resolve(m.get("path", ""), folder)
                if not os.path.isfile(path):
                    warnings.append(f"{where}: file missing ({path}); skipped")
                    continue
                mid = media_for(path)
                src = seg.get("source_timerange") or {"start": 0}
                info = p.media(mid)
                in_ = _t(src["start"]) if info["kind"] != "image" else 0.0
                if info["kind"] != "image":
                    dur = min(dur, round(info["duration"] - in_, 4))
                c = p.add_media_clip(mid, "video", start, in_, dur, min(4.0, seg.get("volume", 1.0)))
                if not info.get("hasAudio") or seg.get("volume", 1.0) == 0:
                    c["volume"] = 0.0

            elif kind == "text":
                if seg.get("material_id") in speech_text_ids:
                    continue  # the script of a text-to-speech clip; handled with its audio
                try:
                    content = json.loads(m.get("content") or "{}")
                except ValueError:
                    content = {}
                text = (content.get("text") or m.get("base_content") or "").strip()
                if not text:
                    continue
                styles = content.get("styles") or [{}]
                st0 = styles[0]
                color = (((st0.get("fill") or {}).get("content") or {}).get("solid") or {}).get("color")
                size = float(m.get("font_size") or st0.get("size") or 15)
                tr = (seg.get("clip") or {}).get("transform") or {}
                bg = m.get("background_color") or ""
                style = {
                    "size": round(size * SIZE_TO_PX * height / 1080),
                    "bold": bool(st0.get("bold", True)),
                    "color": _hex(color) if color else (m.get("text_color") or "#ffffff"),
                    "bgOpacity": round(float(m.get("background_alpha", 1)), 2) if bg else 0.0,
                    "align": {0: "left", 2: "right"}.get(m.get("alignment"), "center"),
                    "x": round(0.5 + tr.get("x", 0) / 2, 3),
                    "y": round(0.5 - tr.get("y", 0) / 2, 3),   # CapCut's y points up
                }
                if bg:
                    style["bg"] = bg if bg.startswith("#") else "#000000"
                p.add_text(text, start, dur, style, fadeIn=0, fadeOut=0)

            elif kind == "audio":
                check_seg(seg, where)
                if m.get("type") == "text_to_audio":
                    tk, tm = byid.get(m.get("text_id"), (None, None))
                    script = ""
                    if tm:
                        try:
                            script = json.loads(tm.get("content") or "{}").get("text", "")
                        except ValueError:
                            script = ""
                    script = script.strip() or (m.get("name") or "").strip()
                    if not script:
                        warnings.append(f"{where}: text-to-speech clip without a script; skipped")
                        continue
                    c = p.add_voice(script, start, voice, speed)
                    c["volume"] = min(4.0, seg.get("volume", 1.0))
                    voices_made.append((c, dur))
                    continue
                path = _resolve(m.get("path", ""), folder)
                if not os.path.isfile(path):
                    warnings.append(f"{where}: file missing ({path}); skipped")
                    continue
                mid = media_for(path)
                src = seg.get("source_timerange") or {"start": 0}
                in_ = _t(src["start"])
                dur = min(dur, round(p.media(mid)["duration"] - in_, 4))
                # Music goes on the music track; a second, overlapping music clip goes on the
                # audio track so both are heard (one track plays one clip at a time in the preview).
                is_music = m.get("type") == "music"
                track_id = "music" if is_music and start >= music_end - 1e-3 else "audio"
                c = p.add_media_clip(mid, track_id, start, in_, dur, min(4.0, seg.get("volume", 1.0)))
                c["fadeIn"], c["fadeOut"] = fades(seg)
                if track_id == "music":
                    music_end = max(music_end, start + dur)

            elif kind in ("sticker", "effect", "filter", "adjust"):
                warnings.append(f"{where}: {kind} clips are not supported; skipped")

    # CapCut music is usually set quietly by hand, so don't duck it further.
    p.update_track("music", {"duck": False})
    for t in p.data["tracks"]:
        p._sort(t)
    p.save()

    # Speech: generate with Kokoro, keeping each clip's CapCut start time.
    tts_dir = p.subdir("tts")
    for i, (c, capcut_dur) in enumerate(voices_made, 1):
        log(f"voice {i}/{len(voices_made)}: {c['text'][:60]}…")
        wav = tts.synthesize(c["text"], c["voice"], c["speed"], tts_dir)
        entry = mediamod.probe(wav)
        entry["id"] = "m_" + os.path.basename(wav)[4:20]
        entry["generated"] = True
        entry["name"] = f"voice: {c['text'][:30]}"
        p.add_media(entry)
        p.voice_ready(c["id"], entry["id"], entry["duration"])
        c["capcutDuration"] = capcut_dur
    p.save()

    # Report where Kokoro's pacing now collides with the next voiceover.
    report = []
    vclips = sorted(p.track("voice")["clips"], key=lambda c: c["start"])
    for a, b in zip(vclips, vclips[1:]):
        over = a["start"] + a["duration"] - b["start"]
        if over > 0.05:
            report.append(f"voiceover at {a['start']:.1f} s now runs {over:.1f} s into the next one "
                          f"(at {b['start']:.1f} s)")
    for c in vclips:
        c.pop("capcutDuration", None)
    p.save()
    with open(os.path.join(root, ".last"), "w") as f:
        f.write(os.path.basename(target))
    return {"project": target, "warnings": warnings, "overlaps": report,
            "voices": [(round(c["start"], 2), round(c["duration"], 2)) for c in vclips]}
