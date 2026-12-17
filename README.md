# Tutorial Maker

A minimal video editor for screen-recorded tutorials. You put recordings on a
timeline, add text overlays and generated voiceover (Kokoro, offline), add
background music, preview everything with sound, and export an MP4. It can
also record clips of a web app for you, with a visible cursor and narration
timed to the actions. Everything you can do in the editor, an AI agent can do
through MCP, while you watch the edits appear live.

Runs locally on macOS and Linux. Windows is not supported.

![Tutorial Maker editor: media panel, preview, voiceover inspector and timeline](docs/screenshot.png)

## Setup

Needs `git`, `python3` and `ffmpeg`/`ffprobe`:

```bash
brew install ffmpeg          # macOS
sudo apt install ffmpeg      # Debian/Ubuntu
```

```bash
git clone https://github.com/zabooma/tutorial-maker.git
cd tutorial-maker
./setup.sh
```

`setup.sh` installs the rest into
`.venv`: Pillow and Playwright's Chromium (for app capture). Voiceover uses
[Kokoro](https://github.com/thewh1teagle/kokoro-onnx), which goes into its own
`.venv-tts` (it needs Python 3.10–3.13; set `TM_TTS_PYTHON` to pick one), and
its model files (about 350 MB) are downloaded once into `models/`. Run it
again after pulling changes. Then start the editor:

```bash
bin/tutorial-maker serve --open
```

The editor runs at http://127.0.0.1:8765/. Projects are saved automatically
under `~/Movies/TutorialMaker` (or `~/Videos/TutorialMaker`), one folder per
project.

Several projects can be open at once. Each window shows the project named in
its address (`/?project=<folder>`). In the Projects menu, click a project to
open it in the current window, or ↗ to open it in a new one. A window showing
the same project as another window, or as an agent, sees their edits live.

To get it as its own app window with a Dock icon, use the install icon at the
right of Chrome's or Edge's address bar (or the browser menu, under Cast, save
and share > Install page as app). The installed app still needs the editor
server running; if it isn't, the app says so.

## Editing

- **Import**: use the Import button (system file chooser), or drop files on the
  Media panel (this copies them into the project). Files from Import are used
  in place. A small preview copy is made of each video for smooth scrubbing.
- **Timeline**: drag media from the panel onto a track, or double-click it to
  append. Drag clips to move them (a single clip can also move between the
  Audio and Music tracks), and drag their edges to trim. Shift- or ⌘-click
  selects more than one clip. Snapping to the playhead and clip edges is on
  by default.
- **Text overlays**: use **+ Text** or press T. Edit the text and its style in
  the inspector, and drag the text in the preview to place it.
- **Voiceover**: use **+ Voiceover** or press V, then type what should be
  said. The audio is generated in the background, and the clip's length
  follows the speech. Changing the text, voice or speed regenerates it. Blank
  lines add a short pause; `[pause 1.5]` adds a longer one. Voices are
  American (`a…`) and British (`b…`) English; the default is `af_heart` (set
  `VOICEOVER_VOICE` to change it). To hear them all:
  `PYTHONPATH=. .venv-tts/bin/python -m tutorialmaker.voiceover --samples /tmp/voices`.
- **Music**: background music is ducked automatically while voiceover plays.
  Turn this off with the "duck" checkbox on the track.
- **Export**: renders H.264/AAC MP4 into the project's `exports` folder. Give
  a file name to choose the name there, or a full path to save elsewhere.

| Keys | |
|---|---|
| Space | play / pause |
| S or ⌘B | split at the playhead (the selected clips, or every clip under it) |
| Delete | delete the selection |
| ⌘C ⌘X ⌘V | copy / cut / paste at the playhead |
| ⌘D | duplicate |
| ⌘Z, ⇧⌘Z | undo, redo |
| ← → (⇧) | step one frame (one second) |
| + − or ⌘-scroll | zoom |

## Using it with an agent (MCP)

Register the MCP server from the repository folder (the path must be absolute,
hence `$PWD`):

```bash
claude mcp add tutorial-maker -- "$PWD/bin/tutorial-maker" mcp
```

```bash
codex mcp add tutorial-maker -- "$PWD/bin/tutorial-maker" mcp
```

The Codex entry also covers Codex in the ChatGPT desktop app. Other MCP
clients (Claude Desktop, Cursor, …) take the same command in their JSON
config:

```json
{"mcpServers": {"tutorial-maker": {"command": "/path/to/tutorial-maker/bin/tutorial-maker", "args": ["mcp"]}}}
```

The MCP server talks to the running editor and starts it if needed, so an
agent's edits show up live in the browser and can be undone there. Each agent
has its own current project: it starts on the project you opened last, and
`open_project` / `new_project` switch only that agent, so several agents can
work on different projects at once. Tools that only read are marked
read-only, so clients can run them without asking.

Things to ask an agent:

- "Make a new project called *Intro*, import the recordings in ~/Desktop/takes,
  and put them on the timeline in name order."
- "Write a short voiceover for each clip that says what's happening, and place
  each one at the start of its clip."
- "Look at the frame at 0:42 and add a title that says *Step 2: Export*."
- "Record a tutorial of my app at http://localhost:5173: open the settings,
  switch to dark mode, and narrate each step." (see [Recording app
  clips](#recording-app-clips))
- "Export the video as intro.mp4."

| Tools | |
|---|---|
| Projects | `list_projects`, `open_project`, `new_project`, `update_settings`, `open_editor` |
| Reading | `get_timeline` (clips, times, marks), `get_frame` (the composited frame as an image), `list_voices` |
| Media | `import_media`, `remove_media` |
| Editing | `add_clip`, `add_text`, `add_voiceover` (waits and returns the real duration), `update_clip`, `split_clip`, `delete_clips`, `close_gap`, `set_track`, `place_at_mark`, `undo`, `redo` |
| Export | `export_video`, `export_status` |
| App capture | `capture_start`, `capture_inspect`, `capture_screenshot`, `capture_start_clip`, `capture_steps`, `capture_stop_clip`, `capture_review`, `capture_retake`, `capture_run_script`, `capture_status`, `capture_stop` |

## Recording app clips

The capture tools record a web app (for example a dev server on localhost) in
headless Chromium and import each clip, with its named marks, into the
project. Defaults suit a tutorial series: a 1600×900 page at device scale 1.2
gives 1920×1080 frames at 30 fps, light color scheme, with a drawn cursor and a
ring on each click.

A typical session, usually driven by an agent: `capture_start` on the app's
URL, then for each clip `capture_start_clip`, a few `capture_steps` calls with
`say` steps for the narration, and `capture_stop_clip` to put it on the
timeline. `capture_review` checks a take, `capture_retake` redoes one, and
`capture_stop` closes the browser.

Clip time is virtual. Only cursor moves, clicks, typing and `wait` steps take
time in the clip, and they play at real speed even when the page renders
slowly. Waiting for the app (`wait_for`, `settle`, loading, long computations)
and the time between tool calls are cut, so there is no dead air.

- `capture_start` opens the URL (options: `width`, `height`, `dpr`,
  `color_scheme`, `local_storage` to seed settings before the app loads,
  `ready` to wait for a JS condition). Clips go to the project's `captures`
  folder unless `out_dir` is given.
- `capture_inspect` lists the page's roles and accessible names, which is
  what step targets use;
  `capture_screenshot` shows the page.
- `capture_start_clip` runs the clip's `setup` steps (unrecorded) and starts
  recording; `capture_steps` runs steps; and `capture_stop_clip` encodes the
  MP4, writes `<clip>.marks.json` beside it, imports it, and can put it on the
  timeline.
- `capture_review` shows a contact sheet of a clip at its marks.
- `place_at_mark` moves a clip (usually a voiceover) to a mark of a recorded
  clip on the timeline, and keeps it there through retakes. `get_timeline`
  shows each recording's marks.

**Narration.** A `say` step marks a point for a voiceover line and holds until
the line has been spoken (`"wait": "none"` carries on while it is spoken;
`until_said` holds until it ends). The speech is generated while recording, so
holds match the narration on the first take, and when the clip is on the
timeline each line becomes a voiceover at its mark.

**Retakes.** Every finished clip's setup and steps are saved in a recipe,
`capture.json` in the clips folder. Put whatever brings the app to the clip's
starting state in its `setup` (load a project, pick a tab, reset the camera,
park the cursor). `capture_retake` records a clip again from the recipe, with
changed steps if given. Recording a clip name again replaces the earlier take
in place: its timeline clip switches to the new take and takes its length,
later clips move by the difference, its narration is regenerated, and
voiceovers placed with `place_at_mark` follow their marks. `capture_run_script`
re-records a recipe (all clips, `chunks`, or `start_from`), replaying earlier
clips unrecorded so the app reaches the same state.

Steps are objects like these. Targets use accessible roles and names, or
`text`, `label`, `placeholder`, `title`, `testid`, `selector`, or `x`/`y`, with
optional `exact`, `has_text`, `within` and `nth`. Times are milliseconds: `ms`
is cursor travel time, and `after`/`hold` is the hold afterwards.

```json
[{"do": "click", "target": {"role": "button", "name": "Add", "exact": true}, "ms": 800, "after": 900},
 {"do": "mark", "name": "menu"},
 {"do": "hover", "target": {"text": "Weekly report"}, "hold": 1200},
 {"do": "type", "target": {"label": "Title"}, "text": "Q3 summary", "tab": true},
 {"do": "wait_for", "js": "() => document.title.includes('ready')", "timeout": 600000},
 {"do": "drag", "from": {"x": 900, "y": 420}, "to": {"x": 950, "y": 490}, "ms": 2500},
 {"do": "scroll", "target": {"x": 950, "y": 560}, "dy": -100, "ticks": 3},
 {"do": "key", "key": "Escape"},
 {"do": "wait", "ms": 2000}]
```

Other steps: `double_click`, `move`, `jump` (moves the cursor without
animating, before a clip starts), `settle` (real wait, cut from the clip),
`set_files` (file inputs), `eval` (runs JS and returns its value; `arg_file`
passes a file's text, e.g. a project to load), `say` and `until_said`.

```json
{"do": "eval", "js": "(t) => window.app.loadProject(t)", "arg_file": "demo-project.json"}
```

### Capture scripts

A capture session's recipe already makes a re-record one command
(`bin/tutorial-maker capture captures/capture.json [CLIP ...]`). For logic a
recipe can't hold (loops, conditions, app helpers), write a Python script
instead:

```python
# tutorials/my-tutorial/capture/shoot.py
URL = "http://127.0.0.1:1431/"
OPTIONS = {"local_storage": {"app.theme": "light"}, "ready": "() => window.appReady"}
CLIPS = "../clips"                    # relative to this file; default clips/

def setup(cap, chunk):                # optional; runs after each browser launch
    cap.jump_to(800, 450)

def chunk_A1(cap):                    # chunks are recorded in this order
    cap.start_clip("02-chart")
    cap.click({"role": "tab", "name": "Chart"}, ms=900, after=2500)
    cap.mark("legend")
    cap.hover(cap.page.get_by_text("Revenue").last, hold=2200)   # Playwright locators work too
    cap.stop_clip()
    cap.save_checkpoint("ck-A1.json", cap.eval("() => window.app.getProject()"))

def chunk_A2(cap):
    cap.eval("(p) => window.app.loadProject(p)", open("ck-A1.json").read())
    cap.wait_for(js="() => window.app.idle()")
    ...
```

```bash
bin/tutorial-maker capture tutorials/my-tutorial/capture/shoot.py A2
```

`--from A2` records A2 and every later chunk. Each chunk gets a fresh browser.
If the renderer crashes during a chunk (it can, in long recordings), the chunk
is restarted from its beginning (`--retries`, default 2), so a chunk should
start from the checkpoint the previous one saved. Agents run scripts with
`capture_run_script` (in the background; `capture_status` reports progress),
and the finished clips are imported into the project.

The `cap` object has the same actions as the steps (`click`, `hover`,
`move_to`, `type`, `key`, `drag`, `scroll`, `wait`, `settle`, `wait_for`,
`mark`, `eval`), plus `page` (the Playwright page) and `run_steps(list)`.

## Troubleshooting

- **"Kokoro is not installed" or "model files are missing"**: run
  `./setup.sh` again. If it warns that Kokoro could not be installed, point
  it at a Python 3.10–3.13, e.g. `TM_TTS_PYTHON=python3.12 ./setup.sh`.
- **Port 8765 is in use**: start with `--port 8790`, or set `TM_PORT`
  (the MCP server reads it too).
- **Text overlays use the wrong font**: set `TM_FONT` / `TM_FONT_BOLD` to
  `.ttf` files. The defaults are Arial on macOS and DejaVu Sans on Linux.
- **App capture fails to start**: `.venv/bin/playwright install
  chromium-headless-shell`.

## Tests

```bash
.venv/bin/python -m unittest discover tests
```

## How it works

- `tutorialmaker/model.py`: the project JSON, editing operations and undo
  history.
- `tutorialmaker/editor.py`: the open projects (one session each), background
  jobs (preview copies, waveforms, thumbnails, speech, export) and change
  events.
- `tutorialmaker/server.py`: local HTTP API and media streaming. It listens on
  127.0.0.1 only and requires an `X-TM` header on writes.
- `tutorialmaker/render.py`: builds one ffmpeg filter graph for the export.
- `tutorialmaker/textimg.py`: text overlays are rendered to PNG with Pillow,
  and both the preview and the export use those images.
- `tutorialmaker/mcp_server.py`: MCP over stdio.
- `tutorialmaker/capture.py`: app capture (Playwright, CDP screencast, virtual
  clock) and the capture script runner.
- `web/`: the editor UI (plain ES modules, no build step). The preview mixes
  audio with Web Audio, using the same fades and ducking as the export.

Environment: `TM_PORT` (default 8765), `TM_PROJECTS` (projects folder),
`TM_MODELS` (Kokoro model folder, default `models/`), `TM_VOICEOVER` (a
different TTS command taking the same arguments as
`python -m tutorialmaker.voiceover`), `TM_FONT` / `TM_FONT_BOLD` (overlay fonts).

## License

[MIT](LICENSE). Contributions are welcome; see [CONTRIBUTING.md](CONTRIBUTING.md).

Voiceover uses the Kokoro-82M model (Apache-2.0) through kokoro-onnx (MIT),
which phonemizes with espeak-ng (GPL-3.0). These are downloaded by `setup.sh`,
not shipped in this repository.
