"""Whitelisted howdy config keys: reading and strict validation."""
import configparser
import os
import re
import stat

from .errors import invalid_args

CONFIG_PATH = "/etc/howdy/config.ini"
KEYS = ("disabled", "certainty", "timeout", "dark_threshold", "abort_if_ssh",
        "abort_if_lid_closed", "device_path", "detection_notice",
        "save_failed", "save_successful")
STATUS_EXTRA_KEYS = ("recording_plugin", "max_height", "frame_width", "frame_height")
BOOL_KEYS = ("disabled", "abort_if_ssh", "abort_if_lid_closed", "detection_notice",
             "save_failed", "save_successful")
VIDEO_NODE_RE = re.compile(r"^/dev/video[0-9]+$")


def read_config(path: str = CONFIG_PATH, keys: tuple = KEYS) -> dict[str, str]:
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read(path, encoding="utf-8")
    except (configparser.Error, OSError):
        return {}
    values: dict[str, str] = {}
    for section in parser.sections():
        for key in keys:
            if key not in values and parser.has_option(section, key):
                values[key] = parser.get(section, key).strip()
    return values


def _validate_device_path(value: str) -> str:
    if not value.startswith("/dev/") or ".." in value.split("/"):
        raise invalid_args("device_path must be under /dev/")
    real = os.path.realpath(value)
    if not VIDEO_NODE_RE.fullmatch(real):
        raise invalid_args("device_path must resolve to /dev/videoN")
    try:
        mode = os.stat(real).st_mode
    except OSError:
        raise invalid_args("device_path does not exist") from None
    if not stat.S_ISCHR(mode):
        raise invalid_args("device_path is not a character device")
    return value


def validate_value(key: str, value: str) -> str:
    if key not in KEYS:
        raise invalid_args("Unknown or forbidden config key: %r" % key)
    if not isinstance(value, str) or not value.isascii() or not value.isprintable() or value != value.strip():
        raise invalid_args("Invalid value for %s" % key)
    if key in BOOL_KEYS:
        if value not in ("true", "false"):
            raise invalid_args("%s must be true or false" % key)
        return value
    if key == "certainty":
        if not re.fullmatch(r"[0-9]{1,2}(\.[0-9])?", value) or not 1.0 <= float(value) <= 10.0:
            raise invalid_args("certainty must be between 1.0 and 10.0")
        return "%.1f" % float(value)
    if key in ("timeout", "dark_threshold"):
        low, high = (1, 60) if key == "timeout" else (0, 100)
        if not re.fullmatch(r"[0-9]{1,3}", value) or not low <= int(value) <= high:
            raise invalid_args("%s must be an integer between %d and %d" % (key, low, high))
        return str(int(value))
    return _validate_device_path(value)


def validate_changes(changes: dict[str, str]) -> dict[str, str]:
    if not changes:
        raise invalid_args("No changes given")
    return {key: validate_value(key, value) for key, value in changes.items()}
