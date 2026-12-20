"""Things that differ between Windows, macOS and Linux: text encoding, files
in use, serving the editor, exporting and speech.
Run: python -m unittest discover tests"""
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.request
from unittest import mock

from tutorialmaker import editor as editormod
from tutorialmaker import media as mediamod
from tutorialmaker import oscompat, server, textimg, tts, voiceover

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NAME = "Été – 日本"


def make_video(path, seconds=1):
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc=s=320x180:r=30:d={seconds}",
                    "-f", "lavfi", "-i", f"sine=d={seconds}", "-pix_fmt", "yuv420p", path], check=True)


class TempDirTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)


class CompatTest(TempDirTest):
    def test_replace_waits_for_an_open_file(self):
        a, b = os.path.join(self.root, "a"), os.path.join(self.root, "b")
        for p in (a, b):
            with open(p, "w", encoding="utf-8") as f:
                f.write(p)
        held = open(b, "rb")
        threading.Timer(0.3, held.close).start()
        oscompat.replace(a, b)
        with open(b, encoding="utf-8") as f:
            self.assertEqual(f.read(), a)
        held.close()

    def test_command_path_with_spaces(self):
        p = os.path.join(self.root, "my voice tool")
        open(p, "w", encoding="utf-8").close()
        self.assertEqual(oscompat.split_command(p), [p])
        self.assertEqual(oscompat.split_command('tool "a b" -c'), ["tool", "a b", "-c"])

    def test_slug_is_a_valid_folder_name(self):
        self.assertEqual(editormod.slug("CON"), "_CON")
        self.assertEqual(editormod.slug("Intro."), "Intro")
        self.assertEqual(editormod.slug("Part 1: start"), "Part-1-start")

    def test_overlay_font_is_found(self):
        self.assertTrue(textimg.font_path(False))
        self.assertTrue(textimg.font_path(True))


class ServerTest(TempDirTest):
    def setUp(self):
        super().setUp()
        self.old = getattr(server.Handler, "hub", None)
        server.Handler.hub = editormod.Hub(self.root)
        self.httpd = server.HTTPServer(("127.0.0.1", 0), server.Handler)
        self.httpd.daemon_threads = True
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        server.Handler.hub = self.old

    def test_scripts_are_served_as_javascript(self):
        with urllib.request.urlopen(self.base + "/web/js/app.js") as r:
            self.assertEqual(r.headers.get_content_type(), "text/javascript")

    def test_port_is_not_shared(self):
        with self.assertRaises(OSError):
            server.HTTPServer(self.httpd.server_address, server.Handler).server_close()

    def test_file_can_be_replaced_while_it_is_sent(self):
        p, new = os.path.join(self.root, "v.mp4"), os.path.join(self.root, "new")
        with open(p, "wb") as f:
            f.write(b"a" * 100)
        with open(new, "wb") as f:
            f.write(b"b" * 50)
        with mock.patch.object(oscompat, "WINDOWS", True):
            chunks = server._chunks(p, 10, 80, size=30)
            self.assertEqual(next(chunks), b"a" * 30)
            self.assertEqual(next(chunks), b"a" * 30)
            os.replace(new, p)
            self.assertEqual(list(chunks), [])


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class ExportTest(TempDirTest):
    def setUp(self):
        super().setUp()
        self.ed = editormod.Hub(os.path.join(self.root, NAME)).new_project(NAME)
        self.clip = os.path.join(self.root, NAME + ".mp4")

    def wait(self, job):
        end = time.time() + 120
        while job["status"] not in ("done", "error") and time.time() < end:
            time.sleep(0.05)
        return job

    def build(self, seconds):
        make_video(self.clip, seconds)
        m = self.ed.import_paths([self.clip])["media"][0]
        self.assertEqual(m["name"], NAME + ".mp4")
        self.ed.op("add_clip", {"mediaId": m["id"], "start": 0})
        self.ed.op("add_text", {"text": NAME, "start": 0, "duration": 1})

    def test_export_with_accented_names(self):
        self.build(2)
        self.assertEqual(self.ed.still(0.5)[:2], b"\xff\xd8")
        job = self.wait(self.ed.start_render(NAME + " out"))
        self.assertEqual(job["status"], "done", job.get("error"))
        self.assertAlmostEqual(mediamod.probe(job["output"])["duration"], 2.0, delta=0.1)

    def test_cancelled_export_says_so(self):
        self.build(60)
        job = self.ed.start_render("long")
        end = time.time() + 60
        while not self.ed.render_procs and time.time() < end:
            time.sleep(0.01)
        self.ed.cancel_render()
        self.wait(job)
        self.assertEqual((job["status"], job["error"]), ("error", "cancelled"))
        self.assertFalse(os.path.exists(job["output"] + ".part.mp4"))


class LauncherTest(TempDirTest):
    def test_agent_connects_and_starts_the_editor(self):
        """The launcher speaks MCP in UTF-8 and starts the editor by itself."""
        import socket
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        if not os.path.isfile(oscompat.venv_python(os.path.join(ROOT, ".venv"))):
            self.skipTest("setup has not been run")
        launcher = os.path.join(ROOT, "bin", "tutorial-maker" + (".cmd" if oscompat.WINDOWS else ""))
        msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                 "params": {"name": "new_project", "arguments": {"name": NAME}}}]
        env = dict(os.environ, TM_PROJECTS=self.root, HOME=self.root, USERPROFILE=self.root)
        p = subprocess.run([launcher, "mcp", "--port", str(port)], env=env, capture_output=True, timeout=60,
                           input="".join(json.dumps(m, ensure_ascii=False) + "\n" for m in msgs).encode())
        self.addCleanup(self.stop_editor, port)
        replies = [json.loads(l) for l in p.stdout.decode().splitlines()]
        self.assertEqual(replies[0]["result"]["serverInfo"]["name"], "tutorial-maker", p.stderr)
        self.assertFalse(replies[1]["result"].get("isError"), replies[1])
        names = []
        for d in os.listdir(self.root):
            f = os.path.join(self.root, d, "project.json")
            if os.path.isfile(f):
                with open(f, encoding="utf-8") as fh:
                    names.append(json.load(fh)["name"])
        self.assertIn(NAME, names)

    @staticmethod
    def stop_editor(port):
        """Stop only the editor this test started, found by its own port."""
        if oscompat.WINDOWS:
            subprocess.run(["powershell", "-NoProfile", "-Command",
                            f"Get-NetTCPConnection -LocalPort {port} -State Listen | "
                            "ForEach-Object { Stop-Process -Id $_.OwningProcess -Force }"], capture_output=True)
        else:
            subprocess.run(["pkill", "-f", f"tutorialmaker serve --port {port}$"])


class SpeechTest(TempDirTest):
    def test_speech(self):
        py = oscompat.venv_python(os.path.join(ROOT, ".venv-tts"))
        if voiceover.missing_models() or not os.path.isfile(py):
            self.skipTest("Kokoro is not installed")
        self.assertIn("af_heart", tts.voices())
        out = tts.synthesize("Café – a short test.", "af_heart", 1.0, self.root)
        self.assertGreater(mediamod.probe(out)["duration"], 0.5)


if __name__ == "__main__":
    unittest.main()
