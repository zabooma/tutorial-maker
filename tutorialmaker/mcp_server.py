"""MCP server (stdio) so agents can edit projects.

It talks to the running editor over its local HTTP API, starting the editor in
the background if it isn't running, so any edits show up live in the browser.
Each MCP connection (one per agent) has its own current project, so several
agents can work on different projects at the same time.
"""
import urllib.parse
import base64
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

from .server import DEFAULT_PORT

PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")

STYLE_SCHEMA = {
    "type": "object",
    "description": "Text style. Any subset of: size (px at project resolution, default 56), bold (bool), "
                   "color and bg (#rrggbb), bgOpacity (0-1, 0 = no box), padding, radius, "
                   "align (left|center|right), maxWidth (wrap width as fraction of frame, default 0.8), "
                   "x and y (box centre as fraction of the frame; default x 0.5, y 0.85 = lower third).",
}

TOOLS = [
    {"name": "get_timeline",
     "description": "Show the open project: settings, total duration, media library, and every clip on each track "
                    "(video, text, voice, audio, music) with ids and times in seconds. Call this first. "
                    "Until you call open_project or new_project, this is the project most recently opened "
                    "by the user.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "list_projects", "description": "List saved projects (most recent first).",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "open_project", "description": "Switch to a saved project by folder name (from list_projects). This changes only "
                    "which project your tools work on; other agents and the user's editor windows are "
                    "not affected.",
     "inputSchema": {"type": "object", "properties": {"folder": {"type": "string"}}, "required": ["folder"]}},
    {"name": "new_project", "description": "Create a new, empty project and switch to it (for your tools only).",
     "inputSchema": {"type": "object", "properties": {
         "name": {"type": "string"}, "width": {"type": "integer", "default": 1920},
         "height": {"type": "integer", "default": 1080}, "fps": {"type": "integer", "default": 30}},
         "required": ["name"]}},
    {"name": "import_media",
     "description": "Add files (screen recordings, images, music, audio) to the project's media library. "
                    "Returns media ids to use with add_clip. Files are referenced in place, not copied.",
     "inputSchema": {"type": "object", "properties": {"paths": {"type": "array", "items": {"type": "string"},
                                                                 "description": "Absolute file paths"}},
                     "required": ["paths"]}},
    {"name": "remove_media",
     "description": "Remove files from the project's media library: the given media_ids, or every imported file "
                    "no clip uses with unused=true. Media still used by a clip is refused (delete the clips first). "
                    "The files on disk are not deleted. This is not an undo step.",
     "inputSchema": {"type": "object", "properties": {
         "media_ids": {"type": "array", "items": {"type": "string"}},
         "unused": {"type": "boolean", "description": "Remove every imported file no clip uses"}}}},
    {"name": "add_clip",
     "description": "Place a media file on a track. Video/image files go on 'video'; audio goes on 'audio' or "
                    "'music' (a video file there contributes only its sound). Omit start to append at the end of "
                    "the track. 'in' is the offset into the source file; duration defaults to the rest of the file "
                    "(5 s for images).",
     "inputSchema": {"type": "object", "properties": {
         "media_id": {"type": "string"}, "track": {"type": "string", "enum": ["video", "audio", "music"]},
         "start": {"type": "number"}, "in": {"type": "number"}, "duration": {"type": "number"},
         "volume": {"type": "number", "description": "0-4, default 1"}}, "required": ["media_id"]}},
    {"name": "add_text",
     "description": "Add a text overlay shown over the video from start for duration seconds. "
                    "Use \\n for line breaks; long lines wrap automatically.",
     "inputSchema": {"type": "object", "properties": {
         "text": {"type": "string"}, "start": {"type": "number"}, "duration": {"type": "number", "default": 4},
         "style": STYLE_SCHEMA, "fade_in": {"type": "number", "default": 0.25},
         "fade_out": {"type": "number", "default": 0.25}}, "required": ["text", "start"]}},
    {"name": "add_voiceover",
     "description": "Generate spoken audio from text with Kokoro and place it on the voiceover track. Waits for "
                    "generation and returns the clip with its real duration, so you can place the next clip after "
                    "it. Omit start to append after the last voiceover clip. In the text, blank lines add a short "
                    "pause and a line like [pause 1.5] adds a longer one. Music is ducked under voiceover.",
     "inputSchema": {"type": "object", "properties": {
         "text": {"type": "string"}, "start": {"type": "number"},
         "voice": {"type": "string", "description": "Voice name from list_voices (default af_heart)"},
         "speed": {"type": "number", "description": "0.5-2.0, default 1"}}, "required": ["text"]}},
    {"name": "update_clip",
     "description": "Change a clip. Fields: start, duration, in, volume, fadeIn, fadeOut, track (moves a clip "
                    "between the audio and music tracks only), text (text and voiceover clips), style (text clips, merged), voice and "
                    "speed (voiceover clips). Changing a voiceover's text/voice/speed regenerates it (waits) and "
                    "resets its duration to the new audio.",
     "inputSchema": {"type": "object", "properties": {
         "clip_id": {"type": "string"}, "changes": {"type": "object"}}, "required": ["clip_id", "changes"]}},
    {"name": "split_clip",
     "description": "Split clips at a timeline time (rounded to a frame). With clip_ids, only those; otherwise every clip "
                    "under that time except voiceovers (half a voiceover would still hold the whole script).",
     "inputSchema": {"type": "object", "properties": {
         "time": {"type": "number"}, "clip_ids": {"type": "array", "items": {"type": "string"}}}, "required": ["time"]}},
    {"name": "delete_clips", "description": "Delete clips by id.",
     "inputSchema": {"type": "object", "properties": {"clip_ids": {"type": "array", "items": {"type": "string"}}},
                     "required": ["clip_ids"]}},
    {"name": "close_gap",
     "description": "On one track, shift every clip that starts at or after `time` left so it closes the gap before it.",
     "inputSchema": {"type": "object", "properties": {
         "track": {"type": "string", "enum": ["video", "text", "voice", "audio", "music"]}, "time": {"type": "number"}},
         "required": ["track", "time"]}},
    {"name": "set_track",
     "description": "Change a track: volume (0-4), muted, and for music: duck (lower under voiceover) and duckLevel (0-1).",
     "inputSchema": {"type": "object", "properties": {
         "track": {"type": "string", "enum": ["video", "text", "voice", "audio", "music"]},
         "volume": {"type": "number"}, "muted": {"type": "boolean"}, "duck": {"type": "boolean"},
         "duckLevel": {"type": "number"}}, "required": ["track"]}},
    {"name": "update_settings", "description": "Change project name, width, height or fps.",
     "inputSchema": {"type": "object", "properties": {
         "name": {"type": "string"}, "width": {"type": "integer"}, "height": {"type": "integer"}, "fps": {"type": "integer"}}}},
    {"name": "undo", "description": "Undo the last edit.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "redo", "description": "Redo the last undone edit.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "list_voices", "description": "List Kokoro voice names. Prefix: a = American, b = British; f/m = female/male.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "get_frame",
     "description": "Render the composited frame (video + text overlays) at a time, as an image. Use it to check "
                    "text placement and what is on screen.",
     "inputSchema": {"type": "object", "properties": {"time": {"type": "number"}}, "required": ["time"]}},
    {"name": "export_video",
     "description": "Render the timeline to an MP4 (H.264/AAC). Waits up to `wait_seconds` (default 600) and returns "
                    "the file path; if still running, returns a job id for export_status.",
     "inputSchema": {"type": "object", "properties": {
         "output": {"type": "string", "description": "File name or relative path (saved in the project's exports folder; .mp4 is added if missing), or an absolute .mp4 path. Default: a timestamped name in the exports folder"},
         "wait_seconds": {"type": "number", "default": 600}}}},
    {"name": "export_status", "description": "Progress of an export started with export_video.",
     "inputSchema": {"type": "object", "properties": {"job_id": {"type": "string"}}, "required": ["job_id"]}},
    {"name": "open_editor", "description": "Open your current project in a new editor window in the user's browser.",
     "inputSchema": {"type": "object", "properties": {}}},
]


class ToolError(Exception):
    pass


class Client:
    GLOBAL = ("/api/projects", "/api/voices", "/api/project/")

    def __init__(self, port):
        self.base = f"http://127.0.0.1:{port}"
        self.port = port
        self.project = None   # this connection's project folder

    def _scoped(self, path):
        if path.startswith(self.GLOBAL):
            return path
        if self.project is None:
            # Start on the project the user opened last, and stay on it.
            self.project = self._req("GET", "/api/state", project=False)["key"]
        return path + ("&" if "?" in path else "?") + "project=" + urllib.parse.quote(self.project)

    def editor_url(self):
        self._scoped("/api/state")
        return f"{self.base}/?project={urllib.parse.quote(self.project)}"

    def _req(self, method, path, body=None, raw=False, timeout=600, project=True):
        if project:
            path = self._scoped(path)
        data = json.dumps(body).encode() if body is not None else None
        headers = {"X-TM": "1", "Content-Type": "application/json"} if method == "POST" else {}
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                out = r.read()
                return out if raw else json.loads(out)
        except urllib.error.HTTPError as e:
            try:
                msg = json.loads(e.read()).get("error")
            except Exception:
                msg = str(e)
            raise ToolError(msg)

    def get(self, path, raw=False):
        return self._ensure(lambda: self._req("GET", path, raw=raw))

    def post(self, path, body=None):
        return self._ensure(lambda: self._req("POST", path, body or {}))

    def _ensure(self, fn):
        try:
            return fn()
        except urllib.error.URLError:
            self._start_server()
            return fn()

    def _start_server(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        env = dict(os.environ, PYTHONPATH=root)
        log = open(os.path.join(os.path.expanduser("~"), ".tutorial-maker.log"), "a")
        subprocess.Popen([sys.executable, "-m", "tutorialmaker", "serve", "--port", str(self.port)],
                         cwd=root, env=env, stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True)
        for _ in range(50):
            time.sleep(0.2)
            try:
                self._req("GET", "/api/projects", timeout=2, project=False)
                return
            except (urllib.error.URLError, ConnectionError):
                continue
        raise ToolError("could not start the editor server")


def _r(v):
    return round(v, 3)


def _text(s):
    return str(s).replace("\\n", "\n")


def _media_info(m):
    d = {"id": m["id"], "file": m["name"], "kind": m["kind"]}
    if m["kind"] == "image":
        d["duration"] = None
        d["note"] = "still image: any length; add_clip defaults to 5 s"
    else:
        d["duration"] = m.get("duration")
    if m.get("width"):
        d["size"] = f"{m['width']}x{m['height']}"
    return d


def summarize(state, base):
    p = state["project"]
    tracks = []
    for t in p["tracks"]:
        clips = []
        for c in t["clips"]:
            d = {"id": c["id"], "start": _r(c["start"]), "end": _r(c["start"] + c["duration"]),
                 "duration": _r(c["duration"])}
            if c["type"] == "media":
                m = p["media"].get(c["mediaId"], {})
                d.update(media_id=c["mediaId"], file=m.get("name"), **{"in": _r(c.get("in", 0))})
                if c.get("volume", 1) != 1:
                    d["volume"] = c["volume"]
            elif c["type"] == "text":
                d.update(text=c["text"], x=c["style"]["x"], y=c["style"]["y"], size=c["style"]["size"])
            elif c["type"] == "voice":
                d.update(text=c["text"], voice=c["voice"], speed=c["speed"], status=c.get("status"))
                if c.get("error"):
                    d["error"] = c["error"]
            for k in ("fadeIn", "fadeOut"):
                if c.get(k):
                    d[k] = c[k]
            clips.append(d)
        info = {"track": t["id"], "volume": t["volume"], "muted": t["muted"], "clips": clips}
        if t["kind"] == "music":
            info.update(duck=t.get("duck"), duckLevel=t.get("duckLevel"))
        tracks.append(info)
    media = [dict(_media_info(m), path=m["path"]) for m in p["media"].values() if not m.get("generated")]
    return {"project": p["name"], "folder": state["folder"], "resolution": f"{p['width']}x{p['height']}",
            "fps": p["fps"], "duration": state["duration"], "media": media, "tracks": tracks,
            "editor": base}


class Server:
    def __init__(self, port):
        self.api = Client(port)

    def op(self, name, args, wait=False):
        return self.api.post("/api/op", {"op": name, "args": args, "wait": wait})

    def call(self, name, a):
        api = self.api
        if name == "get_timeline":
            return summarize(api.get("/api/state"), api.editor_url())
        if name == "list_projects":
            r = api.get("/api/projects")
            if api.project:
                r["current"] = api.project
            return r
        if name in ("open_project", "new_project"):
            if name == "open_project":
                state = api.post("/api/project/open", {"folder": a["folder"]})
            else:
                state = api.post("/api/project/new", a)
            api.project = state["key"]
            return summarize(state, api.editor_url())
        if name == "import_media":
            r = api.post("/api/import", {"paths": a["paths"]})
            return {"media": [_media_info(m) for m in r["media"]], "errors": r["errors"]}
        if name == "remove_media":
            if not a.get("unused") and not a.get("media_ids"):
                raise ToolError("give media_ids, or unused=true")
            return self.op("remove_media", {"mediaIds": a.get("media_ids") or [], "unused": bool(a.get("unused"))})
        if name == "add_clip":
            args = {"mediaId": a["media_id"]}
            for k in ("track", "start", "in", "duration", "volume"):
                if k in a:
                    args[k] = a[k]
            return self.op("add_clip", args)
        if name == "add_text":
            return self.op("add_text", {"text": _text(a["text"]), "start": a["start"], "duration": a.get("duration", 4),
                                        "style": a.get("style"), "fadeIn": a.get("fade_in", 0.25),
                                        "fadeOut": a.get("fade_out", 0.25)})
        if name == "add_voiceover":
            args = {k: a[k] for k in ("text", "start", "voice", "speed") if k in a}
            args["text"] = _text(args.get("text", ""))
            r = self.op("add_voiceover", args, wait=True)
            if r["result"].get("status") == "error":
                raise ToolError(f"speech generation failed: {r['result'].get('error')}")
            return r
        if name == "update_clip":
            changes = dict(a["changes"])
            if "text" in changes:
                changes["text"] = _text(changes["text"])
            return self.op("update_clip", {"clipId": a["clip_id"], "patch": changes}, wait=True)
        if name == "split_clip":
            return self.op("split", {"time": a["time"], "clipIds": a.get("clip_ids")})
        if name == "delete_clips":
            return self.op("delete", {"clipIds": a["clip_ids"]})
        if name == "close_gap":
            return self.op("close_gap", {"track": a["track"], "time": a["time"]})
        if name == "set_track":
            patch = {k: a[k] for k in ("volume", "muted", "duck", "duckLevel") if k in a}
            return self.op("update_track", {"track": a["track"], "patch": patch})
        if name == "update_settings":
            return self.op("update_settings", {"patch": a})
        if name in ("undo", "redo"):
            return self.op(name, {})
        if name == "list_voices":
            return api.get("/api/voices")
        if name == "get_frame":
            jpg = api.get(f"/api/frame?t={float(a['time'])}", raw=True)
            return {"_image": base64.b64encode(jpg).decode()}
        if name == "export_video":
            job = api.post("/api/render", {"output": a.get("output")})
            return self._wait_export(job["id"], float(a.get("wait_seconds", 600)))
        if name == "export_status":
            return self._wait_export(a["job_id"], 0)
        if name == "open_editor":
            import webbrowser
            url = api.editor_url()
            webbrowser.open(url)
            return {"opened": url}
        raise ToolError(f"unknown tool {name}")

    def _wait_export(self, job_id, wait):
        end = time.time() + wait
        while True:
            jobs = {j["id"]: j for j in self.api.get("/api/state")["jobs"]}
            j = jobs.get(job_id)
            if not j:
                raise ToolError("unknown or expired export job")
            if j["status"] == "done":
                return {"status": "done", "output": j["output"]}
            if j["status"] == "error":
                raise ToolError("export failed: " + j.get("error", ""))
            if time.time() >= end:
                return {"status": "running", "job_id": job_id, "progress": j["progress"], "output": j.get("output")}
            time.sleep(0.5)


READ_ONLY = {"get_timeline", "list_projects", "list_voices", "get_frame", "export_status"}
DESTRUCTIVE = {"delete_clips"}   # undoable, but removes work


def annotate(tool):
    """MCP tool hints, so clients can let read-only calls through without asking."""
    name = tool["name"]
    hints = {"readOnlyHint": name in READ_ONLY, "openWorldHint": False}
    if name not in READ_ONLY:
        hints["destructiveHint"] = name in DESTRUCTIVE
    return {**tool, "annotations": hints}


def main(port=None):
    srv = Server(port or DEFAULT_PORT)
    out = sys.stdout

    def send(msg):
        out.write(json.dumps(msg) + "\n")
        out.flush()

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
            continue
        mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
        if mid is None:
            continue  # notifications need no reply
        try:
            if method == "initialize":
                v = params.get("protocolVersion")
                result = {"protocolVersion": v if v in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[1],
                          "capabilities": {"tools": {}},
                          "serverInfo": {"name": "tutorial-maker", "version": "0.1.0"},
                          "instructions": "Edits the Tutorial Maker video project that is open in the editor. "
                                          "Start with get_timeline. Times are in seconds. The user may be "
                                          "watching the editor; edits appear there live and can be undone."}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": [annotate(t) for t in TOOLS]}
            elif method == "tools/call":
                try:
                    r = srv.call(params["name"], params.get("arguments") or {})
                    if isinstance(r, dict) and "_image" in r:
                        content = [{"type": "image", "data": r["_image"], "mimeType": "image/jpeg"}]
                    else:
                        content = [{"type": "text", "text": json.dumps(r, indent=1)}]
                    result = {"content": content}
                except (ToolError, KeyError, ValueError) as e:
                    msg_ = f"missing argument {e.args[0]!r}" if isinstance(e, KeyError) else str(e)
                    result = {"content": [{"type": "text", "text": msg_}], "isError": True}
            else:
                send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"unknown method {method}"}})
                continue
            send({"jsonrpc": "2.0", "id": mid, "result": result})
        except Exception as e:
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": str(e)}})
