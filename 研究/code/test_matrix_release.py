# -*- coding: utf-8 -*-
"""run_matrix 发布修复的隔离回归测试，不运行真实算例。"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import run_matrix  # noqa: E402


class MatrixTimeoutTests(unittest.TestCase):
    def test_stop_process_tree_kills_real_slow_process(self):
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        started = time.monotonic()
        try:
            run_matrix.stop_process_tree(child)
            self.assertIsNotNone(child.poll())
            self.assertLess(time.monotonic() - started, 10)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()

    def test_run_one_records_timeout(self):
        with tempfile.TemporaryDirectory(prefix="sf_matrix_timeout_") as d:
            class FakePopen:
                def __init__(self, *a, **kw):
                    self.pid = 123456
                    self.returncode = None

                def poll(self):
                    return self.returncode

                def wait(self, timeout=None):
                    self.returncode = -9
                    return self.returncode

                def kill(self):
                    self.returncode = -9

            started = time.monotonic()
            with mock.patch.object(run_matrix.subprocess, "Popen", FakePopen), \
                    mock.patch.object(run_matrix, "stop_process_tree",
                                      side_effect=lambda p: setattr(p, "returncode", -9)), \
                    mock.patch.object(run_matrix, "RUNS", d), \
                    mock.patch.object(run_matrix, "OUT", d), \
                    mock.patch.object(run_matrix, "peak_working_set_mb",
                                      return_value=1.0):
                r = run_matrix.run_one("M10", "3000", 200, "official", {},
                                       timeout=0.05)
            self.assertEqual(r["status"], "timeout", r)
            self.assertLess(time.monotonic() - started, 5)


class JudgeVerificationTests(unittest.TestCase):
    def good_metrics(self):
        r = run_matrix.BASE[("M10", "3000")]
        return dict(window=r["window"], backlog_begin=r["b0"],
                    backlog_end=r["b1"], backlog_final=0,
                    served=3695, tasks=3695, late=0,
                    max_single_cage=r["single"], last_finish=r["last"],
                    distance=r["dist"], cell_conflicts=0,
                    edge_conflicts=0, errors=[],
                    verification_state="passed", energy_checked=True)

    def test_missing_verification_state_fails_closed(self):
        d = self.good_metrics()
        passed, failed = run_matrix.judge("M10", "3000", d)
        self.assertTrue(passed, failed)
        del d["verification_state"]
        passed, failed = run_matrix.judge("M10", "3000", d)
        self.assertFalse(passed)
        self.assertIn("verification", failed)
        d["verification_state"] = "passed"
        del d["energy_checked"]
        passed, failed = run_matrix.judge("M10", "3000", d)
        self.assertFalse(passed)
        self.assertIn("energy_checked", failed)


class MatrixIsolationTests(unittest.TestCase):
    def test_subset_name_and_resume_fingerprint(self):
        """用 --help 之外的纯函数检查：不同参数指纹不同，合法参数可规范化。"""
        base = run_matrix.fingerprint({})
        home10 = run_matrix.fingerprint({"home_bonus": "10"})
        home20 = run_matrix.fingerprint({"home_bonus": "20"})
        self.assertNotEqual(base, home10)
        self.assertNotEqual(home10, home20)
        self.assertEqual(home10, run_matrix.fingerprint({"home_bonus": 10}))

    def test_main_subset_does_not_touch_full_scan(self):
        """mock 掉真实求解，验证子集写独立文件且主扫描 SHA256 不变。"""
        with tempfile.TemporaryDirectory(prefix="sf_matrix_subset_") as d:
            out = os.path.join(d, "output")
            runs = os.path.join(d, "runs")
            os.makedirs(out)
            main_scan = os.path.join(out, "官方档位扫描_official.csv")
            original = "算例,N,口径,状态\nM10_3000,100,official,fail\n"
            with open(main_scan, "w", encoding="utf-8-sig") as f:
                f.write(original)
            with open(main_scan, "rb") as f:
                before = hashlib.sha256(f.read()).hexdigest()

            def fake_run_one(mp, case, n, variant, overrides, timeout,
                             run_tag="", runs_dir=None):
                return dict(status="timeout", failed="synthetic", solve_s=0.1,
                            peak_mem_mb=0, json=os.path.join(out, "none.json"),
                            log=os.path.join(runs, "none.log"), rc=-9)

            argv = ["run_matrix.py", "--cases", "M10_3000", "--agv", "200",
                    "--timeout", "1"]
            with mock.patch.object(run_matrix, "OUT", out), \
                    mock.patch.object(run_matrix, "RUNS", runs), \
                    mock.patch.object(run_matrix, "run_one", fake_run_one), \
                    mock.patch.object(sys, "argv", argv):
                rc = run_matrix.main()
            self.assertEqual(rc, 0)
            with open(main_scan, "rb") as f:
                after = hashlib.sha256(f.read()).hexdigest()
            self.assertEqual(before, after, "子集运行覆盖了全量主表")
            subsets = [n for n in os.listdir(out)
                       if n.startswith("官方档位扫描_official_subset-")]
            self.assertEqual(len(subsets), 1, os.listdir(out))
            with open(os.path.join(out, subsets[0]), encoding="utf-8-sig",
                      newline="") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["N"], "200")
            self.assertEqual(rows[0]["状态"], "timeout")
            self.assertTrue(rows[0]["参数指纹"])


class ReleaseRequiredArtifactTests(unittest.TestCase):
    def test_missing_zip_fails_in_release_mode(self):
        script = os.path.abspath(os.path.join(
            HERE, "..", "分析脚本", "check_release.py"))
        empty_root = tempfile.mkdtemp(prefix="sf_empty_release_")
        code = "\n".join([
            "import sys",
            "sys.path.insert(0, %r)" % os.path.dirname(script),
            "import check_release as c",
            "c.ROOT = %r" % empty_root,
            "sys.exit(c.main(['--allow-dirty']))",
        ])
        p = subprocess.run([sys.executable, "-c", code],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace")
        combined = p.stdout + p.stderr
        self.assertNotEqual(p.returncode, 0, combined)
        self.assertIn("缺少正式 ZIP", combined)
        self.assertIn("缺少交付目录", combined)


if __name__ == "__main__":
    unittest.main(verbosity=2)
