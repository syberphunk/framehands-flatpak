#!/usr/bin/env python3
import configparser
import json
import os
from pathlib import Path
import subprocess
import sys
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk

APP_ID = "io.github.syberphunk.FrameHands"
UID = os.getuid()
INTERACTION = (("aim", "Laser pointer"), ("touch", "Direct touch"), ("gaze", "Eye gaze"))
PERFORMANCE = (("quality", "Best tracking"), ("balanced", "Balanced"), ("power", "Battery saver"))
TRACKING_UNITS = ("framehands-camd.service", "framehands-track.service", "framehands-view.service",
                  "framehands-input.service")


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


def combo(title, subtitle, choices):
    row = Adw.ComboRow(title=title, subtitle=subtitle)
    row.set_model(Gtk.StringList.new([label for _, label in choices]))
    return row


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="FrameHands")
        self.set_default_size(720, 860)
        self.state = None
        self.busy = False
        self.loading = False

        self.toasts = Adw.ToastOverlay()
        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        self.refresh_button = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Refresh")
        self.refresh_button.connect("clicked", lambda *_: self.refresh())
        header.pack_end(self.refresh_button)
        self.spinner = Adw.Spinner(visible=False)
        header.pack_start(self.spinner)
        view.add_top_bar(header)
        self.banner = Adw.Banner(revealed=False)
        view.add_top_bar(self.banner)

        page = Adw.PreferencesPage()
        view.set_content(page)
        self.toasts.set_child(view)
        self.set_content(self.toasts)

        status = Adw.PreferencesGroup(title="Status")
        self.setup_row = Adw.ActionRow(title="SteamVR setup", subtitle="Checking…")
        self.setup_button = Gtk.Button(label="Set up", valign=Gtk.Align.CENTER, visible=False)
        self.setup_button.add_css_class("suggested-action")
        self.setup_button.connect("clicked", lambda *_: self.setup())
        self.setup_row.add_suffix(self.setup_button)
        self.steamvr_row = Adw.ActionRow(title="SteamVR", subtitle="Checking…")
        self.services_row = Adw.ActionRow(title="Hand tracking", subtitle="Checking…")
        self.version_row = Adw.ActionRow(title="Version", subtitle="")
        for row in (self.setup_row, self.steamvr_row, self.services_row, self.version_row):
            status.add(row)
        page.add(status)

        options = Adw.PreferencesGroup(title="Hand tracking",
                                       description="Changes apply straight away. FrameHands starts with SteamVR "
                                                   "when hand tracking is on.")
        self.tracking = Adw.SwitchRow(title="Hand tracking", subtitle="Start FrameHands with SteamVR")
        self.render = Adw.SwitchRow(title="Show hands", subtitle="Draw your hands in VR")
        self.interaction = combo("Interaction", "How you point at and press things", INTERACTION)
        self.games = Adw.SwitchRow(title="Pause during games", subtitle="Stop tracking while a game is running")
        self.recover = Adw.SwitchRow(title="Recover automatically",
                                     subtitle="Restart tracking if it stalls")
        self.performance = combo("Performance", "Tracking quality against battery use", PERFORMANCE)
        self.debug = Adw.SwitchRow(title="Debug logging", subtitle="Write more detail to the logs")
        self.switches = {self.tracking: "TRACKING", self.render: "RENDER", self.games: "PAUSE_IN_GAMES",
                         self.recover: "AUTO_RECOVER", self.debug: "DEBUG"}
        self.combos = {self.interaction: ("HANDS_INTERACTION_MODE", INTERACTION),
                       self.performance: ("PERFORMANCE", PERFORMANCE)}
        for row, key in self.switches.items():
            row.connect("notify::active", self.switch_changed, key)
        for row, (key, choices) in self.combos.items():
            row.connect("notify::selected", self.combo_changed, key, choices)
        for row in (self.tracking, self.render, self.interaction, self.games, self.recover, self.performance,
                    self.debug):
            options.add(row)
        self.options = options
        page.add(options)

        diagnostics = Adw.PreferencesGroup(title="Troubleshooting")
        for title, subtitle, args in (("Check for problems", "Run the FrameHands self-check", ("doctor",)),
                                      ("Service status", "Show what is running", ("status",)),
                                      ("Recent logs", "The last 100 log lines", ("logs",))):
            row = Adw.ActionRow(title=title, subtitle=subtitle, activatable=True)
            row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
            row.connect("activated", lambda _row, t=title, a=args: self.show_output(t, a))
            diagnostics.add(row)
        page.add(diagnostics)

        removal = Adw.PreferencesGroup(title="Remove",
                                       description="Removes FrameHands from SteamVR and stops its services. "
                                                   "Do this before you uninstall the app.")
        self.remove_row = Adw.ActionRow(title="Remove from SteamVR")
        remove_button = Gtk.Button(label="Remove", valign=Gtk.Align.CENTER)
        remove_button.add_css_class("destructive-action")
        remove_button.connect("clicked", lambda *_: self.confirm_remove())
        self.remove_row.add_suffix(remove_button)
        removal.add(self.remove_row)
        self.removal = removal
        page.add(removal)

        self.refresh()
        GLib.timeout_add_seconds(10, self.tick)

    def tick(self):
        if not self.busy and self.is_visible():
            self.refresh(quiet=True)
        return True

    def set_busy(self, busy):
        self.busy = busy
        self.spinner.set_visible(busy)
        self.refresh_button.set_sensitive(not busy)
        self.setup_button.set_sensitive(not busy)

    def toast(self, text):
        self.toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(text.strip())[:300], timeout=6))

    def refresh(self, quiet=False):
        if self.busy:
            return
        if not quiet:
            self.set_busy(True)
        in_thread(lambda: helper("status", timeout=60), lambda result: self.show_status(result, quiet))

    def show_status(self, result, quiet):
        if not quiet:
            self.set_busy(False)
        code, out, err = result
        try:
            state = json.loads(out) if code == 0 else None
        except ValueError:
            state = None
        if state is None:
            self.banner.set_title(f"FrameHands could not check the headset: {(err or out).strip()[:200]}")
            self.banner.set_revealed(True)
            return
        self.state = state
        problems = state["problems"] + state["conflicts"]
        self.banner.set_title(" ".join(problems)[:400])
        self.banner.set_revealed(bool(problems))
        setup = state["setup"]
        self.setup_row.set_subtitle({
            "none": "Not set up. FrameHands needs to add itself to SteamVR.",
            "ready": "Set up",
            "stale": "Needs updating after an app update",
            "blocked": "Another FrameHands install is in the way. See the message above.",
        }[setup])
        self.setup_button.set_label("Update" if setup == "stale" else "Set up")
        self.setup_button.set_visible(setup in ("none", "stale") and not state["problems"])
        if not state["steamvr"]:
            self.steamvr_row.set_subtitle("Not running")
        elif setup == "ready" and not state["camera_hook"]:
            self.steamvr_row.set_subtitle("Running. Restart SteamVR when you are ready, so it loads FrameHands.")
        else:
            self.steamvr_row.set_subtitle("Running")
        units = state["units"]
        running = [unit for unit in TRACKING_UNITS if units[unit]["active"]]
        config = state["config"]
        tracking = config.get("TRACKING", "1") != "0" and config.get("AUTO_START", "1") != "0"
        if running:
            self.services_row.set_subtitle(f"Running ({len(running)} of {len(TRACKING_UNITS)} services)")
        elif tracking and setup == "ready":
            self.services_row.set_subtitle("On. Starts with SteamVR.")
        else:
            self.services_row.set_subtitle("Off")
        self.version_row.set_subtitle(state["version"] or "unknown")
        ready = setup == "ready"
        self.options.set_sensitive(ready)
        self.removal.set_sensitive(setup in ("ready", "stale"))
        self.loading = True
        try:
            self.tracking.set_active(tracking)
            self.render.set_active(config.get("RENDER", "1") != "0")
            self.games.set_active(config.get("PAUSE_IN_GAMES", "0") == "1")
            self.recover.set_active(config.get("AUTO_RECOVER", "1") != "0")
            self.debug.set_active(config.get("DEBUG", "0") == "1")
            for row, (key, choices) in self.combos.items():
                values = [value for value, _ in choices]
                current = config.get(key, values[0])
                row.set_selected(values.index(current) if current in values else 0)
        finally:
            self.loading = False

    def change(self, key, value):
        if self.loading or self.busy:
            return
        self.set_busy(True)

        def done(result):
            self.set_busy(False)
            code, out, err = result
            if code != 0:
                self.toast((err or out or "That change failed").strip())
            self.refresh()
        in_thread(lambda: helper("set", key, value, timeout=120), done)

    def switch_changed(self, row, _param, key):
        self.change(key, "1" if row.get_active() else "0")

    def combo_changed(self, row, _param, key, choices):
        self.change(key, choices[row.get_selected()][0])

    def setup(self):
        self.set_busy(True)

        def done(result):
            self.set_busy(False)
            code, out, err = result
            self.show_text("Set up", (out + ("\n" + err if err else "")).strip())
            self.refresh()
        in_thread(lambda: helper("setup"), done)

    def confirm_remove(self):
        dialog = Adw.AlertDialog(heading="Remove FrameHands from SteamVR?",
                                 body="FrameHands stops and SteamVR no longer loads it. "
                                      "You can set it up again later.")
        purge = Gtk.CheckButton(label="Also delete my FrameHands settings and downloaded models")
        dialog.set_extra_child(purge)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("remove", "Remove")
        dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def respond(_dialog, response):
            if response != "remove":
                return
            args = ("remove", "--config", "--models") if purge.get_active() else ("remove",)
            self.set_busy(True)

            def done(result):
                self.set_busy(False)
                code, out, err = result
                self.show_text("Remove", (out + ("\n" + err if err else "")).strip())
                self.refresh()
            in_thread(lambda: helper(*args), done)
        dialog.connect("response", respond)
        dialog.present(self)

    def show_output(self, title, args):
        self.set_busy(True)

        def done(result):
            self.set_busy(False)
            code, out, err = result
            self.show_text(title, (out + ("\n" + err if err else "")).strip() or "No output.")
        in_thread(lambda: cli(*args), done)

    def show_text(self, title, text):
        dialog = Adw.Dialog(title=title, content_width=900, content_height=640)
        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        copy = Gtk.Button(label="Copy")
        copy.connect("clicked", lambda *_: (self.get_clipboard().set(text), self.toast("Copied")))
        header.pack_start(copy)
        view.add_top_bar(header)
        buffer = Gtk.TextBuffer(text=text)
        textview = Gtk.TextView(buffer=buffer, editable=False, monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                                top_margin=12, bottom_margin=12, left_margin=12, right_margin=12)
        view.set_content(Gtk.ScrolledWindow(child=textview, vexpand=True))
        dialog.set_child(view)
        dialog.present(self)


class Application(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)

    def do_activate(self):
        window = self.get_active_window() or Window(self)
        window.present()


if __name__ == "__main__":
    sys.exit(Application().run(sys.argv))
