"""Unlock policy ("cooldown"): policy.ini handling and the decision function.

Standard library only and import-safe under `python3 -I -S`: the PAM gate
(`howdy-gate`) loads this very file, and the D-Bus service reuses it, so both
always decide identically.
"""
import configparser
import json
import os

POLICY_DIR = "/etc/howdy-gtk"
POLICY_FILE = POLICY_DIR + "/policy.ini"
STATE_DIR = "/run/howdy-gtk/state"
BOOT_ID_FILE = "/proc/sys/kernel/random/boot_id"
SECTION = "policy"

# key -> (type, default)
SCHEMA = {
    "require_password_after_boot": (bool, True),
    "face_window_minutes": (int, 60),
    "allow_login_screen": (bool, False),
    "allow_lock_screen": (bool, True),
    "allow_sudo": (bool, True),
    "allow_polkit": (bool, True),
    "allow_other": (bool, True),
}
WINDOW_MAX = 1440
PLACE_KEY = {
    "login": "allow_login_screen",
    "lock": "allow_lock_screen",
    "sudo": "allow_sudo",
    "polkit": "allow_polkit",
    "other": "allow_other",
}
_TRUE = ("true", "yes", "1", "on")
_FALSE = ("false", "no", "0", "off")


class PolicyError(ValueError):
    pass


def defaults() -> dict:
    return {k: d for k, (_t, d) in SCHEMA.items()}


def _check(key: str, value):
    if key not in SCHEMA:
        raise PolicyError("Unknown policy key: %s" % key)
    kind = SCHEMA[key][0]
    if kind is bool:
        if not isinstance(value, bool):
            raise PolicyError("%s must be a boolean" % key)
        return value
    if isinstance(value, bool) or not isinstance(value, int):
        raise PolicyError("%s must be an integer" % key)
    if not 0 <= value <= WINDOW_MAX:
        raise PolicyError("%s must be between 0 and %d" % (key, WINDOW_MAX))
    return value


def validate_changes(changes: dict) -> dict:
    """Validate a partial update; raises PolicyError, returns a clean copy."""
    if not isinstance(changes, dict):
        raise PolicyError("changes must be a dictionary")
    return {k: _check(k, v) for k, v in changes.items()}


def _parse_value(key: str, text: str):
    kind = SCHEMA[key][0]
    text = text.strip().lower()
    if kind is bool:
        if text in _TRUE:
            return True
        if text in _FALSE:
            return False
        raise PolicyError("bad boolean for %s" % key)
    try:
        return _check(key, int(text))
    except ValueError:
        raise PolicyError("bad integer for %s" % key) from None


def load_policy(path: str = POLICY_FILE, strict: bool = False) -> dict:
    """Missing file -> defaults. Unreadable/invalid: strict raises, otherwise per-key defaults."""
    result = defaults()
    try:
        parser = configparser.ConfigParser(interpolation=None)
        with open(path, encoding="utf-8") as fh:
            parser.read_file(fh)
    except FileNotFoundError:
        return result
    except (OSError, configparser.Error, UnicodeError) as exc:
        if strict:
            raise PolicyError("cannot read policy: %s" % exc) from None
        return result
    if not parser.has_section(SECTION):
        return result
    for key in SCHEMA:
        if parser.has_option(SECTION, key):
            try:
                result[key] = _parse_value(key, parser.get(SECTION, key))
            except PolicyError:
                if strict:
                    raise
    return result


def save_policy(policy: dict, path: str = POLICY_FILE) -> None:
    """Atomic write, mode 0644."""
    import tempfile
    directory = os.path.dirname(path)
    os.makedirs(directory, mode=0o755, exist_ok=True)
    lines = ["# Managed by howdy-gtk. See README (unlock policy).", "[%s]" % SECTION]
    for key in SCHEMA:
        value = policy[key]
        lines.append("%s = %s" % (key, ("true" if value else "false") if isinstance(value, bool) else value))
    fd, tmp = tempfile.mkstemp(prefix=".policy.", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def apply_changes(changes: dict, path: str = POLICY_FILE) -> dict:
    clean = validate_changes(changes)
    policy = load_policy(path)
    policy.update(clean)
    save_policy(policy, path)
    return policy


def read_boot_id(path: str = BOOT_ID_FILE) -> str:
    try:
        with open(path, encoding="ascii") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def load_state(path: str, boot_id: str):
    """Return the session state dict. {} = no (current-boot) information: nobody has had a
    session yet. Raises PolicyError when the file exists but cannot be trusted."""
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, UnicodeError) as exc:
        raise PolicyError("unreadable state: %s" % exc) from None
    if not isinstance(data, dict):
        raise PolicyError("state is not an object")
    if not boot_id or data.get("boot_id") != boot_id:
        return {}  # stale (previous boot) or unknown boot
    return data


def place_for(service: str, state) -> str:
    if service == "gdm-password":
        return "lock" if isinstance(state, dict) and state.get("locked") is True else "login"
    if service in ("sudo", "sudo-i"):
        return "sudo"
    if service == "polkit-1":
        return "polkit"
    return "other"


def decide(policy: dict, state, place: str, now: float):
    """Return (allow_face, reason). state None = unreadable -> deny. Never raises."""
    try:
        if not isinstance(policy, dict) or not isinstance(state, dict):
            return False, "error"
        key = PLACE_KEY.get(place)
        if key is None or policy.get(key) is not True:
            return False, "place-disabled"
        if policy.get("require_password_after_boot") is not False:
            if state.get("had_session") is not True:
                return False, "after-boot"
        window = policy.get("face_window_minutes")
        if isinstance(window, bool) or not isinstance(window, int) or window < 0:
            return False, "error"
        if place == "lock" and window > 0:
            since = state.get("locked_since")
            if isinstance(since, bool) or not isinstance(since, (int, float)) or since <= 0:
                return False, "window-expired"
            if now - since > window * 60:
                return False, "window-expired"
        return True, "ok"
    except Exception:  # fail closed
        return False, "error"
