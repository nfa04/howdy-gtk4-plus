from typing import Optional

from gi.repository import Gio, GLib

from .asyncutil import Pending
from .errors import ServiceError, not_authorized

AUTHORITY = "org.freedesktop.PolicyKit1"
AUTHORITY_PATH = "/org/freedesktop/PolicyKit1/Authority"
ALLOW_USER_INTERACTION = 1
CALL_TIMEOUT_MS = 3600 * 1000  # polkit may wait for the user to type a password

ACTION_MANAGE_OWN = "org.howdy.FaceUnlock1.manage-own"
ACTION_MANAGE_OTHERS = "org.howdy.FaceUnlock1.manage-others"
ACTION_CONFIGURE = "org.howdy.FaceUnlock1.configure"
ACTION_VERIFY = "org.howdy.FaceUnlock1.verify"


def is_authorized(connection: Gio.DBusConnection, sender: str, action: str) -> Pending:
    """Resolves to bool; errors only for transport failures."""
    pending = Pending()

    def done(conn: Gio.DBusConnection, res: Gio.AsyncResult) -> None:
        try:
            reply = conn.call_finish(res)
        except GLib.Error as exc:
            pending.resolve(None, ServiceError("org.freedesktop.DBus.Error.Failed", "polkit: " + exc.message))
            return
        pending.resolve(bool(reply.unpack()[0][0]))

    params = GLib.Variant("((sa{sv})sa{ss}us)", (
        ("system-bus-name", {"name": GLib.Variant("s", sender)}), action, {}, ALLOW_USER_INTERACTION, "",
    ))
    connection.call(
        AUTHORITY, AUTHORITY_PATH, "org.freedesktop.PolicyKit1.Authority", "CheckAuthorization",
        params, GLib.VariantType("((bba{ss}))"), Gio.DBusCallFlags.ALLOW_INTERACTIVE_AUTHORIZATION,
        CALL_TIMEOUT_MS, None, done,
    )
    return pending


def check(connection: Optional[Gio.DBusConnection], sender: str, action: str):
    """Coroutine: raises NotAuthorized unless polkit grants the action."""
    allowed = yield is_authorized(connection, sender, action)
    if not allowed:
        raise not_authorized("Not authorized for " + action)
