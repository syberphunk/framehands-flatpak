#!/usr/bin/env python3
import configparser
import json
import os
from pathlib import Path
import subprocess
import sys
import threading

if os.environ.get("GAMESCOPE_WAYLAND_DISPLAY") and os.environ.get("DISPLAY") and "GDK_BACKEND" not in os.environ:
    os.environ["GDK_BACKEND"] = "x11"

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk

APP_ID = "io.github.syberphunk.FrameHands"
REMOVED = Path(GLib.get_user_config_dir()) / "removed"
REMOVED_TITLE = "FrameHands is removed from SteamVR"
UID = os.getuid()
TRACKING_UNITS = ("framehands-camd.service", "framehands-track.service", "framehands-view.service",
                  "framehands-input.service")
OPEN_DASHBOARD = "open FrameHands from + → Launch Application in SteamVR"

CSS = """
window.framehands { font-size: 20px; }
.hero { padding: 40px; border-radius: 28px; background: alpha(@window_fg_color, 0.05); }
.hero-title { font-size: 36px; font-weight: 800; }
.hero-detail { font-size: 21px; opacity: 0.8; }
.step { font-size: 22px; }
.step-number { font-size: 22px; font-weight: 800; min-width: 52px; min-height: 52px; border-radius: 26px;
               background: alpha(@accent_bg_color, 0.35); }
.tile { min-height: 92px; padding: 14px 22px; border-radius: 18px; }
.tile .tile-title { font-size: 22px; font-weight: 700; }
.tile .tile-value { font-size: 18px; opacity: 0.8; }
.big { min-height: 76px; padding: 0 32px; font-size: 22px; font-weight: 700; border-radius: 18px; }
button:focus-visible { outline: 5px solid @accent_color; outline-offset: 4px; }
.output { font-size: 17px; }
"""


def host_files():
    info = configparser.ConfigParser(interpolation=None)
    info.read("/.flatpak-info")
    app_path = info.get("Instance", "app-path", fallback="")
    if not app_path:
        raise RuntimeError("FrameHands must run as a Flatpak")
    return Path(app_path).parents[3] / "current/active/files"


def host_command(*argv):
    return ["flatpak-spawn", "--host", "env", "-u", "LD_PRELOAD", "-u", "LD_LIBRARY_PATH",
            f"XDG_RUNTIME_DIR=/run/user/{UID}", f"DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{UID}/bus",
            "PATH=/usr/local/bin:/usr/bin:/bin", f"HOME={Path.home()}", *argv]


def host_run(*argv, timeout=None):
    try:
        result = subprocess.run(host_command(*argv), text=True, capture_output=True, timeout=timeout)
    except FileNotFoundError as exc:
        return 127, "", str(exc)
    except subprocess.TimeoutExpired:
        return 124, "", "timed out"
    return result.returncode, result.stdout, result.stderr


def helper(*args, timeout=None):
    return host_run("python3", str(host_files() / "lib/framehands-flatpak/host.py"), *args, timeout=timeout)


def cli(*args):
    return host_run("python3", str(host_files() / "lib/framehands/framehands"), *args, timeout=120)


def open_dashboard():
    unit = Path.home() / ".config/systemd/user/framehands-dashboard.service"
    if host_run("test", "-f", str(unit))[0] != 0:
        return
    command = host_command("python3", str(host_files() / "lib/framehands/framehands"), "run-dashboard")
    os.execvp(command[0], command)


def in_thread(work, done):
    def run():
        try:
            result = work()
        except Exception as exc:
            result = (1, "", str(exc))
        GLib.idle_add(lambda: (done(result), False)[1])
    threading.Thread(target=run, daemon=True).start()


def label(text="", css=(), **props):
    props.setdefault("xalign", 0)
    widget = Gtk.Label(label=text, wrap=True, **props)
    for name in css:
        widget.add_css_class(name)
    return widget


def big_button(text, on_click, css=()):
    button = Gtk.Button(label=text)
    button.add_css_class("big")
    for name in css:
        button.add_css_class(name)
    button.connect("clicked", lambda *_: on_click())
    return button


def text_of(result):
    code, out, err = result
    return (out + ("\n" + err if err else "")).strip()


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="FrameHands Setup")
        self.add_css_class("framehands")
        self.set_default_size(1280, 720)
        self.state = None
        self.checking = False
        self.reading = False
        self.working = False
        self.generation = 0
        self.removal = None
        self.auto_setup_done = False
        self.setup_error = None
        self.primary_action = None

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.set_content(self.stack)
        self.stack.add_named(self.build_home(), "home")
        self.stack.add_named(self.build_troubleshooting(), "troubleshooting")
        self.stack.add_named(self.build_remove(), "remove")

        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self.key_pressed)
        self.add_controller(keys)

        self.refresh()
        GLib.timeout_add_seconds(10, self.tick)

    def build_home(self):
        page = Gtk.Box(spacing=32, margin_top=32, margin_bottom=32, margin_start=32, margin_end=32)

        hero = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20, width_request=460)
        hero.add_css_class("hero")
        self.hero_icon = Gtk.Image(icon_name=APP_ID, pixel_size=112, halign=Gtk.Align.START)
        self.spinner = Adw.Spinner(width_request=112, height_request=112, halign=Gtk.Align.START, visible=False)
        self.hero_title = label("Checking your headset", ("hero-title",))
        self.hero_detail = label("", ("hero-detail",), vexpand=True, valign=Gtk.Align.START)
        self.primary = big_button("", self.run_primary, ("suggested-action",))
        self.primary.set_visible(False)
        self.version = label("", ("dim-label",))
        for widget in (self.hero_icon, self.spinner, self.hero_title, self.hero_detail, self.primary,
                       self.version):
            hero.append(widget)
        page.append(hero)

        side = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, hexpand=True)
        side.append(label("Getting started", ("hero-title",)))
        for number, text in enumerate((
                "This app adds FrameHands to SteamVR. It does this by itself when you open it.",
                "Start or restart SteamVR so it loads FrameHands.",
                "In SteamVR, open FrameHands from + → Launch Application. Its tour turns on hand tracking "
                "and shows you how to use it. Keep a controller nearby.",
                "Change how FrameHands works from that same dashboard whenever you like."), 1):
            row = Gtk.Box(spacing=18)
            badge = label(str(number), ("step-number",), xalign=0.5, valign=Gtk.Align.START)
            badge.set_wrap(False)
            row.append(badge)
            row.append(label(text, ("step",), hexpand=True))
            side.append(row)
        side.append(Gtk.Box(vexpand=True))

        def tile(title, detail, on_click):
            button = Gtk.Button(hexpand=True)
            button.add_css_class("tile")
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, valign=Gtk.Align.CENTER)
            box.append(label(title, ("tile-title",)))
            box.append(label(detail, ("tile-value",)))
            button.set_child(box)
            button.connect("clicked", lambda *_: on_click())
            return button

        self.troubleshoot_tile = tile("Troubleshooting", "Check for problems and read logs",
                                      lambda: self.show_page("troubleshooting"))
        self.remove_tile = tile("Remove from SteamVR", "Do this before uninstalling",
                                lambda: self.show_page("remove"))
        tiles = Gtk.Box(spacing=14, homogeneous=True)
        tiles.append(self.troubleshoot_tile)
        tiles.append(self.remove_tile)
        side.append(tiles)
        page.append(side)
        return page

    def build_troubleshooting(self):
        page = Gtk.Box(spacing=32, margin_top=32, margin_bottom=32, margin_start=32, margin_end=32)
        side = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16, width_request=360)
        side.append(label("Troubleshooting", ("hero-title",)))
        for text, args in (("Check for problems", ("doctor",)), ("What's running", ("status",)),
                           ("Recent logs", ("logs",))):
            side.append(big_button(text, lambda a=args: self.show_output(a)))
        self.copy_button = big_button("Copy", self.copy_output)
        side.append(self.copy_button)
        spacer = Gtk.Box(vexpand=True)
        side.append(spacer)
        side.append(big_button("Back", lambda: self.show_page("home")))
        page.append(side)
        self.output = Gtk.TextView(editable=False, monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                                   top_margin=16, bottom_margin=16, left_margin=16, right_margin=16,
                                   cursor_visible=False)
        self.output.add_css_class("output")
        self.output.get_buffer().set_text("Pick a check on the left. The result appears here.")
        frame = Gtk.Frame(child=Gtk.ScrolledWindow(child=self.output), hexpand=True)
        page.append(frame)
        return page

    def build_remove(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20, margin_top=64, margin_bottom=48,
                       margin_start=120, margin_end=120)
        page.append(label("Remove FrameHands from SteamVR?", ("hero-title",)))
        page.append(label("FrameHands stops and SteamVR no longer loads it. You can set it up again later. "
                          "Do this before you uninstall the app.", ("hero-detail",)))
        page.append(Gtk.Box(vexpand=True))
        self.remove_keep = big_button("Remove, keep my settings", lambda: self.remove(False),
                                      ("destructive-action",))
        page.append(self.remove_keep)
        self.remove_purge = big_button("Remove, and delete my settings and downloaded models",
                                       lambda: self.remove(True), ("destructive-action",))
        page.append(self.remove_purge)
        self.remove_cancel = big_button("Cancel", lambda: self.show_page("home"))
        page.append(self.remove_cancel)
        return page

    def show_page(self, name):
        self.stack.set_visible_child_name(name)
        focus = {"home": self.primary if self.primary.get_visible() else self.troubleshoot_tile,
                 "remove": self.remove_cancel}.get(name)
        if focus is not None:
            focus.grab_focus()

    def key_pressed(self, _controller, keyval, _code, _state):
        if keyval in (Gdk.KEY_Escape, Gdk.KEY_BackSpace) and self.stack.get_visible_child_name() != "home":
            self.show_page("home")
            return True
        return False

    def tick(self):
        if not self.working and self.is_visible() and self.stack.get_visible_child_name() == "home":
            self.refresh()
        return True

    def set_busy(self, busy, title=None, detail=""):
        self.working = busy
        self.generation += 1
        self.spinner.set_visible(busy)
        self.hero_icon.set_visible(not busy)
        if busy:
            self.primary.set_visible(False)
            self.hero_title.set_label(title or "Working")
            self.hero_detail.set_label(detail)
        for widget in (self.remove_tile, self.remove_keep, self.remove_purge):
            widget.set_sensitive(not busy)

    def hero(self, title, detail="", action=None, icon=APP_ID):
        self.hero_icon.set_from_icon_name(icon)
        self.hero_title.set_label(title)
        self.hero_detail.set_label(detail)
        self.primary_action = action
        self.primary.set_visible(action is not None)
        if action is not None:
            self.primary.set_label(action[0])

    def run_primary(self):
        if self.primary_action and not self.working:
            self.primary_action[1]()

    def refresh(self):
        if self.checking or self.working:
            return
        self.checking = True
        generation = self.generation
        in_thread(lambda: helper("status", timeout=60), lambda result: self.show_status(result, generation))

    def show_status(self, result, generation):
        self.checking = False
        if self.working:
            return
        if generation != self.generation:
            self.refresh()
            return
        code, out, err = result
        try:
            state = json.loads(out) if code == 0 else None
        except ValueError:
            state = None
        if state is None:
            self.hero("FrameHands could not check the headset", (err or out).strip()[:400],
                      ("Check again", self.refresh), "dialog-warning-symbolic")
            return
        self.state = state
        setup = state["setup"]
        config = state["config"]
        self.version.set_label(f"Version {state['version'] or 'unknown'}")
        if (setup in ("none", "stale") and not state["problems"] and not self.auto_setup_done
                and not (setup == "none" and REMOVED.exists())):
            self.auto_setup_done = True
            self.setup()
            return
        self.remove_tile.set_sensitive(setup in ("ready", "stale"))
        self.remove_keep.set_sensitive(True)
        self.remove_purge.set_sensitive(True)
        tracking = config.get("TRACKING", "0") != "0" and config.get("AUTO_START", "1") != "0"
        running = [unit for unit in TRACKING_UNITS if state["units"][unit]["active"]]
        if state["problems"]:
            self.hero("FrameHands can't run here", "\n".join(state["problems"]),
                      ("Check again", self.refresh), "dialog-warning-symbolic")
        elif state["conflicts"]:
            self.hero("Another FrameHands is installed",
                      "\n".join(state["conflicts"]), ("Check again", self.refresh), "dialog-warning-symbolic")
        elif self.setup_error and setup != "ready":
            self.hero("Setup didn't finish", self.setup_error, ("Try again", self.setup), "dialog-warning-symbolic")
        elif setup == "none" and REMOVED.exists():
            self.hero(*(self.removal or ("FrameHands is removed from SteamVR", "", ("Set up again", self.setup))))
            self.remove_tile.set_sensitive(self.removal is not None and self.removal[0] != REMOVED_TITLE)
        elif setup != "ready":
            self.hero("FrameHands isn't set up", "", ("Set up", self.setup))
        elif not state["steamvr"]:
            self.hero("FrameHands is set up", f"Start SteamVR, then {OPEN_DASHBOARD}.")
        elif not state["camera_hook"]:
            self.hero("Restart SteamVR to finish",
                      f"FrameHands is set up. Restart SteamVR when you are ready, then {OPEN_DASHBOARD}.")
        elif not tracking:
            self.hero("FrameHands is ready", f"To turn on hand tracking, {OPEN_DASHBOARD}.")
        elif running:
            self.hero("Hand tracking is on", f"To change how it works, {OPEN_DASHBOARD}.")
        else:
            self.hero("Hand tracking is starting", "This takes a few seconds after SteamVR starts.")

    def setup(self):
        if self.working:
            return
        REMOVED.unlink(missing_ok=True)
        self.removal = None
        self.set_busy(True, "Setting up FrameHands", "Adding FrameHands to SteamVR. This can take a minute "
                                                     "the first time, while tracking models download.")

        def done(result):
            self.set_busy(False)
            self.setup_error = None if result[0] == 0 else (text_of(result)[-400:] or "Unknown error")
            self.refresh()
        in_thread(lambda: helper("setup"), done)

    def remove(self, purge):
        if self.working:
            return
        self.show_page("home")
        self.set_busy(True, "Removing FrameHands from SteamVR")
        args = ("remove", "--config", "--models") if purge else ("remove",)

        def done(result):
            self.set_busy(False)
            self.auto_setup_done = True
            if result[0] in (0, 3):
                REMOVED.parent.mkdir(parents=True, exist_ok=True)
                REMOVED.touch()
                self.removal = ((REMOVED_TITLE, text_of(result)[:400], ("Set up again", self.setup))
                                if result[0] == 0 else
                                ("Start SteamVR to finish removing", text_of(result)[:400],
                                 ("Remove again", lambda: self.remove(False)), "dialog-warning-symbolic"))
                self.hero(*self.removal)
                self.remove_tile.set_sensitive(result[0] == 3)
            else:
                self.hero("Removing didn't finish", text_of(result)[-400:], ("Check again", self.refresh),
                          "dialog-warning-symbolic")
        in_thread(lambda: helper(*args), done)

    def show_output(self, args):
        if self.reading:
            return
        self.reading = True
        self.output.get_buffer().set_text("Working…")

        def done(result):
            self.reading = False
            self.output.get_buffer().set_text(text_of(result) or "No output.")
        in_thread(lambda: cli(*args), done)

    def copy_output(self):
        buffer = self.output.get_buffer()
        self.get_clipboard().set(buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False))


class Application(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)

    def do_startup(self):
        Adw.Application.do_startup(self)
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        provider = Gtk.CssProvider()
        provider.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), provider,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def do_activate(self):
        window = self.get_active_window() or Window(self)
        window.present()


if __name__ == "__main__":
    if sys.argv[1:] == ["--dashboard"]:
        open_dashboard()
        del sys.argv[1:]
    sys.exit(Application().run(sys.argv))
