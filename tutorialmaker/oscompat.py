"""The few places where Windows behaves differently from macOS and Linux."""
import os
import shlex
import subprocess
import time

WINDOWS = os.name == "nt"
SETUP = "setup.ps1" if WINDOWS else "setup.sh"


def _retry(fn, seconds=5.0):
    """Windows refuses to replace or delete a file while any program has it open
    (a reader, a virus scanner), usually only for a moment: try again briefly."""
    end = time.monotonic() + seconds
    while True:
        try:
            return fn()
        except PermissionError:
            if not WINDOWS or time.monotonic() >= end:
                raise
            time.sleep(0.05)


def replace(src, dst):
    _retry(lambda: os.replace(src, dst))


def remove(path):
    _retry(lambda: os.remove(path))


def venv_python(venv):
    return os.path.join(venv, "Scripts", "python.exe") if WINDOWS else os.path.join(venv, "bin", "python")


def split_command(s):
    """A command setting as an argument list. It may be just a path, spaces included."""
    if os.path.isfile(s):
        return [s]
    if WINDOWS:   # backslashes are path separators here, not escapes
        return [a.strip('"') for a in shlex.split(s, posix=False)]
    return shlex.split(s)


def popen_background(cmd, **kw):
    """Start a program that outlives this one and shows no console window."""
    if not WINDOWS:
        return subprocess.Popen(cmd, start_new_session=True, **kw)
    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    try:
        # Leave the agent's job object, which would end the editor with the agent.
        return subprocess.Popen(cmd, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **kw)
    except PermissionError:   # the job does not allow leaving it
        return subprocess.Popen(cmd, creationflags=flags, **kw)
