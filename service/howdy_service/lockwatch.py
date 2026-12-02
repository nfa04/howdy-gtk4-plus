"""howdy-lockwatch: tiny root daemon that mirrors logind lock state into /run/howdy-gtk/state.

For every uid with a session of class "user" it writes <uid>.json:
  {"boot_id": ..., "had_session": true, "locked": bool, "locked_since": unix float or 0}
The file is the input of howdy-gate. /run is tmpfs, so a reboot clears it, which is what
implements "require password after restart". No polling: purely logind signals.

The state logic (Tracker) is pure and unit tested; main() wires it to the system bus.
"""
import json
import os
import sys
import time
from typing import Optional

from . import policy

LOGIND = "org.freedesktop.login1"
MANAGER_PATH = "/org/freedesktop/login1"
MANAGER_IFACE = "org.freedesktop.login1.Manager"
SESSION_IFACE = "org.freedesktop.login1.Session"
SESSION_PREFIX = "/org/freedesktop/login1/session/"


class Tracker:
    """Pure session/lock bookkeeping. Sessions are keyed by their logind object path."""

    def __init__(self, boot_id: str, prior: Optional[dict] = None) -> None:
        self.boot_id = boot_id
        self.sessions: dict[str, dict] = {}
        self.seen_uids: set[int] = set()
        # uid -> locked_since from a previous run of this daemon in the same boot
        self.prior: dict[int, float] = dict(prior or {})

    def add_session(self, path: str, uid: int, cls: str, locked: bool, now: float) -> set:
        """Record a session; returns the set of uids whose state changed."""
        if cls != "user":
            return set()
        since = 0.0
        if locked:
            old = self.sessions.get(path)
            since = (old["since"] if old and old["locked"] else 0.0) or self.prior.get(uid) or now
        self.sessions[path] = {"uid": uid, "locked": bool(locked), "since": since}
        self.seen_uids.add(uid)
        return {uid}

    def remove_session(self, path: str) -> set:
        sess = self.sessions.pop(path, None)
        return {sess["uid"]} if sess else set()

    def set_locked(self, path: str, locked: bool, now: float) -> set:
        sess = self.sessions.get(path)
        if sess is None or sess["locked"] == bool(locked):
            return set()
        sess["locked"] = bool(locked)
        sess["since"] = now if locked else 0.0
        return {sess["uid"]}

    def state_for(self, uid: int) -> dict:
        locked = [s["since"] for s in self.sessions.values() if s["uid"] == uid and s["locked"]]
        return {
            "boot_id": self.boot_id,
            "had_session": uid in self.seen_uids,
            "locked": bool(locked),
            "locked_since": float(min(locked)) if locked else 0,
        }


def write_state(state_dir: str, uid: int, state: dict) -> None:
    """Atomic write (tmp + rename); dir 0755, file 0644."""
    os.makedirs(state_dir, mode=0o755, exist_ok=True)
    final = os.path.join(state_dir, "%d.json" % uid)
    tmp = final + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh)
            fh.flush()
        os.chmod(tmp, 0o644)
        os.replace(tmp, final)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_prior(state_dir: str, boot_id: str) -> dict:
    """locked_since values written earlier in this boot (survives a daemon restart)."""
    prior: dict[int, float] = {}
    try:
        names = os.listdir(state_dir)
    except OSError:
        return prior
    for name in names:
        if not name.endswith(".json") or not name[:-5].isdigit():
            continue
        try:
            data = policy.load_state(os.path.join(state_dir, name), boot_id)
        except policy.PolicyError:
            continue
        since = data.get("locked_since")
        if data.get("locked") is True and isinstance(since, (int, float)) and since > 0:
            prior[int(name[:-5])] = float(since)
    return prior


def flush(tracker: Tracker, state_dir: str, uids: set) -> None:
    for uid in sorted(uids):
        try:
            write_state(state_dir, uid, tracker.state_for(uid))
        except OSError as exc:
            print("howdy-lockwatch: cannot write state for %d: %s" % (uid, exc), file=sys.stderr)


# --- D-Bus wiring (not unit tested; needs logind) ---------------------------------------------

def main(state_dir: str = policy.STATE_DIR) -> int:
    from gi.repository import Gio, GLib

    boot_id = policy.read_boot_id()
    tracker = Tracker(boot_id, read_prior(state_dir, boot_id))
    bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
    loop = GLib.MainLoop()

    def get_all(path: str, done) -> None:
        def cb(conn, res):
            try:
                props = conn.call_finish(res).unpack()[0]
            except GLib.Error:
                return
            done(props)
        bus.call(LOGIND, path, "org.freedesktop.DBus.Properties", "GetAll", GLib.Variant("(s)", (SESSION_IFACE,)),
                 GLib.VariantType("(a{sv})"), Gio.DBusCallFlags.NONE, 5000, None, cb)

    def track(path: str) -> None:
        def have(props):
            uid = props.get("User", (None, None))[0]
            if uid is None:
                return
            changed = tracker.add_session(path, int(uid), str(props.get("Class", "")),
                                          bool(props.get("LockedHint", False)), time.time())
            flush(tracker, state_dir, changed)
        get_all(path, have)

    def on_manager(_c, _s, _p, _i, signal, params, _u):
        if signal == "SessionNew":
            track(params.unpack()[1])
        elif signal == "SessionRemoved":
            flush(tracker, state_dir, tracker.remove_session(params.unpack()[1]))

    def on_props(_c, _s, path, _i, _sig, params, _u):
        if not path.startswith(SESSION_PREFIX):
            return
        iface, changed, _inval = params.unpack()
        if iface == SESSION_IFACE and "LockedHint" in changed:
            flush(tracker, state_dir, tracker.set_locked(path, bool(changed["LockedHint"]), time.time()))

    bus.signal_subscribe(LOGIND, MANAGER_IFACE, None, MANAGER_PATH, None, Gio.DBusSignalFlags.NONE, on_manager, None)
    bus.signal_subscribe(LOGIND, "org.freedesktop.DBus.Properties", "PropertiesChanged", None, SESSION_IFACE,
                         Gio.DBusSignalFlags.NONE, on_props, None)
    # logind going away (restart): sessions persist, but re-enumerate when it comes back.
    try:
        reply = bus.call_sync(LOGIND, MANAGER_PATH, MANAGER_IFACE, "ListSessions", None,
                              GLib.VariantType("(a(susso))"), Gio.DBusCallFlags.NONE, 10000, None)
        for _sid, _uid, _user, _seat, path in reply.unpack()[0]:
            track(path)
    except GLib.Error as exc:
        print("howdy-lockwatch: ListSessions failed: %s" % exc.message, file=sys.stderr)
        return 1
    loop.run()
    return 0
