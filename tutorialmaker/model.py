"""Project data model and editing operations.

A project is one JSON document. The editor UI, the MCP server and the renderer
all work on this same structure, through the operations in this module.

Times are in seconds (floats). Every clip has `start` (position on the
timeline) and `duration`. Clips that play a media file also have `in`: the
offset into the source file where the clip begins.
"""
import copy
import math
import json
import os
import secrets
import time

from . import oscompat

TRACK_KINDS = ("video", "text", "voice", "audio", "music")

# Which media kinds a track accepts.
ACCEPTS = {
    "video": ("video", "image"),
    "audio": ("audio", "video"),
    "music": ("audio", "video"),
}

DEFAULT_TEXT_STYLE = {
    "size": 56,            # font size in pixels at the project's resolution
    "bold": True,
    "color": "#ffffff",
    "bg": "#000000",
    "bgOpacity": 0.65,     # 0 = no box
    "padding": 24,
    "radius": 14,
    "align": "center",     # left | center | right (lines within the box)
    "maxWidth": 0.8,       # wrap width as a fraction of the frame width
    "x": 0.5,              # box centre, fraction of the frame
    "y": 0.85,
}

MIN_CLIP = 0.05


def new_id(prefix="c"):
    return f"{prefix}_{secrets.token_hex(4)}"


def new_project(name, width=1920, height=1080, fps=30):
    return {
        "version": 1,
        "name": name,
        "width": int(width),
        "height": int(height),
        "fps": int(fps),
        "media": {},
        "tracks": [
            {"id": "video", "kind": "video", "name": "Video", "volume": 1.0, "muted": False, "clips": []},
            {"id": "text", "kind": "text", "name": "Text", "volume": 1.0, "muted": False, "clips": []},
            {"id": "voice", "kind": "voice", "name": "Voiceover", "volume": 1.0, "muted": False, "clips": []},
            {"id": "audio", "kind": "audio", "name": "Audio", "volume": 1.0, "muted": False, "clips": []},
            {"id": "music", "kind": "music", "name": "Music", "volume": 0.5, "muted": False,
             "duck": True, "duckLevel": 0.35, "clips": []},
        ],
    }


class OpError(Exception):
    pass


def _num(v, name, lo=None, hi=None):
    try:
        v = float(v)
    except (TypeError, ValueError):
        raise OpError(f"{name} must be a number")
    if v != v:
        raise OpError(f"{name} must be a number")
    if (lo is not None and v < lo) or (hi is not None and v > hi):
        if lo is not None and hi is not None:
            raise OpError(f"{name} must be between {lo:g} and {hi:g} (got {v:g})")
        if lo is not None:
            raise OpError(f"{name} must be at least {lo:g} (got {v:g})")
        raise OpError(f"{name} must be at most {hi:g} (got {v:g})")
    return round(v, 4)


class Project:
    """A loaded project with undo history. Not thread safe: callers lock."""

    HISTORY = 200

    def __init__(self, path, data):
        self.path = path          # project.json
        self.dir = os.path.dirname(path)
        self.data = data
        self.undo_stack = []
        self.redo_stack = []
        self.rev = 0
        self._last_coalesce = (None, 0.0)
        # Media removed from the library this session, so an undo that brings
        # back a clip using it can bring the media back too.
        self.trash = {}
        self.restored_media = []

    # ---------- persistence ----------

    @classmethod
    def create(cls, directory, name, **kw):
        os.makedirs(directory, exist_ok=True)
        p = cls(os.path.join(directory, "project.json"), new_project(name, **kw))
        p.save()
        return p

    @classmethod
    def load(cls, path):
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        # Older files may lack tracks added later.
        have = {t["id"] for t in data.get("tracks", [])}
        for t in new_project("x")["tracks"]:
            if t["id"] not in have:
                data["tracks"].append(t)
        data.setdefault("media", {})
        return cls(path, data)

    def save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, indent=1)
        oscompat.replace(tmp, self.path)

    def subdir(self, name):
        d = os.path.join(self.dir, name)
        os.makedirs(d, exist_ok=True)
        return d

    # ---------- history ----------

    def _snapshot(self):
        d = {k: v for k, v in self.data.items() if k != "media"}
        return copy.deepcopy(d)

    def checkpoint(self, coalesce=None):
        """Record the state before an edit. Edits with the same coalesce key
        within 1.5 s (typing in a text box) share one undo step."""
        now = time.monotonic()
        key, at = self._last_coalesce
        self._last_coalesce = (coalesce, now)
        if coalesce is not None and coalesce == key and now - at < 1.5:
            return
        self.undo_stack.append(self._snapshot())
        del self.undo_stack[:-self.HISTORY]
        self.redo_stack.clear()

    def _restore(self, snap):
        media = self.data["media"]
        self.data = copy.deepcopy(snap)
        self.data["media"] = media
        # A restored clip may use media removed since that snapshot.
        for mid in self.media_in_use():
            if mid not in media and mid in self.trash:
                media[mid] = self.trash.pop(mid)
                self.restored_media.append(media[mid])

    def undo(self):
        if not self.undo_stack:
            return False
        self.redo_stack.append(self._snapshot())
        self._restore(self.undo_stack.pop())
        self._last_coalesce = (None, 0.0)
        return True

    def redo(self):
        if not self.redo_stack:
            return False
        self.undo_stack.append(self._snapshot())
        self._restore(self.redo_stack.pop())
        self._last_coalesce = (None, 0.0)
        return True

    def changed(self):
        self.rev += 1
        self.save()

    # ---------- lookups ----------

    def track(self, track_id):
        for t in self.data["tracks"]:
            if t["id"] == track_id:
                return t
        raise OpError(f"no track {track_id!r}; tracks are {', '.join(TRACK_KINDS)}")

    def find_clip(self, clip_id):
        for t in self.data["tracks"]:
            for c in t["clips"]:
                if c["id"] == clip_id:
                    return t, c
        raise OpError(f"no clip {clip_id!r}")

    def media(self, media_id):
        m = self.data["media"].get(media_id)
        if not m:
            raise OpError(f"no media {media_id!r}")
        return m

    def frame(self, t):
        """Round a time to the nearest frame boundary."""
        fps = self.data["fps"]
        return round(round(float(t) * fps) / fps, 4)

    def frame_up(self, t):
        """Round a time up to a frame boundary (for appending after a clip)."""
        fps = self.data["fps"]
        # Times are stored to 4 decimals, so 116/30 s comes back as 3.8667;
        # tolerate that instead of rounding up to the next frame.
        return round(math.ceil(round(float(t) * fps, 2)) / fps, 4)

    def track_end(self, track):
        return round(max((c["start"] + c["duration"] for c in track["clips"]), default=0.0), 4)

    def duration(self):
        return round(max((self.track_end(t) for t in self.data["tracks"]), default=0.0), 4)

    def _sort(self, track):
        track["clips"].sort(key=lambda c: c["start"])

    def media_limit(self, clip):
        """Longest the clip may be given its in point, or None if unlimited."""
        mid = clip.get("mediaId")
        if not mid or mid not in self.data["media"]:
            return None
        m = self.data["media"][mid]
        if m["kind"] == "image":
            return None
        return max(MIN_CLIP, m["duration"] - clip.get("in", 0.0))

    # ---------- operations ----------

    def add_media(self, entry):
        self.trash.pop(entry["id"], None)
        self.data["media"][entry["id"]] = entry

    def media_in_use(self):
        """Media ids that some clip on the timeline uses."""
        return {c["mediaId"] for t in self.data["tracks"] for c in t["clips"] if c.get("mediaId")}

    def unused_media(self):
        """Imported media no clip uses (generated speech is not listed)."""
        used = self.media_in_use()
        return [mid for mid, m in self.data["media"].items() if mid not in used and not m.get("generated")]

    def remove_media(self, media_ids):
        """Take media out of the library. Media a clip still uses is refused,
        and nothing is removed when any id is refused. The files on disk stay."""
        ids = list(dict.fromkeys(media_ids))
        if not ids:
            raise OpError("no media to remove")
        unknown = [i for i in ids if i not in self.data["media"]]
        if unknown:
            raise OpError(f"no media {', '.join(map(repr, unknown))}; nothing was removed")
        counts = {}
        for t in self.data["tracks"]:
            for c in t["clips"]:
                if c.get("mediaId") in ids:
                    counts[c["mediaId"]] = counts.get(c["mediaId"], 0) + 1
        if counts:
            used = ", ".join(f"{self.data['media'][i]['name']} ({n} clip{'s' if n != 1 else ''})"
                             for i, n in counts.items())
            raise OpError(f"still used on the timeline: {used}; delete those clips first. Nothing was removed")
        removed = []
        for i in ids:
            m = self.data["media"].pop(i)
            self.trash[i] = m
            removed.append(m)
        return removed

    def add_media_clip(self, media_id, track=None, start=None, in_=0.0, duration=None, volume=1.0):
        m = self.media(media_id)
        if track is None:
            track = "video" if m["kind"] in ("video", "image") else "audio"
        t = self.track(track)
        if t["kind"] not in ACCEPTS or m["kind"] not in ACCEPTS[t["kind"]]:
            raise OpError(f"a {m['kind']} file cannot go on the {track} track")
        in_ = _num(in_ or 0, "in", 0)
        if m["kind"] == "image":
            in_ = 0.0
            full = 5.0
        else:
            if in_ >= m["duration"]:
                raise OpError("in point is past the end of the media")
            full = m["duration"] - in_
        if duration is None:
            duration = full
        else:
            duration = _num(duration, "duration", MIN_CLIP)
            if m["kind"] != "image" and duration > full + 1e-3:
                raise OpError(f"duration {duration:g} s is longer than the {full:.3f} s of source left after the in-point")
            duration = min(duration, full) if m["kind"] != "image" else duration
        start = self.frame_up(self.track_end(t)) if start is None else self.frame(_num(start, "start", 0))
        clip = {"id": new_id(), "type": "media", "mediaId": media_id, "start": start,
                "duration": round(duration, 4), "in": in_, "volume": _num(volume, "volume", 0, 4),
                "fadeIn": 0.0, "fadeOut": 0.0}
        t["clips"].append(clip)
        self._sort(t)
        return clip

    def add_text(self, text, start=0.0, duration=4.0, style=None, fadeIn=0.25, fadeOut=0.25):
        t = self.track("text")
        st = dict(DEFAULT_TEXT_STYLE)
        st.update(_clean_style(style or {}))
        clip = {"id": new_id(), "type": "text", "text": str(text), "start": self.frame(_num(start, "start", 0)),
                "duration": _num(duration, "duration", MIN_CLIP), "style": st,
                "fadeIn": _num(fadeIn, "fadeIn", 0), "fadeOut": _num(fadeOut, "fadeOut", 0)}
        t["clips"].append(clip)
        self._sort(t)
        return clip

    def add_voice(self, text, start=None, voice="af_heart", speed=1.0):
        t = self.track("voice")
        start = self.frame_up(self.track_end(t)) if start is None else self.frame(_num(start, "start", 0))
        words = max(1, len(str(text).split()))
        clip = {"id": new_id(), "type": "voice", "text": str(text), "voice": voice,
                "speed": _num(speed, "speed", 0.5, 2.0), "start": start,
                "duration": round(max(1.0, words / 2.6 / float(speed)), 3), "in": 0.0,
                "mediaId": None, "status": "pending", "volume": 1.0, "fadeIn": 0.0, "fadeOut": 0.0}
        t["clips"].append(clip)
        self._sort(t)
        return clip

    def voice_ready(self, clip_id, media_id, audio_duration):
        """Attach generated speech to a voice clip; its length follows the audio."""
        try:
            _, c = self.find_clip(clip_id)
        except OpError:
            return None
        c["mediaId"] = media_id
        c["status"] = "ready"
        c.pop("error", None)
        c["in"] = 0.0
        c["duration"] = round(audio_duration, 4)
        return c

    def voice_failed(self, clip_id, message):
        try:
            _, c = self.find_clip(clip_id)
        except OpError:
            return None
        c["status"] = "error"
        c["error"] = message
        return c

    def update_clip(self, clip_id, patch):
        """Change clip fields. Returns (clip, needs_tts)."""
        t, c = self.find_clip(clip_id)
        needs_tts = False
        for k, v in patch.items():
            if k in ("start",):
                c["start"] = self.frame(_num(v, k, 0))
            elif k == "duration":
                c["duration"] = _num(v, k, MIN_CLIP)
            elif k == "in" and c["type"] in ("media", "voice"):
                c["in"] = _num(v, k, 0)
            elif k in ("volume",):
                c[k] = _num(v, k, 0, 4)
            elif k in ("fadeIn", "fadeOut"):
                c[k] = _num(v, k, 0, 30)
            elif k == "text" and c["type"] in ("text", "voice"):
                if c["type"] == "voice" and str(v) != c["text"]:
                    needs_tts = True
                c["text"] = str(v)
            elif k == "style" and c["type"] == "text":
                c["style"].update(_clean_style(v))
            elif k == "voice" and c["type"] == "voice":
                needs_tts = needs_tts or v != c["voice"]
                c["voice"] = str(v)
            elif k == "speed" and c["type"] == "voice":
                v = _num(v, k, 0.5, 2.0)
                needs_tts = needs_tts or v != c["speed"]
                c["speed"] = v
            elif k == "track":
                self._move_track(t, c, v)
                t = self.track(v)
            elif k in ("id", "type", "mediaId", "status", "error"):
                continue
            else:
                raise OpError(f"clip field {k!r} cannot be changed")
        self._clamp_media(c)
        if needs_tts:
            c["status"] = "pending"
        self._sort(t)
        return c, needs_tts

    def _move_track(self, src, clip, dest_id):
        dest = self.track(dest_id)
        if dest is src:
            return
        if not (clip["type"] == "media" and src["kind"] in ("audio", "music") and dest["kind"] in ("audio", "music")):
            raise OpError(f"clips can only move between the audio and music tracks (this one is on {src['id']})")
        src["clips"].remove(clip)
        dest["clips"].append(clip)

    def _clamp_media(self, c):
        """Refuse a clip that would play past the end of its source."""
        if c.get("mediaId") and c["mediaId"] in self.data["media"]:
            m = self.data["media"][c["mediaId"]]
            if m["kind"] != "image":
                if c.get("in", 0.0) > m["duration"] - MIN_CLIP:
                    raise OpError(f"in-point {c['in']:g} s is past the end of the {m['duration']:.3f} s source")
                lim = self.media_limit(c)
                if lim is not None and c["duration"] > lim + 1e-3:
                    raise OpError(f"duration {c['duration']:g} s is longer than the {lim:.3f} s of source "
                                  f"left after the in-point ({c.get('in', 0):g} s)")
                if lim is not None:
                    c["duration"] = round(min(c["duration"], lim), 4)

    def split(self, clip_id, at):
        """Split a clip at timeline time `at`. Returns the new right-hand clip."""
        t, c = self.find_clip(clip_id)
        at = self.frame(_num(at, "time"))
        off = at - c["start"]
        if off < MIN_CLIP or c["duration"] - off < MIN_CLIP:
            raise OpError("split point must be inside the clip")
        right = copy.deepcopy(c)
        right["id"] = new_id()
        right["start"] = round(at, 4)
        right["duration"] = round(c["duration"] - off, 4)
        if "in" in c:
            right["in"] = round(c["in"] + off, 4)
        c["duration"] = round(off, 4)
        # Fades belong to the outer edges.
        c["fadeOut"] = 0.0
        right["fadeIn"] = 0.0
        t["clips"].append(right)
        self._sort(t)
        return right

    def delete(self, clip_ids):
        ids = set(clip_ids)
        known = {c["id"] for t in self.data["tracks"] for c in t["clips"]}
        unknown = sorted(ids - known)
        if unknown:
            raise OpError(f"no clip {', '.join(map(repr, unknown))}; nothing was deleted")
        n = 0
        for t in self.data["tracks"]:
            before = len(t["clips"])
            t["clips"] = [c for c in t["clips"] if c["id"] not in ids]
            n += before - len(t["clips"])
        if not n:
            raise OpError("no matching clips")
        return n

    def paste(self, clips, at):
        """Insert copies of clips (each with a `track`) so the earliest starts at `at`."""
        if not clips:
            raise OpError("nothing to paste")
        at = self.frame(_num(at, "time", 0))
        first = min(float(c["start"]) for c in clips)
        out = []
        for src in clips:
            c = copy.deepcopy(src)
            track = self.track(c.pop("track"))
            if c.get("type") == "media" and c.get("mediaId") not in self.data["media"]:
                raise OpError("pasted clip refers to unknown media")
            c["id"] = new_id()
            c["start"] = round(at + float(c["start"]) - first, 4)
            track["clips"].append(c)
            self._sort(track)
            out.append(c)
        return out

    def close_gap(self, track_id, at):
        """Ripple: pull every clip after the gap at `at` left to close it."""
        t = self.track(track_id)
        at = _num(at, "time", 0)
        later = [c for c in t["clips"] if c["start"] >= at - 1e-6]
        if not later:
            raise OpError("no clips start at or after this time")
        prev_end = max((c["start"] + c["duration"] for c in t["clips"] if c["start"] < at - 1e-6), default=0.0)
        shift = round(min(c["start"] for c in later) - prev_end, 4)
        if shift <= 1e-4:
            raise OpError(f"no gap: the clips before {at:g} s run up to {prev_end:g} s")
        for c in later:
            c["start"] = round(c["start"] - shift, 4)
        return shift

    def update_track(self, track_id, patch):
        t = self.track(track_id)
        for k, v in patch.items():
            if k == "volume":
                t["volume"] = _num(v, k, 0, 4)
            elif k == "muted":
                t["muted"] = bool(v)
            elif k == "duck" and t["kind"] == "music":
                t["duck"] = bool(v)
            elif k == "duckLevel" and t["kind"] == "music":
                t["duckLevel"] = _num(v, k, 0, 1)
            else:
                raise OpError(f"track field {k!r} cannot be changed")
        return t

    def update_settings(self, patch):
        for k, v in patch.items():
            if k == "name":
                if not str(v).strip():
                    raise OpError("name cannot be empty")
                self.data["name"] = str(v).strip()
            elif k in ("width", "height"):
                v = _num(v, k, 16, 7680)
                if v != int(v) or int(v) % 2:
                    raise OpError(f"{k} must be a whole, even number of pixels (got {v:g})")
                self.data[k] = int(v)
            elif k == "fps":
                v = _num(v, k, 1, 120)
                if v != int(v):
                    raise OpError(f"fps must be a whole number (got {v:g})")
                self.data["fps"] = int(v)
            else:
                raise OpError(f"setting {k!r} cannot be changed")


def _clean_style(st):
    out = {}
    for k, v in (st or {}).items():
        if k not in DEFAULT_TEXT_STYLE:
            raise OpError(f"unknown text style field {k!r}; fields are {', '.join(DEFAULT_TEXT_STYLE)}")
        if k in ("color", "bg"):
            v = str(v)
            if not (v.startswith("#") and len(v) in (4, 7)):
                raise OpError(f"{k} must be a #rrggbb colour")
        elif k == "align":
            if v not in ("left", "center", "right"):
                raise OpError("align must be left, center or right")
        elif k == "bold":
            v = bool(v)
        elif k == "size":
            v = _num(v, k, 8, 400)
        elif k in ("padding", "radius"):
            v = _num(v, k, 0, 200)
        elif k == "bgOpacity":
            v = _num(v, k, 0, 1)
        elif k == "maxWidth":
            v = _num(v, k, 0.1, 1)
        elif k in ("x", "y"):
            v = _num(v, k, -0.5, 1.5)
        out[k] = v
    return out
