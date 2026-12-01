"""PAM enable/disable backends: authselect, pam-auth-update, manual. All methods are coroutines."""
import os
import shutil
from typing import Optional

from . import asyncutil
from .errors import howdy_failed, unsupported

PAM_DIRS = ("/etc/pam.d", "/usr/lib/pam.d")
PAM_AUTH_UPDATE = "/usr/sbin/pam-auth-update"
PROFILE_ID = "custom/howdy"
FEATURE = "with-howdy"
BLOCKING_FEATURE = "with-pam-u2f-2fa"
_PKG_DIR = os.path.dirname(os.path.abspath(__file__))
REGEN_CANDIDATES = (
    "/usr/share/howdy-service/regen-profile.sh",
    "/usr/libexec/howdy-service-regen-profile",
    os.path.join(_PKG_DIR, "..", "data", "authselect", "regen-profile.sh"),
)


def parse_authselect_current(raw: str) -> tuple[str, set[str]]:
    tokens = raw.split()
    if not tokens:
        return "", set()
    return tokens[0], set(tokens[1:])


def find_regen_script() -> Optional[str]:
    for path in REGEN_CANDIDATES:
        if os.path.isfile(path):
            return os.path.realpath(path)
    return None


def grep_pam_howdy(dirs: tuple[str, ...] = PAM_DIRS, only: Optional[str] = None) -> bool:
    for directory in dirs:
        try:
            names = [only] if only else os.listdir(directory)
        except OSError:
            continue
        for name in names:
            try:
                with open(os.path.join(directory, name), encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        if "pam_howdy" in line and not line.lstrip().startswith("#"):
                            return True
            except OSError:
                continue
    return False


class AuthselectBackend:
    name = "authselect"

    def _current(self):
        status, out = yield asyncutil.subprocess_run(["authselect", "current", "--raw"])
        return (status == 0), out

    def state(self):
        ok, out = yield from self._current()
        profile, features = parse_authselect_current(out) if ok else ("", set())
        enabled = FEATURE in features and profile == PROFILE_ID
        blocked = BLOCKING_FEATURE if BLOCKING_FEATURE in features else ""
        return {"enabled": enabled, "manageable": not blocked, "blocked_reason": blocked}

    def _run(self, argv: list[str]):
        status, out = yield asyncutil.subprocess_run(argv, timeout=120)
        if status != 0:
            raise howdy_failed(out.strip() or "%s failed" % " ".join(argv[:2]))

    def set_enabled(self, enabled: bool):
        ok, out = yield from self._current()
        if not ok:
            raise howdy_failed("authselect current failed: " + out.strip())
        profile, features = parse_authselect_current(out)
        if not enabled:
            if FEATURE in features:
                yield from self._run(["authselect", "disable-feature", FEATURE])
            return
        if BLOCKING_FEATURE in features:
            raise unsupported("Face unlock cannot be combined with " + BLOCKING_FEATURE)
        if profile != PROFILE_ID:
            if profile.startswith("custom/"):
                raise unsupported("A custom authselect profile (%s) is active; not replacing it" % profile)
            script = find_regen_script()
            if not script:
                raise howdy_failed("regen-profile.sh not found")
            base = profile if profile else "local"
            yield from self._run(["/bin/sh", script, "--base", base])
            keep = sorted(features - {FEATURE})
            yield from self._run(["authselect", "select", PROFILE_ID] + keep + ["--force"])
        yield from self._run(["authselect", "enable-feature", FEATURE])


class PamAuthUpdateBackend:
    name = "pam-auth-update"

    def state(self):
        enabled = grep_pam_howdy(("/etc/pam.d",), only="common-auth")
        return {"enabled": enabled, "manageable": True, "blocked_reason": ""}
        yield  # pragma: no cover - makes this a coroutine

    def set_enabled(self, enabled: bool):
        flag = "--enable" if enabled else "--remove"
        status, out = yield asyncutil.subprocess_run(
            [PAM_AUTH_UPDATE, "--package", flag, "howdy"], timeout=120, env={"DEBIAN_FRONTEND": "noninteractive"})
        if status != 0:
            raise howdy_failed(out.strip() or "pam-auth-update failed")


class ManualBackend:
    name = "manual"

    def state(self):
        return {"enabled": grep_pam_howdy(), "manageable": False, "blocked_reason": ""}
        yield  # pragma: no cover

    def set_enabled(self, enabled: bool):
        raise unsupported("PAM must be configured manually on this system")
        yield  # pragma: no cover


def detect():
    """Coroutine returning the backend instance for this host."""
    if shutil.which("authselect", path="/usr/bin:/usr/sbin:/bin:/sbin"):
        status, _out = yield asyncutil.subprocess_run(["authselect", "current", "--raw"])
        if status == 0:
            return AuthselectBackend()
    if os.access(PAM_AUTH_UPDATE, os.X_OK):
        return PamAuthUpdateBackend()
    return ManualBackend()
