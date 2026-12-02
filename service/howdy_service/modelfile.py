"""Editing Howdy's per-user model JSON (/etc/howdy/models/<user>.dat) and atomic file writes."""
import json
import os
import tempfile

from .errors import howdy_failed, invalid_args


def atomic_write(path: str, data: str, default_mode: int = 0o644) -> None:
    """Write text atomically (tmp in same dir, fsync, rename), keeping mode and owner of an existing file."""
    directory = os.path.dirname(path) or "."
    try:
        st = os.stat(path)
        mode, owner = st.st_mode & 0o7777, (st.st_uid, st.st_gid)
    except FileNotFoundError:
        mode, owner = default_mode, None
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        if owner is not None:
            try:
                os.chown(tmp, *owner)
            except PermissionError:
                pass  # not root (tests); the real service runs as root
        os.rename(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def rename_model(models_dir: str, user: str, model_id: int, label: str) -> None:
    """`label` must already be sanitized."""
    path = os.path.join(models_dir, user + ".dat")
    try:
        with open(path, encoding="utf-8") as fh:
            encodings = json.load(fh)
    except FileNotFoundError:
        raise invalid_args("No model with id %d" % model_id) from None
    except (OSError, ValueError) as exc:
        raise howdy_failed("Could not read the model file: %s" % exc) from None
    if not isinstance(encodings, list):
        raise howdy_failed("Unexpected model file format")
    for enc in encodings:
        if isinstance(enc, dict) and enc.get("id") == model_id:
            enc["label"] = label
            break
    else:
        raise invalid_args("No model with id %d" % model_id)
    atomic_write(path, json.dumps(encodings))
