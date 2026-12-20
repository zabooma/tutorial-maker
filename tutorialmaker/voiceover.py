"""Turn narration text into a voiceover WAV with Kokoro (local, offline).

  python -m tutorialmaker.voiceover script.txt                 -> script.wav
  python -m tutorialmaker.voiceover script.txt -v am_michael -s 1.1 -o intro.wav
  python -m tutorialmaker.voiceover --list                     all voice names
  python -m tutorialmaker.voiceover --samples ~/Videos/voices  one clip per English voice
  python -m tutorialmaker.voiceover --download                 fetch the model files
  echo "Hello" | python -m tutorialmaker.voiceover - -o hello.wav

Script format: paragraphs separated by blank lines get a short gap between them.
A line on its own like [pause 2] inserts that many seconds of silence.
Lines starting with # are comments and are not spoken.

The model files (about 350 MB) live in models/ at the top of the repository,
or in the folder named by TM_MODELS.
"""
import argparse
import hashlib
import os
import re
import sys
import urllib.request

from . import oscompat

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODELS_DIR = os.environ.get("TM_MODELS") or os.path.join(ROOT, "models")
RELEASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
FILES = {
    "kokoro-v1.0.onnx": "7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5",
    "voices-v1.0.bin": "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d",
}
DEFAULT_VOICE = os.environ.get("VOICEOVER_VOICE", "af_heart")
PAUSE_RE = re.compile(r"^\[pause\s+([0-9.]+)\]$", re.I)
SAMPLE_TEXT = ("Welcome to this tutorial. In this video we open a project, "
               "make a few changes, and preview the result before exporting.")


def model_path(name):
    return os.path.join(MODELS_DIR, name)


def missing_models():
    return [n for n in FILES if not os.path.isfile(model_path(n))]


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def download(emit=print):
    """Fetch any missing model file into MODELS_DIR, checking its SHA-256."""
    os.makedirs(MODELS_DIR, exist_ok=True)
    for name in missing_models():
        dest, tmp = model_path(name), model_path(name) + ".part"
        emit(f"downloading {name} ...")
        urllib.request.urlretrieve(RELEASE + name, tmp)
        got = _sha256(tmp)
        if got != FILES[name]:
            oscompat.remove(tmp)
            raise SystemExit(f"{name}: checksum mismatch (got {got})")
        oscompat.replace(tmp, dest)
    emit(f"models ready in {MODELS_DIR}")


def lang_for(voice):
    # Voice prefix: a = American English, b = British English.
    return "en-gb" if voice.startswith("b") else "en-us"


def parse(text):
    """Yield ("say", paragraph) and ("pause", seconds) in order."""
    para = []
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("#"):
            continue
        m = PAUSE_RE.match(line)
        if m or not line:
            if para:
                yield "say", " ".join(para)
                para = []
                yield "pause", None  # default gap between paragraphs
            if m:
                yield "pause", float(m.group(1))
            continue
        para.append(line)
    if para:
        yield "say", " ".join(para)


def synth(kokoro, text, voice, speed, gap):
    import numpy as np
    pieces, rate = [], 24000
    pending_gap = 0.0
    for kind, value in parse(text):
        if kind == "pause":
            pending_gap = max(pending_gap, gap) if value is None else pending_gap + value
            continue
        if pieces and pending_gap:
            pieces.append(np.zeros(int(rate * pending_gap), dtype=np.float32))
        pending_gap = 0.0
        audio, rate = kokoro.create(value, voice=voice, speed=speed, lang=lang_for(voice))
        pieces.append(audio.astype(np.float32))
    if not pieces:
        sys.exit("nothing to say: the script is empty")
    return np.concatenate(pieces), rate


def load():
    missing = missing_models()
    if missing:
        sys.exit(f"Kokoro model files missing in {MODELS_DIR}: {', '.join(missing)}; "
                 "run: python -m tutorialmaker.voiceover --download")
    from kokoro_onnx import Kokoro
    return Kokoro(model_path("kokoro-v1.0.onnx"), model_path("voices-v1.0.bin"))


def main():
    ap = argparse.ArgumentParser(prog="python -m tutorialmaker.voiceover", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("script", nargs="?", help="narration text file, or - for stdin")
    ap.add_argument("-v", "--voice", default=DEFAULT_VOICE, help=f"voice name (default {DEFAULT_VOICE})")
    ap.add_argument("-s", "--speed", type=float, default=1.0, help="speaking speed, 0.5-2.0 (default 1.0)")
    ap.add_argument("-g", "--gap", type=float, default=0.6, help="seconds between paragraphs (default 0.6)")
    ap.add_argument("-o", "--out", help="output .wav (default: next to the script)")
    ap.add_argument("--list", action="store_true", help="list voice names and exit")
    ap.add_argument("--samples", metavar="DIR", help="write one sample clip per English voice into DIR")
    ap.add_argument("--download", action="store_true", help="download the model files and exit")
    args = ap.parse_args()

    if args.download:
        download()
        return

    import soundfile as sf
    kokoro = load()
    voices = sorted(kokoro.get_voices())

    if args.list:
        print("\n".join(voices))
        return
    if args.samples:
        os.makedirs(args.samples, exist_ok=True)
        for v in (v for v in voices if v[:1] in "ab"):
            audio, rate = synth(kokoro, SAMPLE_TEXT, v, args.speed, args.gap)
            path = os.path.join(args.samples, f"{v}.wav")
            sf.write(path, audio, rate)
            print(path)
        return
    if not args.script:
        ap.error("give a script file (or - for stdin), --list, --samples DIR or --download")
    if args.voice not in voices:
        sys.exit(f"unknown voice {args.voice!r}; run with --list")

    text = sys.stdin.read() if args.script == "-" else open(args.script, encoding="utf-8").read()
    out = args.out or (os.path.splitext(args.script)[0] + ".wav" if args.script != "-" else "voiceover.wav")
    audio, rate = synth(kokoro, text, args.voice, args.speed, args.gap)
    sf.write(out, audio, rate)
    print(f"{out}  ({len(audio) / rate:.1f} s, voice {args.voice})")


if __name__ == "__main__":
    main()
