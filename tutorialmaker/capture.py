"""App capture: record tutorial clips of a web app with Playwright.

A Capture drives headless Chromium with a visible, animated cursor and records
the page through the CDP screencast. Time in a clip is virtual: it moves only
by scripted durations (cursor moves, holds, typing), so slow rendering on the
capture machine never stretches the motion, and waiting for the app (loading,
toolpath generation, simulation) leaves no dead air. stop_clip() encodes a
constant 30 fps H.264 MP4 and writes the named marks to <clip>.marks.json.

The default 1600x900 CSS viewport at device scale 1.2 gives 1920x1080 frames.
Needs `pip install playwright` and its Chromium (`playwright install chromium`).
"""
import base64
import bisect
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time

from . import oscompat

CHROMIUM_ARGS = ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"]

CURSOR_CSS = """#__cur{position:fixed;z-index:2147483647;pointer-events:none;width:22px;height:22px;left:0;top:0;transform:translate(-3px,-2px)}
#__cur.down svg{transform:scale(.85)} #__ring{position:fixed;z-index:2147483646;pointer-events:none;width:34px;height:34px;border-radius:50%;border:3px solid rgba(37,99,235,.7);transform:translate(-50%,-50%) scale(.3);opacity:0;transition:transform .35s ease-out,opacity .45s}"""

# Installed on every document (so it survives reloads); headless has no cursor.
CURSOR_JS = """(() => {
  const css = %s;
  const install = () => {
    if (document.getElementById('__cur') || !document.body) return;
    const st = document.createElement('style'); st.textContent = css; document.head.appendChild(st);
    const c = document.createElement('div'); c.id = '__cur';
    c.innerHTML = '<svg width="22" height="22" viewBox="0 0 22 22"><path d="M2 2 L2 18 L6.5 13.8 L9.6 20.5 L12.4 19.2 L9.4 12.6 L15.5 12.6 Z" fill="#111" stroke="#fff" stroke-width="1.4" stroke-linejoin="round"/></svg>';
    const p = window.__curPos || [-100, -100]; c.style.left = p[0] + 'px'; c.style.top = p[1] + 'px';
    document.body.appendChild(c);
    const r = document.createElement('div'); r.id = '__ring'; document.body.appendChild(r);
    window.addEventListener('mousemove', (e) => { window.__curPos = [e.clientX, e.clientY]; c.style.left = e.clientX + 'px'; c.style.top = e.clientY + 'px' }, true);
    window.addEventListener('mousedown', (e) => { c.classList.add('down'); r.style.transition = 'none'; r.style.left = e.clientX + 'px'; r.style.top = e.clientY + 'px'; r.style.opacity = '1'; r.style.transform = 'translate(-50%%,-50%%) scale(.3)'; requestAnimationFrame(() => { r.style.transition = ''; r.style.transform = 'translate(-50%%,-50%%) scale(1.3)'; r.style.opacity = '0' }) }, true);
    window.addEventListener('mouseup', () => c.classList.remove('down'), true);
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', install); else install();
})()""" % json.dumps(CURSOR_CSS)

SEED_JS = """(ls) => { if (!sessionStorage.getItem('__tmSeeded')) { for (const [k, v] of Object.entries(ls)) localStorage.setItem(k, v); sessionStorage.setItem('__tmSeeded', '1') } }"""


class CaptureError(Exception):
    pass


class RendererCrashed(CaptureError):
    pass


def _ease(t):
    return 2 * t * t if t < 0.5 else 1 - (-2 * t + 2) ** 2 / 2


class Clip:
    def __init__(self, cap, name, out_dir):
        self.cap, self.name, self.out_dir = cap, name, out_dir
        self.dir = os.path.join(out_dir, f".frames-{name}")
        shutil.rmtree(self.dir, ignore_errors=True)
        os.makedirs(self.dir)
        self.frames = []      # (jpeg path, wall time the frame was drawn)
        self.marks = {}
        self.lines = []       # narration from say steps: {mark, text, voice, speed, duration}
        self.setup = []       # steps run before recording (saved in the recipe)
        self.steps = []       # recorded steps (saved in the recipe)
        self.said_until = 0.0
        self.t0 = cap.t

    def on_frame(self, f):
        p = os.path.join(self.dir, f"{len(self.frames):05d}.jpg")
        with open(p, "wb") as fh:
            fh.write(base64.b64decode(f["data"]))
        self.frames.append((p, f.get("metadata", {}).get("timestamp") or time.time()))

    def mark(self, name):
        self.marks[name] = round(self.cap.t - self.t0, 2)
        return self.marks[name]

    def encode(self, t_end):
        """Constant-rate MP4: output frame k shows the newest screencast frame
        captured by virtual time k/fps, so marks line up exactly with the video."""
        if not self.frames:
            raise CaptureError(f"clip {self.name!r} got no frames")
        fps = self.cap.fps
        n = max(1, round((t_end - self.t0) * fps))
        to_v = self.cap.virtual_time
        frames = sorted(((p, min(max(to_v(w), self.t0), t_end)) for p, w in self.frames), key=lambda f: f[1])
        out = os.path.join(self.out_dir, f"{self.name}.mp4")
        w, h = self.cap.out_size
        proc = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "image2pipe", "-framerate", str(fps),
                                 "-c:v", "mjpeg", "-i", "-", "-vf", f"scale={w}:{h}:flags=lanczos,format=yuv420p",
                                 "-r", str(fps), "-c:v", "libx264", "-crf", "18", "-preset", "medium", out],
                                stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        j, cur, data = 0, None, b""
        try:
            for k in range(n):
                t = self.t0 + (k + 0.5) / fps
                while j + 1 < len(frames) and frames[j + 1][1] <= t:
                    j += 1
                if frames[j][0] != cur:
                    cur = frames[j][0]
                    with open(cur, "rb") as fh:
                        data = fh.read()
                proc.stdin.write(data)
            proc.stdin.close()
        except OSError:   # ffmpeg stopped reading; its exit code and message follow
            pass
        err = proc.stderr.read().decode(errors="replace")
        proc.stderr.close()
        proc.wait()
        shutil.rmtree(self.dir, ignore_errors=True)
        if proc.returncode:
            raise CaptureError("ffmpeg failed: " + err.strip()[-400:])
        duration = round(t_end - self.t0, 2)
        with open(os.path.join(self.out_dir, f"{self.name}.marks.json"), "w", encoding="utf-8") as fh:
            json.dump({"duration": duration, **self.marks, **({"lines": self.lines} if self.lines else {})}, fh)
        r = {"path": out, "name": self.name, "duration": duration, "frames": len(self.frames),
             "marks": dict(self.marks)}
        if self.lines:
            r["lines"] = list(self.lines)
        return r


class Capture:
    """One browser page to record. Times given to actions are milliseconds."""

    def __init__(self, url, out_dir, width=1600, height=900, dpr=1.2, color_scheme="light",
                 local_storage=None, ready=None, settle_ms=1500, fps=30, headless=True, log=None,
                 recipe=None, speech=None, base_dir=None):
        self.url, self.out_dir = url, os.path.abspath(os.path.expanduser(out_dir))
        self.width, self.height, self.dpr = int(width), int(height), float(dpr)
        self.out_size = (round(self.width * self.dpr / 2) * 2, round(self.height * self.dpr / 2) * 2)
        self.color_scheme, self.local_storage = color_scheme, dict(local_storage or {})
        self.ready, self.settle_ms, self.fps, self.headless = ready, settle_ms, int(fps), headless
        self.log = log or (lambda *a: print(*a, file=sys.stderr))
        self.t = 0.0          # virtual clock, seconds
        self.segs = []        # (wall start, wall end, virtual start, virtual end) of each recorded wait
        self.x, self.y = self.width / 2, self.height / 2
        self.clip = None
        self.crashed = False
        self._pw = self.browser = self.page = self.cdp = None
        self.options = {"url": url, "out_dir": self.out_dir, "width": self.width, "height": self.height, "dpr": self.dpr,
                        "color_scheme": color_scheme, "local_storage": self.local_storage, "ready": ready,
                        "settle_ms": settle_ms}
        self.recipe = recipe          # Recipe: where finished clips' steps are saved
        self.speech = speech          # (text, voice, speed) -> seconds, for say steps
        self.base_dir = base_dir or self.out_dir   # relative file paths in steps

    # -- lifecycle
    def start(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise CaptureError(f"Playwright is not installed: run {oscompat.SETUP} again")
        os.makedirs(self.out_dir, exist_ok=True)
        self._pw = sync_playwright().start()
        try:
            self.browser = self._pw.chromium.launch(headless=self.headless, args=CHROMIUM_ARGS)
            ctx = self.browser.new_context(viewport={"width": self.width, "height": self.height},
                                           device_scale_factor=self.dpr, color_scheme=self.color_scheme,
                                           accept_downloads=True)
            if self.local_storage:
                ctx.add_init_script(script=f"({SEED_JS})({json.dumps(self.local_storage)})")
            ctx.add_init_script(script="try { delete window.showSaveFilePicker; window.showSaveFilePicker = undefined } catch {}")
            ctx.add_init_script(script=CURSOR_JS)
            self.page = ctx.new_page()
            self.page.on("pageerror", lambda e: self.log("pageerror:", str(e)[:300]))
            self.page.on("dialog", self._on_dialog)
            self.page.on("crash", self._on_crash)
            self.page.goto(self.url)
            if self.ready:
                self.page.wait_for_function(self.ready, timeout=120000)
            self.page.wait_for_timeout(self.settle_ms)
            self.cdp = ctx.new_cdp_session(self.page)
            self.page.mouse.move(self.x, self.y)
        except Exception:
            self.close()
            raise
        return self

    def _on_dialog(self, d):
        self.log("dialog:", d.message[:200])
        d.accept()

    def _on_crash(self, *_):
        self.crashed = True
        self.log("renderer crashed")

    def close(self):
        if self.clip:
            # No Page.stopScreencast here: a CDP call to a crashed page never
            # returns, and closing the browser ends the screencast anyway.
            shutil.rmtree(self.clip.dir, ignore_errors=True)
            self.clip = None
        for fn in (lambda: self.browser and self.browser.close(), lambda: self._pw and self._pw.stop()):
            try:
                fn()
            except Exception:
                pass
        self._pw = self.browser = self.page = self.cdp = None

    def _check(self):
        if self.crashed:
            raise RendererCrashed("the browser renderer crashed")
        if not self.page:
            raise CaptureError("no capture session; start one first")

    def _alive(self):
        """Check the renderer before a raw CDP call (which would hang on a crashed page)."""
        self._check()
        try:
            self.page.evaluate("1")
        except Exception as e:
            if "crash" in str(e).lower():
                self.crashed = True
                raise RendererCrashed("the browser renderer crashed")
            raise

    # -- clock
    def wait(self, ms):
        """Hold for ms of clip time (the app keeps running and is recorded)."""
        self._check()
        w0, v0 = time.time(), self.t
        self.page.wait_for_timeout(ms)
        self.t = v0 + ms / 1000
        self.segs.append((w0, time.time(), v0, self.t))

    def virtual_time(self, wall):
        """Clip time of something drawn at a wall-clock time. Time between the
        recorded waits (real waiting, slow calls) collapses to a point."""
        i = bisect.bisect_right(self.segs, (wall, float("inf"))) - 1
        if i < 0:
            return self.segs[0][2] if self.segs else self.t
        w0, w1, v0, v1 = self.segs[i]
        if wall >= w1 or w1 <= w0:
            return v1
        return v0 + (wall - w0) / (w1 - w0) * (v1 - v0)

    def settle(self, ms):
        """Wait real time that is cut from the clip."""
        self._check()
        self.page.wait_for_timeout(ms)

    # -- targets
    def locate(self, target):
        """A Playwright Locator, a selector string, or a dict:
        role+name, text, label, placeholder, title, alt, testid or selector; with
        optional exact, has_text, within (another target), nth, visible (default true).
        label matches the whole label unless exact is false; the others match parts."""
        from playwright.sync_api import Locator
        if isinstance(target, Locator):
            return target
        p = self.page
        if isinstance(target, str):
            return p.locator(target).first
        if not isinstance(target, dict):
            raise CaptureError(f"bad target {target!r}")
        root = self.locate(target["within"]) if target.get("within") else p
        exact = target.get("exact")
        if "role" in target:
            kw = {"name": target["name"]} if "name" in target else {}
            if exact is not None:
                kw["exact"] = exact
            loc = root.get_by_role(target["role"], **kw)
        elif "text" in target:
            loc = root.get_by_text(target["text"], exact=bool(exact))
        elif "label" in target:
            loc = root.get_by_label(target["label"], exact=True if exact is None else bool(exact))
        elif "placeholder" in target:
            loc = root.get_by_placeholder(target["placeholder"], exact=bool(exact))
        elif "title" in target:
            loc = root.get_by_title(target["title"], exact=bool(exact))
        elif "alt" in target:
            loc = root.get_by_alt_text(target["alt"], exact=bool(exact))
        elif "testid" in target:
            loc = root.get_by_test_id(target["testid"])
        elif "selector" in target:
            loc = root.locator(target["selector"])
        else:
            raise CaptureError(f"target needs role, text, label, placeholder, title, alt, testid or selector: {target!r}")
        if target.get("has_text"):
            loc = loc.filter(has_text=target["has_text"])
        if target.get("visible", True):
            loc = loc.filter(visible=True)
        return loc.nth(int(target["nth"])) if "nth" in target else loc.first

    def point(self, target):
        """(x, y) for a target, or a dict with x and y in CSS pixels."""
        if isinstance(target, dict) and "x" in target and "y" in target:
            return float(target["x"]), float(target["y"])
        if isinstance(target, (list, tuple)) and len(target) == 2:
            return float(target[0]), float(target[1])
        self._check()
        loc = self.locate(target)
        try:
            loc.wait_for(state="visible", timeout=10000)
        except Exception:
            raise CaptureError(f"nothing visible matches {target!r} (capture_inspect lists roles and names)")
        loc.scroll_into_view_if_needed(timeout=10000)
        b = loc.bounding_box(timeout=10000)
        if not b:
            raise CaptureError(f"target is not on screen: {target!r}")
        return b["x"] + b["width"] / 2, b["y"] + b["height"] / 2

    # -- cursor
    def move_to(self, x, y, ms=600):
        self._check()
        steps = max(8, round(ms / 16))
        x0, y0 = self.x, self.y
        for i in range(1, steps + 1):
            e = _ease(i / steps)
            self.page.mouse.move(x0 + (x - x0) * e, y0 + (y - y0) * e)
            self.wait(ms / steps)
        self.x, self.y = x, y

    def jump_to(self, x, y):
        """Put the cursor somewhere without animating (before a clip starts)."""
        self._check()
        self.page.mouse.move(x, y)
        self.x, self.y = x, y

    def hover(self, target, ms=600, hold=0):
        self.move_to(*self.point(target), ms)
        if hold:
            self.wait(hold)

    def click(self, target, ms=600, after=700, button="left", count=1):
        self.move_to(*self.point(target), ms)
        self.wait(200)
        for i in range(count):
            self.page.mouse.down(button=button, click_count=i + 1)
            self.wait(90)
            self.page.mouse.up(button=button, click_count=i + 1)
            if i + 1 < count:
                self.wait(60)
        self.wait(after)

    def type(self, target, text, delay=110, clear=True, ms=600, enter=False, tab=False, after=400):
        """Click a field, optionally select what is in it, and type at a visible pace."""
        if target is not None:
            loc = self.locate(target) if not isinstance(target, dict) or "x" not in target else None
            self.click(target, ms=ms, after=200)
            if clear and loc is not None:
                try:
                    loc.select_text(timeout=2000)
                except Exception:
                    self.page.keyboard.press("ControlOrMeta+a")
                self.wait(150)
        for ch in str(text):
            self.page.keyboard.type(ch)
            self.wait(delay)
        if enter or tab:
            self.wait(250)
            self.page.keyboard.press("Enter" if enter else "Tab")
        self.wait(after)

    def key(self, keys, after=300, repeat=1):
        self._check()
        for _ in range(int(repeat)):
            self.page.keyboard.press(keys)
            self.wait(80)
        self.wait(after)

    def drag(self, start, end, ms=1200, after=200):
        x0, y0 = self.point(start)
        self.move_to(x0, y0, 500)
        self.page.mouse.down()
        self.wait(120)
        self.move_to(*self.point(end), ms)
        self.page.mouse.up()
        self.wait(after)

    def scroll(self, target=None, dy=100, dx=0, ticks=1, ms=600, gap=120, settle=0):
        if target is not None:
            self.move_to(*self.point(target), ms)
        for _ in range(int(ticks)):
            self.page.mouse.wheel(dx, dy)
            self.wait(gap)
        if settle:
            self.settle(settle)

    def set_files(self, target, files):
        self._check()
        self.locate(target).set_input_files(files)

    def wait_for(self, text=None, target=None, js=None, state="visible", timeout=60000, settle=300):
        """Wait (real time, cut from the clip) for text, an element or a JS condition."""
        self._check()
        if js:
            self.page.wait_for_function(js, timeout=timeout)
        elif text is not None:
            self.page.get_by_text(text).filter(visible=True).first.wait_for(state="visible", timeout=timeout)
        elif target is not None:
            self.locate(target).wait_for(state=state, timeout=timeout)
        else:
            raise CaptureError("wait_for needs text, target or js")
        if settle:
            self.settle(settle)

    def path(self, p):
        return os.path.join(self.base_dir, os.path.expanduser(p))

    def say(self, text, voice=None, speed=1.0, name=None, wait="full", pad=300):
        """Narration: mark this point for a voiceover line and, by default, hold
        until it has been spoken (wait="none" carries on while it is spoken)."""
        if not self.clip:
            raise CaptureError("say needs a recording clip")
        if not self.speech:
            raise CaptureError("say needs speech generation (not available here)")
        speed = float(speed or 1.0)
        dur = self.speech(text, voice, speed)
        name = name or f"line{len(self.clip.lines) + 1}"
        t = self.mark(name)
        self.clip.lines.append({"mark": name, "text": text, "voice": voice, "speed": speed,
                                "duration": round(dur, 3)})
        self.clip.steps.append({"do": "say", "text": text, **({"voice": voice} if voice else {}),
                                **({"speed": speed} if speed != 1.0 else {}), "name": name, "wait": wait,
                                "pad": pad})
        self.clip.said_until = self.t + dur
        if wait != "none":
            self.wait(dur * 1000 + pad)
        return {"mark": name, "at": t, "duration": round(dur, 3)}

    def until_said(self, pad=300):
        """Hold until the last say line has been spoken."""
        if self.clip and self.clip.said_until > self.t:
            self.wait((self.clip.said_until - self.t) * 1000 + pad)

    def eval(self, js, arg=None):
        self._check()
        return self.page.evaluate(js, arg)

    def screenshot(self):
        self._check()
        return self.page.screenshot(type="jpeg", quality=80)

    # -- checkpoints (JSON files a script uses to restart a chunk)
    def save_checkpoint(self, path, data):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(data if isinstance(data, str) else json.dumps(data))

    # -- clips
    def start_clip(self, name, setup=None):
        """Run the setup steps (not recorded; saved with the clip so a retake
        starts from the same state), then start recording."""
        self._alive()
        if self.clip:
            raise CaptureError(f"clip {self.clip.name!r} is still recording; stop it first")
        if not name or os.path.basename(name) != name or name.startswith("."):
            raise CaptureError(f"bad clip name {name!r}")
        setup = list(setup or [])
        if setup:
            try:
                self.run_steps(setup)
            except CaptureError as e:
                raise CaptureError(f"setup: {e}")
        self.clip = Clip(self, name, self.out_dir)
        self.clip.setup = setup
        clip = self.clip

        def on_frame(f):
            if self.clip is clip:
                clip.on_frame(f)
            try:
                self.cdp.send("Page.screencastFrameAck", {"sessionId": f["sessionId"]})
            except Exception:
                pass
        self._frame_handler = on_frame
        self.cdp.on("Page.screencastFrame", on_frame)
        w, h = self.out_size
        self.cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 92, "maxWidth": w, "maxHeight": h,
                                               "everyNthFrame": 1})
        return name

    def mark(self, name):
        if not self.clip:
            raise CaptureError("no clip is recording")
        t = self.clip.mark(name)
        self.log(f"  mark {self.clip.name} {name} {t}")
        return t

    def stop_clip(self):
        self._alive()
        if not self.clip:
            raise CaptureError("no clip is recording")
        self.settle(150)   # let the last frames of the clip arrive
        clip, t_end = self.clip, self.t
        if not clip.frames:
            # Chromium sends frames only when the page repaints. Nothing moved
            # in this clip, so one still shows all of it.
            p = os.path.join(clip.dir, "still.jpg")
            self.page.screenshot(path=p, type="jpeg", quality=92)
            clip.frames.append((p, 0.0))   # clamped to the clip's start
        try:
            self.cdp.send("Page.stopScreencast")
        finally:
            self.cdp.remove_listener("Page.screencastFrame", self._frame_handler)
            self.clip = None
        r = clip.encode(t_end)
        self.log(f"clip {r['name']} {r['frames']} frames {r['duration']}s")
        if self.recipe is not None:
            self.recipe.put(clip.name, clip.setup, clip.steps, self.options)
            r["recipe"] = self.recipe.path
        return r

    def discard_clip(self):
        if not self.clip:
            raise CaptureError("no clip is recording")
        self._alive()
        try:
            self.cdp.send("Page.stopScreencast")
        finally:
            self.cdp.remove_listener("Page.screencastFrame", self._frame_handler)
            shutil.rmtree(self.clip.dir, ignore_errors=True)
            self.clip = None

    # -- JSON steps (what the MCP tools and simple scripts use)
    def run_step(self, s):
        s = dict(s)
        do = s.pop("do", None)
        tgt = s.pop("target", None)
        if do == "click":
            self.click(tgt, **_pick(s, "ms", "after", "button", "count"))
        elif do == "double_click":
            self.click(tgt, count=2, **_pick(s, "ms", "after"))
        elif do == "hover":
            self.hover(tgt, **_pick(s, "ms", "hold"))
        elif do == "move":
            self.move_to(*self.point(tgt if tgt is not None else s), s.get("ms", 600))
        elif do == "type":
            self.type(tgt, s["text"], **_pick(s, "delay", "clear", "ms", "enter", "tab", "after"))
        elif do == "key":
            self.key(s["key"], **_pick(s, "after", "repeat"))
        elif do == "drag":
            self.drag(s.get("from", tgt), s["to"], **_pick(s, "ms", "after"))
        elif do == "scroll":
            self.scroll(tgt, **_pick(s, "dy", "dx", "ticks", "ms", "gap", "settle"))
        elif do == "wait":
            self.wait(s["ms"])
        elif do == "settle":
            self.settle(s["ms"])
        elif do == "wait_for":
            self.wait_for(target=tgt, **_pick(s, "text", "js", "state", "timeout", "settle"))
        elif do == "set_files":
            files = s["files"] if isinstance(s["files"], list) else [s["files"]]
            self.set_files(tgt, [self.path(f) for f in files])
        elif do == "eval":
            arg = s.get("arg")
            if s.get("arg_file"):
                with open(self.path(s["arg_file"]), errors="replace", encoding="utf-8") as fh:
                    arg = fh.read()
            return self.eval(s["js"], arg)
        elif do == "say":
            return self.say(s["text"], **_pick(s, "voice", "speed", "name", "wait", "pad"))
        elif do == "until_said":
            self.until_said(**_pick(s, "pad"))
        elif do == "mark":
            return self.mark(s["name"])
        elif do == "jump":
            self.jump_to(*self.point(tgt if tgt is not None else s))
        else:
            raise CaptureError(f"unknown step {do!r}; use click, double_click, hover, move, jump, type, key, "
                               "drag, scroll, wait, settle, wait_for, set_files, eval, say, until_said or mark")

    def run_steps(self, steps):
        out = []
        for i, s in enumerate(steps):
            try:
                r = self.run_step(s)
            except CaptureError:
                raise
            except Exception as e:
                raise CaptureError(f"step {i + 1} ({s.get('do')}) failed: {str(e).splitlines()[0][:300]}")
            if self.clip is not None and s.get("do") not in ("say",):
                self.clip.steps.append(s)
            if r is not None:
                out.append({"step": i + 1, "result": r})
        return out


def _pick(d, *keys):
    return {k: d[k] for k in keys if k in d}


def read_marks(media_path):
    """The marks saved next to a recorded clip, or None."""
    p = os.path.splitext(media_path)[0] + ".marks.json"
    try:
        with open(p, encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return None
    return {k: v for k, v in d.items() if k not in ("duration", "lines")}


def mediamod_duration(path):
    from . import media as mediamod
    return mediamod.probe(path)["duration"]


def read_lines(media_path):
    """Narration lines (from say steps) saved next to a recorded clip."""
    p = os.path.splitext(media_path)[0] + ".marks.json"
    try:
        with open(p, encoding="utf-8") as fh:
            return json.load(fh).get("lines") or []
    except (OSError, ValueError):
        return []


def speech_in(cache_dir):
    """A speech-duration function that generates Kokoro audio into cache_dir
    (the project's tts folder, so the editor reuses it for the voiceover)."""
    from . import media as mediamod, tts

    def speech(text, voice, speed):
        try:
            path = tts.synthesize(text, voice or tts.DEFAULT_VOICE, float(speed or 1.0), cache_dir)
        except tts.TTSError as e:
            raise CaptureError(f"speech generation failed: {e}")
        return mediamod.probe(path)["duration"]
    os.makedirs(cache_dir, exist_ok=True)
    return speech


def contact_sheet(video, times, labels=None, cols=3, width=640):
    """A JPEG grid of frames of a video at the given times, labelled."""
    from io import BytesIO
    from PIL import Image, ImageDraw, ImageFont
    labels = labels or [f"{t:.2f}s" for t in times]
    tiles = []
    for t in times:
        out = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{max(0, t):.3f}", "-i", video, "-frames:v", "1",
                              "-vf", f"scale={width}:-2", "-f", "image2pipe", "-c:v", "mjpeg", "-"],
                             capture_output=True)
        if out.returncode or not out.stdout:
            raise CaptureError(f"could not read a frame at {t:.2f}s of {os.path.basename(video)}")
        tiles.append(Image.open(BytesIO(out.stdout)).convert("RGB"))
    w, h = tiles[0].size
    cols = max(1, min(cols, len(tiles)))
    rows = (len(tiles) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * w + (cols - 1) * 6, rows * (h + 30) + (rows - 1) * 6), "#222")
    draw = ImageDraw.Draw(sheet)
    try:
        font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 20)
    except OSError:
        font = ImageFont.load_default()
    for i, (im, lab) in enumerate(zip(tiles, labels)):
        x, y = (i % cols) * (w + 6), (i // cols) * (h + 36)
        sheet.paste(im, (x, y + 30))
        draw.text((x + 6, y + 4), lab, fill="#fff", font=font)
    buf = BytesIO()
    sheet.save(buf, "JPEG", quality=82)
    return buf.getvalue()


class Recipe:
    """The clips of a capture session: start options, and each clip's setup
    and recorded steps, in order. Saved as JSON after every clip so the
    session can be re-recorded (capture_retake, capture_run_script)."""

    def __init__(self, path):
        self.path = os.path.abspath(os.path.expanduser(path))
        self.data = {"version": 1, "start": {}, "clips": []}
        if os.path.isfile(self.path):
            with open(self.path, encoding="utf-8") as fh:
                self.data = json.load(fh)

    def clip(self, name):
        return next((c for c in self.data["clips"] if c["name"] == name), None)

    def names(self):
        return [c["name"] for c in self.data["clips"]]

    def put(self, name, setup, steps, options=None):
        if options:
            self.data["start"] = {k: v for k, v in options.items() if v not in (None, {})}
        entry = {"name": name, "setup": list(setup), "steps": list(steps)}
        old = self.clip(name)
        if old:
            self.data["clips"][self.data["clips"].index(old)] = entry
        else:
            self.data["clips"].append(entry)
        self.save()

    def save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.data, fh, indent=1)
        oscompat.replace(tmp, self.path)


def run_recipe(path, names=None, start_from=None, retries=2, out_dir=None, emit=print, log=None, speech=None):
    """Re-record the clips of a recipe in one browser. A clip with setup steps
    starts from them; a clip without them depends on the clips before it, which
    are replayed unrecorded (back to the nearest clip that has setup) so the app
    reaches the same state. After a renderer crash the browser restarts and that
    replay runs again."""
    rec = Recipe(path)
    clips = rec.data["clips"]
    known = rec.names()
    if not clips:
        raise CaptureError(f"{os.path.basename(path)} has no clips")
    if start_from:
        if start_from not in known:
            raise CaptureError(f"no clip {start_from!r}; clips: {', '.join(known)}")
        wanted = set(known[known.index(start_from):])
    elif names:
        bad = [n for n in names if n not in known]
        if bad:
            raise CaptureError(f"no clip {', '.join(bad)}; clips: {', '.join(known)}")
        wanted = set(names)
    else:
        wanted = set(known)
    last = max(i for i, c in enumerate(clips) if c["name"] in wanted)

    def base(i):
        """First clip to replay so that clip i starts in the right state."""
        while i > 0 and not clips[i]["setup"]:
            i -= 1
        return i
    needed = set()
    for i, c in enumerate(clips):
        if c["name"] in wanted:
            needed.update(range(base(i), i + 1))
    opts = dict(rec.data.get("start") or {})
    url = opts.pop("url")
    saved_out = opts.pop("out_dir", None)
    out_dir = os.path.abspath(out_dir or saved_out or os.path.dirname(rec.path))
    speech = speech or speech_in(os.path.join(out_dir, ".tts"))
    done = []
    unrecorded = lambda c: c["setup"] + [s for s in c["steps"] if s.get("do") not in ("mark", "say")]
    i, attempt, cap = min(needed), 0, None
    try:
        while i <= last:
            c = clips[i]
            if i not in needed:
                i += 1
                continue
            try:
                if cap is None:
                    cap = Capture(url, out_dir, log=log, speech=speech, base_dir=os.path.dirname(rec.path), **opts)
                    cap.start()
                    for j in range(base(i), i):     # bring the app back to the state this clip starts from
                        emit(f"REPLAY {clips[j]['name']}")
                        cap.run_steps(unrecorded(clips[j]))
                if c["name"] in wanted:
                    emit(f"CHUNK {c['name']}" + (f" (retry {attempt})" if attempt else ""))
                    cap.start_clip(c["name"], c["setup"])
                    cap.run_steps(c["steps"])
                    r = cap.stop_clip()
                    emit("CLIP " + json.dumps(r))
                    done.append(r)
                else:
                    emit(f"REPLAY {c['name']}")
                    cap.run_steps(unrecorded(c))
                i += 1
                attempt = 0
            except Exception as e:
                crashed = (cap is not None and cap.crashed) or isinstance(e, RendererCrashed) or "crash" in str(e).lower()
                if cap:
                    cap.close()
                cap = None
                if crashed and attempt < int(retries):
                    attempt += 1
                    emit(f"CRASH {c['name']}: restarting the browser")
                    continue
                raise CaptureError(f"clip {c['name']} failed: {str(e).splitlines()[0][:400]}") from e
    finally:
        if cap:
            cap.close()
    return done


# -- capture scripts ---------------------------------------------------------
#
# A capture script is a Python file kept with the tutorial:
#
#     URL = "http://127.0.0.1:1431/"
#     OPTIONS = {"local_storage": {...}, "ready": "() => window.__pcTest"}
#     CLIPS = "../clips"                 # optional, relative to the script
#     def setup(cap, chunk): ...         # optional, after each (re)launch
#     def chunk_A1(cap): ...             # recorded in definition order
#
# `tutorial-maker capture shoot.py A2` runs chunk A2; `--from A2` runs A2 and
# every later chunk. Each chunk gets a fresh browser; when the renderer crashes
# the chunk is restarted from its beginning (scripts save a checkpoint at the
# end of a chunk and load the previous one at its start).

def load_script(path):
    path = os.path.abspath(os.path.expanduser(path))
    spec = importlib.util.spec_from_file_location("tm_capture_script", path)
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, os.path.dirname(path))
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.path.pop(0)
    chunks = getattr(mod, "CHUNKS", None)
    if chunks is None:
        chunks = [(n[len("chunk_"):], f) for n, f in vars(mod).items() if n.startswith("chunk_") and callable(f)]
    else:
        chunks = [(getattr(f, "__name__", str(i)).removeprefix("chunk_"), f) for i, f in enumerate(chunks)]
    if not chunks and callable(getattr(mod, "run", None)):
        chunks = [("run", mod.run)]
    if not getattr(mod, "URL", None):
        raise CaptureError(f"{os.path.basename(path)} does not set URL")
    return mod, chunks, path


def run_script(path, names=None, start_from=None, retries=2, out_dir=None, emit=print, log=None):
    mod, chunks, path = load_script(path)
    known = [n for n, _ in chunks]
    if start_from:
        if start_from not in known:
            raise CaptureError(f"no chunk {start_from!r}; chunks: {', '.join(known)}")
        chunks = chunks[known.index(start_from):]
    elif names:
        bad = [n for n in names if n not in known]
        if bad:
            raise CaptureError(f"no chunk {', '.join(bad)}; chunks: {', '.join(known)}")
        chunks = [c for c in chunks if c[0] in names]
    out_dir = out_dir or os.path.join(os.path.dirname(path), getattr(mod, "CLIPS", "clips"))
    out_dir = os.path.abspath(out_dir)
    opts = dict(getattr(mod, "OPTIONS", {}) or {})
    clips = []
    cwd = os.getcwd()
    os.chdir(os.path.dirname(path))   # relative paths in a script are relative to it
    try:
        _run_chunks(mod, chunks, out_dir, opts, retries, emit, log, clips)
    finally:
        os.chdir(cwd)
    return clips


def _run_chunks(mod, chunks, out_dir, opts, retries, emit, log, clips):
    setup = getattr(mod, "setup", None)
    for name, fn in chunks:
        for attempt in range(int(retries) + 1):
            cap = Capture(mod.URL, out_dir, log=log, speech=speech_in(os.path.join(out_dir, ".tts")), **opts)
            done = []
            orig = cap.stop_clip

            def stop_clip(orig=orig, done=done):
                r = orig()
                done.append(r)
                return r
            cap.stop_clip = stop_clip
            try:
                emit(f"CHUNK {name}" + (f" (retry {attempt})" if attempt else ""))
                cap.start()
                if setup:
                    setup(cap, name)
                fn(cap)
                if cap.clip:
                    cap.stop_clip()
                for r in done:
                    emit("CLIP " + json.dumps(r))
                clips += done
                break
            except Exception as e:
                crashed = cap.crashed or isinstance(e, RendererCrashed) or "crash" in str(e).lower()
                if crashed and attempt < int(retries):
                    emit(f"CRASH {name}: restarting the chunk")
                    continue
                raise CaptureError(f"chunk {name} failed: {str(e).splitlines()[0][:400]}") from e
            finally:
                cap.close()
                time.sleep(0.2)
