#!/usr/bin/env python3
import importlib.util
from importlib.machinery import SourceFileLoader
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve()
STATUS = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}") / "framehands/update-status"


def load_host(path):
    loader = SourceFileLoader("framehands_host", str(path))
    spec = importlib.util.spec_from_file_location("framehands_host", path, loader=loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


host = load_host(HERE.parents[2] / "framehands-flatpak/host.py")


def report(value):
    STATUS.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=STATUS.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(value + "\n")
            stream.close()
            temp.replace(STATUS)
        finally:
            temp.unlink(missing_ok=True)


def flatpak(*args):
    env = dict(host.ENV, LC_ALL="C")
    result = subprocess.run(("flatpak", host.installation_flag(), *args), text=True, env=env,
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode != 0:
        lines = (result.stderr or result.stdout).strip().splitlines()
        raise RuntimeError(lines[-1] if lines else "flatpak failed")
    return result.stdout


def field(text, name):
    match = re.search(rf"^\s*{name}:\s*(\S.*)$", text, re.MULTILINE)
    return match.group(1).strip() if match else ""


def latest():
    origin = flatpak("info", "--show-origin", host.APP_ID).strip()
    ref = flatpak("info", "--show-ref", host.APP_ID).strip()
    installed = flatpak("info", "--show-commit", host.APP_ID).strip()
    remote = flatpak("remote-info", origin, ref)
    commit = field(remote, "Commit")
    if not commit:
        raise RuntimeError("the FrameHands repository did not report a version")
    label = field(remote, "Version") or commit[:12]
    return label, commit, installed


def install(label, commit):
    report("DOWNLOADING")
    flatpak("update", "-y", "--noninteractive", f"--commit={commit}", host.APP_ID)
    report("INSTALLING")
    setup = host.app_dir() / "current/active/files/lib/framehands-flatpak/host.py"
    result = subprocess.run((sys.executable, str(setup), "setup"), env=host.ENV, stdin=subprocess.DEVNULL,
                            text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout).strip() or "setup failed")
    report("RESTART HEADSET")
    return 0


def main():
    automatic = len(sys.argv) == 3 and sys.argv[1] == "notify" and sys.argv[2] in ("stable", "dev")
    try:
        label, commit, installed = latest()
        if automatic:
            print("UP TO DATE" if commit == installed else "AVAILABLE " + label)
            return 0
        if commit == installed:
            report("UP TO DATE")
            return 0
        if len(sys.argv) == 2 and sys.argv[1] == "check":
            report("AVAILABLE " + label)
            return 0
        if len(sys.argv) == 3 and sys.argv[1] == "install" and sys.argv[2] == label:
            return install(label, commit)
        raise ValueError("usage: framehands-updater.py check|notify <stable|dev>|install <version>")
    except Exception as exc:
        error = "ERROR " + str(exc)[:80]
        if automatic:
            print(error, file=sys.stderr)
        else:
            report(error)
        return 1


if __name__ == "__main__":
    sys.exit(main())
