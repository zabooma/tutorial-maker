"""Speech generation through the `voiceover` CLI (Kokoro).

Set TM_VOICEOVER to the command if it is not on PATH or in ~/.local/bin.
"""
import hashlib
import os
import shutil
import subprocess
import threading

DEFAULT_VOICE = os.environ.get("VOICEOVER_VOICE", "af_heart")
_voices = None
_lock = threading.Lock()


class TTSError(Exception):
    pass


def command():
    env = os.environ.get("TM_VOICEOVER")
    if env:
        return env
    found = shutil.which("voiceover")
    if found:
        return found
    local = os.path.expanduser("~/.local/bin/voiceover")
    if os.path.isfile(local):
        return local
    raise TTSError("the voiceover command was not found; set TM_VOICEOVER to its path")


def voices():
    global _voices
    with _lock:
        if _voices is None:
            try:
                out = subprocess.run([command(), "--list"], capture_output=True, text=True, check=True).stdout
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
    proc = subprocess.run([command(), "-", "-v", voice, "-s", f"{speed}", "-o", tmp],
                          input=text, capture_output=True, text=True)
    if proc.returncode != 0 or not os.path.isfile(tmp):
        raise TTSError((proc.stderr or proc.stdout).strip()[-300:] or "voiceover failed")
    os.replace(tmp, out)
    return out
