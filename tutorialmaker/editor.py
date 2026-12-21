"""The editing session: the open project, background jobs and change events."""
import json
import os
import queue
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import media as mediamod
from . import oscompat, render, textimg, tts
from .model import OpError, Project


MEDIA_WATCH_INTERVAL = 2.0   # seconds between checks for media files changed on disk
PROBED_FIELDS = ("duration", "width", "height", "hasAudio", "codec", "fps")


def _remove(path):
    try:
        oscompat.remove(path)
    except OSError:
        pass


def default_root():
    env = os.environ.get("TM_PROJECTS")
    if env:
        return os.path.expanduser(env)
    for d in ("~/Movies", "~/Videos"):
        if os.path.isdir(os.path.expanduser(d)):
            return os.path.join(os.path.expanduser(d), "TutorialMaker")
    return os.path.expanduser("~/TutorialMaker")


def slug(name):
    s = re.sub(r"[^A-Za-z0-9._ -]+", "", name).strip().rstrip(". ").replace(" ", "-")
    if re.fullmatch(r"(con|prn|aux|nul|com\d|lpt\d)(\..*)?", s, re.I):
        s = "_" + s   # names Windows reserves for devices
    return s or "untitled"


class Hub:
    """All open projects. Each browser window and each agent works on one project,
    named by its folder; several projects can be open at the same time."""

    def __init__(self, root=None):
        self.root = root or default_root()
        os.makedirs(self.root, exist_ok=True)
        self.lock = threading.RLock()
        self.sessions = {}             # folder name -> Editor
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="media")
        self.tts_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tts")
        self.render_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="render")
        threading.Thread(target=self._watch_media, name="media-watch", daemon=True).start()

    def _watch_media(self):
        """Notice media files replaced on disk while their projects are open."""
        while True:
            time.sleep(MEDIA_WATCH_INTERVAL)
            with self.lock:
                editors = list(self.sessions.values())
            for ed in editors:
                try:
                    ed.check_sources()
                except Exception:
                    pass

    def list_projects(self):
        out = []
        for d in sorted(os.listdir(self.root)):
            pj = os.path.join(self.root, d, "project.json")
            if os.path.isfile(pj):
                out.append({"folder": d, "modified": os.path.getmtime(pj)})
        out.sort(key=lambda x: -x["modified"])
        return out

    def last_folder(self):
        """The most recently opened project (used when no project is named)."""
        last = os.path.join(self.root, ".last")
        name = open(last, encoding="utf-8").read().strip() if os.path.isfile(last) else None
        if name and os.path.isfile(os.path.join(self.root, name, "project.json")):
            return name
        projects = self.list_projects()
        if projects:
            return projects[0]["folder"]
        return self.new_project("Untitled").key

    def _remember(self, folder):
        with open(os.path.join(self.root, ".last"), "w", encoding="utf-8") as f:
            f.write(folder)

    def get(self, folder=None):
        """The session for a project folder, loading it if needed."""
        folder = folder or self.last_folder()
        with self.lock:
            ed = self.sessions.get(folder)
            if ed:
                return ed
            if os.path.basename(folder) != folder or folder.startswith("."):
                raise OpError(f"no project {folder!r}")
            pj = os.path.join(self.root, folder, "project.json")
            if not os.path.isfile(pj):
                raise OpError(f"no project {folder!r}; call list_projects for the names")
            ed = Editor(self, Project.load(pj))
            self.sessions[folder] = ed
            ed.start()
            return ed

    def open_project(self, folder):
        ed = self.get(folder)
        self._remember(ed.key)
        return ed

    def new_project(self, name, width=1920, height=1080, fps=30):
        with self.lock:
            base = slug(name)
            folder, n = base, 2
            while os.path.exists(os.path.join(self.root, folder)):
                folder, n = f"{base}-{n}", n + 1
            p = Project.create(os.path.join(self.root, folder), name, width=width, height=height, fps=fps)
            ed = Editor(self, p)
            self.sessions[folder] = ed
            self._remember(folder)
            return ed


class Editor:
    """One open project: its edits, background jobs and change events."""

    def __init__(self, hub, project):
        self.hub = hub
        self.root = hub.root
        self.project = project
        self.key = os.path.basename(project.dir)
        self.lock = threading.RLock()
        self.subscribers = set()
        self.sub_lock = threading.Lock()
        self.jobs = {}
        self.job_seq = 0
        self.pool, self.tts_pool, self.render_pool = hub.pool, hub.tts_pool, hub.render_pool
        self.tts_running = {}          # clip id -> (text, voice, speed) being synthesized
        self.render_procs = []
        self._seen = {}                # media id -> new stamp waiting to settle

    def start(self):
        """Catch up on preview files and speech for a project just loaded from disk."""
        with self.lock:
            for m in self.project.data["media"].values():
                self._schedule_media(m)
            self._ensure_voices()

    # ---------- events ----------

    def subscribe(self):
        q = queue.Queue(maxsize=500)
        with self.sub_lock:
            self.subscribers.add(q)
        return q

    def unsubscribe(self, q):
        with self.sub_lock:
            self.subscribers.discard(q)

    def broadcast(self, event):
        msg = json.dumps(event)
        with self.sub_lock:
            for q in list(self.subscribers):
                try:
                    q.put_nowait(msg)
                except queue.Full:
                    pass

    def state(self):
        p = self.project
        return {"project": p.data, "key": self.key, "rev": p.rev, "folder": p.dir, "projectsRoot": self.root,
                "duration": p.duration(), "canUndo": bool(p.undo_stack), "canRedo": bool(p.redo_stack),
                "jobs": list(self.jobs.values())}

    def _changed(self):
        self.project.changed()
        self.broadcast({"type": "state", **self.state()})

    # ---------- jobs ----------

    def _job(self, kind, label):
        self.job_seq += 1
        j = {"id": f"j{self.job_seq}", "kind": kind, "label": label, "progress": 0.0, "status": "running"}
        self.jobs[j["id"]] = j
        self.broadcast({"type": "job", "job": j})
        return j

    def _job_update(self, j, **kw):
        j.update(kw)
        self.broadcast({"type": "job", "job": j})
        if j["status"] != "running":
            # Keep finished jobs briefly so clients can see the result.
            def drop():
                time.sleep(30)
                self.jobs.pop(j["id"], None)
            threading.Thread(target=drop, daemon=True).start()

    # ---------- media ----------

    def import_paths(self, paths):
        added, errors = [], []
        for p in paths:
            try:
                entry = mediamod.probe(p)
            except mediamod.MediaError as e:
                errors.append(str(e))
                continue
            entry["id"] = mediamod.media_id_for(entry["path"])
            with self.lock:
                existing = self.project.data["media"].get(entry["id"])
                if existing:
                    added.append(existing)
                    continue
                self.project.add_media(entry)
                self._schedule_media(entry)
                added.append(entry)
        if added:
            with self.lock:
                self._changed()
        return {"media": added, "errors": errors}

    def _schedule_media(self, entry):
        cache = self.project.subdir("cache")
        paths = mediamod.cache_paths(cache, entry["id"])
        project = self.project
        # Preview files older than the media file are from an earlier version
        # of it (a retake): they count as missing and are made again.
        src = entry["path"]
        entry["stamp"] = mediamod.source_stamp(src)
        entry["proxy"] = mediamod.cache_fresh(paths["proxy"], src)
        entry["peaks"] = mediamod.cache_fresh(paths["peaks"], src)
        entry["thumbs"] = mediamod.cache_fresh(paths["thumbs"], src)
        if entry["kind"] == "video":
            entry["thumbCount"] = mediamod.thumb_count(entry)

        stamp = entry["stamp"]

        def task(what, fn):
            def run():
                j = self._job("media", f"{what}: {entry['name']}")
                try:
                    fn(lambda f: self._job_update(j, progress=round(f, 3)))
                    if mediamod.source_stamp(src) != stamp:
                        # The file changed while this was being made: drop it;
                        # check_sources schedules a new one.
                        _remove(paths[what])
                        self._job_update(j, status="done", progress=1.0)
                        return
                    mediamod.mark_made_from(paths[what], src)
                    with self.lock:
                        entry[what] = True
                        if self.project is project:
                            self._changed()
                    self._job_update(j, status="done", progress=1.0)
                except Exception as e:
                    self._job_update(j, status="error", error=str(e)[-300:])
            self.pool.submit(run)

        if entry["kind"] in ("video", "image") and not entry["thumbs"]:
            task("thumbs", lambda _: mediamod.make_thumbs(entry, paths["thumbs"]))
        if entry.get("hasAudio") and not entry["peaks"]:
            task("peaks", lambda _: mediamod.make_peaks(entry, paths["peaks"]))
        if entry["kind"] == "video" and not entry["proxy"] and not os.environ.get("TM_NO_PROXY"):
            task("proxy", lambda prog: mediamod.make_proxy(entry, paths["proxy"], prog))

    def check_sources(self):
        """Make preview files again for media whose file changed on disk since
        they were made. A change is acted on once the file has stopped changing
        for one check, so a clip still being written is not read half-done."""
        with self.lock:
            changed = False
            for m in list(self.project.data["media"].values()):
                stamp = mediamod.source_stamp(m["path"])
                if stamp is None or stamp == m.get("stamp"):
                    self._seen.pop(m["id"], None)
                    continue
                if self._seen.get(m["id"]) != stamp:
                    self._seen[m["id"]] = stamp
                    continue
                del self._seen[m["id"]]
                try:
                    info = mediamod.probe(m["path"])
                except mediamod.MediaError:
                    continue
                if info["kind"] == m["kind"]:
                    for k in PROBED_FIELDS:
                        if k in info and not (m["kind"] == "image" and k == "duration"):
                            m[k] = info[k]
                for path in mediamod.cache_paths(self.project.subdir("cache"), m["id"]).values():
                    _remove(path)
                self._schedule_media(m)
                changed = True
            if changed:
                self._changed()
            return changed

    def media_file(self, media_id, kind):
        with self.lock:
            m = self.project.data["media"].get(media_id)
            if not m:
                return None
            if kind == "src":
                p = mediamod.cache_paths(self.project.subdir("cache"), media_id)["proxy"]
                return p if m.get("proxy") and mediamod.cache_fresh(p, m["path"]) else m["path"]
            p = mediamod.cache_paths(self.project.subdir("cache"), media_id).get(kind)
            return p if p and mediamod.cache_fresh(p, m["path"]) else None

    def text_image(self, clip_id):
        with self.lock:
            _, c = self.project.find_clip(clip_id)
            if c["type"] != "text":
                raise OpError("not a text clip")
            d = self.project.data
            return textimg.render(c, d["width"], d["height"], self.project.subdir("cache"))

    # ---------- voiceover ----------

    def _ensure_voices(self):
        """Queue speech generation for voice clips whose audio is out of date."""
        for t in self.project.data["tracks"]:
            for c in t["clips"]:
                if c["type"] == "voice" and c.get("status") == "pending":
                    key = (c["text"], c["voice"], c["speed"])
                    if self.tts_running.get(c["id"]) != key:
                        self._queue_tts(c, key)

    def _queue_tts(self, clip, key):
        project = self.project
        cid = clip["id"]
        self.tts_running[cid] = key
        text, voice, speed = key

        def run():
            j = self._job("tts", f"voiceover: {text[:40]}")
            try:
                path = tts.synthesize(text, voice, speed, project.subdir("tts"))
                entry = mediamod.probe(path)
                entry["id"] = "m_" + os.path.basename(path)[4:20]
                entry["generated"] = True
                entry["name"] = f"voice: {text[:30]}"
                with self.lock:
                    if self.tts_running.get(cid) == key:
                        del self.tts_running[cid]
                    if self.project is project:
                        project.add_media(entry)
                        self._schedule_media(entry)
                        try:
                            _, c = project.find_clip(cid)
                        except OpError:
                            c = None
                        if c and (c["text"], c["voice"], c["speed"]) == key:
                            project.voice_ready(cid, entry["id"], entry["duration"])
                            self._changed()
                self._job_update(j, status="done", progress=1.0, clipId=cid)
            except Exception as e:
                with self.lock:
                    if self.tts_running.get(cid) == key:
                        del self.tts_running[cid]
                    if self.project is project:
                        project.voice_failed(cid, str(e)[-300:])
                        self._changed()
                self._job_update(j, status="error", error=str(e)[-300:], clipId=cid)
        self.tts_pool.submit(run)

    def wait_voices(self, clip_ids, timeout=300):
        end = time.time() + timeout
        while time.time() < end:
            with self.lock:
                pending = []
                for cid in clip_ids:
                    try:
                        _, c = self.project.find_clip(cid)
                    except OpError:
                        continue
                    if c.get("status") == "pending":
                        pending.append(cid)
            if not pending:
                return True
            time.sleep(0.2)
        return False

    # ---------- edits ----------

    def op(self, name, args):
        args = dict(args or {})
        with self.lock:
            p = self.project
            fn = getattr(self, f"_op_{name}", None)
            if fn is None:
                raise OpError(f"unknown operation {name!r}")
            # An edit that fails must leave no trace: not a half-applied
            # change, not an empty undo step, and not a lost redo.
            saved = (p._snapshot(), list(p.undo_stack), list(p.redo_stack), p._last_coalesce)
            try:
                result = fn(p, args)
            except Exception:
                p._restore(saved[0])
                p.undo_stack[:], p.redo_stack[:] = saved[1], saved[2]
                p._last_coalesce = saved[3]
                raise
            self._ensure_voices()
            self._changed()
            return result

    def _op_undo(self, p, a):
        done = p.undo()
        self._reschedule_restored(p)
        return {"undone": done}

    def _op_redo(self, p, a):
        done = p.redo()
        self._reschedule_restored(p)
        return {"redone": done}

    def _reschedule_restored(self, p):
        # Media brought back by an undo gets its preview files made again.
        while p.restored_media:
            self._schedule_media(p.restored_media.pop())

    def _op_remove_media(self, p, a):
        """Remove media from the library: the ids given, or every unused
        imported file with unused=true. The files on disk are not deleted; the
        project's own preview copies of them are."""
        ids = p.unused_media() if a.get("unused") else list(a.get("mediaIds") or [])
        if a.get("unused") and not ids:
            return {"removed": []}
        removed = p.remove_media(ids)
        cache = p.subdir("cache")
        for m in removed:
            for path in mediamod.cache_paths(cache, m["id"]).values():
                _remove(path)
            m["proxy"] = m["peaks"] = m["thumbs"] = False
        return {"removed": [{"id": m["id"], "name": m["name"], "path": m["path"]} for m in removed]}

    def _op_add_clip(self, p, a):
        p.checkpoint()
        return p.add_media_clip(a["mediaId"], a.get("track"), a.get("start"), a.get("in", 0),
                                a.get("duration"), a.get("volume", 1.0))

    def _op_add_text(self, p, a):
        p.checkpoint()
        return p.add_text(a.get("text", "Text"), a.get("start", 0), a.get("duration", 4),
                          a.get("style"), a.get("fadeIn", 0.25), a.get("fadeOut", 0.25))

    def _check_voice(self, voice):
        try:
            known = tts.voices()
        except tts.TTSError:
            return  # can't list voices; generation will report the problem
        if voice not in known:
            raise OpError(f"unknown voice {voice!r}; call list_voices for the names (e.g. af_heart, bm_george)")

    def _op_add_voiceover(self, p, a):
        voice = a.get("voice") or tts.DEFAULT_VOICE
        self._check_voice(voice)
        if not str(a.get("text", "")).strip():
            raise OpError("the voiceover text is empty")
        p.checkpoint()
        return p.add_voice(a.get("text", ""), a.get("start"), voice, a.get("speed", 1.0))

    def _op_update_clip(self, p, a):
        patch = a.get("patch") or {}
        if "voice" in patch:
            self._check_voice(patch["voice"])
        keys = ",".join(sorted(patch))
        coalesce = (a["clipId"], keys) if set(patch) <= {"text", "style", "volume", "fadeIn", "fadeOut"} else None
        p.checkpoint(coalesce)
        clip, _ = p.update_clip(a["clipId"], patch)
        return clip

    def _op_update_clips(self, p, a):
        """Several clip patches as one undo step (used when dragging a selection)."""
        for u in a["updates"]:
            if "voice" in u["patch"]:
                self._check_voice(u["patch"]["voice"])
        p.checkpoint()
        return [p.update_clip(u["clipId"], u["patch"])[0] for u in a["updates"]]

    def _op_split(self, p, a):
        at = float(a["time"])
        ids = a.get("clipIds") or ([a["clipId"]] if a.get("clipId") else None)
        if not ids:
            ids = [c["id"] for t in p.data["tracks"] for c in t["clips"]
                   if c["start"] < at < c["start"] + c["duration"] and c["type"] != "voice"]
        if not ids:
            raise OpError("no clip under that time")
        p.checkpoint()
        out = []
        for cid in ids:
            try:
                out.append(p.split(cid, at))
            except OpError:
                if len(ids) == 1:
                    raise
        if not out:
            raise OpError("split point must be inside the clip")
        return out

    def _op_delete(self, p, a):
        p.checkpoint()
        return {"deleted": p.delete(a["clipIds"])}

    def _op_paste(self, p, a):
        p.checkpoint()
        return p.paste(a["clips"], a["time"])

    def _op_close_gap(self, p, a):
        p.checkpoint()
        return {"shift": p.close_gap(a["track"], a["time"])}

    def _op_update_track(self, p, a):
        p.checkpoint()
        return p.update_track(a["track"], a["patch"])

    def _op_update_settings(self, p, a):
        p.checkpoint()
        p.update_settings(a["patch"])
        return {k: p.data[k] for k in ("name", "width", "height", "fps")}

    def _op_regenerate(self, p, a):
        _, c = p.find_clip(a["clipId"])
        if c["type"] != "voice":
            raise OpError("not a voiceover clip")
        c["status"] = "pending"
        self.tts_running.pop(c["id"], None)
        return c

    # ---------- render ----------

    def start_render(self, out=None, t0=0.0, t1=None):
        with self.lock:
            p = self.project
            if p.duration() <= 0:
                raise OpError("the timeline is empty")
            if not out:
                stamp = time.strftime("%Y%m%d-%H%M%S")
                out = os.path.join(p.subdir("exports"), f"{slug(p.data['name'])}-{stamp}.mp4")
            else:
                # A bare name or relative path goes in the project's exports folder;
                # only an absolute (or ~) path saves somewhere else.
                out = os.path.expanduser(out.strip())
                if not os.path.isabs(out):
                    out = os.path.join(p.subdir("exports"), out)
                if not os.path.splitext(out)[1]:
                    out += ".mp4"
                out = os.path.abspath(out)
                if os.path.splitext(out)[1].lower() != ".mp4":
                    raise OpError(f"the output must be an .mp4 file: {out}")
                if not os.path.isdir(os.path.dirname(out)):
                    raise OpError(f"the folder does not exist: {os.path.dirname(out)}")
            pending = [c for t in p.data["tracks"] for c in t["clips"] if c.get("status") == "pending"]
        j = self._job("render", f"export: {os.path.basename(out)}")
        j["output"] = out

        def run():
            if pending:
                self.wait_voices([c["id"] for c in pending])
            procs = []
            self.render_procs = procs
            try:
                with self.lock:
                    snapshot = Project(p.path, json.loads(json.dumps(p.data)))
                render.run(snapshot, out, lambda f: self._job_update(j, progress=round(f, 3)), procs, t0, t1)
                self._job_update(j, status="done", progress=1.0)
            except Exception as e:
                self._job_update(j, status="error", error=str(e)[-600:])
        self.render_pool.submit(run)
        return j

    def cancel_render(self):
        for proc in self.render_procs:
            if proc.poll() is None:
                proc.cancelled = True   # on Windows the exit code does not tell
                proc.terminate()
        return True

    def still(self, t):
        with self.lock:
            p = self.project
            snapshot = Project(p.path, json.loads(json.dumps(p.data)))
        out = os.path.join(p.subdir("cache"), f"still_{threading.get_ident()}.jpg")
        render.still(snapshot, float(t), out)
        with open(out, "rb") as f:
            data = f.read()
        oscompat.remove(out)
        return data
