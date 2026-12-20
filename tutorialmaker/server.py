"""Local HTTP server: serves the editor UI, the JSON API and media files.

It listens on 127.0.0.1 only. POST requests must carry an `X-TM: 1` header,
which a web page from another site cannot send without our permission, and
the Host header must be localhost, which blocks DNS-rebinding tricks.
"""
import base64
import json
import mimetypes
import os
import platform
import queue
import shutil
import subprocess
import sys
import threading
import traceback
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import oscompat, textimg, tts
from .editor import Hub
from .media import MediaError
from .model import OpError
from .render import RenderError
from .tts import TTSError

WEB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
# Windows takes these from the registry, which other programs change; browsers
# refuse modules that are not served as JavaScript.
for _ext, _type in ((".js", "text/javascript"), (".css", "text/css"), (".mp4", "video/mp4"),
                    (".wav", "audio/wav"), (".png", "image/png")):
    mimetypes.add_type(_type, _ext)
DEFAULT_PORT = int(os.environ.get("TM_PORT", "8765"))
WINDOWS_PICKER = """
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false
Add-Type -AssemblyName System.Windows.Forms
$owner = New-Object System.Windows.Forms.Form -Property @{TopMost = $true; ShowInTaskbar = $false}
$d = New-Object System.Windows.Forms.OpenFileDialog -Property @{Multiselect = $true; Title = 'Import media'}
if ($d.ShowDialog($owner) -eq 'OK') { $d.FileNames | ForEach-Object { [Console]::WriteLine($_) } }
$owner.Dispose()
"""
USER_ERRORS = (OpError, MediaError, RenderError, TTSError, KeyError, ValueError)


def pick_files():
    """Show the system file chooser and return the chosen paths."""
    if platform.system() == "Darwin":
        script = ('set f to choose file with prompt "Import media" with multiple selections allowed\n'
                  'set out to ""\nrepeat with x in f\nset out to out & POSIX path of x & linefeed\nend repeat\n'
                  'return out')
        p = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, encoding="utf-8", errors="replace")
    elif oscompat.WINDOWS:
        # The owner window keeps the dialog in front of the browser.
        code = base64.b64encode(WINDOWS_PICKER.encode("utf-16-le")).decode()
        p = subprocess.run(["powershell", "-NoProfile", "-STA", "-EncodedCommand", code],
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           creationflags=subprocess.CREATE_NO_WINDOW)
        if p.returncode != 0:
            raise OpError("could not open the file chooser; drop files on the media panel instead")
    elif shutil.which("zenity"):
        p = subprocess.run(["zenity", "--file-selection", "--multiple", "--separator=\n", "--title=Import media"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
    elif shutil.which("kdialog"):
        p = subprocess.run(["kdialog", "--getopenfilename", os.path.expanduser("~"), "--multiple", "--separate-output"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
    else:
        raise OpError("no file chooser available; drop files on the media panel instead")
    return [l for l in p.stdout.splitlines() if l.strip()] if p.returncode == 0 else []


def reveal(path):
    if platform.system() == "Darwin":
        subprocess.Popen(["open", "-R", path])
    elif oscompat.WINDOWS:
        subprocess.Popen(f'explorer /select,"{os.path.normpath(path)}"')
    else:
        subprocess.Popen(["xdg-open", os.path.dirname(path)])


def _chunks(path, start, length, size=1 << 20):
    """Part of a file, piece by piece. A browser may take minutes to read a
    video, and on Windows an open file cannot be replaced by a new preview or
    take, so there the file is closed between pieces."""
    f = open(path, "rb")
    try:
        st = os.fstat(f.fileno())
        stamp = (st.st_size, st.st_mtime_ns)
        pos, end = start, start + length
        while pos < end:
            if f.closed:
                try:
                    f = open(path, "rb")
                except OSError:
                    return
                st = os.fstat(f.fileno())
                if (st.st_size, st.st_mtime_ns) != stamp:
                    return   # replaced meanwhile: the browser asks again
            f.seek(pos)
            data = f.read(min(size, end - pos))
            if oscompat.WINDOWS:
                f.close()
            if not data:
                return
            pos += len(data)
            yield data
    finally:
        f.close()


class HTTPServer(ThreadingHTTPServer):
    # On Windows "reuse address" would let two editors share one port.
    allow_reuse_address = not oscompat.WINDOWS
    allow_reuse_port = False


class Handler(BaseHTTPRequestHandler):
    hub: Hub = None
    port = DEFAULT_PORT
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        if os.environ.get("TM_LOG"):
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    # ---------- helpers ----------

    def _host_ok(self):
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        return host in ("127.0.0.1", "localhost", "[::1]")

    def _send(self, code, body, ctype="application/json", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json_body(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        return json.loads(raw or b"{}")

    def _file(self, path, ctype=None, cache=False):
        if not path or not os.path.isfile(path):
            return self._send(404, {"error": "not found"})
        ctype = ctype or mimetypes.guess_type(path)[0] or "application/octet-stream"
        size = os.path.getsize(path)
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        code = 200
        if rng and rng.startswith("bytes="):
            a, _, b = rng[6:].split(",")[0].partition("-")
            try:
                if a:
                    start = int(a)
                    end = int(b) if b else size - 1
                else:
                    start = max(0, size - int(b))
                end = min(end, size - 1)
                if start > end:
                    raise ValueError
                code = 206
            except ValueError:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
        length = end - start + 1
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "max-age=3600" if cache else "no-cache")
        if code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if self.command == "HEAD":
            return
        try:
            for chunk in _chunks(path, start, length):
                self.wfile.write(chunk)
        except ConnectionError:
            pass

    # ---------- GET ----------

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"error": "bad host"})
        url = urllib.parse.urlparse(self.path)
        path, q = url.path, urllib.parse.parse_qs(url.query)
        hub = self.hub
        try:
            if path == "/" or path == "/index.html":
                if not q.get("project"):
                    # Each window works on the project named in its URL.
                    key = urllib.parse.quote(hub.last_folder())
                    return self._send(302, b"", "text/plain", {"Location": f"/?project={key}"})
                return self._file(os.path.join(WEB, "index.html"), "text/html; charset=utf-8")
            if path == "/sw.js":   # served from the root so it controls the whole app
                return self._file(os.path.join(WEB, "sw.js"), "text/javascript; charset=utf-8")
            if path == "/web/manifest.webmanifest":
                return self._file(os.path.join(WEB, "manifest.webmanifest"), "application/manifest+json")
            if path == "/favicon.ico":
                return self._file(os.path.join(WEB, "icons", "favicon.png"), "image/png")
            if path.startswith("/web/"):
                full = os.path.normpath(os.path.join(WEB, path[5:]))
                if not full.startswith(WEB + os.sep):
                    return self._send(404, {"error": "not found"})
                return self._file(full)
            if path == "/api/projects":
                return self._send(200, {"root": hub.root, "projects": hub.list_projects(),
                                        "open": sorted(hub.sessions)})
            if path == "/api/voices":
                return self._send(200, {"voices": tts.voices(), "default": tts.DEFAULT_VOICE})
            # Everything below belongs to one project, named by ?project=<folder>
            # (the most recently opened project when it is left out).
            ed = hub.get((q.get("project") or [None])[0])
            if path == "/api/state":
                with ed.lock:
                    return self._send(200, ed.state())
            if path == "/api/events":
                return self._events(ed)
            if path == "/api/frame":
                return self._send(200, ed.still(float(q["t"][0])), "image/jpeg")
            if path.startswith("/media/"):
                mid = path[7:]
                return self._file(ed.media_file(mid, "src"))
            if path.startswith("/peaks/"):
                return self._file(ed.media_file(path[7:], "peaks"), "application/json", cache=True)
            if path.startswith("/thumbs/"):
                return self._file(ed.media_file(path[8:], "thumbs"), "image/jpeg", cache=True)
            if path.startswith("/textimg/"):
                png, w, h = ed.text_image(path[9:])
                with open(png, "rb") as f:
                    return self._send(200, f.read(), "image/png")
            return self._send(404, {"error": "not found"})
        except USER_ERRORS as e:
            return self._send(400, {"error": _msg(e)})
        except Exception as e:
            traceback.print_exc()
            return self._send(500, {"error": str(e)})

    def _events(self, ed):
        q = ed.subscribe()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        self.close_connection = True
        try:
            with ed.lock:
                first = json.dumps({"type": "state", **ed.state()})
            self.wfile.write(f"data: {first}\n\n".encode())
            self.wfile.flush()
            while True:
                try:
                    msg = q.get(timeout=15)
                    self.wfile.write(f"data: {msg}\n\n".encode())
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            ed.unsubscribe(q)

    # ---------- POST ----------

    def do_POST(self):
        if not self._host_ok() or self.headers.get("X-TM") != "1":
            return self._send(403, {"error": "forbidden"})
        url = urllib.parse.urlparse(self.path)
        path, q = url.path, urllib.parse.parse_qs(url.query)
        hub = self.hub
        try:
            if path == "/api/upload":
                return self._upload(hub.get((q.get("project") or [None])[0]), q)
            body = self._json_body()
            if path == "/api/project/new":
                ed = hub.new_project(body.get("name") or "Untitled", body.get("width", 1920),
                                     body.get("height", 1080), body.get("fps", 30))
                with ed.lock:
                    return self._send(200, ed.state())
            if path == "/api/project/open":
                ed = hub.open_project(body["folder"])
                with ed.lock:
                    return self._send(200, ed.state())
            if path == "/api/reveal":
                p = body["path"]
                if not os.path.exists(p):
                    raise OpError("file not found")
                reveal(p)
                return self._send(200, {"ok": True})
            ed = hub.get((q.get("project") or [None])[0])
            if path == "/api/op":
                result = ed.op(body["op"], body.get("args"))
                if body.get("wait") and body["op"] in ("add_voiceover", "update_clip", "regenerate"):
                    ids = [r["id"] for r in (result if isinstance(result, list) else [result])
                           if isinstance(r, dict) and r.get("type") == "voice"]
                    ed.wait_voices(ids)
                    with ed.lock:
                        result = [ed.project.find_clip(i)[1] for i in ids] if isinstance(result, list) else \
                            (ed.project.find_clip(ids[0])[1] if ids else result)
                with ed.lock:
                    return self._send(200, {"result": result, "rev": ed.project.rev,
                                            "duration": ed.project.duration()})
            if path == "/api/import":
                return self._send(200, ed.import_paths(body["paths"]))
            if path == "/api/pick":
                paths = pick_files()
                return self._send(200, ed.import_paths(paths) if paths else {"media": [], "errors": []})
            if path == "/api/render":
                return self._send(200, ed.start_render(body.get("output"), float(body.get("from", 0)),
                                                       body.get("to")))
            if path == "/api/render/cancel":
                return self._send(200, {"ok": ed.cancel_render()})
            return self._send(404, {"error": "not found"})
        except USER_ERRORS as e:
            return self._send(400, {"error": _msg(e)})
        except Exception as e:
            traceback.print_exc()
            return self._send(500, {"error": str(e)})

    def _upload(self, ed, q):
        """Save a dropped file into the project's uploads folder and import it."""
        name = os.path.basename(q.get("name", ["upload"])[0]) or "upload"
        n = int(self.headers.get("Content-Length") or 0)
        d = ed.project.subdir("uploads")
        base, ext = os.path.splitext(name)
        dest, i = os.path.join(d, name), 2
        while os.path.exists(dest):
            dest, i = os.path.join(d, f"{base}-{i}{ext}"), i + 1
        with open(dest + ".part", "wb") as f:
            left = n
            while left > 0:
                chunk = self.rfile.read(min(1 << 20, left))
                if not chunk:
                    break
                f.write(chunk)
                left -= len(chunk)
        oscompat.replace(dest + ".part", dest)
        return self._send(200, ed.import_paths([dest]))


def _msg(e):
    if isinstance(e, KeyError):
        return f"missing argument {e.args[0]!r}"
    return str(e)


def serve(port=DEFAULT_PORT, open_browser=False, root=None):
    Handler.hub = Hub(root)
    Handler.port = port
    httpd = HTTPServer(("127.0.0.1", port), Handler)
    httpd.daemon_threads = True
    url = f"http://127.0.0.1:{port}/"
    print(f"Tutorial Maker running at {url}  (projects in {Handler.hub.root})", flush=True)
    if open_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
