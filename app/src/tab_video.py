"""Video tab: camera preview through the xdg-desktop-portal Camera API and PipeWire."""
import os
from typing import Optional

import gi

try:
    gi.require_version("Gst", "1.0")
    from gi.repository import Gst
    Gst.init(None)
except (ValueError, ImportError):
    Gst = None

from gi.repository import Adw, Gio, GLib, Gtk

from i18n import _

PORTAL = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
CAMERA_IFACE = "org.freedesktop.portal.Camera"

MISSING_PLUGINS = _(
    "Install the GStreamer PipeWire plugin (Fedora: pipewire-gstreamer, Debian/Ubuntu: gstreamer1.0-pipewire) "
    "and the GTK4 sink (Fedora: gstreamer1-plugin-gtk4, Debian/Ubuntu: gstreamer1.0-gtk4)."
)


class VideoTab(Gtk.Box):
    def __init__(self, window) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.window = window
        self._gen = 0
        self._conn: Optional[Gio.DBusConnection] = None
        self._pipeline = None
        self._subscription = 0
        self._token = 0
        self._active = False

        self.status_page = Adw.StatusPage(vexpand=True)
        self.spinner = Adw.Spinner(width_request=32, height_request=32, halign=Gtk.Align.CENTER)
        self.retry_button = Gtk.Button(label=_("Try again"), halign=Gtk.Align.CENTER, css_classes=["pill"])
        self.retry_button.connect("clicked", lambda _b: self.start(force=True))
        self.status_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.status_box.append(self.spinner)
        self.status_box.append(self.retry_button)
        self.status_page.set_child(self.status_box)

        self.picture = Gtk.Picture(content_fit=Gtk.ContentFit.CONTAIN, can_shrink=True, height_request=260)
        frame = Gtk.Box(css_classes=["video-preview"], overflow=Gtk.Overflow.HIDDEN)
        frame.append(self.picture)
        self.picture.set_hexpand(True)

        self.device_row = Adw.ActionRow(title=_("Camera used by Howdy"), subtitle_selectable=True)
        self.device_row.add_css_class("property")
        note = Adw.ActionRow(title=_("Preview source"), subtitle=_(
            "The preview uses the camera chosen by the system. Howdy itself uses the camera above, which is usually an infrared camera."))
        note.add_css_class("property")
        group = Adw.PreferencesGroup()
        group.add(self.device_row)
        group.add(note)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin_top=12, margin_bottom=24,
                          margin_start=12, margin_end=12)
        content.append(frame)
        content.append(group)
        clamp = Adw.Clamp(child=content, maximum_size=640)
        self.preview_page = Gtk.ScrolledWindow(child=clamp, hscrollbar_policy=Gtk.PolicyType.NEVER)

        self.stack = Gtk.Stack(vexpand=True)
        self.stack.add_named(self.status_page, "status")
        self.stack.add_named(self.preview_page, "preview")
        self.append(self.stack)
        self._show_status("camera-video-symbolic", _("Camera preview"), "", spinner=False)

    def on_status(self, status: dict) -> None:
        self.device_row.set_subtitle(GLib.markup_escape_text(status.get("device_path", _("Unknown"))))

    def _show_status(self, icon: str, title: str, description: str, spinner: bool = False, retry: bool = False) -> None:
        self.status_page.set_icon_name(icon)
        self.status_page.set_title(title)
        self.status_page.set_description(GLib.markup_escape_text(description))
        self.spinner.set_visible(spinner)
        self.retry_button.set_visible(retry)
        self.stack.set_visible_child_name("status")

    def _fail(self, message: str, retry: bool = True) -> None:
        self._teardown()
        self._show_status("dialog-warning-symbolic", _("Camera preview unavailable"), message, retry=retry)

    def start(self, force: bool = False) -> None:
        if self._active and not force:
            return
        self._teardown()
        self._active = True
        self._gen += 1
        gen = self._gen
        if Gst is None or not all(Gst.ElementFactory.find(n) for n in ("pipewiresrc", "gtk4paintablesink", "videoconvert")):
            self._fail(MISSING_PLUGINS, retry=False)
            return
        self._show_status("camera-video-symbolic", _("Starting camera…"), "", spinner=True)
        Gio.bus_get(Gio.BusType.SESSION, None, lambda _s, res: self._on_bus(gen, res))

    def stop(self) -> None:
        self._gen += 1
        self._active = False
        self._teardown()
        self._show_status("camera-video-symbolic", _("Camera preview"), "", spinner=False)

    def _teardown(self) -> None:
        if self._subscription and self._conn:
            self._conn.signal_unsubscribe(self._subscription)
        self._subscription = 0
        if self._pipeline is not None:
            self._pipeline.get_bus().remove_signal_watch()
            self._pipeline.set_state(Gst.State.NULL)
            self._pipeline = None
        self.picture.set_paintable(None)

    def _on_bus(self, gen: int, res) -> None:
        if gen != self._gen:
            return
        try:
            self._conn = Gio.bus_get_finish(res)
        except GLib.Error as e:
            self._fail(_("Could not connect to the session bus: {}").format(e.message))
            return
        self._conn.call(PORTAL, PORTAL_PATH, "org.freedesktop.DBus.Properties", "Get",
                        GLib.Variant("(ss)", (CAMERA_IFACE, "IsCameraPresent")), GLib.VariantType("(v)"),
                        Gio.DBusCallFlags.NONE, -1, None, lambda c, r: self._on_present(gen, c, r))

    def _on_present(self, gen: int, conn, res) -> None:
        if gen != self._gen:
            return
        try:
            present = conn.call_finish(res).unpack()[0]
        except GLib.Error:
            self._fail(_("The camera portal (xdg-desktop-portal) is not available."))
            return
        if not present:
            self._fail(_("No camera was found by the system."))
            return
        self._token += 1
        token = f"howdy_gtk_{os.getpid()}_{self._token}"
        sender = conn.get_unique_name()[1:].replace(".", "_")
        path = f"{PORTAL_PATH}/request/{sender}/{token}"
        self._subscription = conn.signal_subscribe(
            PORTAL, "org.freedesktop.portal.Request", "Response", path, None, Gio.DBusSignalFlags.NONE,
            lambda *a: self._on_response(gen, a[5]))
        conn.call(PORTAL, PORTAL_PATH, CAMERA_IFACE, "AccessCamera",
                  GLib.Variant("(a{sv})", ({"handle_token": GLib.Variant("s", token)},)), None,
                  Gio.DBusCallFlags.NONE, -1, None, lambda c, r: self._on_access_call(gen, c, r))

    def _on_access_call(self, gen: int, conn, res) -> None:
        if gen != self._gen:
            return
        try:
            conn.call_finish(res)
        except GLib.Error as e:
            self._fail(_("Camera access request failed: {}").format(e.message))

    def _on_response(self, gen: int, params) -> None:
        if gen != self._gen:
            return
        if self._subscription:
            self._conn.signal_unsubscribe(self._subscription)
            self._subscription = 0
        if params.unpack()[0] != 0:
            self._fail(_("Camera access was denied. Allow it for Howdy in the system settings and try again."))
            return
        self._conn.call_with_unix_fd_list(
            PORTAL, PORTAL_PATH, CAMERA_IFACE, "OpenPipeWireRemote", GLib.Variant("(a{sv})", ({},)),
            GLib.VariantType("(h)"), Gio.DBusCallFlags.NONE, -1, None, None,
            lambda c, r: self._on_remote(gen, c, r))

    def _on_remote(self, gen: int, conn, res) -> None:
        if gen != self._gen:
            return
        try:
            reply, fds = conn.call_with_unix_fd_list_finish(res)
            fd = fds.get(reply.unpack()[0])
        except GLib.Error as e:
            self._fail(_("Could not open the camera: {}").format(e.message))
            return
        self._play(fd)

    def _play(self, fd: int) -> None:
        try:
            pipeline = Gst.Pipeline.new("howdy-preview")
            src = Gst.ElementFactory.make("pipewiresrc", None)
            src.set_property("fd", fd)
            convert = Gst.ElementFactory.make("videoconvert", None)
            sink = Gst.ElementFactory.make("gtk4paintablesink", None)
            for element in (src, convert, sink):
                pipeline.add(element)
            if not (src.link(convert) and convert.link(sink)):
                raise RuntimeError("link failed")
        except Exception as e:
            os.close(fd)
            self._fail(_("Could not build the video pipeline: {}").format(e))
            return
        bus = pipeline.get_bus()
        bus.add_signal_watch()
        bus.connect("message::error", self._on_gst_error)
        self._pipeline = pipeline
        self.picture.set_paintable(sink.get_property("paintable"))
        pipeline.set_state(Gst.State.PLAYING)
        self.stack.set_visible_child_name("preview")

    def _on_gst_error(self, _bus, message) -> None:
        err, _debug = message.parse_error()
        self._fail(_("Video error: {}").format(err.message))
