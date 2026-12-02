"""Wrappers around the howdy CLI. Coroutines; argv lists only, never a shell."""
import os
import re
import shutil
from typing import Optional

from . import asyncutil
from .config import CONFIG_PATH, KEYS, STATUS_EXTRA_KEYS, read_config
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


HOWDY_DIR_FALLBACKS = ("/usr/share/howdy", "/usr/lib/security/howdy", "/lib/security/howdy",
                       "/usr/local/share/howdy")
CLI_PATH_RE = re.compile(r"""["']?(/[^\s"']*/cli\.py)["']?""")
EXIT_RESULTS = {
    0: ("match", ""),
    10: ("no-models", "No face model is enrolled for this user."),
    11: ("no-match", "No match before the timeout."),
    12: ("aborted", "The matcher was aborted (invalid invocation)."),
    13: ("too-dark", "The camera image was too dark."),
}
TEST_EXTRA_TIMEOUT = 30
OUTPUT_TAIL_LINES = 10


def find_howdy_dir(launcher: Optional[str] = None, fallbacks: tuple = HOWDY_DIR_FALLBACKS) -> Optional[str]:
    """Directory holding compare.py: from the `howdy` launcher script's cli.py path, else known locations."""
    launcher = launcher if launcher is not None else find_howdy()
    candidates = []
    if launcher:
        try:
            with open(launcher, encoding="utf-8", errors="replace") as fh:
                head = fh.read(4096)
            for line in head.splitlines():
                if line.lstrip().startswith("#"):
                    continue
                match = CLI_PATH_RE.search(line)
                if match:
                    candidates.append(os.path.dirname(match.group(1)))
                    break
        except OSError:
            pass
    for directory in candidates + list(fallbacks):
        if os.path.isfile(os.path.join(directory, "compare.py")):
            return directory
    return None


def tail_output(output: str, lines: int = OUTPUT_TAIL_LINES) -> str:
    kept = [ln.rstrip() for ln in output.strip().splitlines() if ln.strip()]
    return "\n".join(kept[-lines:])


def map_compare_exit(status: int, output: str) -> tuple[str, str]:
    """Map compare.py's exit code to (result, details)."""
    if status in EXIT_RESULTS:
        result, details = EXIT_RESULTS[status]
        if result in ("too-dark", "aborted"):
            tail = tail_output(output)
            details = details + ("\n" + tail if tail else "")
        return result, details
    tail = tail_output(output)
    return "error", ("compare.py exited with status %d" % status) + ("\n" + tail if tail else "")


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

    def read_status_config(self) -> dict[str, str]:
        return read_config(self.config_path, KEYS + STATUS_EXTRA_KEYS)

    def test_recognition(self, user: str):
        """Run Howdy's own matcher (what pam_howdy runs). Returns (result, details)."""
        directory = find_howdy_dir()
        if not directory:
            return "error", "Could not locate Howdy's compare.py"
        try:
            timeout = int(self.read_config().get("timeout", "4"))
        except ValueError:
            timeout = 4
        status, output = yield asyncutil.subprocess_run(
            ["/usr/bin/python3", os.path.join(directory, "compare.py"), user],
            timeout=timeout + TEST_EXTRA_TIMEOUT, cwd=directory)
        if status == -1 and output.rstrip().endswith("Timed out"):
            return "error", "The matcher did not finish in time and was stopped."
        result, details = map_compare_exit(status, output)
        if self.read_config().get("disabled") == "true":
            details = (details + "\n" if details else "") + "Note: Howdy is disabled in its configuration, so PAM will skip it."
        return result, details

    def set_config(self, changes: dict[str, str]):
        for key, value in changes.items():
            status, out = yield from self._run(["-y", "set", key, value])
            if status != 0:
                raise howdy_failed(out or "howdy set %s failed" % key)

    # --- rename / liveness / camera check (see modelfile.py, liveness.py, camera_check.py) ---

    def rename_model(self, user: str, model_id: int, label: str):
        from . import modelfile
        modelfile.rename_model(self.models_dir, user, int(model_id), label)
        return None
        yield  # pragma: no cover

    def read_liveness(self) -> tuple:
        from . import liveness
        return liveness.read_liveness(self.config_path)

    def set_liveness(self, enabled: bool, timeout_s: int):
        from . import liveness
        liveness.validate_timeout(timeout_s)
        yield asyncutil.in_thread(lambda: liveness.set_liveness(self.config_path, enabled, timeout_s))

    def check_camera(self, path: str):
        from . import camera_check
        try:
            threshold = float(self.read_config().get("dark_threshold", "60"))
        except ValueError:
            threshold = 60.0
        return (yield asyncutil.in_thread(lambda: camera_check.check_camera(path, threshold)))
