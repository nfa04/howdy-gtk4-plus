"""Async wrapper around the org.howdy.FaceUnlock1 D-Bus service."""
import os
from typing import Any, Callable, Optional

from gi.repository import Gio, GLib, GObject

from i18n import _

BUS_NAME = "org.howdy.FaceUnlock1"
OBJECT_PATH = "/org/howdy/FaceUnlock1"
INTERFACE = "org.howdy.FaceUnlock1"
ERROR_PREFIX = "org.howdy.FaceUnlock1.Error."
LONG_TIMEOUT = 180000

Callback = Optional[Callable[[Any, Optional[str]], None]]


def friendly_error(err: GLib.Error) -> str:
    """Turn a D-Bus error into a message fit for the user."""
    name = Gio.DBusError.get_remote_error(err) or ""
    message = err.message or ""
    if message.startswith("GDBus.Error:"):
        message = message.split(":", 2)[-1].strip()
    if name.startswith(ERROR_PREFIX):
        kind = name[len(ERROR_PREFIX):]
        if kind == "NotAuthorized":
            return _("Authorization was denied or cancelled.")
        if kind == "InvalidArgs":
            return _("Invalid value: {}").format(message)
        if kind == "HowdyFailed":
            return _("Howdy reported an error: {}").format(message)
        if kind == "Unsupported":
            return _("This is not supported on your system: {}").format(message)
        if kind == "Busy":
            return _("The camera or Howdy is busy with another operation. Try again in a moment.")
    if name in ("org.freedesktop.DBus.Error.ServiceUnknown", "org.freedesktop.DBus.Error.NameHasNoOwner"):
        return _("The Howdy service is not available.")
    if err.matches(Gio.io_error_quark(), Gio.IOErrorEnum.TIMED_OUT) or name == "org.freedesktop.DBus.Error.NoReply":
        return _("The service did not answer in time.")
    return message


class Client(GObject.Object):
    __gsignals__ = {
        "changed": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "availability": (GObject.SignalFlags.RUN_FIRST, None, (bool,)),
    }

    def __init__(self) -> None:
        super().__init__()
        self.proxy: Optional[Gio.DBusProxy] = None
        self.available = False
        self._pending: list = []
        bus = Gio.BusType.SESSION if os.environ.get("HOWDY_GTK_SESSION_BUS") else Gio.BusType.SYSTEM
        Gio.DBusProxy.new_for_bus(
            bus,
            Gio.DBusProxyFlags.DO_NOT_LOAD_PROPERTIES | Gio.DBusProxyFlags.DO_NOT_AUTO_START_AT_CONSTRUCTION,
            None, BUS_NAME, OBJECT_PATH, INTERFACE, None, self._on_proxy,
        )

    def _on_proxy(self, _src, res) -> None:
        try:
            self.proxy = Gio.DBusProxy.new_for_bus_finish(res)
        except GLib.Error as e:
            self.proxy = None
            msg = friendly_error(e)
            for method, params, timeout, cb in self._pending:
                if cb:
                    cb(None, msg)
            self._pending = []
            return
        self.proxy.connect("g-signal", self._on_signal)
        self.proxy.connect("notify::g-name-owner", self._on_owner)
        self._on_owner()
        pending, self._pending = self._pending, []
        for args in pending:
            self.call(*args)

    def _on_owner(self, *_args) -> None:
        available = self.proxy is not None and self.proxy.get_name_owner() is not None
        if available != self.available:
            self.available = available
            self.emit("availability", available)

    def _on_signal(self, _proxy, _sender, signal, params) -> None:
        if signal == "Changed":
            self.emit("changed", params.unpack()[0])

    def call(self, method: str, params: Optional[GLib.Variant] = None, timeout: int = -1, callback: Callback = None) -> None:
        """Call a method; callback(result, error) gets the unpacked reply or a friendly error string."""
        if self.proxy is None:
            self._pending.append((method, params, timeout, callback))
            return

        def done(proxy, res):
            try:
                reply = proxy.call_finish(res).unpack()
            except GLib.Error as e:
                if callback:
                    callback(None, friendly_error(e))
                return
            if callback:
                callback(reply[0] if len(reply) == 1 else (reply or None), None)

        self.proxy.call(method, params, Gio.DBusCallFlags.ALLOW_INTERACTIVE_AUTHORIZATION, timeout, None, done)

    def get_status(self, cb: Callback) -> None:
        self.call("GetStatus", None, -1, cb)

    def list_users(self, cb: Callback) -> None:
        self.call("ListUsers", None, -1, cb)

    def list_models(self, user: str, cb: Callback) -> None:
        self.call("ListModels", GLib.Variant("(s)", (user,)), -1, cb)

    def add_model(self, user: str, label: str, cb: Callback) -> None:
        self.call("AddModel", GLib.Variant("(ss)", (user, label)), LONG_TIMEOUT, cb)

    def remove_model(self, user: str, model_id: int, cb: Callback) -> None:
        self.call("RemoveModel", GLib.Variant("(su)", (user, model_id)), -1, cb)

    def clear_models(self, user: str, cb: Callback) -> None:
        self.call("ClearModels", GLib.Variant("(s)", (user,)), -1, cb)

    def list_cameras(self, probe: bool, cb: Callback) -> None:
        self.call("ListCameras", GLib.Variant("(b)", (probe,)), LONG_TIMEOUT if probe else -1, cb)

    def get_config(self, cb: Callback) -> None:
        self.call("GetConfig", None, -1, cb)

    def set_config(self, changes: dict, cb: Callback) -> None:
        self.call("SetConfig", GLib.Variant("(a{ss})", (changes,)), -1, cb)

    def set_pam_enabled(self, enabled: bool, cb: Callback) -> None:
        self.call("SetPamEnabled", GLib.Variant("(b)", (enabled,)), LONG_TIMEOUT, cb)

    def verify(self, cb: Callback) -> None:
        self.call("Verify", None, LONG_TIMEOUT, cb)

    def test_recognition(self, user: str, cb: Callback) -> None:
        """Run Howdy's matcher; cb gets (result, details) with result in match/no-match/no-models/too-dark/aborted/error."""
        self.call("TestRecognition", GLib.Variant("(s)", (user,)), LONG_TIMEOUT, cb)

    def get_policy(self, cb: Callback) -> None:
        self.call("GetPolicy", None, -1, cb)

    def set_policy(self, changes: dict, cb: Callback) -> None:
        """changes: key -> bool or int (face_window_minutes)."""
        wrapped = {k: GLib.Variant("b" if isinstance(v, bool) else "i", v) for k, v in changes.items()}
        self.call("SetPolicy", GLib.Variant("(a{sv})", (wrapped,)), -1, cb)

    def get_policy_state(self, cb: Callback) -> None:
        self.call("GetPolicyState", None, -1, cb)

    # --- activity log (configure: triggers the admin prompt) ---

    def list_attempts(self, limit: int, cb: Callback) -> None:
        """cb gets a list of (time, user, place, result, snapshot_id), newest first."""
        self.call("ListAttempts", GLib.Variant("(u)", (limit,)), LONG_TIMEOUT, cb)

    def get_snapshot(self, snapshot_id: str, cb: Callback) -> None:
        """cb gets the JPEG as GLib.Bytes (taken straight from the variant, not a Python list)."""
        params = GLib.Variant("(s)", (snapshot_id,))
        if self.proxy is None:
            cb(None, _("The Howdy service is not available."))
            return

        def done(proxy, res):
            try:
                reply = proxy.call_finish(res)
            except GLib.Error as e:
                cb(None, friendly_error(e))
                return
            cb(reply.get_child_value(0).get_data_as_bytes(), None)

        self.proxy.call("GetSnapshot", params, Gio.DBusCallFlags.ALLOW_INTERACTIVE_AUTHORIZATION,
                        LONG_TIMEOUT, None, done)

    def clear_activity(self, cb: Callback) -> None:
        self.call("ClearActivity", None, LONG_TIMEOUT, cb)

    def rename_model(self, user: str, model_id: int, label: str, cb: Callback) -> None:
        self.call("RenameModel", GLib.Variant("(sus)", (user, model_id, label)), -1, cb)

    def check_camera(self, path: str, cb: Callback) -> None:
        """cb gets {mean_brightness d, dark_frame_ratio d, is_ir b, frames i}; path "" = configured camera."""
        self.call("CheckCamera", GLib.Variant("(s)", (path,)), LONG_TIMEOUT, cb)

    def set_liveness(self, enabled: bool, timeout_s: int, cb: Callback) -> None:
        self.call("SetLiveness", GLib.Variant("(bu)", (enabled, timeout_s)), -1, cb)
