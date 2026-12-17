#!/bin/sh
# One-time setup: Python venv (Pillow, Playwright), a second venv for Kokoro TTS
# with its model files, and a check for ffmpeg.
set -e
DIR=$(cd "$(dirname "$0")" && pwd)
python3 -m venv "$DIR/.venv"
"$DIR/.venv/bin/pip" install -q -r "$DIR/requirements.txt"
# Headless Chromium for app capture (reuses a cached copy when the version matches).
"$DIR/.venv/bin/playwright" install chromium-headless-shell >/dev/null || echo "warning: could not install Chromium for app capture"
# Kokoro TTS in its own venv: onnxruntime lags new Python releases, so use the
# newest Python it supports (override with TM_TTS_PYTHON).
tts_ok=
for py in ${TM_TTS_PYTHON:-python3.13 python3.12 python3.11 python3.10 python3}; do
  command -v "$py" >/dev/null || continue
  rm -rf "$DIR/.venv-tts"
  "$py" -m venv "$DIR/.venv-tts" && "$DIR/.venv-tts/bin/pip" install -q -r "$DIR/requirements-tts.txt" 2>/dev/null && { tts_ok=1; break; }
done
if [ -n "$tts_ok" ]; then
  # Voice model, about 350 MB, downloaded once into models/ (or $TM_MODELS).
  PYTHONPATH="$DIR" "$DIR/.venv-tts/bin/python" -m tutorialmaker.voiceover --download || echo "warning: could not download the Kokoro model files; voiceover will not work"
else
  rm -rf "$DIR/.venv-tts"
  echo "warning: could not install Kokoro (needs Python 3.10-3.13; set TM_TTS_PYTHON); voiceover will not work"
fi
command -v ffmpeg >/dev/null || echo "warning: ffmpeg not found (brew install ffmpeg / apt install ffmpeg)"
command -v ffprobe >/dev/null || echo "warning: ffprobe not found"
echo "Ready. Start with: $DIR/bin/tutorial-maker serve --open"
