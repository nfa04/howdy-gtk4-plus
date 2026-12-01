"""Wrappers around the howdy CLI. Coroutines; argv lists only, never a shell."""
import os
import re
import shutil
from typing import Optional

from . import asyncutil
from .config import CONFIG_PATH, read_config
from .errors import howdy_failed, invalid_args

MODELS_DIR = "/etc/howdy/models"
SEARCH_PATH = "/usr/bin:/usr/local/bin"
MAX_LABEL = 24
ADD_TIMEOUT = 180
LIST_LINE_RE = re.compile(r"^(\d+),(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),(.*)$")


def sanitize_label(label: str) -> str:
    cleaned = "".join(ch for ch in label if ch.isprintable() and ch != ",")
    cleaned = cleaned.strip()[:MAX_LABEL].strip()
    if not cleaned:
        raise invalid_args("Label must not be empty")
    if cleaned.startswith("-"):
        cleaned = cleaned.lstrip("-").strip()
        if not cleaned:
            raise invalid_args("Label must not be empty")
    return cleaned


def parse_list(output: str) -> list[tuple[int, str, str]]:
    models = []
    for line in output.splitlines():
        match = LIST_LINE_RE.match(line.strip("\r"))
        if match:
            models.append((int(match.group(1)), match.group(2), match.group(3)))
    return models


def find_howdy() -> Optional[str]:
    return shutil.which("howdy", path=SEARCH_PATH)


def list_users(models_dir: str = MODELS_DIR) -> list[str]:
    try:
        names = os.listdir(models_dir)
    except OSError:
        return []
    return sorted(n[:-4] for n in names if n.endswith(".dat") and re.fullmatch(r"[A-Za-z0-9_.@$-]+", n[:-4]))


class HowdyCli:
    def __init__(self, models_dir: str = MODELS_DIR, config_path: str = CONFIG_PATH) -> None:
        self.models_dir = models_dir
        self.config_path = config_path

    def _binary(self) -> str:
        path = find_howdy()
        if not path:
            raise howdy_failed("howdy executable not found")
        return path

    def _run(self, args: list[str], timeout: int = 30):
        status, output = yield asyncutil.subprocess_run([self._binary()] + args, timeout=timeout)
        return status, output.strip()

    def _fix_perms(self, user: str) -> None:
        path = os.path.join(self.models_dir, user + ".dat")
        try:
            if os.path.exists(path):
                os.chmod(path, 0o644)
        except OSError:
            pass

    def version(self):
        status, out = yield from self._run(["version"])
        return out.splitlines()[-1] if status == 0 and out else ""

    def read_config(self) -> dict[str, str]:
        return read_config(self.config_path)

    def list_users(self) -> list[str]:
        return list_users(self.models_dir)

    def list_models(self, user: str):
        status, out = yield from self._run(["-U", user, "--plain", "list"])
        models = parse_list(out)
        if status != 0 and not models and out and "no face model" not in out.lower():
            raise howdy_failed(out)
        return models

    def add_model(self, user: str, label: str):
        label = sanitize_label(label)
        before = {m[0] for m in (yield from self.list_models(user))}
        status, out = yield from self._run(["-U", user, "-y", "add", label], timeout=ADD_TIMEOUT)
        self._fix_perms(user)
        if status != 0:
            raise howdy_failed(out or "howdy add failed")
        after = [m[0] for m in (yield from self.list_models(user))]
        new = [i for i in after if i not in before]
        if not new and not after:
            raise howdy_failed(out or "Model was not created")
        return max(new) if new else max(after)

    def remove_model(self, user: str, model_id: int):
        status, out = yield from self._run(["-U", user, "-y", "remove", str(int(model_id))])
        self._fix_perms(user)
        if status != 0:
            raise howdy_failed(out or "howdy remove failed")

    def clear_models(self, user: str):
        status, out = yield from self._run(["-U", user, "-y", "clear"])
        self._fix_perms(user)
        if status != 0:
            raise howdy_failed(out or "howdy clear failed")

    def set_config(self, changes: dict[str, str]):
        for key, value in changes.items():
            status, out = yield from self._run(["-y", "set", key, value])
            if status != 0:
                raise howdy_failed(out or "howdy set %s failed" % key)
