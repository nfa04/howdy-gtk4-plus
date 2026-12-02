#!/usr/bin/env python3
"""In-memory fake of org.howdy.FaceUnlock1 on the SESSION bus, for developing the GUI."""
import os
import sys
import time

import gi
from gi.repository import Gio, GLib

HERE = os.path.dirname(os.path.abspath(__file__))
XML = os.path.join(HERE, "..", "..", "data", "org.howdy.FaceUnlock1.xml")
CALLER = GLib.get_user_name()

TEST_RESULTS = [
    ("match", ""), ("no-match", ""), ("no-models", ""), ("too-dark", ""),
    ("aborted", "Aborted: lid closed"), ("error", "Traceback (most recent call last):\n  File \"compare.py\", line 1\nRuntimeError: camera busy"),
]
state = {
    "test_calls": 0,
    "models": {CALLER: []} if "--no-models" in sys.argv else {CALLER: [(0, "2026-01-01 12:00:00", "Initial model")], "alice": []},
    "next_id": 1,
    "config": {
        "disabled": "false", "certainty": "3.5", "timeout": "4", "dark_threshold": "60",
        "abort_if_ssh": "true", "abort_if_lid_closed": "true",
        "device_path": "/dev/v4l/by-path/pci-0000:00:14.0-usb-0:5:1.0-video-index0", "detection_notice": "false",
    },
    "pam": False,
    "liveness": (False, 5),
    "emitter_tool": next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--emitter=")), "installed"),
}
CAMERAS = [
    ("/dev/v4l/by-path/pci-0000:00:14.0-usb-0:5:1.0-video-index0", "Integrated Camera", False),
    ("/dev/v4l/by-path/pci-0000:00:14.0-usb-0:5:1.0-video-index2", "Integrated IR Camera", True),
]


def status():
    return {
        "howdy_version": GLib.Variant("s", "3.0.0-fake"),
        "pam_backend": GLib.Variant("s", "authselect"),
        "pam_enabled": GLib.Variant("b", state["pam"]),
        "pam_manageable": GLib.Variant("b", True),
        "pam_blocked_reason": GLib.Variant("s", ""),
        "dlib_data_present": GLib.Variant("b", True),
        "device_path": GLib.Variant("s", state["config"]["device_path"]),
        "howdy_disabled": GLib.Variant("b", state["config"]["disabled"] == "true"),
        "caller": GLib.Variant("s", CALLER),
        "device_realpath": GLib.Variant("s", "/dev/video2"),
        "recording_plugin": GLib.Variant("s", "opencv"),
        "max_height": GLib.Variant("i", 320),
        "frame_width": GLib.Variant("i", -1),
        "frame_height": GLib.Variant("i", -1),
        "ir_emitter_tool": GLib.Variant("s", state["emitter_tool"]),
        "liveness_enabled": GLib.Variant("b", state["liveness"][0]),
        "liveness_timeout_s": GLib.Variant("u", state["liveness"][1]),
    }


def on_call(conn, sender, path, iface, method, params, inv):
    args = params.unpack()
    emit = lambda what: conn.emit_signal(None, path, iface, "Changed", GLib.Variant("(s)", (what,)))
    user = lambda u: u or CALLER

    def ret(fmt=None, val=None):
        inv.return_value(GLib.Variant(fmt, val) if fmt else None)

    if method == "GetStatus":
        ret("(a{sv})", (status(),))
    elif method == "ListUsers":
        ret("(as)", (sorted(state["models"]),))
    elif method == "ListModels":
        ret("(a(uss))", (state["models"].get(user(args[0]), []),))
    elif method == "AddModel":
        u, label = user(args[0]), args[1]
        def finish():
            mid = state["next_id"]
            state["next_id"] += 1
            state["models"].setdefault(u, []).append((mid, time.strftime("%Y-%m-%d %H:%M:%S"), label))
            ret("(u)", (mid,))
            emit("models")
            return False
        GLib.timeout_add(2000, finish)
    elif method == "RemoveModel":
        u = user(args[0])
        state["models"][u] = [m for m in state["models"].get(u, []) if m[0] != args[1]]
        ret(); emit("models")
    elif method == "ClearModels":
        state["models"][user(args[0])] = []
        ret(); emit("models")
    elif method == "ListCameras":
        GLib.timeout_add(1500 if args[0] else 0, lambda: (ret("(a(ssb))", ([(p, n, i and args[0]) for p, n, i in CAMERAS],)), False)[1])
    elif method == "GetConfig":
        ret("(a{ss})", (state["config"],))
    elif method == "SetConfig":
        bad = [k for k in args[0] if k not in state["config"]]
        if bad:
            inv.return_dbus_error("org.howdy.FaceUnlock1.Error.InvalidArgs", "unknown key " + bad[0])
            return
        state["config"].update(args[0])
        ret(); emit("config")
    elif method == "SetPamEnabled":
        state["pam"] = args[0]
        ret(); emit("pam")
    elif method == "TestRecognition":
        result = TEST_RESULTS[state["test_calls"] % len(TEST_RESULTS)]
        state["test_calls"] += 1
        GLib.timeout_add(2000, lambda: (ret("(ss)", result), False)[1])
    elif method == "RenameModel":
        u = user(args[0])
        models = state["models"].get(u, [])
        if not any(m[0] == args[1] for m in models):
            inv.return_dbus_error("org.howdy.FaceUnlock1.Error.InvalidArgs", "No model with id %d" % args[1])
            return
        label = args[2].replace(",", "").strip()[:24]
        if not label:
            inv.return_dbus_error("org.howdy.FaceUnlock1.Error.InvalidArgs", "Label must not be empty")
            return
        state["models"][u] = [(m[0], m[1], label) if m[0] == args[1] else m for m in models]
        ret(); emit("models")
    elif method == "CheckCamera":
        path = args[0] or state["config"]["device_path"]
        ir = path.endswith("index2")
        report = {"mean_brightness": GLib.Variant("d", 11.5 if ir else 96.0),
                  "dark_frame_ratio": GLib.Variant("d", 0.93 if ir else 0.0),
                  "is_ir": GLib.Variant("b", ir), "frames": GLib.Variant("i", 24)}
        GLib.timeout_add(1200, lambda: (ret("(a{sv})", (report,)), False)[1])
    elif method == "SetLiveness":
        if not 3 <= args[1] <= 15:
            inv.return_dbus_error("org.howdy.FaceUnlock1.Error.InvalidArgs", "timeout_s must be between 3 and 15")
            return
        state["liveness"] = (args[0], args[1])
        ret(); emit("config")
    elif method == "Verify":
        GLib.timeout_add(1000, lambda: (ret("(b)", (True,)), False)[1])


def on_bus(conn, name):
    info = Gio.DBusNodeInfo.new_for_xml(open(XML).read())
    conn.register_object("/org/howdy/FaceUnlock1", info.interfaces[0], on_call, None, None)


Gio.bus_own_name(Gio.BusType.SESSION, "org.howdy.FaceUnlock1", Gio.BusNameOwnerFlags.NONE, on_bus, None, lambda *a: sys.exit("name lost"))
print("fake service running", flush=True)
GLib.MainLoop().run()
