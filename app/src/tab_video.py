"""Video tab: camera preview through the xdg-desktop-portal Camera API and PipeWire."""
import logging
import os
import time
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

try:
    import numpy as np
except ImportError:  # the brightness meter falls back to summing bytes
    np = None

log = logging.getLogger("howdy-gtk.video")

PORTAL = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
CAMERA_IFACE = "org.freedesktop.portal.Camera"

MISSING_PLUGINS = _(
    "Install the GStreamer PipeWire plugin (Fedora: pipewire-gstreamer, Debian/Ubuntu: gstreamer1.0-pipewire) "
    "and the GTK4 sink (Fedora: gstreamer1-plugin-gtk4, Debian/Ubuntu: gstreamer1.0-gtk4)."
)


DENIED = _("Camera access was denied. Allow camera access for this app in Settings → Privacy → Camera, then try again.")


def structure_value(props, key: str) -> str:
    if props is None or not props.has_field(key):
        return ""
    value = props.get_value(key)
    return str(value) if value is not None else ""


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
        self._fd = -1
        self._devices: list = []  # dicts: serial, name, v4l2, props
        self._used_by_howdy = -1
        self._populating = False
        self._user_picked = False
        self._status: dict = {}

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

        def info_row(title: str) -> Adw.ActionRow:
            row = Adw.ActionRow(title=title, subtitle_selectable=True, subtitle_lines=0, title_lines=0)
            row.add_css_class("property")
            return row
        self.device_row = info_row(_("Camera used by Howdy"))
        self.recorder_row = info_row(_("Recorder"))
        self.resolution_row = info_row(_("Resolution"))
        self.preview_row = Adw.ComboRow(title=_("Preview camera"), model=Gtk.StringList(), visible=False)
        self.preview_row.connect("notify::selected", self._on_preview_selected)
        self.note_row = Adw.ActionRow(title=_("Preview source"), title_lines=0, subtitle_lines=0, subtitle=_(
            "The preview uses the camera chosen by the system. Howdy itself uses the camera above, which is usually an infrared camera."))
        self.note_row.add_css_class("property")
        self.level = Gtk.LevelBar(min_value=0, max_value=255, valign=Gtk.Align.CENTER, width_request=120, hexpand=True)
        self.level_value = Gtk.Label(label="–", css_classes=["numeric"], width_chars=4, xalign=1)
        self.level_state = Gtk.Label(wrap=True, xalign=0, css_classes=["caption"])
        self.brightness_row = Adw.ActionRow(title=_("Brightness"), title_lines=0, subtitle_lines=0, visible=False, subtitle=_(
            "Howdy ignores frames in which too many pixels are very dark (the dark frame threshold in Settings)."))
        self.brightness_row.add_suffix(self.level)
        self.brightness_row.add_suffix(self.level_value)
        self._dark_threshold = 60.0
        self._last_level = 0.0
        group = Adw.PreferencesGroup()
        for row in (self.preview_row, self.brightness_row, self.device_row, self.recorder_row, self.resolution_row, self.note_row):
            group.add(row)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin_top=12, margin_bottom=24,
                          margin_start=12, margin_end=12)
        content.append(frame)
        content.append(group)
        clamp = Adw.Clamp(child=content, maximum_size=640)
        self.preview_page = Gtk.ScrolledWindow(child=clamp, hscrollbar_policy=Gtk.PolicyType.NEVER)

        # Not homogeneous: otherwise the status page is as wide as the (wide) preview page and its text is clipped.
        self.stack = Gtk.Stack(vexpand=True, hhomogeneous=False, vhomogeneous=False)
        self.stack.add_named(self.status_page, "status")
        self.stack.add_named(self.preview_page, "preview")
        self.append(self.stack)
        self._show_status("camera-video-symbolic", _("Camera preview"), "", spinner=False)

    def on_status(self, status: dict) -> None:
        self._status = status
        path = status.get("device_path", "")
        real = status.get("device_realpath", "")
        text = path or _("Unknown")
        if real and real != path:
            text += f"\n→ {real}"
        self.device_row.set_subtitle(GLib.markup_escape_text(text))
        self.window.client.get_config(self._on_dark_config)
        self.recorder_row.set_visible("recording_plugin" in status)
        self.recorder_row.set_subtitle(GLib.markup_escape_text(status.get("recording_plugin", "") or _("Default")))
        width, height = status.get("frame_width", -1), status.get("frame_height", -1)
        res = f"{width} × {height}" if width > 0 and height > 0 else _("Auto")
        max_height = status.get("max_height", -1)
        if max_height > 0:
            res += "\n" + _("Frames are scaled to at most {} px high for recognition.").format(max_height)
        self.resolution_row.set_visible("frame_width" in status or "max_height" in status)
        self.resolution_row.set_subtitle(GLib.markup_escape_text(res))
        if self._devices:
            before = self._selected_serial()
            self._select_default_preview(keep=self._user_picked)
            if self._pipeline is not None and self._selected_serial() != before:
                self._play()

    def _on_dark_config(self, config, err) -> None:
        try:
            self._dark_threshold = float(config.get("dark_threshold", 60)) if not err else self._dark_threshold
        except (TypeError, ValueError):
            pass

    def _previewing_howdy_camera(self) -> bool:
        return self._used_by_howdy >= 0 and self.preview_row.get_selected() == self._used_by_howdy

    def show_level(self, mean: float, dark_pct: float) -> None:
        """Update the brightness row from a frame's mean (0..255) and share of very dark pixels (%)."""
        self.level.set_value(mean)
        self.level_value.set_label("%d" % round(mean))
        skipped = dark_pct > self._dark_threshold
        text = _("{dark:.0f}% of pixels are very dark; Howdy skips frames above {limit:.0f}%.").format(
            dark=dark_pct, limit=self._dark_threshold)
        text += " " + (_("This frame would be skipped.") if skipped else _("This frame is bright enough."))
        self.brightness_row.set_subtitle(GLib.markup_escape_text(text))
        for cls in ("error", "success"):
            self.level_value.remove_css_class(cls)
        self.level_value.add_css_class("error" if skipped else "success")

    def _on_sample(self, sink) -> int:
        """Streaming thread: compute the frame's statistics, hand them to the main loop at about 5 per second."""
        sample = sink.emit("pull-sample")
        if sample is None:
            return Gst.FlowReturn.OK
        now = time.monotonic()
        if now - self._last_level < 0.2:
            return Gst.FlowReturn.OK
        self._last_level = now
        ok, info = sample.get_buffer().map(Gst.MapFlags.READ)
        if not ok:
            return Gst.FlowReturn.OK
        try:
            data = bytes(info.data)
        finally:
            sample.get_buffer().unmap(info)
        if not data:
            return Gst.FlowReturn.OK
        if np is not None:
            arr = np.frombuffer(data, dtype=np.uint8)
            mean, dark = float(arr.mean()), float((arr < 32).mean() * 100)
        else:
            mean = sum(data) / len(data)
            dark = sum(1 for b in data if b < 32) * 100 / len(data)
        GLib.idle_add(self._update_level, mean, dark)
        return Gst.FlowReturn.OK

    def _update_level(self, mean: float, dark: float) -> bool:
        show = self._pipeline is not None and self._previewing_howdy_camera()
        self.brightness_row.set_visible(show)
        if show:
            self.show_level(mean, dark)
        return False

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
        if os.environ.get("HOWDY_GTK_FAKE_CAMERA_DENIED"):  # development hook to exercise the failure page
            GLib.idle_add(lambda: self._on_denied(gen) or False)
            return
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
        self.brightness_row.set_visible(False)
        if self._fd >= 0:
            os.close(self._fd)
            self._fd = -1
        self._devices = []
        self._user_picked = False

    def _on_denied(self, gen: int) -> None:
        if gen == self._gen:
            self._fail(DENIED)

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
            self._fail(DENIED)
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
        self._fd = fd
        self._discover(fd)
        self._select_default_preview()
        self._play()

    def _discover(self, fd: int) -> None:
        """List the camera nodes visible through the portal's PipeWire connection."""
        self._devices = []
        provider = Gst.DeviceProviderFactory.get_by_name("pipewiredeviceprovider")
        if provider is None or provider.find_property("fd") is None:
            log.debug("no pipewire device provider with an fd property; preview uses the default camera")
            return
        try:
            provider.set_property("fd", os.dup(fd))
            provider.start()
            seen = set()
            for device in provider.get_devices():
                props = device.get_properties()
                if "Video/Source" not in device.get_device_class():
                    continue
                serial = structure_value(props, "object.serial")
                if serial in seen:
                    continue
                seen.add(serial)
                v4l2 = structure_value(props, "api.v4l2.path")
                name = structure_value(props, "api.v4l2.cap.card") or device.get_display_name()
                log.debug("preview device: serial=%s v4l2=%s name=%r node.name=%s object.path=%s",
                          serial, v4l2, name, structure_value(props, "node.name"), structure_value(props, "object.path"))
                self._devices.append({"serial": serial, "name": name, "v4l2": v4l2,
                                      "node": structure_value(props, "node.name")})
            provider.stop()
        except Exception as e:  # provider quirks must never break the preview
            log.debug("device discovery failed: %s", e)
            self._devices = []

    def _selected_serial(self) -> str:
        index = self.preview_row.get_selected()
        return self._devices[index]["serial"] if 0 <= index < len(self._devices) else ""

    def _select_default_preview(self, keep: bool = False) -> None:
        previous = self._selected_serial() if keep else ""
        real = self._status.get("device_realpath", "")
        self._used_by_howdy = next((i for i, d in enumerate(self._devices) if real and d["v4l2"] == real), -1)
        labels = []
        for i, d in enumerate(self._devices):
            label = d["name"] + (f" ({d['v4l2']})" if d["v4l2"] else "")
            labels.append(label + (" " + _("(used by Howdy)") if i == self._used_by_howdy else ""))
        self._populating = True
        self.preview_row.set_model(Gtk.StringList.new(labels))
        wanted = next((i for i, d in enumerate(self._devices) if previous and d["serial"] == previous), -1)
        self.preview_row.set_selected(wanted if wanted >= 0 else max(self._used_by_howdy, 0))
        self._populating = False
        self.preview_row.set_visible(len(self._devices) > 1)
        self.note_row.set_visible(self._used_by_howdy < 0)

    def _on_preview_selected(self, *_args) -> None:
        if not self._populating:
            self._user_picked = True
        if not self._populating and self._active and self._fd >= 0 and self._devices:
            self._play()

    def _play(self) -> None:
        if self._pipeline is not None:
            self._pipeline.get_bus().remove_signal_watch()
            self._pipeline.set_state(Gst.State.NULL)
            self._pipeline = None
        try:
            pipeline = Gst.Pipeline.new("howdy-preview")
            src = Gst.ElementFactory.make("pipewiresrc", None)
            src.set_property("fd", os.dup(self._fd))
            index = self.preview_row.get_selected()
            if self._devices and 0 <= index < len(self._devices) and self._devices[index]["serial"]:
                device = self._devices[index]
                src.set_property("target-object", device["serial"])
                log.debug("preview source: %s", device)
            convert = Gst.ElementFactory.make("videoconvert", None)
            scale = Gst.ElementFactory.make("videoscale", None)
            sink = Gst.ElementFactory.make("gtk4paintablesink", None)
            main = [src, convert, scale, sink]
            if all(Gst.ElementFactory.find(n) for n in ("tee", "queue", "appsink", "capsfilter")):
                tee = Gst.ElementFactory.make("tee", None)
                q1 = Gst.ElementFactory.make("queue", None)
                q2 = Gst.ElementFactory.make("queue", None)
                q2.set_property("leaky", 2)
                q2.set_property("max-size-buffers", 1)
                convert2 = Gst.ElementFactory.make("videoconvert", None)
                scale2 = Gst.ElementFactory.make("videoscale", None)
                caps = Gst.ElementFactory.make("capsfilter", None)
                caps.set_property("caps", Gst.Caps.from_string("video/x-raw,format=GRAY8,width=64,height=48"))
                appsink = Gst.ElementFactory.make("appsink", None)
                appsink.set_property("emit-signals", True)
                appsink.set_property("max-buffers", 1)
                appsink.set_property("drop", True)
                appsink.set_property("sync", False)
                appsink.connect("new-sample", self._on_sample)
                main = [src, tee, q1, convert, scale, sink]
                side = [tee, q2, convert2, scale2, caps, appsink]
                for element in main + side[1:]:
                    pipeline.add(element)
                chains = [main, side]
            else:
                for element in main:
                    pipeline.add(element)
                chains = [main]
            for chain in chains:
                for x, y in zip(chain, chain[1:]):
                    if not x.link(y):
                        raise RuntimeError("link failed")
        except Exception as e:
            self._fail(_("Could not build the video pipeline: {}").format(e))
            return
        bus = pipeline.get_bus()
        bus.add_signal_watch()
        bus.connect("message::error", self._on_gst_error)
        bus.connect("message::state-changed", self._on_gst_state, pipeline)
        self._pipeline = pipeline
        self.picture.set_paintable(sink.get_property("paintable"))
        pipeline.set_state(Gst.State.PLAYING)
        self.stack.set_visible_child_name("preview")

    def _on_gst_state(self, _bus, message, pipeline) -> None:
        if message.src == pipeline:
            old, new, _pending = message.parse_state_changed()
            log.debug("pipeline %s -> %s", old.value_nick, new.value_nick)

    def _on_gst_error(self, _bus, message) -> None:
        err, _debug = message.parse_error()
        self._fail(_("Video error: {}").format(err.message))
