#!/usr/bin/env python3
"""Entry point of howdy-gtk: an unprivileged GTK4/libadwaita front end for the Howdy D-Bus service."""
import logging
import os
import signal
import sys

if os.geteuid() == 0:
    print("howdy-gtk must not be run as root. Start it as a regular user.", file=sys.stderr)
    sys.exit(1)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from i18n import _

APP_ID = "org.howdy.HowdyGtk"
CSS = b"""
.video-preview { background: black; border-radius: 12px; }
"""


class Application(Adw.Application):
    def __init__(self) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.force_onboarding = False
        self.window = None
        self.add_main_option("force-onboarding", 0, GLib.OptionFlags.NONE, GLib.OptionArg.NONE,
                             _("Open the setup guide even if a face model exists"), None)
        self.page = ""
        self.add_main_option("page", 0, GLib.OptionFlags.NONE, GLib.OptionArg.STRING,
                             _("Open this page first: models, video or settings"), "PAGE")
        self.connect("handle-local-options", self._on_local_options)

    def _on_local_options(self, _app, options) -> int:
        self.force_onboarding = options.contains("force-onboarding")
        value = options.lookup_value("page", GLib.VariantType("s"))
        self.page = value.get_string() if value else ""
        return -1

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        GLib.set_application_name("Howdy")
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        display = Gdk.Display.get_default()
        Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        here = os.path.dirname(os.path.abspath(__file__))
        icons = os.path.join(here, "..", "data", "icons")
        if os.path.isdir(icons):
            Gtk.IconTheme.get_for_display(display).add_search_path(os.path.abspath(icons))
        Gtk.Window.set_default_icon_name(APP_ID)

    def do_activate(self) -> None:
        from window import MainWindow
        if self.window is None:
            self.window = MainWindow(self, force_onboarding=self.force_onboarding, page=self.page)
        elif self.force_onboarding:
            self.window.open_onboarding()
        self.window.present()


def main() -> int:
    if os.environ.get("HOWDY_GTK_DEBUG"):
        logging.basicConfig(level=logging.DEBUG, format="%(name)s: %(message)s")
    GLib.set_prgname(APP_ID)
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    return Application().run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
