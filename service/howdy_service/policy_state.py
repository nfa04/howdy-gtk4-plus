"""Service-side helpers around policy.py (D-Bus payloads, gate presence). Not used by the gate."""
import os

from gi.repository import GLib

from . import policy

GATE_BINARIES = ("/usr/libexec/howdy-gate", "/usr/lib/howdy/howdy-gate", "/usr/local/libexec/howdy-gate")
PAM_DIRS = ("/etc/pam.d", "/usr/lib/pam.d")


def _pam_has(token: str, dirs=PAM_DIRS) -> bool:
    for directory in dirs:
        try:
            names = os.listdir(directory)
        except OSError:
            continue
        for name in names:
            try:
                with open(os.path.join(directory, name), encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        if token in line and not line.lstrip().startswith("#"):
                            return True
            except OSError:
                continue
    return False


def gate_installed(binaries=GATE_BINARIES, dirs=PAM_DIRS) -> bool:
    """False if the gate binary is missing, or pam_howdy is wired in without the gate."""
    if not any(os.access(b, os.X_OK) for b in binaries):
        return False
    if _pam_has("pam_howdy", dirs) and not _pam_has("howdy-gate", dirs):
        return False
    return True


def variants(pol: dict) -> dict:
    return {k: GLib.Variant("b" if isinstance(v, bool) else "i", v) for k, v in pol.items()}


def describe_state(pol: dict, state, gate_ok: bool, now: float) -> dict:
    """What the gate would decide for the user at the lock screen (GetPolicyState payload).
    state None = unreadable."""
    locked_since = 0
    window_ends = 0
    if isinstance(state, dict) and state.get("locked") is True and isinstance(state.get("locked_since"), (int, float)):
        locked_since = int(state["locked_since"])
        if pol.get("face_window_minutes", 0) > 0 and locked_since > 0:
            window_ends = locked_since + pol["face_window_minutes"] * 60
    if not gate_ok:
        allowed, reason = False, "gate-missing"
    elif state is None:
        allowed, reason = False, "error"
    else:
        allowed, reason = policy.decide(pol, state, "lock", now)
        if state.get("locked") is not True and reason in ("ok", "window-expired"):
            allowed, reason = True, "not-locked"
    return {
        "face_allowed": GLib.Variant("b", allowed),
        "reason": GLib.Variant("s", reason),
        "locked_since": GLib.Variant("x", locked_since),
        "window_ends": GLib.Variant("x", window_ends),
    }
