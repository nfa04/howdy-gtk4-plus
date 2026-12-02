import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from howdy_service import caller, cameras, config, howdy_cli, pam_backends, status  # noqa: E402
from howdy_service.errors import INVALID_ARGS, ServiceError  # noqa: E402


class ListParsing(unittest.TestCase):
    def test_parse(self):
        out = "0,2026-01-01 12:00:00,Initial model\n1,2026-02-03 04:05:06,my label\nnoise line\n"
        self.assertEqual(howdy_cli.parse_list(out), [(0, "2026-01-01 12:00:00", "Initial model"),
                                                    (1, "2026-02-03 04:05:06", "my label")])

    def test_empty(self):
        self.assertEqual(howdy_cli.parse_list(""), [])

    def test_label_keeps_nothing_dangerous(self):
        self.assertEqual(howdy_cli.parse_list("3,2026-01-01 00:00:00,\n"), [(3, "2026-01-01 00:00:00", "")])


class LabelSanitize(unittest.TestCase):
    def test_commas_and_controls(self):
        self.assertEqual(howdy_cli.sanitize_label("a,b\nc\x00d\te"), "abcde")

    def test_truncate(self):
        self.assertEqual(len(howdy_cli.sanitize_label("x" * 100)), 24)

    def test_empty_rejected(self):
        for bad in ("", " ", ",,,", "\n\x01"):
            with self.assertRaises(ServiceError) as cm:
                howdy_cli.sanitize_label(bad)
            self.assertEqual(cm.exception.name, INVALID_ARGS)

    def test_leading_dash(self):
        self.assertEqual(howdy_cli.sanitize_label("--help"), "help")


class ConfigValidation(unittest.TestCase):
    def ok(self, key, value, expected=None):
        self.assertEqual(config.validate_value(key, value), expected or value)

    def bad(self, key, value):
        with self.assertRaises(ServiceError) as cm:
            config.validate_value(key, value)
        self.assertEqual(cm.exception.name, INVALID_ARGS)

    def test_bools(self):
        for key in config.BOOL_KEYS:
            self.ok(key, "true")
            self.ok(key, "false")
            self.bad(key, "True")
            self.bad(key, "yes")

    def test_certainty(self):
        self.ok("certainty", "3.5")
        self.ok("certainty", "3", "3.0")
        self.ok("certainty", "10", "10.0")
        for v in ("0.9", "10.1", "abc", "3.55", "-1", "1e1", ""):
            self.bad("certainty", v)

    def test_ints(self):
        self.ok("timeout", "1")
        self.ok("timeout", "60")
        self.ok("dark_threshold", "0")
        self.ok("dark_threshold", "100")
        for k, v in (("timeout", "0"), ("timeout", "61"), ("dark_threshold", "101"), ("timeout", "4.5"),
                     ("dark_threshold", "-1"), ("timeout", "")):
            self.bad(k, v)

    def test_newline_injection(self):
        for key, base in (("certainty", "3.5"), ("timeout", "4"), ("disabled", "false"),
                          ("device_path", "/dev/video0"), ("dark_threshold", "60")):
            for suffix in ("\nfoo = bar", "\r\nfoo = bar", " # x", "\x00", "\n"):
                self.bad(key, base + suffix)
                self.bad(key, suffix + base)
        self.bad("disabled", "false\n[core]\ncommand = rm")

    def test_unknown_key(self):
        self.bad("command", "true")
        self.bad("certainty\nx", "3")

    def test_device_path(self):
        self.bad("device_path", "/etc/passwd")
        self.bad("device_path", "/dev/../etc/passwd")
        self.bad("device_path", "video0")
        self.bad("device_path", "/dev/null")
        self.bad("device_path", "/dev/video0/../null")

    def test_device_path_resolution(self):
        with mock.patch("os.path.realpath", return_value="/dev/video7"), \
                mock.patch("os.stat") as st:
            import stat as statmod
            st.return_value.st_mode = statmod.S_IFCHR | 0o660
            self.ok("device_path", "/dev/v4l/by-path/foo-video-index0")
            st.return_value.st_mode = statmod.S_IFREG | 0o660
            self.bad("device_path", "/dev/v4l/by-path/foo-video-index0")

    def test_changes_atomic(self):
        with self.assertRaises(ServiceError):
            config.validate_changes({"certainty": "3.5", "timeout": "999"})
        with self.assertRaises(ServiceError):
            config.validate_changes({})

    def test_read_config(self):
        with tempfile.NamedTemporaryFile("w", suffix=".ini", delete=False) as fh:
            fh.write("[core]\ndisabled = false\ndetection_notice = true\n[video]\ncertainty = 3.5 \n"
                     "device_path = /dev/video2\nformat = 50%s\n")
        try:
            vals = config.read_config(fh.name)
        finally:
            os.unlink(fh.name)
        self.assertEqual(vals["certainty"], "3.5")
        self.assertEqual(vals["device_path"], "/dev/video2")
        self.assertNotIn("format", vals)


class CompareExitMapping(unittest.TestCase):
    def test_known_codes(self):
        for code, result in ((0, "match"), (10, "no-models"), (11, "no-match"), (12, "aborted"), (13, "too-dark")):
            self.assertEqual(howdy_cli.map_compare_exit(code, "")[0], result)

    def test_unknown_is_error_with_tail(self):
        out = "\n".join("line %d" % i for i in range(30))
        result, details = howdy_cli.map_compare_exit(1, out)
        self.assertEqual(result, "error")
        self.assertIn("status 1", details)
        self.assertIn("line 29", details)
        self.assertNotIn("line 19\n", details + "\n")
        self.assertEqual(len(details.splitlines()), 11)

    def test_too_dark_includes_output(self):
        self.assertIn("Average darkness", howdy_cli.map_compare_exit(13, "Average darkness: 1")[1])


class HowdyDirDetection(unittest.TestCase):
    def make(self, tmp, launcher_text, with_compare=True):
        share = os.path.join(tmp, "share", "howdy")
        os.makedirs(share)
        if with_compare:
            open(os.path.join(share, "compare.py"), "w").close()
        launcher = os.path.join(tmp, "howdy")
        with open(launcher, "w") as fh:
            fh.write(launcher_text.replace("@DIR@", share))
        return launcher, share

    def test_from_launcher(self):
        with tempfile.TemporaryDirectory() as tmp:
            launcher, share = self.make(tmp, '#!/usr/bin/sh\n\n/usr/bin/python3 "@DIR@/cli.py" "$@"\n')
            self.assertEqual(howdy_cli.find_howdy_dir(launcher, fallbacks=()), share)

    def test_exec_form_single_quotes(self):
        with tempfile.TemporaryDirectory() as tmp:
            launcher, share = self.make(tmp, "#!/bin/sh\nexec /usr/bin/python3 '@DIR@/cli.py' \"$@\"\n")
            self.assertEqual(howdy_cli.find_howdy_dir(launcher, fallbacks=()), share)

    def test_fallback_and_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            launcher, share = self.make(tmp, "#!/bin/sh\necho nothing\n")
            self.assertEqual(howdy_cli.find_howdy_dir(launcher, fallbacks=("/nonexistent", share)), share)
            self.assertIsNone(howdy_cli.find_howdy_dir(launcher, fallbacks=("/nonexistent",)))

    def test_launcher_dir_without_compare(self):
        with tempfile.TemporaryDirectory() as tmp:
            launcher, _share = self.make(tmp, '/usr/bin/python3 "@DIR@/cli.py"\n', with_compare=False)
            self.assertIsNone(howdy_cli.find_howdy_dir(launcher, fallbacks=()))


class StatusKeys(unittest.TestCase):
    def build(self, cfg):
        pam = {"enabled": False, "manageable": True, "blocked_reason": ""}
        return {k: v.unpack() for k, v in status.build_status("3.0", "manual", pam, cfg, "me").items()}

    def test_defaults(self):
        got = self.build({})
        self.assertEqual((got["device_realpath"], got["recording_plugin"], got["max_height"],
                          got["frame_width"], got["frame_height"]), ("", "opencv", 320, -1, -1))

    def test_values_and_realpath(self):
        with tempfile.TemporaryDirectory() as tmp:
            real = os.path.join(tmp, "video9")
            open(real, "w").close()
            link = os.path.join(tmp, "by-path")
            os.symlink(real, link)
            got = self.build({"device_path": link, "recording_plugin": "ffmpeg", "max_height": "480",
                              "frame_width": "640", "frame_height": "bad"})
            self.assertEqual(got["device_realpath"], os.path.realpath(real))
            self.assertEqual((got["recording_plugin"], got["max_height"], got["frame_width"], got["frame_height"]),
                             ("ffmpeg", 480, 640, -1))

    def test_read_status_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "config.ini")
            with open(path, "w") as fh:
                fh.write("[video]\nrecording_plugin = v4l2\nmax_height = 240\ndevice_path = /dev/video2\n")
            cfg = config.read_config(path, config.KEYS + config.STATUS_EXTRA_KEYS)
            self.assertEqual(cfg["recording_plugin"], "v4l2")
            self.assertEqual(cfg["max_height"], "240")
            self.assertNotIn("recording_plugin", config.read_config(path))

    def test_dev_backend_provides_keys(self):
        from howdy_service.dev_backend import FakeHowdy
        got = self.build(FakeHowdy().read_status_config())
        for key in config.STATUS_EXTRA_KEYS + ("device_realpath",):
            self.assertIn(key, got)


class UserValidation(unittest.TestCase):
    def test_names(self):
        for good in ("noel", "_svc", "a.b-c", "user$"):
            self.assertEqual(caller.validate_username(good), good)
        for bad in ("", "-x", "a b", "a;b", "a\nb", "../x", "x" * 80, "1abc"):
            with self.assertRaises(ServiceError):
                caller.validate_username(bad)

    def test_resolve_target(self):
        self.assertEqual(caller.resolve_target("", "me"), ("me", False))
        self.assertEqual(caller.resolve_target("me", "me"), ("me", False))
        self.assertEqual(caller.resolve_target("bob", "me"), ("bob", True))

    def test_existing(self):
        caller.require_existing_user("root")
        with self.assertRaises(ServiceError):
            caller.require_existing_user("nosuchuser_zzz")


class ByPathDedupe(unittest.TestCase):
    def test_dedupe_and_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            dev = os.path.join(tmp, "dev")
            bp = os.path.join(tmp, "by-path")
            sysd = os.path.join(tmp, "sys")
            os.makedirs(dev)
            os.makedirs(bp)
            for n, name in ((0, "Cam"), (1, "Cam meta"), (2, "IR cam:")):
                open(os.path.join(dev, "video%d" % n), "w").close()
                os.makedirs(os.path.join(sysd, "video%d" % n))
                with open(os.path.join(sysd, "video%d" % n, "name"), "w") as fh:
                    fh.write(name + "\n")
            for link, n in (("pci-1-usb-0:1:1.0-video-index0", 0), ("pci-1-usbv2-0:1:1.0-video-index0", 0),
                            ("pci-1-usbv2-0:1:1.2-video-index0", 2), ("pci-1-usb-0:1:1.2-video-index0", 2),
                            ("pci-1-usb-0:1:1.0-video-index1", 1)):
                os.symlink(os.path.join(dev, "video%d" % n), os.path.join(bp, link))
            entries = cameras.dedupe_by_path(bp)
            self.assertEqual([os.path.basename(p) for p, _ in entries],
                             ["pci-1-usb-0:1:1.0-video-index0", "pci-1-usb-0:1:1.0-video-index1",
                              "pci-1-usb-0:1:1.2-video-index0"])
            nodes = cameras.list_capture_nodes(bp, sysd, capture_check=lambda real: not real.endswith("video1"))
            self.assertEqual([(os.path.basename(p), n) for p, n in nodes],
                             [("pci-1-usb-0:1:1.0-video-index0", "Cam"),
                              ("pci-1-usb-0:1:1.2-video-index0", "IR cam")])


class AuthselectParsing(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(pam_backends.parse_authselect_current("local with-silent-lastlog with-fingerprint\n"),
                         ("local", {"with-silent-lastlog", "with-fingerprint"}))
        self.assertEqual(pam_backends.parse_authselect_current("custom/howdy with-howdy"),
                         ("custom/howdy", {"with-howdy"}))
        self.assertEqual(pam_backends.parse_authselect_current(""), ("", set()))

    def test_grep_pam_howdy(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "a"), "w") as fh:
                fh.write("#auth sufficient pam_howdy.so\n")
            self.assertFalse(pam_backends.grep_pam_howdy((tmp,)))
            with open(os.path.join(tmp, "b"), "w") as fh:
                fh.write("auth sufficient pam_howdy.so\n")
            self.assertTrue(pam_backends.grep_pam_howdy((tmp,)))
            self.assertFalse(pam_backends.grep_pam_howdy((tmp,), only="a"))


REGEN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "authselect", "regen-profile.sh")
BASE_LOCAL = "/usr/share/authselect/default/local"


@unittest.skipUnless(os.path.isdir(BASE_LOCAL), "authselect default profiles not installed")
class RegenProfile(unittest.TestCase):
    def run_regen(self, root):
        subprocess.run(["sh", REGEN, "--root", root], check=True, capture_output=True)

    def read(self, root, name):
        with open(os.path.join(root, "etc/authselect/custom/howdy", name)) as fh:
            return fh.read().splitlines()

    def test_insert_position_and_idempotent(self):
        with tempfile.TemporaryDirectory() as root:
            self.run_regen(root)
            first = {n: self.read(root, n) for n in ("system-auth", "password-auth", "README")}
            self.run_regen(root)
            second = {n: self.read(root, n) for n in first}
            self.assertEqual(first, second)
            for name in ("system-auth", "password-auth"):
                lines = first[name]
                howdy = [i for i, l in enumerate(lines) if "pam_howdy.so" in l]
                self.assertEqual(len(howdy), 1)
                self.assertIn("howdy-gate", lines[howdy[0] - 1])
                self.assertIn("pam_faillock.so preauth", lines[howdy[0] - 2])
                self.assertIn('{include if "with-howdy" and not "with-pam-u2f-2fa"}', lines[howdy[0]])
                self.assertTrue(lines[howdy[0]].startswith("auth        sufficient"))
            self.assertEqual(sum(1 for l in first["README"] if l.startswith("with-howdy::")), 1)

    def test_bad_args(self):
        r = subprocess.run(["sh", REGEN, "--base", "../x"], capture_output=True)
        self.assertNotEqual(r.returncode, 0)


if __name__ == "__main__":
    unittest.main()
