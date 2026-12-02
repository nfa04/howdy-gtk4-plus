import os
import time
from typing import Any, Callable, Optional

from gi.repository import Gio, GLib

from . import activity as activity_mod
from . import BUS_NAME, OBJECT_PATH, asyncutil, cameras, caller as caller_mod, config as config_mod, pam_backends, policy as policy_mod, policy_state, polkit
from .errors import INVALID_ARGS, ServiceError, busy, invalid_args, not_authorized, unsupported
from .howdy_cli import HowdyCli
from . import liveness as liveness_mod
from .status import build_status

IDLE_SECONDS = 60
XML_CANDIDATES = (
    "/usr/share/dbus-1/interfaces/org.howdy.FaceUnlock1.xml",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "data", "org.howdy.FaceUnlock1.xml"),
)


def load_introspection() -> Gio.DBusNodeInfo:
    for path in XML_CANDIDATES:
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as fh:
                return Gio.DBusNodeInfo.new_for_xml(fh.read())
    raise FileNotFoundError("org.howdy.FaceUnlock1.xml not found")


class Service:
    def __init__(self, bus_type: Gio.BusType, dev: bool = False) -> None:
        self.bus_type = bus_type
        self.dev = dev
        self.loop = GLib.MainLoop()
        self.connection: Optional[Gio.DBusConnection] = None
        self.inflight = 0
        self.idle_timer = 0
        self.camera_busy = False
        if dev:
            from .dev_backend import FakeHowdy, FakePam
            self.howdy = FakeHowdy()
            self.fake_pam = FakePam()
            self.activity = activity_mod.FakeActivity()
        else:
            self.howdy = HowdyCli()
            self.fake_pam = None
            self.activity = activity_mod.Activity()
        self.dev_policy = policy_mod.defaults()
        self.node = load_introspection()

    def run(self) -> None:
        Gio.bus_own_name(self.bus_type, BUS_NAME, Gio.BusNameOwnerFlags.NONE,
                         self._on_bus, None, lambda *_: self.loop.quit())
        self._arm_idle()
        self.loop.run()

    def _on_bus(self, connection: Gio.DBusConnection, _name: str) -> None:
        self.connection = connection
        connection.register_object(OBJECT_PATH, self.node.interfaces[0], self._on_method_call, None, None)

    def _arm_idle(self) -> None:
        if self.dev:  # no bus activation on the session bus, so stay up
            return
        if self.idle_timer:
            GLib.source_remove(self.idle_timer)
        self.idle_timer = GLib.timeout_add_seconds(IDLE_SECONDS, self._on_idle)

    def _on_idle(self) -> bool:
        self.idle_timer = 0
        if self.inflight == 0:
            self.loop.quit()
        return False

    def _emit_changed(self, what: str) -> None:
        if self.connection:
            self.connection.emit_signal(None, OBJECT_PATH, BUS_NAME, "Changed", GLib.Variant("(s)", (what,)))

    def _on_method_call(self, connection, sender, _path, _iface, method, params, invocation) -> None:
        handler = getattr(self, "do_" + method, None)
        if handler is None:
            invocation.return_dbus_error("org.freedesktop.DBus.Error.UnknownMethod", method)
            return
        self.inflight += 1

        def finish() -> None:
            self.inflight -= 1
            if self.inflight == 0:
                self._arm_idle()

        def on_result(value: Any) -> None:
            invocation.return_value(value)
            finish()

        def on_error(exc: BaseException) -> None:
            if isinstance(exc, ServiceError):
                invocation.return_dbus_error(exc.name, exc.message)
            else:
                invocation.return_dbus_error("org.freedesktop.DBus.Error.Failed", "%s: %s" % (type(exc).__name__, exc))
            finish()

        asyncutil.run(handler(sender, params.unpack()), on_result, on_error)

    # --- helpers -----------------------------------------------------------------------------

    def _caller_name(self, sender: str):
        uid = yield caller_mod.get_caller_uid(self.connection, sender)
        return caller_mod.username_for_uid(caller_mod.uid_for_optional(uid))

    def _authorize(self, sender: str, action: str):
        if self.dev:
            return
        yield from polkit.check(self.connection, sender, action)

    def _target_user(self, sender: str, requested: str, own_action: Optional[str]):
        """Resolve + authorize the target user. own_action None means no auth for own user."""
        me = yield from self._caller_name(sender)
        target, is_other = caller_mod.resolve_target(requested, me)
        if is_other:
            yield from self._authorize(sender, polkit.ACTION_MANAGE_OTHERS)
        elif own_action:
            yield from self._authorize(sender, own_action)
        if not self.dev or is_other:
            caller_mod.require_existing_user(target)
        return target

    def _pam(self):
        if self.fake_pam:
            return self.fake_pam
        return (yield from pam_backends.detect())

    def _take_camera(self) -> None:
        if self.camera_busy:
            raise busy()
        self.camera_busy = True

    # --- D-Bus methods (generators; return a GLib.Variant tuple) -----------------------------

    def do_GetStatus(self, sender: str, _args):
        me = yield from self._caller_name(sender)
        backend = yield from self._pam()
        pam = yield from backend.state()
        version = yield from self.howdy.version()
        status = build_status(version, backend.name, pam, self.howdy.read_status_config(), me)
        enabled, timeout_s = self.howdy.read_liveness()
        status["ir_emitter_tool"] = GLib.Variant("s", "installed" if self.dev else liveness_mod.ir_emitter_state())
        status["liveness_enabled"] = GLib.Variant("b", enabled)
        status["liveness_timeout_s"] = GLib.Variant("u", timeout_s)
        return GLib.Variant("(a{sv})", (status,))

    def do_ListUsers(self, _sender: str, _args):
        return GLib.Variant("(as)", (self.howdy.list_users(),))
        yield  # pragma: no cover

    def do_ListModels(self, sender: str, args):
        user = yield from self._target_user(sender, args[0], None)
        models = yield from self.howdy.list_models(user)
        return GLib.Variant("(a(uss))", (models,))

    def do_AddModel(self, sender: str, args):
        user = yield from self._target_user(sender, args[0], polkit.ACTION_MANAGE_OWN)
        from .howdy_cli import sanitize_label
        label = sanitize_label(args[1])
        self._take_camera()
        try:
            new_id = yield from self.howdy.add_model(user, label)
        finally:
            self.camera_busy = False
        self._emit_changed("models")
        return GLib.Variant("(u)", (new_id,))

    def do_RemoveModel(self, sender: str, args):
        user = yield from self._target_user(sender, args[0], polkit.ACTION_MANAGE_OWN)
        yield from self.howdy.remove_model(user, args[1])
        self._emit_changed("models")
        return None

    def do_ClearModels(self, sender: str, args):
        user = yield from self._target_user(sender, args[0], polkit.ACTION_MANAGE_OWN)
        yield from self.howdy.clear_models(user)
        self._emit_changed("models")
        return None

    def do_ListCameras(self, _sender: str, args):
        probe = bool(args[0])
        if probe:
            self._take_camera()
        try:
            found = yield cameras.list_cameras_async(probe)
        finally:
            if probe:
                self.camera_busy = False
        return GLib.Variant("(a(ssb))", (found,))

    def do_GetConfig(self, _sender: str, _args):
        return GLib.Variant("(a{ss})", (self.howdy.read_config(),))
        yield  # pragma: no cover

    def do_SetConfig(self, sender: str, args):
        yield from self._authorize(sender, polkit.ACTION_CONFIGURE)
        changes = config_mod.validate_changes(args[0])
        yield from self.howdy.set_config(changes)
        self._emit_changed("config")
        return None

    def do_SetPamEnabled(self, sender: str, args):
        yield from self._authorize(sender, polkit.ACTION_CONFIGURE)
        backend = yield from self._pam()
        yield from backend.set_enabled(bool(args[0]))
        self._emit_changed("pam")
        return None

    def do_Verify(self, sender: str, _args):
        if self.dev:
            return GLib.Variant("(b)", (True,))
        ok = yield polkit.is_authorized(self.connection, sender, polkit.ACTION_VERIFY)
        return GLib.Variant("(b)", (bool(ok),))

    def do_TestRecognition(self, sender: str, args):
        user = yield from self._target_user(sender, args[0], None)
        self._take_camera()
        try:
            result, details = yield from self.howdy.test_recognition(user)
        finally:
            self.camera_busy = False
        return GLib.Variant("(ss)", (result, details))

    # --- unlock policy -----------------------------------------------------------------------

    def do_GetPolicy(self, _sender: str, _args):
        pol = self.dev_policy if self.dev else policy_mod.load_policy()
        return GLib.Variant("(a{sv})", (policy_state.variants(pol),))
        yield  # pragma: no cover

    def do_SetPolicy(self, sender: str, args):
        yield from self._authorize(sender, polkit.ACTION_CONFIGURE)
        try:
            if self.dev:
                self.dev_policy.update(policy_mod.validate_changes(args[0]))
            else:
                policy_mod.apply_changes(args[0])
        except policy_mod.PolicyError as exc:
            raise invalid_args(str(exc)) from None
        except OSError as exc:
            raise ServiceError("org.freedesktop.DBus.Error.Failed", "Cannot write policy: %s" % exc.strerror) from None
        self._emit_changed("policy")
        return None

    def do_GetPolicyState(self, sender: str, _args):
        uid = caller_mod.uid_for_optional((yield caller_mod.get_caller_uid(self.connection, sender)))
        if self.dev:
            pol = self.dev_policy
            state = {"boot_id": "dev", "had_session": True, "locked": True, "locked_since": time.time() - 600}
            gate_ok = True
        else:
            pol = policy_mod.load_policy()
            gate_ok = policy_state.gate_installed()
            try:
                state = policy_mod.load_state("%s/%d.json" % (policy_mod.STATE_DIR, uid), policy_mod.read_boot_id())
            except policy_mod.PolicyError:
                state = None
        return GLib.Variant("(a{sv})", (policy_state.describe_state(pol, state, gate_ok, time.time()),))

    def do_ListAttempts(self, sender: str, args):
        yield from self._authorize(sender, polkit.ACTION_CONFIGURE)
        attempts = yield from self.activity.list_attempts(args[0])
        return GLib.Variant("(a(xssss))", (attempts,))

    def do_GetSnapshot(self, sender: str, args):
        yield from self._authorize(sender, polkit.ACTION_CONFIGURE)
        data = yield from self.activity.get_snapshot(args[0])
        return GLib.Variant("(ay)", (bytes(data),))

    def do_ClearActivity(self, sender: str, _args):
        yield from self._authorize(sender, polkit.ACTION_CONFIGURE)
        yield from self.activity.clear()
        self._emit_changed("activity")
        return None

    def do_RenameModel(self, sender: str, args):
        user = yield from self._target_user(sender, args[0], polkit.ACTION_MANAGE_OWN)
        from .howdy_cli import sanitize_label
        yield from self.howdy.rename_model(user, int(args[1]), sanitize_label(args[2]))
        self._emit_changed("models")
        return None

    def do_CheckCamera(self, _sender: str, args):
        path = args[0] or self.howdy.read_config().get("device_path", "")
        if not path:
            raise invalid_args("No camera configured")
        if not self.dev:
            config_mod._validate_device_path(path)
        self._take_camera()
        try:
            report = yield from self.howdy.check_camera(path)
        finally:
            self.camera_busy = False
        return GLib.Variant("(a{sv})", ({
            "mean_brightness": GLib.Variant("d", float(report["mean_brightness"])),
            "dark_frame_ratio": GLib.Variant("d", float(report["dark_frame_ratio"])),
            "is_ir": GLib.Variant("b", bool(report["is_ir"])),
            "frames": GLib.Variant("i", int(report["frames"])),
        },))

    def do_SetLiveness(self, sender: str, args):
        yield from self._authorize(sender, polkit.ACTION_CONFIGURE)
        yield from self.howdy.set_liveness(bool(args[0]), int(args[1]))
        self._emit_changed("config")
        return None
