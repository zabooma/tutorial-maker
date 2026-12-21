"""Speech generation with Kokoro, through tutorialmaker.voiceover in a subprocess.

Set TM_VOICEOVER to use another command with the same arguments instead.
"""
import hashlib
import os
import subprocess
import threading

from . import oscompat

DEFAULT_VOICE = os.environ.get("VOICEOVER_VOICE", "af_heart")
_voices = None
_lock = threading.Lock()


class TTSError(Exception):
    pass


def command():
    """The voiceover command as an argument list."""
    env = os.environ.get("TM_VOICEOVER")
    if env:
        return oscompat.split_command(env)
    from . import voiceover
    missing = voiceover.missing_models()
    if missing:
        raise TTSError(f"Kokoro model files are missing; run {oscompat.SETUP} "
                       "(or python -m tutorialmaker.voiceover --download)")
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    py = oscompat.venv_python(os.path.join(root, ".venv-tts"))
    if not os.path.isfile(py):
        raise TTSError(f"Kokoro is not installed; run {oscompat.SETUP}")
    return [py, "-m", "tutorialmaker.voiceover"]


def _env():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ, PYTHONUTF8="1")
    env["PYTHONPATH"] = root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    return env


def voices():
    global _voices
    with _lock:
        if _voices is None:
            try:
                out = subprocess.run(command() + ["--list"], capture_output=True, text=True, encoding="utf-8", errors="replace", check=True, env=_env()).stdout
            except subprocess.CalledProcessError as e:
                raise TTSError(e.stderr.strip()[-300:] or "voiceover --list failed")
            _voices = [v.strip() for v in out.splitlines() if v.strip()]
        return list(_voices)


def cache_name(text, voice, speed):
    return hashlib.sha1(f"{voice}|{speed:.3f}|{text}".encode()).hexdigest()[:16]


def synthesize(text, voice, speed, out_dir):
    """Write speech to a WAV in out_dir (cached by content) and return its path."""
    if not text.strip():
        raise TTSError("the voiceover text is empty")
    out = os.path.join(out_dir, f"tts_{cache_name(text, voice, speed)}.wav")
    if os.path.isfile(out):
        return out
    tmp = out + ".part.wav"
    proc = subprocess.run(command() + ["-", "-v", voice, "-s", f"{speed}", "-o", tmp],
                          input=text, capture_output=True, text=True, encoding="utf-8", errors="replace", env=_env())
    if proc.returncode != 0 or not os.path.isfile(tmp):
        raise TTSError((proc.stderr or proc.stdout).strip()[-300:] or "voiceover failed")
    oscompat.replace(tmp, out)
    return out
