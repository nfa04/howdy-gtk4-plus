import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SERVICE = os.path.join(HERE, "..")
sys.path.insert(0, SERVICE)

from howdy_service import lockwatch, policy  # noqa: E402

GATE_IN = os.path.join(SERVICE, "gate", "howdy-gate.in")
REGEN = os.path.join(SERVICE, "data", "authselect", "regen-profile.sh")
NOW = 1_000_000.0
BOOT = "boot-1"


def pol(**kw):
    p = policy.defaults()
    p.update(kw)
    return p


def st(**kw):
    s = {"boot_id": BOOT, "had_session": True, "locked": False, "locked_since": 0}
    s.update(kw)
    return s


class Decide(unittest.TestCase):
    def test_table(self):
        locked = lambda ago: st(locked=True, locked_since=NOW - ago)
        cases = [
            (pol(), locked(60), "lock", True, "ok"),
            (pol(allow_lock_screen=False), locked(60), "lock", False, "place-disabled"),
            (pol(), st(), "login", False, "place-disabled"),  # login off by default
            (pol(allow_login_screen=True), st(), "login", True, "ok"),
            (pol(allow_login_screen=True), {}, "login", False, "after-boot"),
            (pol(allow_login_screen=True, require_password_after_boot=False), {}, "login", True, "ok"),
            (pol(), {}, "sudo", False, "after-boot"),
            (pol(), st(), "sudo", True, "ok"),
            (pol(allow_sudo=False), st(), "sudo", False, "place-disabled"),
            (pol(allow_polkit=False), st(), "polkit", False, "place-disabled"),
            (pol(allow_other=False), st(), "other", False, "place-disabled"),
            (pol(), st(), "polkit", True, "ok"),
            (pol(), locked(3600), "lock", True, "ok"),                 # boundary: exactly the window
            (pol(), locked(3601), "lock", False, "window-expired"),
            (pol(face_window_minutes=0), locked(10 ** 7), "lock", True, "ok"),
            (pol(face_window_minutes=15), locked(901), "lock", False, "window-expired"),
            (pol(), st(locked=True, locked_since=0), "lock", False, "window-expired"),
            (pol(), st(locked=True, locked_since=NOW - 99999), "sudo", True, "ok"),  # window is lock-only
            (pol(), None, "lock", False, "error"),
            (pol(), st(), "bogus", False, "place-disabled"),
            (pol(face_window_minutes="x"), locked(1), "lock", False, "error"),
            (pol(), {}, "lock", False, "after-boot"),
        ]
        for p, s, place, allow, reason in cases:
            self.assertEqual(policy.decide(p, s, place, NOW), (allow, reason), (p, s, place))

    def test_place_mapping(self):
        self.assertEqual(policy.place_for("gdm-password", st(locked=True)), "lock")
        self.assertEqual(policy.place_for("gdm-password", st()), "login")
        self.assertEqual(policy.place_for("gdm-password", {}), "login")
        self.assertEqual(policy.place_for("gdm-password", None), "login")
        self.assertEqual(policy.place_for("sudo", st()), "sudo")
        self.assertEqual(policy.place_for("sudo-i", st()), "sudo")
        self.assertEqual(policy.place_for("polkit-1", st()), "polkit")
        for other in ("su", "su-l", "run0", "gdm-fingerprint", ""):
            self.assertEqual(policy.place_for(other, st()), "other")


class StateFile(unittest.TestCase):
    def test_load(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "1000.json")
            self.assertEqual(policy.load_state(path, BOOT), {})  # missing
            with open(path, "w") as fh:
                json.dump(st(), fh)
            self.assertEqual(policy.load_state(path, BOOT)["had_session"], True)
            self.assertEqual(policy.load_state(path, "other-boot"), {})  # stale
            self.assertEqual(policy.load_state(path, ""), {})
            with open(path, "w") as fh:
                fh.write("{not json")
            with self.assertRaises(policy.PolicyError):
                policy.load_state(path, BOOT)
            with open(path, "w") as fh:
                fh.write("[1]")
            with self.assertRaises(policy.PolicyError):
                policy.load_state(path, BOOT)


class PolicyFile(unittest.TestCase):
    def test_validation(self):
        ok = policy.validate_changes({"face_window_minutes": 0, "allow_sudo": False})
        self.assertEqual(ok, {"face_window_minutes": 0, "allow_sudo": False})
        for bad in ({"nope": True}, {"allow_sudo": 1}, {"face_window_minutes": True},
                    {"face_window_minutes": 1441}, {"face_window_minutes": -1}, {"face_window_minutes": "5"}):
            with self.assertRaises(policy.PolicyError, msg=bad):
                policy.validate_changes(bad)

    def test_roundtrip_and_atomic_apply(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "etc", "policy.ini")
            self.assertEqual(policy.load_policy(path), policy.defaults())
            policy.apply_changes({"face_window_minutes": 30, "allow_login_screen": True}, path)
            p = policy.load_policy(path, strict=True)
            self.assertEqual(p["face_window_minutes"], 30)
            self.assertTrue(p["allow_login_screen"])
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o644)
            with self.assertRaises(policy.PolicyError):
                policy.apply_changes({"face_window_minutes": 99999}, path)
            self.assertEqual(policy.load_policy(path)["face_window_minutes"], 30)
            self.assertEqual([n for n in os.listdir(os.path.dirname(path))], ["policy.ini"])

    def test_corrupt(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "policy.ini")
            with open(path, "w") as fh:
                fh.write("[policy]\nface_window_minutes = lots\nallow_sudo = false\n")
            self.assertEqual(policy.load_policy(path)["face_window_minutes"], 60)  # lenient
            self.assertFalse(policy.load_policy(path)["allow_sudo"])
            with self.assertRaises(policy.PolicyError):
                policy.load_policy(path, strict=True)
            with open(path, "w") as fh:
                fh.write("garbage without section")
            with self.assertRaises(policy.PolicyError):
                policy.load_policy(path, strict=True)


class Lockwatch(unittest.TestCase):
    def test_tracker(self):
        t = lockwatch.Tracker(BOOT)
        self.assertFalse(t.state_for(1000)["had_session"])
        self.assertEqual(t.add_session("/s1", 1000, "greeter", False, 5), set())
        self.assertFalse(t.state_for(1000)["had_session"])
        self.assertEqual(t.add_session("/s1", 1000, "user", False, 5), {1000})
        s = t.state_for(1000)
        self.assertEqual((s["had_session"], s["locked"], s["locked_since"], s["boot_id"]), (True, False, 0, BOOT))
        t.add_session("/s2", 1000, "user", False, 6)
        self.assertEqual(t.set_locked("/s1", True, 100), {1000})
        self.assertEqual(t.set_locked("/s1", True, 200), set())  # no change
        t.set_locked("/s2", True, 150)
        s = t.state_for(1000)
        self.assertTrue(s["locked"])
        self.assertEqual(s["locked_since"], 100)  # earliest of the locked sessions
        t.set_locked("/s1", False, 300)
        self.assertEqual(t.state_for(1000)["locked_since"], 150)
        t.set_locked("/s2", False, 310)
        self.assertFalse(t.state_for(1000)["locked"])
        # marker survives the last session ending, other users untouched
        self.assertEqual(t.remove_session("/s1"), {1000})
        t.remove_session("/s2")
        self.assertTrue(t.state_for(1000)["had_session"])
        self.assertFalse(t.state_for(1001)["had_session"])
        self.assertEqual(t.remove_session("/nope"), set())

    def test_startup_locked_uses_prior_or_now(self):
        t = lockwatch.Tracker(BOOT, {1000: 42.0})
        t.add_session("/s1", 1000, "user", True, 500)
        t.add_session("/s9", 1001, "user", True, 500)
        self.assertEqual(t.state_for(1000)["locked_since"], 42.0)
        self.assertEqual(t.state_for(1001)["locked_since"], 500)

    def test_write_and_prior(self):
        with tempfile.TemporaryDirectory() as d:
            sd = os.path.join(d, "state")
            t = lockwatch.Tracker(BOOT)
            t.add_session("/s1", 1000, "user", True, 77.5)
            lockwatch.flush(t, sd, {1000})
            path = os.path.join(sd, "1000.json")
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o644)
            self.assertEqual(stat.S_IMODE(os.stat(sd).st_mode), 0o755)
            self.assertEqual(os.listdir(sd), ["1000.json"])
            with open(path) as fh:
                self.assertEqual(json.load(fh), {"boot_id": BOOT, "had_session": True, "locked": True, "locked_since": 77.5})
            self.assertEqual(lockwatch.read_prior(sd, BOOT), {1000: 77.5})
            self.assertEqual(lockwatch.read_prior(sd, "other"), {})


class StateDescription(unittest.TestCase):
    def test_describe(self):
        from howdy_service import policy_state as ps
        d = lambda *a: {k: v.unpack() for k, v in ps.describe_state(*a).items()}
        r = d(pol(), st(locked=True, locked_since=NOW - 60), True, NOW)
        self.assertEqual((r["face_allowed"], r["reason"], r["window_ends"]), (True, "ok", NOW - 60 + 3600))
        self.assertEqual(d(pol(), st(), True, NOW)["reason"], "not-locked")
        self.assertEqual(d(pol(), {}, True, NOW)["reason"], "after-boot")
        self.assertEqual(d(pol(), st(), False, NOW)["reason"], "gate-missing")
        self.assertEqual(d(pol(), None, True, NOW)["reason"], "error")
        self.assertEqual(d(pol(), st(locked=True, locked_since=NOW - 7200), True, NOW)["reason"], "window-expired")
        self.assertEqual(d(pol(face_window_minutes=0), st(locked=True, locked_since=1), True, NOW)["window_ends"], 0)

    def test_gate_installed(self):
        from howdy_service import policy_state as ps
        with tempfile.TemporaryDirectory() as d:
            gate = os.path.join(d, "howdy-gate")
            pam = os.path.join(d, "pam")
            os.mkdir(pam)
            self.assertFalse(ps.gate_installed((gate,), (pam,)))
            with open(gate, "w") as fh:
                fh.write("#!/bin/sh\n")
            os.chmod(gate, 0o755)
            self.assertTrue(ps.gate_installed((gate,), (pam,)))  # face not wired at all
            with open(os.path.join(pam, "system-auth"), "w") as fh:
                fh.write("auth sufficient pam_howdy.so\n")
            self.assertFalse(ps.gate_installed((gate,), (pam,)))
            with open(os.path.join(pam, "system-auth"), "w") as fh:
                fh.write("auth [success=ignore default=1] pam_exec.so quiet /usr/libexec/howdy-gate\nauth sufficient pam_howdy.so\n")
            self.assertTrue(ps.gate_installed((gate,), (pam,)))


@unittest.skipIf(os.geteuid() == 0, "test-root override is disabled for root by design")
class GateEndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.user = __import__("pwd").getpwuid(os.getuid()).pw_name
        self.uid = os.getuid()
        # render the template the way meson does
        self.gate = os.path.join(self.root, "howdy-gate")
        with open(GATE_IN) as fh:
            text = fh.read().replace("@lib_dir@", os.path.abspath(SERVICE))
        with open(self.gate, "w") as fh:
            fh.write(text)
        os.chmod(self.gate, 0o755)
        # fake /proc boot id
        self.boot = os.path.join(self.root, "proc/sys/kernel/random")
        os.makedirs(self.boot)
        with open(os.path.join(self.boot, "boot_id"), "w") as fh:
            fh.write(BOOT + "\n")

    def tearDown(self):
        self.tmp.cleanup()

    def put_state(self, **kw):
        d = os.path.join(self.root, "run/howdy-gtk/state")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "%d.json" % self.uid), "w") as fh:
            json.dump(st(**kw), fh)

    def put_policy(self, text):
        d = os.path.join(self.root, "etc/howdy-gtk")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "policy.ini"), "w") as fh:
            fh.write(text)

    def run_gate(self, service="sudo", ptype="auth", test_root=True):
        env = {"PAM_USER": self.user, "PAM_SERVICE": service, "PAM_TYPE": ptype}
        if test_root:
            env["HOWDY_GATE_TEST_ROOT"] = self.root
        return subprocess.run(["/usr/bin/python3", "-I", "-S", self.gate], env=env, capture_output=True, timeout=10).returncode

    def log(self):
        with open(os.path.join(self.root, "var/log/howdy-gtk/gate.jsonl")) as fh:
            return [json.loads(l) for l in fh]

    def test_allow_and_log(self):
        self.put_state()
        self.assertEqual(self.run_gate("sudo"), 0)
        entry = self.log()[-1]
        self.assertEqual((entry["user"], entry["service"], entry["place"], entry["decision"], entry["reason"]),
                         (self.user, "sudo", "sudo", "allow", "ok"))
        self.assertIsInstance(entry["t"], float)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.root, "var/log/howdy-gtk")).st_mode), 0o700)

    def test_denials(self):
        self.assertEqual(self.run_gate("sudo"), 1)  # no state: after boot
        self.assertEqual(self.log()[-1]["reason"], "after-boot")
        self.put_state()
        self.put_policy("[policy]\nallow_sudo = false\n")
        self.assertEqual(self.run_gate("sudo"), 1)
        self.assertEqual(self.log()[-1]["reason"], "place-disabled")
        self.put_policy("")
        import time
        self.put_state(locked=True, locked_since=time.time() - 7200)
        self.assertEqual(self.run_gate("gdm-password"), 1)
        last = self.log()[-1]
        self.assertEqual((last["place"], last["reason"]), ("lock", "window-expired"))
        self.put_state(locked=True, locked_since=time.time() - 60)
        self.assertEqual(self.run_gate("gdm-password"), 0)
        self.assertEqual(self.run_gate("polkit-1"), 0)
        self.assertEqual(self.run_gate("su"), 0)

    def test_fail_closed(self):
        self.put_state()
        self.put_policy("[policy\nbroken")
        self.assertEqual(self.run_gate("sudo"), 1)
        self.assertEqual(self.log()[-1]["reason"], "error")
        self.put_policy("")
        path = os.path.join(self.root, "run/howdy-gtk/state/%d.json" % self.uid)
        with open(path, "w") as fh:
            fh.write("corrupt")
        self.assertEqual(self.run_gate("sudo"), 1)
        env = {"PAM_USER": "no-such-user-xyz", "PAM_SERVICE": "sudo", "PAM_TYPE": "auth", "HOWDY_GATE_TEST_ROOT": self.root}
        rc = subprocess.run(["/usr/bin/python3", "-I", "-S", self.gate], env=env, capture_output=True).returncode
        self.assertEqual(rc, 1)

    def test_stale_boot_and_non_auth(self):
        self.put_state(boot_id="old")
        self.assertEqual(self.run_gate("sudo"), 1)
        self.assertEqual(self.run_gate("sudo", ptype="account"), 0)
        self.assertEqual(self.run_gate("sudo", ptype="session"), 0)

    def test_env_override_ignored_without_test_root(self):
        self.put_state()
        # without HOWDY_GATE_TEST_ROOT the real /etc,/run paths are used (not the temp tree)
        self.run_gate("sudo", test_root=False)
        self.assertFalse(os.path.exists(os.path.join(self.root, "var/log/howdy-gtk/gate.jsonl")))

    def test_log_failure_and_rotation(self):
        self.put_state()
        logdir = os.path.join(self.root, "var/log/howdy-gtk")
        os.makedirs(logdir)
        with open(os.path.join(logdir, "gate.jsonl"), "w") as fh:
            fh.write("x" * (1048576 + 10))
        self.assertEqual(self.run_gate("sudo"), 0)
        self.assertTrue(os.path.exists(os.path.join(logdir, "gate.jsonl.1")))
        self.assertEqual(len(self.log()), 1)
        os.chmod(logdir, 0o500)  # unwritable log dir must not change the decision
        try:
            self.assertEqual(self.run_gate("sudo"), 0)
        finally:
            os.chmod(logdir, 0o700)


@unittest.skipUnless(os.path.isdir("/usr/share/authselect/default/local"), "authselect default profiles not installed")
class RegenGate(unittest.TestCase):
    def test_gate_line_before_howdy(self):
        with tempfile.TemporaryDirectory() as root:
            def run():
                subprocess.run(["sh", REGEN, "--root", root, "--gate", "/usr/libexec/howdy-gate"], check=True, capture_output=True)
            run()
            snap = {}
            for name in ("system-auth", "password-auth"):
                with open(os.path.join(root, "etc/authselect/custom/howdy", name)) as fh:
                    snap[name] = fh.read()
            run()
            for name, text in snap.items():
                with open(os.path.join(root, "etc/authselect/custom/howdy", name)) as fh:
                    self.assertEqual(fh.read(), text)
                lines = text.splitlines()
                i = [n for n, l in enumerate(lines) if "pam_howdy.so" in l]
                self.assertEqual(len(i), 1)
                gate = lines[i[0] - 1]
                self.assertIn("[success=ignore default=1]", gate)
                self.assertIn("pam_exec.so quiet /usr/libexec/howdy-gate", gate)
                self.assertIn('{include if "with-howdy" and not "with-pam-u2f-2fa"}', gate)
                self.assertEqual(sum(1 for l in lines if "howdy-gate" in l), 1)

    def test_bad_gate_path(self):
        for bad in ("relative/path", "/x;rm", "/a b"):
            r = subprocess.run(["sh", REGEN, "--gate", bad], capture_output=True)
            self.assertEqual(r.returncode, 2, bad)


if __name__ == "__main__":
    unittest.main()
