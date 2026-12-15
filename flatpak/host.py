#!/usr/bin/env python3
import argparse
import fcntl
import importlib.util
from importlib.machinery import SourceFileLoader
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True

APP_ID = "io.github.syberphunk.FrameHands"
HOME = Path.home()
UID = os.getuid()
RUNTIME = Path(f"/run/user/{UID}")
UNITS_DIR = HOME / ".config/systemd/user"
DROPIN = UNITS_DIR / "steamvr.service.d/zz-framehands-camera.conf"
MARKER = "# Managed by FrameHands camera hook"
MANAGED_UNITS = ("framehands-camd.service", "framehands-track.service", "framehands-view.service",
                 "framehands-input.service", "framehands-dashboard.service", "framehands-watchdog.service",
                 "framehands-game-monitor.service")
DASHBOARD_UNIT = "framehands-dashboard.service"
OWN_UNIT = "framehands-flatpak.service"
FRAMETOP_UNITS = ("frametop-camd.service", "frametop-hands.service", "frametop-handview.service",
                  "frametop-pointer.service")
OTHER_APP = HOME / ".local/share/framehands/app"
OTHER_LINK = HOME / ".local/bin/framehands"
OTHER_LAUNCHER = HOME / ".local/share/applications/framehands-dashboard.desktop"
LAUNCHER = HOME / ".local/share/applications/framehands-flatpak.desktop"
CONFIG_DIR = HOME / ".config/framehands"
CONFIG = CONFIG_DIR / "config"
MODELS = HOME / ".cache/framehands/models"
STEAMVR_BIN = Path("/opt/steamvr/bin/linuxarm64")
VRPATHREG = STEAMVR_BIN / "vrpathreg"
VRPATHS = HOME / ".config/openvr/openvrpaths.vrpath"
LOG = HOME / ".local/state/framehands-flatpak/host.log"
LOG_LIMIT = 256 * 1024
DIFFERENCES = []
INSTALLATIONS = {HOME / ".local/share/flatpak": "--user", Path("/var/lib/flatpak"): "--system"}


class Failure(Exception):
    pass


def log(message):
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        if LOG.is_file() and LOG.stat().st_size > LOG_LIMIT:
            kept = LOG.read_bytes()[-LOG_LIMIT // 2:]
            LOG.write_bytes(kept[kept.find(b"\n") + 1:])
        with LOG.open("a") as stream:
            stream.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} [{os.getpid()}] {message}\n")
    except OSError:
        pass


def session_environment():
    env = {key: value for key, value in os.environ.items() if key not in ("LD_PRELOAD", "LD_LIBRARY_PATH")}
    runtime = Path(env.get("XDG_RUNTIME_DIR") or RUNTIME)
    if not (runtime / "bus").is_socket():
        runtime = RUNTIME
    env["XDG_RUNTIME_DIR"] = str(runtime)
    env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={runtime}/bus"
    return env


ENV = session_environment()


def app_dir():
    here = Path(__file__).resolve()
    files = next((p for p in here.parents if p.name == "files"), None)
    if files is None or len(files.parents) < 5:
        raise Failure("FrameHands is not running from a Flatpak installation")
    directory = files.parents[3]
    if directory.name != APP_ID or directory.parent.name != "app":
        raise Failure("FrameHands is not running from a Flatpak installation")
    return directory


def installation():
    return app_dir().parent.parent


def installation_flag():
    flag = INSTALLATIONS.get(installation())
    if flag is None:
        raise Failure(f"unsupported Flatpak installation: {installation()}")
    return flag


def root():
    return app_dir() / "current/active/files/lib/framehands"


def driver_path():
    return root() / "pointer/driver/fh_pointer"


def helper_path():
    return app_dir() / "current/active/files/lib/framehands-flatpak/host.py"


def launcher_text():
    command = app_dir() / "current/active/files/bin/framehands-dashboard"
    return (f"[Desktop Entry]\nType=Application\nName=FrameHands\nComment=Hand tracking controls\n"
            f"TryExec={command}\nExec=/usr/bin/flatpak run {installation_flag()} --branch=stable --arch=aarch64 "
            f"--command=framehands-dashboard {APP_ID}\nIcon={APP_ID}\nTerminal=false\nCategories=Utility;\n")


def launcher_ours():
    return LAUNCHER.is_file() and not LAUNCHER.is_symlink() and f"--command=framehands-dashboard {APP_ID}" in (
        read_text(LAUNCHER) or "")


def refresh_launchers():
    if shutil.which("update-desktop-database"):
        run("update-desktop-database", str(LAUNCHER.parent))


def camera_library():
    return root() / "hands/build/libframehands-camera.so"


def load(name, path):
    loader = SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_file_location(name, path, loader=loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def run(*argv, check=False, env=None):
    return subprocess.run(argv, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          env=env or ENV, check=check)


def ctl(*args, check=False):
    return run("systemctl", "--user", *args, check=check)


def active(unit):
    return ctl("is-active", "--quiet", unit).returncode == 0


def enabled(unit):
    return ctl("is-enabled", "--quiet", unit).returncode == 0


def read_text(path):
    try:
        return path.read_text()
    except (OSError, UnicodeDecodeError):
        return None


def write_atomic(path, text, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, prefix=".framehands.", delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(text)
            stream.close()
            temp.chmod(mode)
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def preconditions():
    problems = []
    if UID == 0:
        problems.append("run FrameHands as the SteamOS user, not as root")
    if platform.machine() != "aarch64":
        problems.append("an aarch64 Steam Frame is required")
    if "steamos" not in (read_text(Path("/etc/os-release")) or "").lower():
        problems.append("SteamOS was not detected")
    if not (STEAMVR_BIN / "libopenvr_api.so").is_file():
        problems.append("SteamVR's ARM64 OpenVR library is missing")
    if not os.access(VRPATHREG, os.X_OK):
        problems.append("SteamVR's driver registration tool is missing")
    if not all(os.access(path, os.R_OK) for path in ("/persist/xrservice.json", "/persist/device_config.json")):
        problems.append("the Steam Frame camera calibration files are missing")
    if shutil.which("systemctl") is None or ctl("show-environment").returncode != 0:
        problems.append("the SteamOS user service manager is unavailable")
    return problems


def registered_drivers():
    try:
        data = json.loads(VRPATHS.read_text())
    except (OSError, ValueError):
        return []
    return [str(item) for item in data.get("external_drivers") or [] if isinstance(item, str)]


def ours(text):
    return text is not None and f"{root()}/" in text


def conflicts():
    found = []
    if OTHER_APP.exists() or OTHER_APP.is_symlink():
        found.append(f"FrameHands is already installed outside the Flatpak in {OTHER_APP}. "
                     "Run uninstall.sh from that FrameHands download first.")
    if OTHER_LINK.is_symlink() or OTHER_LINK.exists():
        found.append(f"{OTHER_LINK} belongs to a FrameHands install outside the Flatpak.")
    if OTHER_LAUNCHER.exists():
        found.append(f"{OTHER_LAUNCHER} belongs to a FrameHands install outside the Flatpak.")
    for unit in (*MANAGED_UNITS, OWN_UNIT):
        path = UNITS_DIR / unit
        if path.is_symlink() or (path.exists() and not path.is_file()):
            found.append(f"{path} is not a FrameHands unit file.")
        elif path.is_file() and path.stat().st_size and not ours(read_text(path)) \
                and str(helper_path()) not in (read_text(path) or ""):
            found.append(f"{path} belongs to another FrameHands install.")
    if (LAUNCHER.exists() or LAUNCHER.is_symlink()) and not launcher_ours():
        found.append(f"{LAUNCHER} was not written by FrameHands Setup.")
    if DROPIN.is_symlink() or (DROPIN.exists() and not DROPIN.is_file()):
        found.append(f"{DROPIN} is not a FrameHands file.")
    elif DROPIN.is_file():
        text = read_text(DROPIN) or ""
        if text.partition("\n")[0] != MARKER:
            found.append(f"{DROPIN} exists and was not written by FrameHands.")
        elif str(camera_library()) not in text:
            found.append(f"{DROPIN} belongs to another FrameHands install.")
    mine = os.path.normpath(driver_path())
    for driver in registered_drivers():
        if Path(driver).name == "fh_pointer" and os.path.normpath(driver) != mine:
            found.append(f"SteamVR has another FrameHands input driver registered: {driver}")
    for unit in FRAMETOP_UNITS:
        if active(unit):
            found.append(f"{unit} is running. Stop Frametop hand tracking first; it will not be changed.")
    return found


def expected_units():
    return {unit: (root() / "services" / unit).read_text().replace("@ROOT@", str(root()))
            for unit in MANAGED_UNITS}


def own_unit():
    return (f"[Unit]\nDescription=Keep FrameHands set up after Flatpak updates\nPartOf=steamvr.service\n"
            f"ConditionPathExists={helper_path()}\n\n"
            f"[Service]\nType=oneshot\nExecStart=/usr/bin/python3 {helper_path()} refresh\n\n"
            f"[Install]\nWantedBy=steamvr.service\n")


def expected_dropin():
    hook = load("framehands_camera_hook", root() / "scripts/camera-hook.py")
    environment = ctl("show", "--property=Environment", "--value", "steamvr.service", check=True).stdout
    return hook.dropin(root(), environment)


def setup_differences():
    units = expected_units()
    present = [unit for unit in MANAGED_UNITS if ours(read_text(UNITS_DIR / unit))]
    hook_present = DROPIN.is_file() and str(camera_library()) in (read_text(DROPIN) or "")
    driver = os.path.normpath(driver_path()) in map(os.path.normpath, registered_drivers())
    if not present and not hook_present and not driver:
        return None
    differences = [unit for unit, text in units.items() if read_text(UNITS_DIR / unit) != text]
    if read_text(UNITS_DIR / OWN_UNIT) != own_unit():
        differences.append(OWN_UNIT)
    elif not enabled(OWN_UNIT):
        differences.append(f"{OWN_UNIT} disabled")
    try:
        if read_text(DROPIN) != expected_dropin():
            differences.append("camera hook")
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        differences.append(f"camera hook: {exc}")
    if not driver:
        differences.append("input driver")
    if not enabled(DASHBOARD_UNIT):
        differences.append(f"{DASHBOARD_UNIT} disabled")
    if read_text(LAUNCHER) != launcher_text():
        differences.append("launcher")
    return differences


def setup_state():
    differences = setup_differences()
    DIFFERENCES[:] = differences or []
    if differences is None:
        return "none"
    return "stale" if differences else "ready"


def camera_hook_loaded():
    try:
        with (RUNTIME / "framehands-camera.loaded").open() as marker:
            pid = int(marker.readline(24))
        proc = Path("/proc") / str(pid)
        program = (proc / "cmdline").read_bytes().split(b"\0")[0].decode()
        return proc.stat().st_uid == UID and Path(program).name == "XRService"
    except (OSError, ValueError):
        return False


def release_tag():
    return (read_text(root() / ".framehands-release-tag") or "").strip()


def read_config():
    return load("framehands_cli", root() / "framehands").config()


def status():
    report = {"version": release_tag(), "root": str(root()), "installation": str(installation())}
    report["problems"] = preconditions()
    report["conflicts"] = conflicts()
    report["setup"] = "blocked" if report["conflicts"] else setup_state()
    steamvr = active("steamvr.service")
    report["steamvr"] = steamvr
    report["camera_hook"] = camera_hook_loaded() if steamvr else False
    report["units"] = {unit: {"active": active(unit), "enabled": enabled(unit)} for unit in MANAGED_UNITS}
    report["config"] = read_config() if CONFIG.is_file() else {}
    log_status(report)
    return report


def steamvr_started():
    result = ctl("show", "--property=ActiveEnterTimestamp,NRestarts,MainPID", "steamvr.service")
    return " ".join(result.stdout.split())


def log_status(report):
    if report["setup"] == "none" and not LOG.parent.is_dir():
        return
    running = [unit.removeprefix("framehands-").removesuffix(".service")
               for unit, state in report["units"].items() if state["active"]]
    summary = (f"status setup={report['setup']} steamvr={report['steamvr']} hook={report['camera_hook']} "
               f"running={','.join(running) or '-'} problems={len(report['problems'])} "
               f"conflicts={len(report['conflicts'])} differs={','.join(DIFFERENCES) or '-'} {steamvr_started()}")
    last = LOG.with_name("last-status")
    if read_text(last) != summary:
        log(summary)
        try:
            last.write_text(summary)
        except OSError:
            pass


class Lock:
    def __enter__(self):
        runtime = Path(ENV["XDG_RUNTIME_DIR"])
        self.stream = (runtime / "framehands-install.lock").open("a")
        try:
            fcntl.flock(self.stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.stream.close()
            raise Failure("another FrameHands install or removal is in progress")
        return self

    def __exit__(self, *_):
        self.stream.close()


def vrpathreg(*args):
    with tempfile.TemporaryDirectory(prefix="framehands-") as temp:
        opener = Path(temp) / "xdg-open"
        opener.write_text("#!/bin/sh\nexit 0\n")
        opener.chmod(0o755)
        env = dict(ENV, PATH=f"{temp}:{ENV.get('PATH', '/usr/bin:/bin')}",
                   XDG_CONFIG_HOME=str(HOME / ".config"), LD_LIBRARY_PATH=str(STEAMVR_BIN))
        return run(str(VRPATHREG), *args, env=env)


def cli(*args, check=False):
    return run(str(root() / "framehands"), *args, check=check)


def say(message):
    log(message)
    print(message, flush=True)


def register():
    say("Writing the SteamVR camera hook")
    write_atomic(DROPIN, expected_dropin())
    say("Writing the FrameHands services")
    for unit, text in expected_units().items():
        write_atomic(UNITS_DIR / unit, text)
    write_atomic(UNITS_DIR / OWN_UNIT, own_unit())
    ctl("daemon-reload", check=True)
    ctl("enable", OWN_UNIT, check=True)
    say("Registering the SteamVR input driver")
    result = vrpathreg("adddriver", str(driver_path()))
    log(f"adddriver exit {result.returncode}")
    if result.returncode != 0:
        raise Failure(f"SteamVR driver registration failed: {(result.stderr or result.stdout).strip()}")
    say("Adding FrameHands to the app list")
    write_atomic(LAUNCHER, launcher_text())
    refresh_launchers()


def apply_settings():
    say("Applying FrameHands settings")
    result = cli("sync")
    log(f"sync exit {result.returncode} {(result.stderr or result.stdout).strip()[-300:]}")
    if result.returncode != 0:
        raise Failure((result.stderr or result.stdout).strip() or "framehands sync failed")
    running = [unit for unit in MANAGED_UNITS if active(unit)]
    if running:
        ctl("try-restart", *running)


def setup():
    problems = preconditions()
    if problems:
        raise Failure("; ".join(problems))
    with Lock():
        found = conflicts()
        if found:
            raise Failure("\n".join(found))
        CONFIG_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        CONFIG_DIR.chmod(0o700)
        if not CONFIG.exists():
            say("Creating FrameHands settings")
            write_atomic(CONFIG, (root() / "config/default.conf").read_text(), 0o600)
        fetcher = root() / "hands/mercury/fetch-models.py"
        if fetcher.is_file() and run(sys.executable, str(fetcher), "--check").returncode != 0:
            say("Downloading Mercury tracking models")
            if run(sys.executable, str(fetcher)).returncode != 0:
                say("Mercury tracking models are unavailable. Set up again later to retry.")
        register()
        apply_settings()
    if active("steamvr.service") and not camera_hook_loaded():
        say("Restart SteamVR when ready to load the camera hook and input driver.")
    say("FrameHands is set up.")


def refresh():
    if preconditions() or not CONFIG.is_file():
        return
    with Lock():
        if conflicts() or setup_state() != "stale":
            return
        log("refresh rewrites the setup")
        register()
        apply_settings()


def remove(purge_config, purge_models):
    with Lock():
        own = UNITS_DIR / OWN_UNIT
        if own.is_file() and str(helper_path()) in (read_text(own) or ""):
            ctl("disable", OWN_UNIT)
            own.unlink(missing_ok=True)
        for unit in reversed(MANAGED_UNITS):
            path = UNITS_DIR / unit
            if path.is_file() and ours(read_text(path)):
                ctl("disable", "--now", unit)
                path.unlink(missing_ok=True)
        removed_hook = False
        if DROPIN.is_file() and not DROPIN.is_symlink():
            text = read_text(DROPIN) or ""
            if text.partition("\n")[0] == MARKER and str(camera_library()) in text:
                DROPIN.unlink()
                removed_hook = True
                try:
                    DROPIN.parent.rmdir()
                except OSError:
                    pass
        if launcher_ours():
            LAUNCHER.unlink()
            refresh_launchers()
        ctl("daemon-reload")
        listed = not active("steamvr.service")
        if not listed:
            result = run(str(root() / "dashboard/build/framehands-dashboard"), "--unregister")
            log(f"unregister exit {result.returncode}")
        if os.access(VRPATHREG, os.X_OK):
            result = vrpathreg("removedriver", str(driver_path()))
            log(f"removedriver exit {result.returncode}")
        if purge_models:
            shutil.rmtree(MODELS, ignore_errors=True)
        if purge_config:
            shutil.rmtree(CONFIG_DIR, ignore_errors=True)
    if purge_config:
        shutil.rmtree(LOG.parent, ignore_errors=True)
    if listed:
        print("FrameHands is stopped and SteamVR no longer loads it. It stays in SteamVR's "
              "Launch Application list until you start SteamVR and remove it again.")
        return False
    print("FrameHands is removed from SteamVR.")
    if removed_hook:
        print("Restart SteamVR when ready to unload the camera hook.")
    return True


def main(argv=None):
    parser = argparse.ArgumentParser(prog="framehands-host")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status")
    commands.add_parser("setup")
    commands.add_parser("refresh")
    removal = commands.add_parser("remove")
    removal.add_argument("--config", action="store_true")
    removal.add_argument("--models", action="store_true")
    commands.add_parser("installation")
    args = parser.parse_args(argv)
    try:
        if args.command not in ("status", "installation"):
            log(f"{args.command} {release_tag() or 'unknown'} from {helper_path()}")
        if args.command == "status":
            print(json.dumps(status()))
        elif args.command == "setup":
            setup()
        elif args.command == "refresh":
            refresh()
        elif args.command == "remove":
            if not remove(args.config, args.models):
                return 3
        elif args.command == "installation":
            print(installation_flag())
    except (Failure, OSError, subprocess.CalledProcessError) as exc:
        detail = exc.stderr.strip() if isinstance(exc, subprocess.CalledProcessError) and exc.stderr else exc
        print(f"framehands: {detail}", file=sys.stderr)
        log(f"{args.command} failed: {detail}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
