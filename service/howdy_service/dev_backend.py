"""In-memory fake backends for `--session` development without root."""
import datetime

from gi.repository import GLib

from . import asyncutil, config
from .errors import howdy_failed, invalid_args


class FakeHowdy:
    def __init__(self) -> None:
        self.models: dict[str, list[tuple[int, str, str]]] = {}
        self.config = {"disabled": "false", "certainty": "3.5", "timeout": "4", "dark_threshold": "60",
                       "abort_if_ssh": "true", "abort_if_lid_closed": "true",
                       "device_path": "/dev/video0", "detection_notice": "false",
                       "save_failed": "false", "save_successful": "false"}
        self.status_extra = {"recording_plugin": "opencv", "max_height": "320",
                             "frame_width": "-1", "frame_height": "-1"}

    def version(self):
        return "dev-fake"
        yield  # pragma: no cover

    def read_config(self) -> dict[str, str]:
        return dict(self.config)

    def read_status_config(self) -> dict[str, str]:
        return {**self.status_extra, **self.config}

    def test_recognition(self, user: str):
        pending = asyncutil.Pending()
        GLib.timeout_add_seconds(2, lambda: pending.resolve(None) and False)
        yield pending
        return "match", "(development fake)"

    def list_users(self) -> list[str]:
        return sorted(u for u, m in self.models.items() if m)

    def list_models(self, user: str):
        return list(self.models.get(user, []))
        yield  # pragma: no cover

    def add_model(self, user: str, label: str):
        from .howdy_cli import sanitize_label
        label = sanitize_label(label)
        models = self.models.setdefault(user, [])
        new_id = max((m[0] for m in models), default=-1) + 1
        models.append((new_id, datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), label))
        return new_id
        yield  # pragma: no cover

    def remove_model(self, user: str, model_id: int):
        models = self.models.get(user, [])
        if not any(m[0] == model_id for m in models):
            raise howdy_failed("No model with id %d" % model_id)
        self.models[user] = [m for m in models if m[0] != model_id]
        yield  # pragma: no cover

    def clear_models(self, user: str):
        self.models[user] = []
        return None
        yield  # pragma: no cover

    def set_config(self, changes: dict[str, str]):
        self.config.update(changes)
        return None
        yield  # pragma: no cover

    def rename_model(self, user: str, model_id: int, label: str):
        models = self.models.get(user, [])
        if not any(m[0] == model_id for m in models):
            raise invalid_args("No model with id %d" % model_id)
        self.models[user] = [(m[0], m[1], label) if m[0] == model_id else m for m in models]
        return None
        yield  # pragma: no cover

    liveness = (False, 5)

    def read_liveness(self) -> tuple:
        return self.liveness

    def set_liveness(self, enabled: bool, timeout_s: int):
        self.liveness = (enabled, timeout_s)
        return None
        yield  # pragma: no cover

    def check_camera(self, path: str):
        return {"mean_brightness": 78.5, "dark_frame_ratio": 0.0, "is_ir": False, "frames": 24}
        yield  # pragma: no cover


class FakePam:
    name = "manual"

    def __init__(self) -> None:
        self.enabled = False

    def state(self):
        return {"enabled": self.enabled, "manageable": True, "blocked_reason": ""}
        yield  # pragma: no cover

    def set_enabled(self, enabled: bool):
        self.enabled = enabled
        return None
        yield  # pragma: no cover


__all__ = ["FakeHowdy", "FakePam", "config"]
