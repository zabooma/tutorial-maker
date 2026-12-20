"""Tests for app capture. Run: .venv/bin/python -m unittest discover tests"""
import json
import os
import shutil
import subprocess
import tempfile
import unittest

from tutorialmaker import capture
from tutorialmaker.mcp_server import TOOLS, annotate

try:
    import playwright  # noqa: F401
    HAVE_PW = True
except ImportError:
    HAVE_PW = False

PAGE = """<!doctype html><body style="margin:0;font:20px sans-serif">
<button onclick="o.textContent='clicked'">Press me</button>
<label>Name <input placeholder="Name"></label><p id="o"></p>
<button onclick="setTimeout(()=>{s.textContent='ready'},2000)">Slow</button><p id="s"></p></body>"""


def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=width,height,r_frame_rate:format=duration", "-of", "json", path],
                         capture_output=True, text=True, encoding="utf-8", errors="replace", check=True).stdout
    return json.loads(out)


class MarksTest(unittest.TestCase):
    def test_read_marks(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        with open(os.path.join(d, "a.marks.json"), "w", encoding="utf-8") as fh:
            json.dump({"duration": 5.0, "open": 1.25, "end": 4.5}, fh)
        self.assertEqual(capture.read_marks(os.path.join(d, "a.mp4")), {"open": 1.25, "end": 4.5})
        self.assertIsNone(capture.read_marks(os.path.join(d, "missing.mp4")))


class ToolsTest(unittest.TestCase):
    def test_capture_tools_listed(self):
        names = {t["name"] for t in TOOLS}
        for n in ("capture_start", "capture_steps", "capture_start_clip", "capture_stop_clip", "capture_stop",
                  "capture_run_script", "capture_status", "capture_inspect", "capture_screenshot", "place_at_mark"):
            self.assertIn(n, names)
        shot = annotate(next(t for t in TOOLS if t["name"] == "capture_screenshot"))
        self.assertTrue(shot["annotations"]["readOnlyHint"])


@unittest.skipUnless(HAVE_PW and shutil.which("ffmpeg"), "needs Playwright and ffmpeg")
class RecordTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        page = os.path.join(self.dir, "page.html")
        with open(page, "w", encoding="utf-8") as fh:
            fh.write(PAGE)
        self.url = "file://" + page

    def test_clip_is_full_hd_with_marks_and_no_dead_air(self):
        cap = capture.Capture(self.url, os.path.join(self.dir, "clips"), settle_ms=200)
        cap.start()
        self.addCleanup(cap.close)
        cap.start_clip("t1")
        cap.run_steps([
            {"do": "click", "target": {"role": "button", "name": "Press me"}, "ms": 300, "after": 300},
            {"do": "mark", "name": "typed"},
            {"do": "type", "target": {"placeholder": "Name"}, "text": "ab", "delay": 100, "after": 100},
            {"do": "click", "target": {"role": "button", "name": "Slow"}, "ms": 300, "after": 100},
            {"do": "wait_for", "text": "ready", "settle": 0},   # 2 s of real waiting, not recorded
            {"do": "wait", "ms": 300},
        ])
        self.assertEqual(cap.eval("() => document.getElementById('o').textContent"), "clicked")
        r = cap.stop_clip()
        info = probe(r["path"])
        self.assertEqual((info["streams"][0]["width"], info["streams"][0]["height"]), (1920, 1080))
        self.assertEqual(info["streams"][0]["r_frame_rate"], "30/1")
        self.assertLess(float(info["format"]["duration"]), 3.5)   # the 2 s wait_for was cut
        self.assertAlmostEqual(r["duration"], float(info["format"]["duration"]), delta=0.04)
        self.assertEqual(capture.read_marks(r["path"]), r["marks"])
        self.assertAlmostEqual(r["marks"]["typed"], 0.89, delta=0.02)   # move 0.3 + 0.2 + press 0.09 + after 0.3

    def test_missing_target_is_a_clear_error(self):
        cap = capture.Capture(self.url, os.path.join(self.dir, "clips"), settle_ms=0)
        cap.start()
        self.addCleanup(cap.close)
        with self.assertRaisesRegex(capture.CaptureError, "nothing visible matches"):
            cap.run_steps([{"do": "click", "target": {"role": "button", "name": "Nope"}}])

    def test_script_restarts_a_chunk_after_a_renderer_crash(self):
        flag = os.path.join(self.dir, "crashed")
        script = os.path.join(self.dir, "shoot.py")
        with open(script, "w", encoding="utf-8") as fh:
            fh.write(f"""import os
URL = {self.url!r}
OPTIONS = {{"settle_ms": 0}}
def chunk_one(cap):
    cap.start_clip("one")
    cap.click({{"role": "button", "name": "Press me"}}, ms=200, after=200)
    if not os.path.exists({flag!r}):
        open({flag!r}, "w").close()
        cap.page.goto("chrome://crash")
    cap.mark("done")
    cap.wait(200)
    cap.stop_clip()
""")
        lines = []
        clips = capture.run_script(script, emit=lines.append, log=lambda *a: None)
        self.assertEqual([c["name"] for c in clips], ["one"])
        self.assertTrue(any(l.startswith("CRASH one") for l in lines))
        self.assertTrue(os.path.isfile(os.path.join(self.dir, "clips", "one.mp4")))

    def test_recipe_say_and_replay(self):
        out = os.path.join(self.dir, "clips")
        rec = capture.Recipe(os.path.join(self.dir, "capture.json"))   # not in the clips folder
        speech = lambda text, voice, speed: 1.0          # a 1 s line, no TTS needed
        cap = capture.Capture(self.url, out, settle_ms=0, recipe=rec, speech=speech)
        cap.start()
        self.addCleanup(cap.close)
        cap.start_clip("a", setup=[{"do": "jump", "x": 300, "y": 300}])
        cap.run_steps([{"do": "say", "text": "Press it.", "wait": "none"},
                       {"do": "click", "target": {"role": "button", "name": "Press me"}, "ms": 200, "after": 100},
                       {"do": "until_said", "pad": 0}, {"do": "mark", "name": "end"}])
        r = cap.stop_clip()
        self.assertAlmostEqual(r["marks"]["end"], 1.0, delta=0.02)   # held until the line was spoken
        self.assertEqual(capture.read_lines(r["path"])[0]["text"], "Press it.")
        self.assertEqual(capture.read_marks(r["path"]), r["marks"])  # lines are not marks
        cap.start_clip("b")
        cap.run_steps([{"do": "type", "target": {"placeholder": "Name"}, "text": "x", "after": 100}])
        cap.stop_clip()
        cap.start_clip("c", setup=[{"do": "jump", "x": 10, "y": 10}])
        cap.run_steps([{"do": "type", "target": {"label": "Name", "exact": False}, "text": "y", "after": 100}])
        cap.stop_clip()
        cap.close()
        saved = capture.Recipe(rec.path)
        self.assertEqual(saved.names(), ["a", "b", "c"])
        self.assertEqual(saved.data["start"]["out_dir"], out)
        self.assertEqual(saved.clip("a")["setup"], [{"do": "jump", "x": 300, "y": 300}])
        self.assertEqual([s["do"] for s in saved.clip("a")["steps"]], ["say", "click", "until_said", "mark"])
        self.assertEqual(saved.data["start"]["url"], self.url)
        lines = []
        done = capture.run_recipe(rec.path, ["b"], emit=lines.append, log=lambda *a: None, speech=speech)
        self.assertEqual([c["name"] for c in done], ["b"])
        self.assertEqual(lines[:2], ["REPLAY a", "CHUNK b"])     # b has no setup: a is replayed first
        self.assertEqual(os.path.dirname(done[0]["path"]), out)  # the session's clips folder, not the recipe's
        lines = []
        capture.run_recipe(rec.path, ["c"], emit=lines.append, log=lambda *a: None, speech=speech)
        self.assertEqual(lines[0], "CHUNK c")                    # c has setup: nothing replayed

    def test_label_is_exact_by_default(self):
        cap = capture.Capture(self.url, os.path.join(self.dir, "clips"), settle_ms=0)
        cap.start()
        self.addCleanup(cap.close)
        with self.assertRaisesRegex(capture.CaptureError, "nothing visible matches"):
            cap.point({"label": "Nam"})
        cap.point({"label": "Nam", "exact": False})

    def test_contact_sheet(self):
        cap = capture.Capture(self.url, os.path.join(self.dir, "clips"), settle_ms=0)
        cap.start()
        self.addCleanup(cap.close)
        cap.start_clip("s")
        cap.wait(500)
        r = cap.stop_clip()
        jpg = capture.contact_sheet(r["path"], [0, 0.4], ["a", "b"])
        self.assertTrue(jpg.startswith(b"\xff\xd8"))


if __name__ == "__main__":
    unittest.main()
