"""Tests for RenameModel, CheckCamera maths, liveness config rewriting and IR-emitter detection."""
import json
import os
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from howdy_service import camera_check, howdy_cli, liveness, modelfile  # noqa: E402
from howdy_service.errors import INVALID_ARGS, ServiceError  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(HERE, "howdy_config_fixture.ini"), encoding="utf-8") as _fh:
    CONFIG_TEXT = _fh.read()


class Rename(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.path = os.path.join(self.dir, "bob.dat")
        with open(self.path, "w") as fh:
            json.dump([{"time": 1, "label": "a", "id": 0, "data": [[1.5]]},
                       {"time": 2, "label": "b", "id": 4, "data": [[2.5]]}], fh)
        os.chmod(self.path, 0o644)

    def tearDown(self):
        self.tmp.cleanup()

    def load(self):
        with open(self.path) as fh:
            return json.load(fh)

    def test_rename(self):
        modelfile.rename_model(self.dir, "bob", 4, howdy_cli.sanitize_label("  new, label "))
        data = self.load()
        self.assertEqual([e["label"] for e in data], ["a", "new label"])
        self.assertEqual(data[1]["data"], [[2.5]])
        self.assertEqual(data[1]["time"], 2)

    def test_perms_preserved_and_no_leftovers(self):
        os.chmod(self.path, 0o640)
        modelfile.rename_model(self.dir, "bob", 0, "x")
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o640)
        self.assertEqual(os.listdir(self.dir), ["bob.dat"])

    def test_bad_id(self):
        for model_id in (1, 99):
            with self.assertRaises(ServiceError) as cm:
                modelfile.rename_model(self.dir, "bob", model_id, "x")
            self.assertEqual(cm.exception.name, INVALID_ARGS)
        self.assertEqual(self.load()[0]["label"], "a")

    def test_missing_file(self):
        with self.assertRaises(ServiceError) as cm:
            modelfile.rename_model(self.dir, "nobody", 0, "x")
        self.assertEqual(cm.exception.name, INVALID_ARGS)

    def test_label_sanitized_by_helper(self):
        self.assertEqual(howdy_cli.sanitize_label("x" * 40), "x" * 24)
        with self.assertRaises(ServiceError):
            howdy_cli.sanitize_label(",,")


class DarkFrames(unittest.TestCase):
    def setUp(self):
        import numpy as np
        self.np = np

    def frame(self, value, shape=(48, 64)):
        return self.np.full(shape, value, dtype=self.np.uint8)

    def test_darkness_matches_howdy_histogram(self):
        np = self.np
        f = np.zeros((10, 10), dtype=np.uint8)
        f[:5] = 31   # still bin 0 (0..31)
        f[5:8] = 32  # bin 1
        f[8:] = 255
        self.assertAlmostEqual(camera_check.frame_darkness(f), 50.0)
        # Same result as howdy's cv2.calcHist formula
        import cv2
        hist = cv2.calcHist([f], [0], None, [8], [0, 256])
        self.assertAlmostEqual(camera_check.frame_darkness(f), float(hist[0][0] / np.sum(hist) * 100))

    def test_summarize(self):
        frames = [self.frame(0), self.frame(10), self.frame(100), self.frame(200)]
        report = camera_check.summarize(frames, 60, True)
        self.assertEqual(report["frames"], 4)
        self.assertAlmostEqual(report["dark_frame_ratio"], 0.5)
        self.assertAlmostEqual(report["mean_brightness"], 77.5)
        self.assertTrue(report["is_ir"])

    def test_threshold_is_strict_greater(self):
        half = self.np.zeros((10, 10), dtype=self.np.uint8)
        half[5:] = 200  # exactly 50 % dark
        self.assertEqual(camera_check.summarize([half], 50, False)["dark_frame_ratio"], 0.0)
        self.assertEqual(camera_check.summarize([half], 49, False)["dark_frame_ratio"], 1.0)

    def test_empty(self):
        report = camera_check.summarize([], 60, True)
        self.assertEqual((report["frames"], report["dark_frame_ratio"], report["is_ir"]), (0, 1.0, False))


class LivenessRewrite(unittest.TestCase):
    def test_fixture_parse(self):
        self.assertEqual(liveness.parse_liveness(CONFIG_TEXT), (False, 5))

    def test_enable(self):
        out = liveness.rewrite_liveness(CONFIG_TEXT, True, 8)
        self.assertEqual(liveness.parse_liveness(out), (True, 8))
        self.assertIn("\tnod\t\t8s\t\tfailsafe     min_distance=12", out)
        self.assertEqual(out.count("nod\t"), 1)
        self.assertIn("enabled = true", out)
        # everything else untouched (comments, other sections)
        removed = set(CONFIG_TEXT.splitlines()) - set(out.splitlines())
        self.assertEqual(removed, {"enabled = false", "\tnod\t\t5s\t\tfailsafe     min_distance=12"})
        self.assertIn("# Enable specific extra checks after the user has been recognised", out)
        self.assertIn("[debug]", out)

    def test_disable_and_idempotent(self):
        on = liveness.rewrite_liveness(CONFIG_TEXT, True, 6)
        off = liveness.rewrite_liveness(on, False, 6)
        self.assertEqual(liveness.parse_liveness(off)[0], False)
        self.assertEqual(liveness.rewrite_liveness(off, False, 6), off)
        self.assertEqual(liveness.rewrite_liveness(on, True, 6), on)
        self.assertEqual(liveness.rewrite_liveness(CONFIG_TEXT, False, 5), CONFIG_TEXT)

    def test_replaces_many_continuation_lines(self):
        text = CONFIG_TEXT.replace("failsafe     min_distance=12\n",
                                   "failsafe     min_distance=12\n\tnod\t\t9s\t\tfaildeadly\n", 1)
        out = liveness.rewrite_liveness(text, True, 4)
        self.assertEqual([l for l in out.splitlines() if "nod" in l and not l.startswith("#")],
                         ["\tnod\t\t4s\t\tfailsafe     min_distance=12"])

    def test_missing_section_and_keys(self):
        out = liveness.rewrite_liveness("[core]\nx = 1\n", True, 3)
        self.assertEqual(liveness.parse_liveness(out), (True, 3))
        self.assertTrue(out.startswith("[core]\nx = 1\n"))
        bare = "[rubberstamps]\n\n[debug]\na = b\n"
        out = liveness.rewrite_liveness(bare, True, 7)
        self.assertEqual(liveness.parse_liveness(out), (True, 7))
        self.assertIn("[debug]\na = b", out)

    def test_timeout_validation(self):
        for bad in (2, 16, 0, -1, True):
            with self.assertRaises(ServiceError) as cm:
                liveness.rewrite_liveness(CONFIG_TEXT, True, bad)
            self.assertEqual(cm.exception.name, INVALID_ARGS)
        for good in (3, 15):
            liveness.rewrite_liveness(CONFIG_TEXT, True, good)

    def test_file_roundtrip_keeps_mode(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "config.ini")
            with open(path, "w") as fh:
                fh.write(CONFIG_TEXT)
            os.chmod(path, 0o644)
            liveness.set_liveness(path, True, 10)
            self.assertEqual(liveness.read_liveness(path), (True, 10))
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o644)
            self.assertEqual(os.listdir(d), ["config.ini"])
            liveness.set_liveness(path, False, 10)
            self.assertEqual(liveness.read_liveness(path)[0], False)
        self.assertEqual(liveness.read_liveness("/nonexistent/config.ini"), (False, 5))


class EmitterDetection(unittest.TestCase):
    def test_states(self):
        with tempfile.TemporaryDirectory() as root:
            bindir = os.path.join(root, "bin")
            cfgdir = os.path.join(root, "etc")
            os.makedirs(bindir)
            os.makedirs(cfgdir)
            globs = (os.path.join(cfgdir, "*.ini"), os.path.join(cfgdir, "*.yaml"))
            self.assertEqual(liveness.ir_emitter_state(bindir, globs), "missing")
            tool = os.path.join(bindir, liveness.EMITTER_TOOL)
            with open(tool, "w") as fh:
                fh.write("#!/bin/sh\n")
            os.chmod(tool, 0o755)
            self.assertEqual(liveness.ir_emitter_state(bindir, globs), "installed")
            with open(os.path.join(cfgdir, "video2.yaml"), "w") as fh:
                fh.write("x")
            self.assertEqual(liveness.ir_emitter_state(bindir, globs), "configured")


if __name__ == "__main__":
    unittest.main()
