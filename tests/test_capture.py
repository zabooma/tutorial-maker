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
<input placeholder="Name"><p id="o"></p>
<button onclick="setTimeout(()=>{s.textContent='ready'},2000)">Slow</button><p id="s"></p></body>"""


def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=width,height,r_frame_rate:format=duration", "-of", "json", path],
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out)


class MarksTest(unittest.TestCase):
    def test_read_marks(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        with open(os.path.join(d, "a.marks.json"), "w") as fh:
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
        with open(page, "w") as fh:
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
        with open(script, "w") as fh:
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


if __name__ == "__main__":
    unittest.main()
