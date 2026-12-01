"""Camera enumeration via /dev/v4l/by-path, optional IR probing."""
import fcntl
import os
import struct
from typing import Optional

from . import asyncutil

BY_PATH = "/dev/v4l/by-path"
SYS_V4L = "/sys/class/video4linux"
VIDIOC_QUERYCAP = 0x80685600
V4L2_CAP_VIDEO_CAPTURE = 0x1
V4L2_CAP_DEVICE_CAPS = 0x80000000


def is_capture_device(path: str) -> bool:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        try:
            caps = fcntl.ioctl(fd, VIDIOC_QUERYCAP, bytes(104))
        finally:
            os.close(fd)
    except OSError:
        return True  # cannot query: let later checks report it
    capabilities, device_caps = struct.unpack_from("II", caps, 84)
    if capabilities & V4L2_CAP_DEVICE_CAPS:
        capabilities = device_caps
    return bool(capabilities & V4L2_CAP_VIDEO_CAPTURE)


def dedupe_by_path(by_path_dir: str = BY_PATH) -> list[tuple[str, str]]:
    """Return [(link path, realpath)] with one link per target, preferring non-'usbv2' aliases."""
    try:
        names = sorted(os.listdir(by_path_dir))
    except OSError:
        return []
    chosen: dict[str, str] = {}
    for name in names:
        link = os.path.join(by_path_dir, name)
        target = os.path.realpath(link)
        current = chosen.get(target)
        if current is None or ("usbv2" in current and "usbv2" not in name):
            chosen[target] = name
    return sorted(((os.path.join(by_path_dir, n), t) for t, n in chosen.items()), key=lambda x: x[0])


def device_name(real: str, sys_dir: str = SYS_V4L) -> str:
    try:
        with open(os.path.join(sys_dir, os.path.basename(real), "name"), encoding="utf-8", errors="replace") as fh:
            return fh.read().strip().rstrip(":").rstrip()
    except OSError:
        return os.path.basename(real)


def list_capture_nodes(by_path_dir: str = BY_PATH, sys_dir: str = SYS_V4L,
                       capture_check=is_capture_device) -> list[tuple[str, str]]:
    """[(path, name)] for capture-capable cameras; falls back to /dev/videoN when by-path is absent."""
    entries = dedupe_by_path(by_path_dir)
    if not entries and not os.path.isdir(by_path_dir):
        entries = [("/dev/" + n, "/dev/" + n) for n in sorted(_safe_listdir(sys_dir)) if n.startswith("video")]
    return [(link, device_name(real, sys_dir)) for link, real in entries if capture_check(real)]


def _safe_listdir(path: str) -> list[str]:
    try:
        return os.listdir(path)
    except OSError:
        return []


def probe_is_ir(path: str, frames: int = 5) -> bool:
    try:
        import cv2
        import numpy as np
    except Exception:
        return False
    capture = cv2.VideoCapture(path)
    try:
        grabbed = 0
        for _ in range(frames + 5):
            ok, frame = capture.read()
            if not ok or frame is None:
                continue
            grabbed += 1
            if frame.ndim == 3 and frame.shape[2] >= 3:
                if not (np.array_equal(frame[..., 0], frame[..., 1]) and np.array_equal(frame[..., 1], frame[..., 2])):
                    return False
            if grabbed >= frames:
                break
        return grabbed > 0
    except Exception:
        return False
    finally:
        capture.release()


def list_cameras(probe: bool, by_path_dir: str = BY_PATH, sys_dir: str = SYS_V4L) -> list[tuple[str, str, bool]]:
    nodes = list_capture_nodes(by_path_dir, sys_dir)
    return [(path, name, probe_is_ir(path) if probe else False) for path, name in nodes]


def list_cameras_async(probe: bool) -> asyncutil.Pending:
    return asyncutil.in_thread(lambda: list_cameras(probe))
