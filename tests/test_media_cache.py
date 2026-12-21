"""Preview files follow their media file when it is replaced on disk.
Run: .venv/bin/python -m unittest discover tests"""
import os
import shutil
import subprocess
import tempfile
import time
import unittest

from tutorialmaker import editor as editormod
from tutorialmaker import media as mediamod


def make_video(path, seconds, color):
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                    f"color=c={color}:s=320x180:r=30:d={seconds}", "-pix_fmt", "yuv420p", path],
                   check=True)


def wait_for(cond, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.1)
    return False


def duration(path):
    return mediamod.probe(path)["duration"]


class CacheFreshTest(unittest.TestCase):
    def test_older_cache_is_stale(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        src, cache = os.path.join(d, "a.mp4"), os.path.join(d, "a.proxy.mp4")
        for p in (src, cache):
            open(p, "w", encoding="utf-8").close()
        now = time.time()
        os.utime(src, (now, now))
        os.utime(cache, (now + 5, now + 5))
        self.assertTrue(mediamod.cache_fresh(cache, src))
        os.utime(cache, (now - 5, now - 5))
        self.assertFalse(mediamod.cache_fresh(cache, src))
        self.assertFalse(mediamod.cache_fresh(os.path.join(d, "missing"), src))

    def test_stamp_changes_with_file(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        src = os.path.join(d, "a.mp4")
        with open(src, "w", encoding="utf-8") as f:
            f.write("one")
        first = mediamod.source_stamp(src)
        with open(src, "w", encoding="utf-8") as f:
            f.write("three")
        self.assertNotEqual(first, mediamod.source_stamp(src))
        self.assertIsNone(mediamod.source_stamp(os.path.join(d, "missing")))


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class ReplacedMediaTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        # Drive the checks by hand rather than from the background watcher.
        interval = editormod.MEDIA_WATCH_INTERVAL
        editormod.MEDIA_WATCH_INTERVAL = 3600
        self.addCleanup(setattr, editormod, "MEDIA_WATCH_INTERVAL", interval)
        self.hub = editormod.Hub(os.path.join(self.root, "projects"))
        self.ed = self.hub.new_project("Cache test")
        self.clip = os.path.join(self.root, "clip.mp4")
        make_video(self.clip, 2, "red")
        self.m = self.ed.import_paths([self.clip])["media"][0]
        self.assertTrue(wait_for(lambda: self.m["proxy"] and self.m["thumbs"]))
        self.cache = mediamod.cache_paths(self.ed.project.subdir("cache"), self.m["id"])

    def replace_clip(self, seconds):
        make_video(self.clip, seconds, "blue")
        later = time.time() + 10
        os.utime(self.clip, (later, later))

    def test_replaced_file_gets_new_previews(self):
        self.replace_clip(3)
        # The first check only notes the change; the next acts once it has settled.
        self.assertFalse(self.ed.check_sources())
        self.assertTrue(self.ed.check_sources())
        self.assertAlmostEqual(self.m["duration"], 3.0, places=1)
        self.assertEqual(self.m["stamp"], mediamod.source_stamp(self.clip))
        # Until the new proxy is ready the editor plays the file itself.
        if not self.m["proxy"]:
            self.assertEqual(self.ed.media_file(self.m["id"], "src"), self.clip)
        self.assertTrue(wait_for(lambda: self.m["proxy"] and self.m["thumbs"]))
        self.assertEqual(self.ed.media_file(self.m["id"], "src"), self.cache["proxy"])
        self.assertAlmostEqual(duration(self.cache["proxy"]), 3.0, places=1)
        self.assertFalse(self.ed.check_sources())

    def test_unchanged_file_is_left_alone(self):
        self.assertFalse(self.ed.check_sources())
        self.assertFalse(self.ed.check_sources())

    def test_stale_previews_on_load_are_made_again(self):
        # As if the clip was retaken while the project was closed.
        self.replace_clip(3)
        self.ed._schedule_media(self.m)
        self.assertFalse(self.m["proxy"])
        self.assertEqual(self.ed.media_file(self.m["id"], "src"), self.clip)
        self.assertIsNone(self.ed.media_file(self.m["id"], "thumbs"))
        self.assertTrue(wait_for(lambda: self.m["proxy"] and self.m["thumbs"]))
        self.assertAlmostEqual(duration(self.cache["proxy"]), 3.0, places=1)


if __name__ == "__main__":
    unittest.main()
