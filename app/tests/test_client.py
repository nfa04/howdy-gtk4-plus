#!/usr/bin/env python3
"""Headless client test against fake_service.py (run it first, with HOWDY_GTK_SESSION_BUS=1)."""
import os
import sys

os.environ["HOWDY_GTK_SESSION_BUS"] = "1"
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

from gi.repository import GLib

from client import Client

loop = GLib.MainLoop()
c = Client()
results = {}
steps = []


def step(name, fn):
    steps.append((name, fn))


def run_next(*_a):
    if not steps:
        loop.quit()
        return
    name, fn = steps.pop(0)
    def cb(res, err):
        results[name] = (res, err)
        print(f"{name}: {res!r} err={err}")
        run_next()
    fn(cb)


me = GLib.get_user_name()
step("status", c.get_status)
step("users", c.list_users)
step("models0", lambda cb: c.list_models("", cb))
step("add", lambda cb: c.add_model("", "test", cb))
step("models1", lambda cb: c.list_models("", cb))
step("remove", lambda cb: c.remove_model("", 1, cb))
step("models2", lambda cb: c.list_models("", cb))
step("cams", lambda cb: c.list_cameras(True, cb))
step("setcfg", lambda cb: c.set_config({"certainty": "2.2"}, cb))
step("badcfg", lambda cb: c.set_config({"nope": "1"}, cb))
step("getcfg", c.get_config)
step("pam", lambda cb: c.set_pam_enabled(True, cb))
step("verify", c.verify)
step("pol0", c.get_policy)
step("pol_set", lambda cb: c.set_policy({"face_window_minutes": 30, "allow_sudo": False}, cb))
step("pol_bad", lambda cb: c.set_policy({"face_window_minutes": 5000}, cb))
step("pol_badkey", lambda cb: c.set_policy({"nope": True}, cb))
step("pol1", c.get_policy)
step("polstate", c.get_policy_state)

step("attempts", lambda cb: c.list_attempts(100, cb))
step("snap", lambda cb: c.get_snapshot("20260101T000001.jpg", cb))
step("badsnap", lambda cb: c.get_snapshot("../x", cb))
step("save", lambda cb: c.set_config({"save_failed": "true"}, cb))
step("status2", c.get_status)
step("clear", c.clear_activity)
step("attempts2", lambda cb: c.list_attempts(100, cb))

step("rename", lambda cb: c.rename_model("", 0, "Glasses, on", cb))
step("rename_models", lambda cb: c.list_models("", cb))
step("rename_bad", lambda cb: c.rename_model("", 999, "x", cb))
step("camera_rgb", lambda cb: c.check_camera("/dev/video0", cb))
step("camera_ir", lambda cb: c.check_camera("/dev/v4l/by-path/x-video-index2", cb))
step("live_on", lambda cb: c.set_liveness(True, 9, cb))
step("live_bad", lambda cb: c.set_liveness(True, 2, cb))
step("status3", c.get_status)
for i in range(6):
    step(f"test{i}", lambda cb: c.test_recognition("", cb))
GLib.timeout_add(100, lambda: (run_next(), False)[1])
GLib.timeout_add(60000, loop.quit)
loop.run()

r = lambda k: results[k][0]
assert results["status"][1] is None and r("status")["caller"] == me
assert me in r("users")
assert len(r("models1")) == len(r("models0")) + 1 and len(r("models2")) == len(r("models0"))
assert any(cam[2] for cam in r("cams"))
assert results["badcfg"][1] and "unknown key" in results["badcfg"][1]
assert r("getcfg")["certainty"] == "2.2"
assert r("verify") is True
assert [r(f"test{i}")[0] for i in range(6)] == ["match", "no-match", "no-models", "too-dark", "aborted", "error"]
assert r("test4")[1] and results["test0"][1] is None
for k in ("device_realpath", "recording_plugin", "max_height", "frame_width", "frame_height"):
    assert k in r("status"), k
assert r("pol0")["require_password_after_boot"] is True and r("pol0")["face_window_minutes"] == 60
assert results["pol_set"][1] is None
assert results["pol_bad"][1] and results["pol_badkey"][1]
assert r("pol1")["face_window_minutes"] == 30 and r("pol1")["allow_sudo"] is False
assert r("polstate")["face_allowed"] is True and r("polstate")["reason"] == "ok"

assert len(r("attempts")) >= 5 and len(r("attempts")[0]) == 5
snap = r("snap")
assert snap.get_data()[:2] == b"\xff\xd8", snap
assert results["badsnap"][1]
assert results["save"][1] is None and r("status2")["snapshots_failed"] is True
assert r("attempts2") == []

assert results["rename"][1] is None and any(m[2] == "Glasses on" for m in r("rename_models"))
assert results["rename_bad"][1] and "No model" in results["rename_bad"][1]
assert r("camera_rgb")["is_ir"] is False and r("camera_rgb")["dark_frame_ratio"] == 0.0
assert r("camera_ir")["is_ir"] is True and r("camera_ir")["dark_frame_ratio"] > 0.8 and r("camera_ir")["frames"] == 24
assert results["live_on"][1] is None and results["live_bad"][1]
assert r("status3")["liveness_enabled"] is True and r("status3")["liveness_timeout_s"] == 9
assert r("status3")["ir_emitter_tool"] in ("missing", "installed", "configured")
print("OK")
