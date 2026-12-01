import os

from gi.repository import GLib

DLIB_DIRS = ("/usr/share/howdy/dlib-data", "/usr/share/dlib-data")
LANDMARKS = "shape_predictor_5_face_landmarks.dat"


def dlib_data_present(dirs: tuple[str, ...] = DLIB_DIRS) -> bool:
    return any(os.path.isfile(os.path.join(d, LANDMARKS)) for d in dirs)


def build_status(version: str, backend_name: str, pam: dict, config: dict[str, str], caller: str) -> dict:
    return {
        "howdy_version": GLib.Variant("s", version),
        "pam_backend": GLib.Variant("s", backend_name),
        "pam_enabled": GLib.Variant("b", bool(pam["enabled"])),
        "pam_manageable": GLib.Variant("b", bool(pam["manageable"])),
        "pam_blocked_reason": GLib.Variant("s", pam["blocked_reason"]),
        "dlib_data_present": GLib.Variant("b", dlib_data_present()),
        "device_path": GLib.Variant("s", config.get("device_path", "")),
        "howdy_disabled": GLib.Variant("b", config.get("disabled", "false") == "true"),
        "caller": GLib.Variant("s", caller),
    }
