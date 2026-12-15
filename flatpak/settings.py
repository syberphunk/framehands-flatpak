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
UID = os.getuid()
INTERACTION = (("aim", "Laser pointer"), ("touch", "Direct touch"), ("gaze", "Eye gaze"))
PERFORMANCE = (("quality", "Best tracking"), ("balanced", "Balanced"), ("power", "Battery saver"))
TRACKING_UNITS = ("framehands-camd.service", "framehands-track.service", "framehands-view.service",
                  "framehands-input.service")

CSS = """
window.framehands { font-size: 20px; }
.hero { padding: 40px; border-radius: 28px; background: alpha(@window_fg_color, 0.05); }
.hero-title { font-size: 36px; font-weight: 800; }
.hero-detail { font-size: 21px; opacity: 0.8; }
.section { font-size: 18px; font-weight: 700; opacity: 0.7; margin-top: 6px; }
.tile { min-height: 92px; padding: 14px 22px; border-radius: 18px; }
.tile .tile-title { font-size: 22px; font-weight: 700; }
.tile .tile-value { font-size: 18px; opacity: 0.8; }
.tile:checked .tile-value { opacity: 1; }
.segment { min-height: 76px; font-size: 21px; font-weight: 700; border-radius: 18px; }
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


def host_run(*argv, timeout=600):
    try:
        result = subprocess.run(host_command(*argv), text=True, capture_output=True, timeout=timeout)
    except FileNotFoundError as exc:
        return 127, "", str(exc)
    except subprocess.TimeoutExpired:
        return 124, "", "timed out"
    return result.returncode, result.stdout, result.stderr


def helper(*args, timeout=600):
    return host_run("python3", str(host_files() / "lib/framehands-flatpak/host.py"), *args, timeout=timeout)


def cli(*args):
    return host_run("python3", str(host_files() / "lib/framehands/framehands"), *args, timeout=120)


def in_thread(work, done):
    def run():
        try:
            result = work()
        except Exception as exc:
            result = (1, "", str(exc))
        GLib.idle_add(lambda: (done(result), False)[1])
    threading.Thread(target=run, daemon=True).start()


def label(text="", css=(), **props):
    widget = Gtk.Label(label=text, wrap=True, xalign=0, **props)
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


class Toggle(Gtk.ToggleButton):
    def __init__(self, title, on_text, off_text):
        super().__init__(hexpand=True)
        self.add_css_class("tile")
        self.on_text, self.off_text = on_text, off_text
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, valign=Gtk.Align.CENTER)
        box.append(label(title, ("tile-title",)))
        self.value = label("", ("tile-value",))
        box.append(self.value)
        self.set_child(box)
        self.connect("notify::active", lambda *_: self.value.set_label(on_text if self.get_active() else off_text))


class Choice(Gtk.Box):
    def __init__(self, choices, on_pick):
        super().__init__(spacing=12, homogeneous=True)
        self.choices = choices
        self.buttons = []
        group = None
        for value, text in choices:
            button = Gtk.ToggleButton(label=text, group=group)
            button.add_css_class("segment")
            button.connect("toggled", lambda b, v=value: b.get_active() and on_pick(v))
            group = group or button
            self.buttons.append(button)
            self.append(button)

    def select(self, value):
        values = [v for v, _ in self.choices]
        self.buttons[values.index(value) if value in values else 0].set_active(True)


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="FrameHands")
        self.add_css_class("framehands")
        self.set_default_size(1280, 720)
        self.state = None
        self.busy = False
        self.loading = False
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

        grid = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14, hexpand=True)
        self.tracking = Toggle("Hand tracking", "On. Starts with SteamVR", "Off")
        self.render = Toggle("Show hands", "Drawn in VR", "Hidden")
        self.games = Toggle("Pause during games", "Paused while a game runs", "Always tracking")
        self.recover = Toggle("Recover automatically", "Restarts tracking if it stalls", "Off")
        self.debug = Toggle("Debug logging", "Writing extra detail", "Off")
        self.toggles = {self.tracking: "TRACKING", self.render: "RENDER", self.games: "PAUSE_IN_GAMES",
                        self.recover: "AUTO_RECOVER", self.debug: "DEBUG"}
        for toggle, key in self.toggles.items():
            toggle.connect("toggled", self.toggle_changed, key)
        self.interaction = Choice(INTERACTION, lambda v: self.change("HANDS_INTERACTION_MODE", v))
        self.performance = Choice(PERFORMANCE, lambda v: self.change("PERFORMANCE", v))

        def pair(a, b):
            row = Gtk.Box(spacing=14, homogeneous=True)
            row.append(a)
            row.append(b)
            return row

        self.options = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        for widget in (pair(self.tracking, self.render), label("Point and press with", ("section",)),
                       self.interaction, label("Tracking", ("section",)), self.performance,
                       pair(self.games, self.recover)):
            self.options.append(widget)
        grid.append(self.options)

        troubleshoot = Gtk.Button(hexpand=True)
        troubleshoot.add_css_class("tile")
        troubleshoot.set_child(label("Troubleshooting", ("tile-title",)))
        troubleshoot.connect("clicked", lambda *_: self.show_page("troubleshooting"))
        self.remove_tile = Gtk.Button(hexpand=True)
        self.remove_tile.add_css_class("tile")
        self.remove_tile.set_child(label("Remove from SteamVR", ("tile-title",)))
        self.remove_tile.connect("clicked", lambda *_: self.show_page("remove"))
        extra = Gtk.Box(spacing=14, homogeneous=True)
        for widget in (self.debug, troubleshoot, self.remove_tile):
            extra.append(widget)
        grid.append(extra)

        page.append(Gtk.ScrolledWindow(child=grid, hexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER))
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
        page.append(big_button("Remove, and delete my settings and downloaded models",
                               lambda: self.remove(True), ("destructive-action",)))
        self.remove_cancel = big_button("Cancel", lambda: self.show_page("home"))
        page.append(self.remove_cancel)
        return page

    def show_page(self, name):
        self.stack.set_visible_child_name(name)
        focus = {"home": self.primary if self.primary.get_visible() else self.tracking,
                 "remove": self.remove_cancel}.get(name)
        if focus is not None:
            focus.grab_focus()

    def key_pressed(self, _controller, keyval, _code, _state):
        if keyval in (Gdk.KEY_Escape, Gdk.KEY_BackSpace) and self.stack.get_visible_child_name() != "home":
            self.show_page("home")
            return True
        return False

    def tick(self):
        if not self.busy and self.is_visible() and self.stack.get_visible_child_name() == "home":
            self.refresh()
        return True

    def set_busy(self, busy, title=None, detail=""):
        self.busy = busy
        self.spinner.set_visible(busy)
        self.hero_icon.set_visible(not busy)
        if busy:
            self.primary.set_visible(False)
            self.hero_title.set_label(title or "Working")
            self.hero_detail.set_label(detail)
        for widget in (self.options, self.remove_tile, self.remove_keep):
            if busy:
                widget.set_sensitive(False)

    def hero(self, title, detail="", action=None, icon=APP_ID):
        self.hero_icon.set_from_icon_name(icon)
        self.hero_title.set_label(title)
        self.hero_detail.set_label(detail)
        self.primary_action = action
        self.primary.set_visible(action is not None)
        if action is not None:
            self.primary.set_label(action[0])

    def run_primary(self):
        if self.primary_action and not self.busy:
            self.primary_action[1]()

    def refresh(self):
        if self.busy:
            return
        self.busy = True
        in_thread(lambda: helper("status", timeout=60), self.show_status)

    def show_status(self, result):
        self.busy = False
        code, out, err = result
        try:
            state = json.loads(out) if code == 0 else None
        except ValueError:
            state = None
        if state is None:
            self.hero("FrameHands could not check the headset", (err or out).strip()[:400],
                      ("Check again", self.refresh), "dialog-warning-symbolic")
            self.options.set_sensitive(False)
            return
        self.state = state
        setup = state["setup"]
        config = state["config"]
        self.version.set_label(f"Version {state['version'] or 'unknown'}")
        if (setup in ("none", "stale") and not state["problems"] and not self.auto_setup_done):
            self.auto_setup_done = True
            self.setup()
            return
        self.update_options(state)
        tracking = config.get("TRACKING", "1") != "0" and config.get("AUTO_START", "1") != "0"
        running = [unit for unit in TRACKING_UNITS if state["units"][unit]["active"]]
        if state["problems"]:
            self.hero("FrameHands can't run here", "\n".join(state["problems"]),
                      ("Check again", self.refresh), "dialog-warning-symbolic")
        elif state["conflicts"]:
            self.hero("Another FrameHands is installed",
                      "\n".join(state["conflicts"]), ("Check again", self.refresh), "dialog-warning-symbolic")
        elif self.setup_error and setup != "ready":
            self.hero("Setup didn't finish", self.setup_error, ("Try again", self.setup), "dialog-warning-symbolic")
        elif setup != "ready":
            self.hero("FrameHands needs setting up", "", ("Set up", self.setup))
        elif not tracking:
            self.hero("Hand tracking is off", "Turn it on and FrameHands starts with SteamVR.",
                      ("Turn on", lambda: self.change("TRACKING", "1")))
        elif not state["steamvr"]:
            self.hero("Ready", "Hand tracking starts when SteamVR starts.")
        elif not state["camera_hook"]:
            self.hero("Restart SteamVR to start hand tracking",
                      "FrameHands is set up. SteamVR loads it the next time it starts, so restart SteamVR "
                      "when you are ready.")
        elif running:
            self.hero("Hand tracking is on", "Your hands are being tracked.")
        else:
            self.hero("Hand tracking is starting", "This takes a few seconds after SteamVR starts.")

    def update_options(self, state):
        ready = state["setup"] == "ready" and not state["conflicts"]
        config = state["config"]
        self.options.set_sensitive(ready)
        self.debug.set_sensitive(ready)
        self.remove_tile.set_sensitive(state["setup"] in ("ready", "stale"))
        self.remove_keep.set_sensitive(True)
        self.loading = True
        try:
            self.tracking.set_active(config.get("TRACKING", "1") != "0" and config.get("AUTO_START", "1") != "0")
            self.render.set_active(config.get("RENDER", "1") != "0")
            self.games.set_active(config.get("PAUSE_IN_GAMES", "0") == "1")
            self.recover.set_active(config.get("AUTO_RECOVER", "1") != "0")
            self.debug.set_active(config.get("DEBUG", "0") == "1")
            for toggle in self.toggles:
                toggle.value.set_label(toggle.on_text if toggle.get_active() else toggle.off_text)
            self.interaction.select(config.get("HANDS_INTERACTION_MODE", "aim"))
            self.performance.select(config.get("PERFORMANCE", "quality"))
        finally:
            self.loading = False

    def change(self, key, value):
        if self.loading or self.busy:
            return
        self.set_busy(True, "Saving")

        def done(result):
            self.set_busy(False)
            if result[0] != 0:
                self.hero("That change didn't work", text_of(result)[:400], ("Check again", self.refresh),
                          "dialog-warning-symbolic")
                return
            self.refresh()
        in_thread(lambda: helper("set", key, value, timeout=120), done)

    def toggle_changed(self, toggle, key):
        if not self.loading:
            self.change(key, "1" if toggle.get_active() else "0")

    def setup(self):
        self.set_busy(True, "Setting up FrameHands", "Adding FrameHands to SteamVR. This can take a minute "
                                                     "the first time, while tracking models download.")

        def done(result):
            self.set_busy(False)
            self.setup_error = None if result[0] == 0 else (text_of(result)[-400:] or "Unknown error")
            self.refresh()
        in_thread(lambda: helper("setup"), done)

    def remove(self, purge):
        self.show_page("home")
        self.set_busy(True, "Removing FrameHands from SteamVR")
        args = ("remove", "--config", "--models") if purge else ("remove",)

        def done(result):
            self.set_busy(False)
            self.auto_setup_done = True
            if result[0] == 0:
                self.hero("FrameHands is removed from SteamVR", text_of(result)[:400], ("Set up again", self.setup))
                self.options.set_sensitive(False)
                self.remove_tile.set_sensitive(False)
            else:
                self.hero("Removing didn't finish", text_of(result)[-400:], ("Check again", self.refresh),
                          "dialog-warning-symbolic")
        in_thread(lambda: helper(*args), done)

    def show_output(self, args):
        if self.busy:
            return
        self.busy = True
        self.output.get_buffer().set_text("Working…")

        def done(result):
            self.busy = False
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
    sys.exit(Application().run(sys.argv))
