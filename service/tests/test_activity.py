import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from howdy_service import activity  # noqa: E402
from howdy_service.errors import INVALID_ARGS, ServiceError  # noqa: E402

T0 = 1796155313.0


def sysmsg(service, message, t=T0, **extra):
    entry = {"SYSLOG_IDENTIFIER": service.split("-")[0], "MESSAGE": "pam_howdy(%s:auth): %s" % (service, message),
             "__REALTIME_TIMESTAMP": str(int(t * 1e6)), "_UID": "0", "PRIORITY": "6"}
    entry.update(extra)
    return json.dumps(entry)


def audit(exe, user="noel", t=T0, res="success", grantors="pam_howdy"):
    msg = ("USER_AUTH pid=316414 uid=1000 auid=1000 ses=3 subj=unconfined_u:unconfined_r:unconfined_t:s0 "
           "msg='op=PAM:authentication grantors=%s acct=\"%s\" exe=\"%s\" hostname=fedora addr=? "
           "terminal=/dev/pts/4 res=%s'" % (grantors, user, exe, res))
    return json.dumps({"_TRANSPORT": "audit", "SYSLOG_IDENTIFIER": "audit", "_AUDIT_TYPE_NAME": "USER_AUTH",
                       "MESSAGE": msg, "__REALTIME_TIMESTAMP": str(int(t * 1e6))})


class JournalParsing(unittest.TestCase):
    def test_syslog_messages(self):
        text = "\n".join([
            sysmsg("sudo", "Login approved", T0),
            sysmsg("gdm-password", "Failure, timeout reached", T0 + 1),
            sysmsg("polkit-1", "Failure, image too dark", T0 + 2),
            sysmsg("sudo", "Skipped authentication, SSH session detected", T0 + 3),
            sysmsg("sudo", "Failure, unknown error 12", T0 + 4),
        ])
        got = activity.parse_journal(text)
        self.assertEqual([(g["service"], g["result"]) for g in got],
                         [("sudo", "success"), ("gdm-password", "failure"), ("polkit-1", "error"),
                          ("sudo", "error")])
        self.assertAlmostEqual(got[0]["t"], T0, places=3)

    def test_noise_and_bad_lines(self):
        text = "\n".join([
            "-- Boot abc --", "", "{not json", "[1,2]", "{}",
            json.dumps({"MESSAGE": "unrelated", "__REALTIME_TIMESTAMP": "1"}),
            json.dumps({"MESSAGE": "pam_howdy(sudo:auth): Login approved", "__REALTIME_TIMESTAMP": "x"}),
            json.dumps({"MESSAGE": "pam_howdy(sudo:session): Login approved", "__REALTIME_TIMESTAMP": "5"}),
            json.dumps({"MESSAGE": 17, "__REALTIME_TIMESTAMP": "5"}),
            sysmsg("sudo", "Login approved"),
        ])
        self.assertEqual(len(activity.parse_journal(text)), 1)

    def test_byte_array_message(self):
        msg = list(b"pam_howdy(sudo:auth): Login approved")
        e = {"MESSAGE": msg, "__REALTIME_TIMESTAMP": "1000000"}
        self.assertEqual(activity.parse_journal_entry(e)["result"], "success")

    def test_audit_success_only(self):
        got = activity.parse_journal("\n".join([
            audit("/usr/bin/sudo"), audit("/usr/bin/sudo", res="failed"),
            audit("/usr/bin/sudo", grantors="pam_unix"),
            audit("/usr/libexec/gdm-session-worker", user="alice"),
        ]))
        self.assertEqual([(g["service"], g["user"], g["source"]) for g in got],
                         [("sudo", "noel", "audit"), ("gdm-password", "alice", "audit")])

    def test_service_places(self):
        p = activity.place_for_service
        self.assertEqual([p("gdm-password"), p("sudo-i"), p("sudo"), p("polkit-1"), p("su"), p("")],
                         ["login", "sudo", "sudo", "polkit", "other", "other"])


class GateParsing(unittest.TestCase):
    def test_lines(self):
        text = "\n".join([
            json.dumps({"t": 5.5, "user": "a", "service": "sudo", "place": "sudo", "decision": "deny", "reason": "after-boot"}),
            "garbage", "", "[]", json.dumps({"t": "x", "decision": "deny"}),
            json.dumps({"t": 6, "decision": "maybe"}),
            json.dumps({"t": 7, "user": 3, "place": "mars", "decision": "allow"}),
        ])
        got = activity.parse_gate_log(text)
        self.assertEqual(len(got), 2)
        self.assertEqual(got[0]["reason"], "after-boot")
        self.assertEqual((got[1]["user"], got[1]["place"]), ("", "other"))

    def test_read_with_rotation_and_symlink(self):
        with tempfile.TemporaryDirectory() as d:
            log = os.path.join(d, "gate.jsonl")

            def line(t):
                return json.dumps({"t": t, "user": "a", "place": "lock", "decision": "deny", "reason": "r"}) + "\n"
            open(log, "w").write(line(2) + "bad\n")
            open(log + ".1", "w").write(line(1))
            self.assertEqual(sorted(g["t"] for g in activity.read_gate(log)), [1, 2])
            other = os.path.join(d, "other")
            open(other, "w").write(line(9))
            os.unlink(log + ".1")
            os.symlink(other, log + ".1")
            self.assertEqual([g["t"] for g in activity.read_gate(log)], [2])
            self.assertEqual(activity.read_gate(os.path.join(d, "missing")), [])


class Merge(unittest.TestCase):
    def j(self, **kw):
        base = {"t": T0, "user": "noel", "service": "sudo", "result": "success", "source": "syslog"}
        base.update(kw)
        return base

    def test_order_limit_and_cap(self):
        journal = [self.j(t=T0 + i) for i in range(5)]
        got = activity.merge_attempts(journal, [], [], 3)
        self.assertEqual([g[0] for g in got], [int(T0) + 4, int(T0) + 3, int(T0) + 2])
        many = [self.j(t=T0 + i) for i in range(1200)]
        self.assertEqual(len(activity.merge_attempts(many, [], [], 5000)), 1000)

    def test_gate_deny_and_place(self):
        gate = [{"t": T0 + 100, "user": "noel", "service": "gdm-password", "place": "login",
                 "decision": "deny", "reason": "after-boot"},
                {"t": T0 + 1, "user": "noel", "service": "gdm-password", "place": "lock",
                 "decision": "allow", "reason": "ok"}]
        journal = [self.j(service="gdm-password")]
        got = activity.merge_attempts(journal, gate, [], 10)
        self.assertEqual([(g[2], g[3]) for g in got], [("login", "skipped-by-policy"), ("lock", "success")])
        self.assertEqual(activity.merge_attempts(journal, [], [], 10)[0][2], "login")

    def test_audit_dedupe_and_user_fill(self):
        journal = [self.j(user="", service="gdm-password"),
                   self.j(t=T0 + 1, source="audit", service="gdm-password", user="noel"),
                   self.j(t=T0 + 600, source="audit", service="sudo", user="noel")]
        got = activity.merge_attempts(journal, [], [], 10)
        self.assertEqual(len(got), 2)
        self.assertEqual(got[1][1], "noel")

    def test_snapshot_matching(self):
        journal = [self.j(t=T0, result="failure"), self.j(t=T0 + 3, result="failure"),
                   self.j(t=T0 + 500, result="error"), self.j(t=T0 + 900, result="success")]
        snaps = [(T0 + 1, "a.jpg"), (T0 + 4, "b.jpg"), (T0 + 500, "c.jpg"), (T0 + 950, "d.jpg")]
        got = {g[0]: g[4] for g in activity.merge_attempts(journal, [], snaps, 10)}
        self.assertEqual(got[int(T0)], "a.jpg")
        self.assertEqual(got[int(T0) + 3], "b.jpg")
        self.assertEqual(got[int(T0) + 500], "")
        self.assertEqual(got[int(T0) + 900], "")

    def test_snapshot_used_once(self):
        journal = [self.j(t=T0, result="failure"), self.j(t=T0 + 2, result="failure")]
        got = activity.merge_attempts(journal, [], [(T0 + 1, "a.jpg")], 10)
        self.assertEqual(sorted(g[4] for g in got), ["", "a.jpg"])


class Snapshots(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = os.path.join(self.tmp.name, "snaps")
        os.mkdir(self.d)
        with open(os.path.join(self.d, "20260101T120000.jpg"), "wb") as fh:
            fh.write(b"\xff\xd8jpegdata")
        self.secret = os.path.join(self.tmp.name, "secret.jpg")
        open(self.secret, "wb").write(b"secret")

    def tearDown(self):
        self.tmp.cleanup()

    def assertInvalid(self, sid):
        with self.assertRaises(ServiceError) as cm:
            activity.read_snapshot(sid, self.d)
        self.assertEqual(cm.exception.name, INVALID_ARGS)

    def test_ok_and_listing(self):
        self.assertEqual(activity.read_snapshot("20260101T120000.jpg", self.d), b"\xff\xd8jpegdata")
        listed = activity.list_snapshots(self.d)
        self.assertEqual([n for _t, n in listed], ["20260101T120000.jpg"])
        self.assertAlmostEqual(listed[0][0], 1767268800.0)

    def test_traversal(self):
        for bad in ("../secret.jpg", "/etc/passwd", "a/b.jpg", "..", ".", "", ".hidden.jpg",
                    "x.jpg\x00", "secret.png", "a" * 80 + ".jpg", "a b.jpg", "x.jpg/", "x.jpg\n"):
            self.assertInvalid(bad)
        self.assertInvalid(None)

    def test_missing_symlink_and_nonregular(self):
        self.assertInvalid("20260101T130000.jpg")
        os.symlink(self.secret, os.path.join(self.d, "link.jpg"))
        self.assertInvalid("link.jpg")
        os.mkdir(os.path.join(self.d, "dir.jpg"))
        self.assertInvalid("dir.jpg")
        os.mkfifo(os.path.join(self.d, "fifo.jpg"))
        self.assertInvalid("fifo.jpg")
        self.assertEqual(sorted(n for _t, n in activity.list_snapshots(self.d)), ["20260101T120000.jpg"])

    def test_size_cap(self):
        with open(os.path.join(self.d, "big.jpg"), "wb") as fh:
            fh.truncate(activity.MAX_SNAPSHOT_BYTES + 1)
        self.assertInvalid("big.jpg")


class ClearActivity(unittest.TestCase):
    def test_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            snaps = os.path.join(tmp, "snaps")
            os.mkdir(snaps)
            outside = os.path.join(tmp, "outside.txt")
            open(outside, "w").write("keep")
            for n in ("a.jpg", "b.jpg"):
                open(os.path.join(snaps, n), "wb").write(b"x")
            os.symlink(outside, os.path.join(snaps, "link.jpg"))
            os.mkdir(os.path.join(snaps, "sub"))
            open(os.path.join(snaps, "sub", "keep.jpg"), "w").write("x")
            gate = os.path.join(tmp, "gate.jsonl")
            open(gate, "w").write("line\n")
            gate_target = os.path.join(tmp, "target")
            open(gate_target, "w").write("keep me")
            os.symlink(gate_target, gate + ".1")

            self.assertEqual(activity.clear_activity(snaps, gate), 2)
            self.assertEqual(sorted(os.listdir(snaps)), ["link.jpg", "sub"])
            self.assertEqual(open(outside).read(), "keep")
            self.assertTrue(os.path.exists(os.path.join(snaps, "sub", "keep.jpg")))
            self.assertEqual(os.path.getsize(gate), 0)
            self.assertEqual(open(gate_target).read(), "keep me")

    def test_missing_paths(self):
        self.assertEqual(activity.clear_activity("/nonexistent/x", "/nonexistent/y"), 0)


class Fake(unittest.TestCase):
    def test_fake_jpeg(self):
        for seed in (0, 1):
            self.assertTrue(activity.fake_jpeg(seed).startswith(b"\xff\xd8"))
        self.assertTrue(activity._FALLBACK_JPEG.startswith(b"\xff\xd8"))


if __name__ == "__main__":
    unittest.main()
