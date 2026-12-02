"""CheckCamera: grab ~1 s of frames and report brightness, mirroring Howdy's dark-frame logic."""
import time

MAX_FRAMES = 30
MAX_SECONDS = 1.5


def frame_darkness(gray) -> float:
    """Howdy's compare.py: share (%) of pixels in the first of 8 histogram bins (values 0..31)."""
    import numpy as np
    hist, _edges = np.histogram(gray, bins=8, range=(0, 256))
    total = float(hist.sum())
    if total == 0:
        return 100.0
    return float(hist[0]) / total * 100.0


def summarize(grays: list, dark_threshold: float, is_ir: bool) -> dict:
    """grays: 2-D uint8 arrays. Like Howdy, fully black frames and frames darker than the threshold are 'dark'."""
    if not grays:
        return {"mean_brightness": 0.0, "dark_frame_ratio": 1.0, "is_ir": False, "frames": 0}
    dark = 0
    for g in grays:
        darkness = frame_darkness(g)
        if darkness == 100.0 or darkness > dark_threshold:
            dark += 1
    mean = sum(float(g.mean()) for g in grays) / len(grays)
    return {"mean_brightness": mean, "dark_frame_ratio": dark / len(grays), "is_ir": is_ir, "frames": len(grays)}


def check_camera(path: str, dark_threshold: float, max_frames: int = MAX_FRAMES, seconds: float = MAX_SECONDS) -> dict:
    import cv2
    import numpy as np
    cap = cv2.VideoCapture(path)
    grays, is_ir = [], True
    try:
        if not cap.isOpened():
            return summarize([], dark_threshold, False)
        deadline = time.monotonic() + seconds
        while len(grays) < max_frames and time.monotonic() < deadline:
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            if frame.ndim == 3 and frame.shape[2] >= 3:
                if not (np.array_equal(frame[..., 0], frame[..., 1]) and np.array_equal(frame[..., 1], frame[..., 2])):
                    is_ir = False
                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            else:
                gray = frame
            grays.append(gray)
    finally:
        cap.release()
    return summarize(grays, dark_threshold, is_ir and bool(grays))
