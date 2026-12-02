"""Activity log: pam_howdy results (journal) + gate denials + Howdy snapshots.

Sources
  * journal: pam_syslog lines "pam_howdy(<service>:auth): <message>" (messages from pam_howdy's
    main.cc, e.g. "Login approved", "Failure, timeout reached") and kernel audit USER_AUTH
    records with grantors=pam_howdy (successes only, they carry the user name).
  * gate log: /var/log/howdy-gtk/gate.jsonl (+ .1), written by the unlock-policy gate.
  * snapshots: /var/log/howdy/snapshots/YYYYmmddTHHMMSS.jpg (UTC, JPEG; the text is burnt into
    the image, so only the time is usable for matching).

The parsing/merging functions are pure; Activity wraps them with I/O.
"""
import base64
import json
import os
import pwd
import re
import stat
import time
from datetime import datetime, timezone
from typing import Optional

from . import asyncutil
from .errors import invalid_args

SNAPSHOT_DIR = "/var/log/howdy/snapshots"
GATE_LOG = "/var/log/howdy-gtk/gate.jsonl"
MAX_LIMIT = 1000
MAX_SNAPSHOT_BYTES = 10 * 1024 * 1024
SNAPSHOT_MATCH_SECONDS = 10.0
GATE_MATCH_SECONDS = 15.0
AUDIT_DEDUPE_SECONDS = 5.0
JOURNAL_ENTRIES = 3000
JOURNAL_SINCE = "-30d"
PLACES = ("login", "lock", "sudo", "polkit", "other")
SNAPSHOT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\.jpg\Z")
SNAPSHOT_TIME_RE = re.compile(r"^(\d{8}T\d{6})")
PAM_MESSAGE_RE = re.compile(r"^pam_howdy\(([^:()]*):([^()]*)\):\s*(.*?)\s*\Z", re.S)
AUDIT_RE = re.compile(r"(\w+)=(\"[^\"]*\"|\S+)")
NO_AUID = 4294967295

# message prefix -> result (None = not an attempt)
PAM_RESULTS = (
    ("Login approved", "success"),
    ("Failure, timeout reached", "failure"),
    ("Failure, no face model known", "error"),
    ("Failure, general abort", "error"),
    ("Failure, image too dark", "error"),
    ("Failure, not possible to open camera", "error"),
    ("Failure, unknown error", "error"),
    ("Child killed by signal", "error"),
    ("Can't spawn the howdy process", "error"),
    ("Skipped authentication", None),
)


def place_for_service(service: str) -> str:
    base = os.path.basename(service or "")
    if base.startswith(("gdm", "lightdm", "sddm", "login", "cosmic-greeter")):
        return "login"
    if base.startswith("sudo"):
        return "sudo"
    if base.startswith(("polkit", "pkexec")):
        return "polkit"
    return "other"


def parse_snapshot_time(name: str) -> Optional[float]:
    m = SNAPSHOT_TIME_RE.match(name)
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1), "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def _username(uid) -> str:
    try:
        uid = int(uid)
    except (TypeError, ValueError):
        return ""
    if uid in (0, NO_AUID):
        return ""
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return ""


def parse_journal_entry(entry: dict) -> Optional[dict]:
    """One journald JSON object -> {t, user, service, result, source} or None."""
    try:
        t = int(entry["__REALTIME_TIMESTAMP"]) / 1e6
        message = entry.get("MESSAGE")
        if isinstance(message, list):  # journald encodes non-UTF-8 messages as byte arrays
            message = bytes(message).decode("utf-8", "replace")
        if not isinstance(message, str):
            return None
    except (KeyError, TypeError, ValueError):
        return None
    if entry.get("_AUDIT_TYPE_NAME") == "USER_AUTH" or entry.get("SYSLOG_IDENTIFIER") == "audit":
        fields = {k: v.rstrip("'") if not v.startswith('"') else v for k, v in AUDIT_RE.findall(message)}
        if "pam_howdy" not in fields.get("grantors", "") or fields.get("res") != "success":
            return None
        if "PAM:authentication" not in message:
            return None
        base = os.path.basename(fields.get("exe", "").strip('"'))
        if base == "gdm-session-worker":
            base = "gdm-password"
        elif base == "polkit-agent-helper-1":
            base = "polkit-1"
        return {"t": t, "user": fields.get("acct", "").strip('"'), "service": base,
                "result": "success", "source": "audit"}
    m = PAM_MESSAGE_RE.match(message)
    if not m or m.group(2) != "auth":
        return None
    result = None
    for prefix, res in PAM_RESULTS:
        if m.group(3).startswith(prefix):
            result = res
            break
    if result is None:
        return None
    user = _username(entry.get("_AUDIT_LOGINUID")) or _username(entry.get("_UID"))
    return {"t": t, "user": user, "service": m.group(1), "result": result, "source": "syslog"}


def parse_journal(text: str) -> list[dict]:
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            parsed = parse_journal_entry(entry)
            if parsed:
                out.append(parsed)
    return out


def parse_gate_log(text: str) -> list[dict]:
    """Gate log lines -> [{t, user, service, place, decision, reason}]; bad lines are skipped."""
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            t = float(obj["t"])
            decision = obj["decision"]
        except (ValueError, KeyError, TypeError):
            continue
        if decision not in ("allow", "deny") or t != t or t in (float("inf"), float("-inf")):
            continue
        place = obj.get("place")
        out.append({
            "t": t,
            "user": obj["user"] if isinstance(obj.get("user"), str) else "",
            "service": obj["service"] if isinstance(obj.get("service"), str) else "",
            "place": place if place in PLACES else "other",
            "decision": decision,
            "reason": obj["reason"] if isinstance(obj.get("reason"), str) else "",
        })
    return out


def resolve_place(item: dict, gate: list[dict]) -> str:
    """Prefer the gate's place (it knows login vs lock); else derive from the service name."""
    best, best_dt = None, GATE_MATCH_SECONDS + 1
    for g in gate:
        dt = abs(g["t"] - item["t"])
        if dt <= GATE_MATCH_SECONDS and dt < best_dt and (not item["user"] or not g["user"] or item["user"] == g["user"]):
            best, best_dt = g, dt
    if best is not None:
        return best["place"]
    return place_for_service(item["service"])


def merge_attempts(journal: list[dict], gate: list[dict], snapshots: list[tuple[float, str]],
                   limit: int) -> list[tuple]:
    """-> newest-first [(time, user, place, result, snapshot_id)], at most min(limit, MAX_LIMIT)."""
    limit = max(0, min(int(limit), MAX_LIMIT))
    syslog = [dict(j) for j in journal if j["source"] == "syslog"]
    items = list(syslog)
    for a in journal:  # an audit success only counts when no syslog line already covers it
        if a["source"] != "audit":
            continue
        twin = next((s for s in syslog if s["result"] == "success"
                     and abs(s["t"] - a["t"]) <= AUDIT_DEDUPE_SECONDS), None)
        if twin is None:
            items.append(dict(a))
        elif not twin["user"]:
            twin["user"] = a["user"]
    rows = []
    for j in items:
        rows.append({"t": j["t"], "user": j["user"], "place": resolve_place(j, gate),
                     "result": j["result"], "snap": ""})
    for g in gate:
        if g["decision"] == "deny":
            rows.append({"t": g["t"], "user": g["user"], "place": g["place"],
                         "result": "skipped-by-policy", "snap": ""})
    rows.sort(key=lambda r: r["t"], reverse=True)
    used = set()
    for row in rows:
        if row["result"] not in ("failure", "success"):
            continue
        best = None
        for ts, sid in snapshots:
            if sid in used or abs(ts - row["t"]) > SNAPSHOT_MATCH_SECONDS:
                continue
            if best is None or abs(ts - row["t"]) < abs(best[0] - row["t"]):
                best = (ts, sid)
        if best:
            used.add(best[1])
            row["snap"] = best[1]
    return [(int(r["t"]), r["user"], r["place"], r["result"], r["snap"]) for r in rows[:limit]]


# --- file I/O ---------------------------------------------------------------------------------


def list_snapshots(directory: str = SNAPSHOT_DIR) -> list[tuple[float, str]]:
    out = []
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return out
    for e in entries:
        try:
            if not SNAPSHOT_ID_RE.match(e.name) or not e.is_file(follow_symlinks=False):
                continue
        except OSError:
            continue
        ts = parse_snapshot_time(e.name)
        if ts is None:
            try:
                ts = e.stat(follow_symlinks=False).st_mtime
            except OSError:
                continue
        out.append((ts, e.name))
    return out


def read_snapshot(snapshot_id: str, directory: str = SNAPSHOT_DIR) -> bytes:
    """Validate the id (plain basename, no traversal) and read the file without following links."""
    if not isinstance(snapshot_id, str) or not SNAPSHOT_ID_RE.match(snapshot_id):
        raise invalid_args("Invalid snapshot id")
    try:
        dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    except OSError:
        raise invalid_args("No such snapshot") from None
    try:
        try:
            fd = os.open(snapshot_id, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=dir_fd)
        except OSError:
            raise invalid_args("No such snapshot") from None
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise invalid_args("No such snapshot")
            if st.st_size > MAX_SNAPSHOT_BYTES:
                raise invalid_args("Snapshot is too large")
            with os.fdopen(fd, "rb", closefd=False) as fh:
                data = fh.read(MAX_SNAPSHOT_BYTES + 1)
            if len(data) > MAX_SNAPSHOT_BYTES:
                raise invalid_args("Snapshot is too large")
            return data
        finally:
            os.close(fd)
    finally:
        os.close(dir_fd)


def _gate_paths(gate_log: str) -> list[str]:
    return [gate_log, gate_log + ".1"]


def read_gate(gate_log: str = GATE_LOG) -> list[dict]:
    out = []
    for path in _gate_paths(gate_log):
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        except OSError:
            continue
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                continue
            with os.fdopen(fd, "rb", closefd=False) as fh:
                fh.seek(0, os.SEEK_END)
                size = fh.tell()
                fh.seek(max(0, size - 4 * 1024 * 1024))  # the newest 4 MiB is plenty
                out += parse_gate_log(fh.read().decode("utf-8", "replace"))
        except OSError:
            pass
        finally:
            os.close(fd)
    return out


def clear_activity(snapshot_dir: str = SNAPSHOT_DIR, gate_log: str = GATE_LOG) -> int:
    """Delete regular snapshot files and truncate the gate logs. Never follows symlinks."""
    removed = 0
    try:
        dir_fd = os.open(snapshot_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    except OSError:
        dir_fd = None
    if dir_fd is not None:
        try:
            for name in os.listdir(dir_fd):
                try:
                    st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
                    if stat.S_ISREG(st.st_mode):
                        os.unlink(name, dir_fd=dir_fd)
                        removed += 1
                except OSError:
                    pass
        finally:
            os.close(dir_fd)
    for path in _gate_paths(gate_log):
        try:
            fd = os.open(path, os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        except OSError:
            continue
        try:
            if stat.S_ISREG(os.fstat(fd).st_mode):
                os.ftruncate(fd, 0)
        except OSError:
            pass
        finally:
            os.close(fd)
    return removed


class Activity:
    def __init__(self, snapshot_dir: str = SNAPSHOT_DIR, gate_log: str = GATE_LOG) -> None:
        self.snapshot_dir = snapshot_dir
        self.gate_log = gate_log

    def _journal(self):
        argv = ["journalctl", "-q", "--no-pager", "--output=json", "--reverse", "-n", str(JOURNAL_ENTRIES),
                "--since=" + JOURNAL_SINCE, "--grep=pam_howdy"]
        try:
            status, out = yield asyncutil.subprocess_run(argv, timeout=20)
        except OSError:
            return []
        return parse_journal(out) if status == 0 else []

    def list_attempts(self, limit: int):
        journal = yield from self._journal()
        gate, snaps = yield asyncutil.in_thread(
            lambda: (read_gate(self.gate_log), list_snapshots(self.snapshot_dir)))
        return merge_attempts(journal, gate, snaps, limit)

    def get_snapshot(self, snapshot_id: str):
        return (yield asyncutil.in_thread(lambda: read_snapshot(snapshot_id, self.snapshot_dir)))

    def clear(self):
        yield asyncutil.in_thread(lambda: clear_activity(self.snapshot_dir, self.gate_log))


# --- development fake -------------------------------------------------------------------------

_FALLBACK_JPEG = base64.b64decode("/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAA0JCgsKCA0LCgsODg0PEyAVExISEyccHhcgLikxMC4pLSwzOko+MzZGNywtQFdBRkxOUlNSMj5aYVpQYEpRUk//2wBDAQ4ODhMREyYVFSZPNS01T09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT0//wAARCAAwAEADASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwChRSUVxeyPR5xaKFVnYKgLMxwABkk10dn4aQwhryVw5GdkePl/HnP+etHshOpY5yiunuvDUDKxtZXR8kgPyv09fx5rmpopIJmimQo6nBBo9kCqXG0UlFHsh84lFJRXo+yOTnNrwtEsmpNIwB8uMlfm5BPHTvxmuurhtEvksNQWSX/VspRzjJAPf8wK7dWV1DIwZWGQQcgispx5WF7jq5rxbEoa2mAG4goTu5IHI4/E/wCcV0tcd4j1CO8u0jgYNHCCNw7k9ceo4H60oR5mF7GTRSUVt7IOcbRSZozXoeyOPnFq5a6pe2abLe4ZU/ukBgPpnp1qlmjNDop7j9oaF1rN/dKySTkRsT8qAKMenHJH1qhSZozQqKWyD2gtFJmjNHshc5//2Q==")


def fake_jpeg(seed: int) -> bytes:
    try:
        import cv2
        import numpy as np
        img = np.zeros((240, 320, 3), np.uint8)
        for y in range(240):
            img[y, :, :] = (50 + y // 3 + seed * 20, 90, 170 - y // 3)
        cv2.circle(img, (160, 105), 55, (205, 215, 235), -1)
        cv2.putText(img, "FAILED LOGIN" if seed else "SUCCESSFUL LOGIN", (20, 225),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 1, cv2.LINE_AA)
        ok, buf = cv2.imencode(".jpg", img)
        if ok:
            return buf.tobytes()
    except Exception:  # noqa: BLE001 - cv2 is optional in dev
        pass
    return _FALLBACK_JPEG


class FakeActivity:
    def __init__(self) -> None:
        now = int(time.time())
        try:
            user = pwd.getpwuid(os.getuid()).pw_name
        except KeyError:
            user = "user"
        self.snapshots = {"20260101T000001.jpg": fake_jpeg(1), "20260101T000002.jpg": fake_jpeg(0)}
        self.attempts = [
            (now - 120, user, "lock", "success", "20260101T000002.jpg"),
            (now - 3600, "", "login", "failure", "20260101T000001.jpg"),
            (now - 7200, user, "sudo", "success", ""),
            (now - 9000, user, "lock", "skipped-by-policy", ""),
            (now - 86400 - 600, user, "polkit", "failure", ""),
            (now - 86400 - 4000, user, "login", "skipped-by-policy", ""),
            (now - 2 * 86400, user, "sudo", "error", ""),
            (now - 3 * 86400, user, "lock", "success", ""),
        ]

    def list_attempts(self, limit: int):
        return list(self.attempts[:max(0, min(int(limit), MAX_LIMIT))])
        yield  # pragma: no cover

    def get_snapshot(self, snapshot_id: str):
        if snapshot_id not in self.snapshots:
            raise invalid_args("No such snapshot")
        return self.snapshots[snapshot_id]
        yield  # pragma: no cover

    def clear(self):
        self.snapshots.clear()
        self.attempts = []
        return None
        yield  # pragma: no cover
