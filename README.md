# Tutorial Maker

A minimal video editor for screen-recorded tutorials. You put recordings on a
timeline, add text overlays and generated voiceover (Kokoro, offline), add
background music, preview everything with sound, and export an MP4. Agents can
do the same edits through MCP.

## Setup

Needs `python3`, `ffmpeg`/`ffprobe`, and the `voiceover` command (Kokoro TTS;
found on `PATH`, in `~/.local/bin`, or via `TM_VOICEOVER`).

```bash
./setup.sh
```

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
  lines add a short pause; `[pause 1.5]` adds a longer one.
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

## Importing from CapCut

```bash
bin/tutorial-maker import-capcut "~/Movies/CapCut/User Data/Projects/com.lveditor.draft/<folder>" --voice af_heart
```

This creates a new project from a CapCut desktop draft and only reads the
draft. Video clips, title texts, music and audio (with volume and fades) carry
over. CapCut's text-to-speech clips become voiceover clips, regenerated with
Kokoro from the same script and starting at the same times. The command lists
any voiceover that now runs into the next one, and anything it couldn't
convert (zoom, speed changes, keyframes, stickers, effects). CapCut text sizes
are converted approximately.

## MCP (agent access)

```bash
claude mcp add tutorial-maker -- ~/Projects/tutorial-maker/bin/tutorial-maker mcp
```

```bash
codex mcp add tutorial-maker -- ~/Projects/tutorial-maker/bin/tutorial-maker mcp
```

The Codex entry also covers Codex in the ChatGPT desktop app. Tools that only
read (`get_timeline`, `list_projects`, `list_voices`, `get_frame`,
`export_status`) are marked read-only, so clients can run them without asking.

The MCP server talks to the running editor and starts it if needed, so an
agent's edits show up live in the browser and can be undone there. Each agent
has its own current project: it starts on the project you opened last, and
`open_project` / `new_project` switch only that agent, so several agents can
work on different projects at once. Tools:
`get_timeline`, `list_projects`, `open_project`, `new_project`,
`import_media`, `remove_media`, `add_clip`, `add_text`, `add_voiceover` (waits and returns the
real duration), `update_clip`, `split_clip`, `delete_clips`, `close_gap`,
`set_track`, `update_settings`, `undo`, `redo`, `list_voices`, `get_frame`
(returns the composited frame as an image), `export_video`, `export_status`,
`open_editor`.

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
- `web/`: the editor UI (plain ES modules, no build step). The preview mixes
  audio with Web Audio, using the same fades and ducking as the export.

Environment: `TM_PORT` (default 8765), `TM_PROJECTS` (projects folder),
`TM_VOICEOVER` (TTS command), `TM_FONT` / `TM_FONT_BOLD` (overlay fonts).
