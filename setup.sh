#!/bin/sh
# One-time setup: Python venv with Pillow, plus a check for ffmpeg and the voiceover command.
set -e
DIR=$(cd "$(dirname "$0")" && pwd)
python3 -m venv "$DIR/.venv"
"$DIR/.venv/bin/pip" install -q -r "$DIR/requirements.txt"
command -v ffmpeg >/dev/null || echo "warning: ffmpeg not found (brew install ffmpeg / apt install ffmpeg)"
command -v ffprobe >/dev/null || echo "warning: ffprobe not found"
if ! command -v voiceover >/dev/null && [ ! -x "$HOME/.local/bin/voiceover" ] && [ -z "$TM_VOICEOVER" ]; then
  echo "warning: voiceover command not found; set TM_VOICEOVER to its path"
fi
echo "Ready. Start with: $DIR/bin/tutorial-maker serve --open"
