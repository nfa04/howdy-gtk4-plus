"""Liveness (Howdy "nod" rubberstamp) config editing and IR-emitter tool detection.

config.ini is edited textually: configparser would drop the comments.
"""
import glob
import os
import re
import shutil
from typing import Optional

from .errors import invalid_args
from .modelfile import atomic_write

EMITTER_TOOL = "linux-enable-ir-emitter"
EMITTER_CONFIG_GLOBS = ("/etc/linux-enable-ir-emitter/*.ini", "/etc/linux-enable-ir-emitter/*.yaml",
                        "/etc/linux-enable-ir-emitter/*.yml", "/etc/linux-enable-ir-emitter/*.json",
                        "/usr/local/etc/linux-enable-ir-emitter/*",
                        "/etc/systemd/system/*.wants/linux-enable-ir-emitter*.service")
MIN_TIMEOUT, MAX_TIMEOUT = 3, 15
DEFAULT_TIMEOUT = 5
SECTION_RE = re.compile(r"^\s*\[([^\]]+)\]\s*$")
NOD_RULE = "\tnod\t\t%ds\t\tfailsafe     min_distance=12"
NOD_RE = re.compile(r"^nod\s+([0-9]+)s\b")


def validate_timeout(value: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not MIN_TIMEOUT <= value <= MAX_TIMEOUT:
        raise invalid_args("timeout_s must be between %d and %d" % (MIN_TIMEOUT, MAX_TIMEOUT))
    return value


def ir_emitter_state(path_env: Optional[str] = None, config_globs: tuple = EMITTER_CONFIG_GLOBS) -> str:
    if path_env is None:
        path_env = os.pathsep.join([os.environ.get("PATH", ""), "/usr/local/bin", "/usr/bin", "/usr/sbin"])
    if not shutil.which(EMITTER_TOOL, path=path_env):
        return "missing"
    if any(glob.glob(pattern) for pattern in config_globs):
        return "configured"
    return "installed"


def _section_span(lines: list[str], name: str):
    """(start, end) line indexes of the body of [name] (header excluded), or None."""
    start = None
    for i, line in enumerate(lines):
        m = SECTION_RE.match(line)
        if m:
            if start is not None:
                return start, i
            if m.group(1).strip() == name:
                start = i + 1
    return (start, len(lines)) if start is not None else None


def _is_continuation(line: str) -> bool:
    return line[:1] in (" ", "\t") and bool(line.strip())


def _key_of(line: str) -> Optional[str]:
    if line[:1] in (" ", "\t", "#", ";") or "=" not in line:
        return None
    return line.split("=", 1)[0].strip()


def parse_liveness(text: str) -> tuple[bool, int]:
    """(enabled, timeout_s); timeout defaults to 5 when there is no nod rule."""
    lines = text.splitlines()
    span = _section_span(lines, "rubberstamps")
    if not span:
        return False, DEFAULT_TIMEOUT
    enabled, timeout = False, DEFAULT_TIMEOUT
    in_rules = False
    for line in lines[span[0]:span[1]]:
        if in_rules and _is_continuation(line):
            m = NOD_RE.match(line.strip())
            if m:
                timeout = int(m.group(1))
            continue
        in_rules = False
        key = _key_of(line)
        if key == "enabled":
            enabled = line.split("=", 1)[1].strip().lower() in ("true", "yes", "on", "1")
        elif key == "stamp_rules":
            in_rules = True
            m = NOD_RE.match(line.split("=", 1)[1].strip())
            if m:
                timeout = int(m.group(1))
    return enabled, timeout


def rewrite_liveness(text: str, enabled: bool, timeout_s: int) -> str:
    validate_timeout(timeout_s)
    lines = text.splitlines()
    flag = "enabled = %s" % ("true" if enabled else "false")
    rule_lines = ["stamp_rules =", NOD_RULE % timeout_s]
    span = _section_span(lines, "rubberstamps")
    if span is None:
        out = lines + ([""] if lines and lines[-1].strip() else []) + ["[rubberstamps]", flag]
        return "\n".join(out + (rule_lines if enabled else [])) + "\n"
    start, end = span
    body = lines[start:end]
    new: list[str] = []
    seen_enabled = seen_rules = False
    i = 0
    while i < len(body):
        key = _key_of(body[i])
        if key == "enabled":
            new.append(flag)
            seen_enabled = True
            i += 1
        elif key == "stamp_rules":
            seen_rules = True
            j = i + 1
            while j < len(body) and _is_continuation(body[j]):
                j += 1
            new.extend(rule_lines if enabled else body[i:j])
            i = j
        else:
            new.append(body[i])
            i += 1
    if enabled and not seen_rules:
        # keep trailing blank lines (section separator) after the new rule
        k = len(new)
        while k > 0 and not new[k - 1].strip():
            k -= 1
        new[k:k] = rule_lines
    if not seen_enabled:
        new.insert(0, flag)
    out = lines[:start] + new + lines[end:]
    return "\n".join(out) + "\n"


def set_liveness(config_path: str, enabled: bool, timeout_s: int) -> None:
    with open(config_path, encoding="utf-8") as fh:
        text = fh.read()
    new = rewrite_liveness(text, enabled, timeout_s)
    if new != text:
        atomic_write(config_path, new)


def read_liveness(config_path: str) -> tuple[bool, int]:
    try:
        with open(config_path, encoding="utf-8") as fh:
            return parse_liveness(fh.read())
    except OSError:
        return False, DEFAULT_TIMEOUT
