import pwd
import re
from typing import Optional

from gi.repository import Gio, GLib

from .asyncutil import Pending
from .errors import ServiceError, invalid_args, not_authorized

USERNAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.@-]{0,63}\$?$")


def validate_username(name: str) -> str:
    if not isinstance(name, str) or not USERNAME_RE.fullmatch(name):
        raise invalid_args("Invalid user name")
    return name


def require_existing_user(name: str) -> str:
    validate_username(name)
    try:
        pwd.getpwnam(name)
    except KeyError:
        raise invalid_args("Unknown user") from None
    return name


def username_for_uid(uid: int) -> str:
    try:
        name = pwd.getpwuid(uid).pw_name
    except KeyError:
        raise not_authorized("Caller has no passwd entry") from None
    return validate_username(name)


def get_caller_uid(connection: Gio.DBusConnection, sender: str) -> Pending:
    """Ask the bus daemon for the sender's uid (never trust client-supplied identity)."""
    pending = Pending()

    def done(conn: Gio.DBusConnection, res: Gio.AsyncResult) -> None:
        try:
            reply = conn.call_finish(res)
            pending.resolve(reply.unpack()[0])
        except GLib.Error as exc:
            pending.resolve(None, ServiceError("org.freedesktop.DBus.Error.Failed", exc.message))

    connection.call(
        "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "GetConnectionUnixUser",
        GLib.Variant("(s)", (sender,)), GLib.VariantType("(u)"), Gio.DBusCallFlags.NONE, 10000, None, done,
    )
    return pending


def resolve_target(requested: str, caller: str) -> tuple[str, bool]:
    """Return (target user, is_other). Empty means the caller. Existence is checked separately."""
    if requested == "":
        return caller, False
    validate_username(requested)
    return requested, requested != caller


def uid_for_optional(uid: Optional[int]) -> int:
    if uid is None:
        raise not_authorized("Could not identify caller")
    return uid
