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
                    mode="arrival", initial_max_ms=20,
                    release_events=[dict(time=60, released=3695, assigned=3695, first_start=60)],
                    max_single_cage=r["single"], last_finish=r["last"],
                    distance=r["dist"], cell_conflicts=0,
                    edge_conflicts=0, errors=[],
                    verification_state="passed", energy_checked=True,
                    charge_compliance="passed", beyond_horizon=0,
                    plan_sha256="a"*64, paths_sha256="b"*64,
                    solve_s=10, step_max_ms=20, attempt_max_ms=15,
                    task_step_total_max_ms=30, work_seconds=r["dist"],
                    simulation_windows=[dict(end=i*600, elapsed_s=11,
                        served={1: 695, 2: 3000}.get(i, 0),
                        distance=r["dist"] if i == 1 else 0,
                        work_seconds=r["dist"] if i == 1 else 0)
                        for i in range(1, 9)])

    def test_missing_verification_state_fails_closed(self):
        d = self.good_metrics()
        passed, failed = run_matrix.judge("M10", "3000", d)
        self.assertTrue(passed, failed)
        del d["verification_state"]
        passed, failed = run_matrix.judge("M10", "3000", d)
        self.assertFalse(passed)
        self.assertIn("verification_state", failed)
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

    def test_dataset_hash_changes_custom_fingerprint(self):
        online = dict(mode="arrival", planner_overrides=dict(run_matrix.DEFAULTS))
        self.assertTrue(run_matrix.identity_ok("M10", "3000", 200, {}, online))
        self.assertFalse(run_matrix.identity_ok("M10", "3000", 200, {"cycle_weight": 7}, online))
        a = run_matrix.fingerprint({}, "a" * 64)
        b = run_matrix.fingerprint({}, "b" * 64)
        self.assertNotEqual(a, b)
        self.assertEqual(run_matrix.fingerprint({}),
                         run_matrix.fingerprint({"__base": "D:/other"}))
        d = dict(map="M10", case="3000", agv=200, fleet_kind="original",
                 verification_state="passed", planner_overrides={},
                 dataset={"sha256": "a" * 64})
        self.assertTrue(run_matrix.identity_ok(
            "M10", "3000", 200, {}, d, dataset_sha256="a" * 64,
            require_dataset=True))
        self.assertFalse(run_matrix.identity_ok(
            "M10", "3000", 200, {}, d, dataset_sha256="b" * 64,
            require_dataset=True))
        old = dict(d)
        old.pop("dataset")
        self.assertFalse(run_matrix.identity_ok(
            "M10", "3000", 200, {}, old, dataset_sha256="a" * 64,
            require_dataset=True))
        self.assertTrue(run_matrix.identity_ok(
            "M10", "3000", 200, {}, old, legacy_allowed=True,
            dataset_sha256="a" * 64, require_dataset=False))
        self.assertFalse(run_matrix.identity_ok(
            "M10", "3000", 200, {}, old, legacy_allowed=False,
            dataset_sha256="a" * 64, require_dataset=True))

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
    def test_version_identity_parser_rejects_wrong_commit(self):
        script = os.path.abspath(os.path.join(
            HERE, "..", "分析脚本", "check_release.py"))
        sys.path.insert(0, os.path.dirname(script))
        import check_release as cr
        old_errors = list(cr.errors)
        try:
            cr.errors.clear()
            text = ("version=v1.3.0-official\n"
                    "git_commit=abc\ngit_describe=v1.3.0-official\n")
            values = cr.check_version_identity(text, "abc", "v1.3.0-official")
            self.assertEqual(values["git_commit"], "abc")
            self.assertEqual(cr.errors, [])
            cr.check_version_identity(text, "different", "v1.3.0-official")
            self.assertTrue(any("git_commit" in e for e in cr.errors))
            cr.errors.clear()
            zip_values = cr.parse_version_text(
                "version=v1.3.0-official\ngit_commit=other\n"
                "git_describe=v1.3.0-official\n")
            cr.check_same_package_version(values, zip_values)
            self.assertTrue(any("VERSION 不一致" in e for e in cr.errors))
        finally:
            cr.errors[:] = old_errors

    def test_cmp_ref_rejects_stale_trajectory_metrics_binding(self):
        script = os.path.abspath(os.path.join(
            HERE, "..", "分析脚本", "cmp_ref.py"))
        sys.path.insert(0, os.path.dirname(script))
        import cmp_ref
        with tempfile.TemporaryDirectory(prefix="sf_trajectory_bind_") as d:
            plan = os.path.join(d, "plan.csv")
            paths = os.path.join(d, "paths.csv")
            with open(plan, "wb") as f:
                f.write(b"plan-v1")
            with open(paths, "wb") as f:
                f.write(b"paths-v1")
            import hashlib

            def sha256(path):
                with open(path, "rb") as f:
                    return hashlib.sha256(f.read()).hexdigest()

            identity = {
                role: {"sha256": sha256(path)}
                for role, path in (("plan", plan), ("paths", paths))}
            metrics = {"fleet_kind": "original", "trajectory": identity}
            self.assertEqual(
                cmp_ref.verify_trajectory_binding(metrics, plan, paths),
                "original")
            with open(plan, "ab") as f:
                f.write(b"-changed")
            with self.assertRaises(ValueError):
                cmp_ref.verify_trajectory_binding(metrics, plan, paths)
            with open(plan, "wb") as f:
                f.write(b"plan-v1")
            with self.assertRaises(ValueError):
                cmp_ref.verify_trajectory_binding(
                    {"fleet_kind": "omni_first", "trajectory": {}}, plan, paths)
            with self.assertRaises(ValueError):
                cmp_ref.verify_trajectory_binding(
                    {"fleet_kind": "all_omni"}, plan, paths)
            self.assertEqual(cmp_ref.verify_trajectory_binding(
                {"fleet_kind": "original"}, plan, paths), "original")

    def test_final_requires_frozen_record_hash_even_for_legacy_metrics(self):
        script = os.path.abspath(os.path.join(
            HERE, "..", "分析脚本", "cmp_ref.py"))
        sys.path.insert(0, os.path.dirname(script))
        import cmp_ref
        import hashlib
        with tempfile.TemporaryDirectory(prefix="sf_frozen_bind_") as d:
            plan = os.path.join(d, "plan_M10_3000_200agv_final.csv")
            paths = os.path.join(d, "paths_M10_3000_200agv_final.csv")
            record = os.path.join(d, "冻结记录.csv")
            with open(plan, "wb") as f:
                f.write(b"plan")
            with open(paths, "wb") as f:
                f.write(b"paths")

            def digest(path):
                with open(path, "rb") as f:
                    return hashlib.sha256(f.read()).hexdigest()

            fields = ["case", "N", "status", "plan_sha256", "paths_sha256"]
            with open(record, "w", encoding="utf-8-sig", newline="") as f:
                w = csv.DictWriter(f, fieldnames=fields)
                w.writeheader()
                w.writerow(dict(case="M10_3000", N=200, status="pass",
                                plan_sha256=digest(plan), paths_sha256=digest(paths)))
            cmp_ref.verify_frozen_record_binding(
                "M10_3000_200agv_final", plan, paths, d)
            with open(plan, "ab") as f:
                f.write(b"-changed")
            with self.assertRaises(ValueError):
                cmp_ref.verify_frozen_record_binding(
                    "M10_3000_200agv_final", plan, paths, d)
            with open(record, "w", encoding="utf-8-sig", newline="") as f:
                w = csv.DictWriter(f, fieldnames=fields)
                w.writeheader()
                w.writerow(dict(case="M10_3000", N=200, status="pass",
                                plan_sha256="", paths_sha256=digest(paths)))
            with self.assertRaises(ValueError):
                cmp_ref.verify_frozen_record_binding(
                    "M10_3000_200agv_final", plan, paths, d)

    def test_freeze_final_identity_gate(self):
        script = os.path.abspath(os.path.join(
            HERE, "..", "分析脚本", "freeze_final.py"))
        sys.path.insert(0, os.path.dirname(script))
        import freeze_final as ff
        self.assertIsNone(ff.final_release_identity_error("a", "a", "", "tag"))
        self.assertIn("不是", ff.final_release_identity_error("head", "tag", "", "tag"))
        self.assertIn("未提交改动", ff.final_release_identity_error("a", "a", " M x", "tag"))
        self.assertIn("annotated", ff.final_release_identity_error("a", "a", "", "commit"))

    def test_freeze_record_accepts_mixed_success_and_error_rows(self):
        script = os.path.abspath(os.path.join(
            HERE, "..", "分析脚本", "freeze_final.py"))
        sys.path.insert(0, os.path.dirname(script))
        import freeze_final as ff
        with tempfile.TemporaryDirectory(prefix="sf_freeze_csv_") as d:
            rows = [dict(case="M10_3000", status="pass", solve_s=1.2),
                    dict(case="M10_4500", status="error", rc=2)]
            ff.write_freeze_record(d, "冻结记录.csv", rows)
            with open(os.path.join(d, "冻结记录.csv"), encoding="utf-8-sig",
                      newline="") as f:
                got = list(csv.DictReader(f))
            self.assertEqual(len(got), 2)
            self.assertEqual(got[1]["solve_s"], "")
            self.assertEqual(got[0]["rc"], "")

    def test_freeze_error_row_is_written_even_without_metrics(self):
        # 与 main() 无 JSON 分支使用同一个写出函数；最后一行是 error 时
        # 也必须落盘，不能因 continue 跳过整份记录。
        script = os.path.abspath(os.path.join(
            HERE, "..", "分析脚本", "freeze_final.py"))
        sys.path.insert(0, os.path.dirname(script))
        import freeze_final as ff
        with tempfile.TemporaryDirectory(prefix="sf_freeze_error_") as d:
            row = dict(case="M20_4500", N=300, status="error", rc=2,
                       wall_s=1.0, peak_mb=0.0)
            ff.write_freeze_record(d, "冻结记录_research-x.csv", [row])
            with open(os.path.join(d, "冻结记录_research-x.csv"),
                      encoding="utf-8-sig", newline="") as f:
                got = list(csv.DictReader(f))
            self.assertEqual(len(got), 1)
            self.assertEqual(got[0]["status"], "error")
            self.assertEqual(got[0]["rc"], "2")

    def prepare_package_sandbox(self, d, git_mode="match"):
        """生成最小可打包树；Git 只提供版本闸门所需的三个回答。"""
        import pathlib
        root = pathlib.Path(d)
        res = root / "研究"
        code = res / "code"
        out = code / "output"
        docs = res / "文档"
        (res / "data" / "正式实验").mkdir(parents=True)
        (res / "最终冻结").mkdir(parents=True)
        out.mkdir(parents=True)
        docs.mkdir(parents=True)
        for name in ("core.py", "data_io.py", "fast_kernels.py", "planner.py", "acceptance.py",
                     "charging.py", "requirements.txt", "run_real.py", "selftest.py"):
            (code / name).write_text("# sandbox\n", encoding="utf-8")
        for name in ("readme.md", "使用说明.md", "赛题要求全景.md"):
            (docs / name).write_text("sandbox\n", encoding="utf-8")
        (res / "一键运行.bat").write_text("@echo off\n", encoding="ascii")
        (res / "最终结果说明.md").write_text("sandbox\n", encoding="utf-8")
        (root / "版本记录.md").write_text("sandbox\n", encoding="utf-8")
        (res / "data" / "正式实验" / "placeholder.txt").write_text("data\n")
        cases = [("M10_3000", 200), ("M10_4500", 300), ("M10_6000", 400),
                 ("M05_4500", 300), ("M20_4500", 300)]
        selection = []
        freeze_rows = []
        for case, n in cases:
            tag = f"{case}_{n}agv_final"
            selection.append(dict(case=case, N=n, tag=tag))
            row = dict(case=case, N=n, status="pass")
            (res / "最终冻结" / f"metrics_{tag}.json").write_text(json.dumps({
                "verification_state": "passed", "energy_checked": True,
                "charge_compliance": "passed", "step_max_ms": 50,
                "attempt_max_ms": 40, "synthetic_package_fixture": True,
            }), encoding="utf-8")
            for kind in ("plan", "paths"):
                path = out / f"{kind}_{tag}.csv"
                path.write_text(f"{kind},{case}\n", encoding="utf-8-sig")
                row[f"{kind}_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
            freeze_rows.append(row)
        with open(res / "最终冻结" / "冻结记录.csv", "w",
                  encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=[
                "case", "N", "status", "plan_sha256", "paths_sha256"])
            w.writeheader()
            w.writerows(freeze_rows)
        (out / "最终选型.json").write_text(
            json.dumps({"selection": selection}, ensure_ascii=False),
            encoding="utf-8")
        # 沙箱没有完整官方输入，不能运行真实 check_release；用同路径的
        # 成功桩验证构建脚本确实调用门禁，真实仓库另跑完整检查。
        analysis = res / "分析脚本"
        analysis.mkdir()
        (analysis / "check_release.py").write_text(
            "import sys\nsys.exit(0)\n", encoding="utf-8")
        script = os.path.abspath(os.path.join(
            HERE, "..", "构建交付包.ps1"))
        with open(script, encoding="utf-8-sig") as f:
            source = f.read()
        source = source.replace('$root = Split-Path -Parent $PSScriptRoot',
                                f'$root = "{d}"')
        source = source.replace('$res = $PSScriptRoot',
                                '$res = Join-Path $root "研究"')
        test_ps1 = root / "build_test.ps1"
        test_ps1.write_text(source, encoding="utf-8-sig")
        if git_mode == "match":
            head_line = "echo abc"
            tag_line = "echo abc"
        else:
            head_line = "echo head"
            tag_line = "echo other"
        (root / "git.cmd").write_text(
            "@echo off\r\n"
            f'if "%3"=="rev-parse" {head_line}\r\n'
            f'if "%3"=="rev-list" {tag_line}\r\n'
            'if "%3"=="describe" echo v1.3.0-official\r\n'
            'if "%3"=="status" rem clean\r\n'
            "exit /b 0\r\n", encoding="ascii")
        env = dict(os.environ, PATH=d + os.pathsep + os.environ["PATH"])
        # 从 PowerShell 7 经 Python 启动 Windows PowerShell 时避免加载不兼容的 7.x 模块。
        env.pop("PSMODULEPATH", None)
        return str(test_ps1), env

    def run_package_script(self, ps1, env):
        return subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-File", ps1], capture_output=True, text=True, encoding="utf-8",
            errors="replace", env=env, timeout=90)

    def test_packaging_tag_gate_runs_before_deletion(self):
        with tempfile.TemporaryDirectory(prefix="sf_pack_gate_") as d:
            ps1, env = self.prepare_package_sandbox(d, "mismatch")
            sentinel_dir = os.path.join(d, "交付包")
            sentinel_zip = os.path.join(d, "顺丰杯_赛题1.3_交付包.zip")
            os.makedirs(sentinel_dir)
            with open(os.path.join(sentinel_dir, "keep.txt"), "w") as f:
                f.write("old")
            with open(sentinel_zip, "wb") as f:
                f.write(b"old-zip")
            p = self.run_package_script(ps1, env)
            combined = p.stdout + p.stderr
            self.assertNotEqual(p.returncode, 0, combined)
            self.assertIn("不是 v1.3.0-official", combined)
            self.assertTrue(os.path.isfile(os.path.join(sentinel_dir, "keep.txt")))
            self.assertTrue(os.path.isfile(sentinel_zip))

    def test_packaging_success_path_builds_isolated_zip(self):
        import zipfile
        with tempfile.TemporaryDirectory(prefix="sf_pack_ok_") as d:
            ps1, env = self.prepare_package_sandbox(d, "match")
            old_dir = os.path.join(d, "交付包")
            old_zip = os.path.join(d, "顺丰杯_赛题1.3_交付包.zip")
            os.makedirs(old_dir)
            with open(os.path.join(old_dir, "old.txt"), "w") as f:
                f.write("old")
            with open(old_zip, "wb") as f:
                f.write(b"old-zip")
            with open(os.path.join(d, "交付包SHA256.txt"), "w") as f:
                f.write("old-sha")
            p = self.run_package_script(ps1, env)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertTrue(os.path.isfile(os.path.join(d, "交付包", "VERSION")))
            self.assertFalse(os.path.exists(os.path.join(d, "交付包", "old.txt")))
            with zipfile.ZipFile(old_zip) as zf:
                self.assertIsNone(zf.testzip())
                names = zf.namelist()
                self.assertTrue(any(n.endswith("/acceptance.py") for n in names))
                self.assertTrue(any(n.endswith("/charging.py") for n in names))
                self.assertEqual(len([n for n in names if "/plan_" in n]), 5)
                self.assertEqual(len([n for n in names if "/paths_" in n]), 5)
                version = zf.read("VERSION").decode("utf-8-sig")
                self.assertIn("git_commit=abc", version)
            with open(os.path.join(d, "交付包SHA256.txt"), encoding="utf-8-sig") as f:
                self.assertIn("abc", f.read())

    def test_packaging_rejects_trajectory_mismatch_before_replace(self):
        with tempfile.TemporaryDirectory(prefix="sf_pack_hash_gate_") as d:
            ps1, env = self.prepare_package_sandbox(d, "match")
            old_zip = os.path.join(d, "顺丰杯_赛题1.3_交付包.zip")
            with open(old_zip, "wb") as f:
                f.write(b"old-zip")
            target = os.path.join(
                d, "研究", "code", "output",
                "plan_M10_3000_200agv_final.csv")
            with open(target, "ab") as f:
                f.write(b"tampered")
            p = self.run_package_script(ps1, env)
            self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertIn("与冻结记录不一致", p.stdout + p.stderr)
            with open(old_zip, "rb") as f:
                self.assertEqual(f.read(), b"old-zip")

    def test_packaging_replacement_failure_restores_old_outputs(self):
        with tempfile.TemporaryDirectory(prefix="sf_pack_rollback_") as d:
            ps1, env = self.prepare_package_sandbox(d, "match")
            with open(ps1, encoding="utf-8-sig") as f:
                source = f.read()
            source = source.replace(
                "$replacedZip = $true",
                "$replacedZip = $true\n        throw 'synthetic replacement failure'")
            with open(ps1, "w", encoding="utf-8-sig") as f:
                f.write(source)
            old_dir = os.path.join(d, "交付包")
            old_zip = os.path.join(d, "顺丰杯_赛题1.3_交付包.zip")
            old_sha = os.path.join(d, "交付包SHA256.txt")
            os.makedirs(old_dir)
            with open(os.path.join(old_dir, "keep.txt"), "w") as f:
                f.write("old")
            with open(old_zip, "wb") as f:
                f.write(b"old-zip")
            with open(old_sha, "w", encoding="utf-8") as f:
                f.write("old-sha")
            p = self.run_package_script(ps1, env)
            self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertTrue(os.path.isfile(os.path.join(old_dir, "keep.txt")))
            with open(old_zip, "rb") as f:
                self.assertEqual(f.read(), b"old-zip")
            with open(old_sha, encoding="utf-8-sig") as f:
                self.assertEqual(f.read(), "old-sha")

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
