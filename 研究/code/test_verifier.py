# -*- coding: utf-8 -*-
"""verifier/check_basic 的故障注入回归测试。

运行：python test_verifier.py
只使用临时目录中的 3x3 小图，不依赖官方数据。
"""
from __future__ import annotations

import contextlib
import csv
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from verifier import verify  # noqa: E402
from core import Grid  # noqa: E402
from data_io import parse_case_tag, validate_case_tag  # noqa: E402

MAP = {
    "列数": 3, "行数": 3, "障碍物坐标": [],
    "上料点": [{"编号": "U1", "横坐标": 0, "纵坐标": 0}],
    "下料点": [{"编号": "D1", "横坐标": 2, "纵坐标": 0}],
    "发运卡位": [{"编号": "C1", "横坐标": 2, "纵坐标": 1}],
    "充电位": [], "等候格": [],
    "运行参数": {"单笼时限(秒)": 1200, "放笼耗时(秒)": 10,
               "取笼耗时(秒)": {"全向": 16, "差速": 14},
               "旋转耗时(秒)": {"全向": 5, "差速": 2}},
}
TASK_HEADER = ["任务编号", "到达时刻(秒)", "发车时刻(秒)", "上料点", "下料点",
               "发运卡位", "优先级", "最晚完成时刻(秒)"]
PLAN_HEADER = ["算例编号", "任务编号", "AGV编号", "开始空驶时刻(秒)",
               "开始取笼时刻(秒)", "放笼完成时刻(秒)"]
PATH_HEADER = ["AGV编号", "车型", "起始时刻", "结束时刻", "横坐标", "纵坐标",
               "动作", "朝向"]
FLEET_HEADER = ["AGV编号", "车型", "横坐标", "纵坐标", "初始朝向", "初始电量百分比"]


class VerifierFaultTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="sf_verify_test_")
        d = self.tmp.name
        self.map_p = os.path.join(d, "map.json")
        self.task_p = os.path.join(d, "task.csv")
        self.plan_p = os.path.join(d, "plan.csv")
        self.path_p = os.path.join(d, "paths.csv")
        self.fleet_p = os.path.join(d, "fleet.csv")
        with open(self.map_p, "w", encoding="utf-8") as f:
            json.dump(MAP, f, ensure_ascii=False)
        self.write_tasks(1000)
        self.write_plan()
        self.trace = self.make_trace()
        self.write_paths(self.trace)
        self.write_fleet(0, 1, "N")

    def tearDown(self):
        self.tmp.cleanup()

    def write_csv(self, path, header, rows):
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(header)
            w.writerows(rows)

    def write_tasks(self, depart):
        self.write_csv(self.task_p, TASK_HEADER,
                       [["T1", 0, depart, "U1", "D1", "C1", "中", ""]])

    def write_plan(self, rows=None):
        if rows is None:
            rows = [["T", "T1", "V001", 0, 1, 29]]
        self.write_csv(self.plan_p, PLAN_HEADER, rows)

    def make_trace(self):
        """返回逐秒 (x,y,action,head)；t=0..40。"""
        tr = []
        for t in range(41):
            if t == 0:
                x, y, a = 0, 1, "start"
            elif t == 1:
                x, y, a = 0, 0, "move"
            elif 2 <= t <= 17:
                x, y, a = 0, 0, "pick"
            elif t == 18:
                x, y, a = 1, 0, "move"
            elif t == 19:
                x, y, a = 2, 0, "move"
            elif 20 <= t <= 29:
                x, y, a = 2, 0, "drop"
            else:
                x, y, a = 2, 0, "wait"
            tr.append((x, y, a, 0))
        return tr

    def write_paths(self, trace, times=None):
        rows = []
        if times is None:
            times = list(range(len(trace)))
        for t, (x, y, a, h) in zip(times, trace):
            rows.append(["V001", "全向", t, t, x, y, a, h])
        self.write_csv(self.path_p, PATH_HEADER, rows)

    def write_fleet(self, x, y, head):
        self.write_csv(self.fleet_p, FLEET_HEADER,
                       [["V001", "全向", x, y, head, 100]])

    def run_verify(self):
        return verify(self.map_p, self.task_p, self.plan_p, self.path_p,
                      horizon=40, warm=5, win_end=35,
                      fleet_path=self.fleet_p, fleet_n=1)

    def assert_has_error(self, needle):
        rep = self.run_verify()
        self.assertTrue(rep["errors"], "预期校验失败，但 errors 为空")
        self.assertTrue(any(needle in e for e in rep["errors"]),
                        f"未找到 {needle!r}：{rep['errors']}")

    def test_valid_sample_passes(self):
        rep = self.run_verify()
        self.assertEqual(rep["errors"], [], rep["errors"])
        self.assertEqual(rep["served"], 1)
        self.assertEqual(rep["late"], 0)

    def test_missing_task(self):
        self.write_plan([])
        self.assert_has_error("任务缺失")

    def test_duplicate_plan(self):
        self.write_plan([["T", "T1", "V001", 0, 1, 29],
                         ["T", "T1", "V001", 0, 1, 29]])
        self.assert_has_error("任务重复")

    def test_late_task_is_error(self):
        self.write_tasks(20)       # deadline=20，实际 finish=29
        self.assert_has_error("超过单笼截止")

    def test_trace_gap_is_error(self):
        times = [t for t in range(len(self.trace)) if t != 5]
        trace = [self.trace[t] for t in times]
        self.write_paths(trace, times)
        self.assert_has_error("缺口或重叠")

    def test_wrong_initial_cell(self):
        self.write_fleet(1, 1, "N")
        self.assert_has_error("t=0 位置")

    def test_overrun_is_error(self):
        trace = self.trace + [(2, 0, "wait", 0)] * 5  # 到 t=45，超过 horizon=40
        self.write_paths(trace)
        self.assert_has_error("超出仿真时长")

    def test_check_basic_unknown_tag_fails(self):
        script = os.path.abspath(os.path.join(
            HERE, "..", "分析脚本", "check_basic.py"))
        p = subprocess.run([sys.executable, script, "--tags",
                            "M10_3000_999agv_research-not-exist"],
                           cwd=os.path.dirname(script),
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace")
        self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("缺少 plan/paths", p.stdout)


class VerificationStateTests(unittest.TestCase):
    """校验失败必须写进 metrics，不能在 JSON 里留下假通过的 passed。"""

    def run_main(self, errors):
        import run_real
        from unittest import mock
        with tempfile.TemporaryDirectory(prefix="sf_real_state_") as d:
            json_path = os.path.join(d, "metrics.json")
            fake_scene = type("Scene", (), dict(
                name="M10", nx=3, ny=3, blocked=[], starts=[(0, 0)],
                agv_id=["V001"], kinds=["omni"], headings=[0], soc0=[1.0]))()
            fake_grid = type("Grid", (), dict(
                bfs_time=0, bfs_count=0, astar_count=0, astar_time=0,
                local_cache_hits=0, local_cache_miss=0,
                local_cache_evictions=0, local_cache_bytes=0))()
            fake_car = type("Car", (), dict(
                kind="omni", agv="V1", dist=0, work=0))()
            fake_pl = type("Planner", (), dict(
                prepare=lambda self: None,
                dispatch=lambda self: 1,
                step_ms=[], attempt_ms=[], fail_reasons={}, _legfail={},
                plan_rows=[], unserved=[], stage_stats={}, stage_time={},
                slow_steps=[], failure_trace={}, task_trace={},
                path_cache_evictions=0, path_cache_hits=0,
                field_cache_hits=0))()
            rep = dict(
                tasks=1, planned=1, served=1, window=0, warm=0, tail=0,
                throughput=0, backlog_begin=0, backlog_end=0,
                backlog_final=0, on_time=1, on_time_rate=1, late=0,
                beyond_horizon=0, last_finish=1, distance=0,
                work_seconds=0, energy_kwh=0, energy_checked=True,
                min_soc_pct=100, charge_seconds=0, blocked_cells=0,
                cell_conflicts=0, edge_conflicts=0, errors=errors)
            tag = "M10_3000_200agv_research-verifygate_limit1"
            argv = ["run_real.py", "--map", "M10", "--case", "3000",
                    "--agv", "200", "--limit", "1",
                    "--tag", tag, "--json", json_path]
            with mock.patch.object(sys, "argv", argv), \
                    mock.patch.object(run_real, "find_base", return_value=d), \
                    mock.patch.object(run_real, "resolve_paths",
                                      return_value=("m", "t", "f")), \
                    mock.patch.object(run_real.os.path, "exists",
                                      return_value=True), \
                    mock.patch.object(run_real, "load_map",
                                      return_value=fake_scene), \
                    mock.patch.object(run_real, "load_fleet",
                                      return_value=fake_scene), \
                    mock.patch.object(run_real, "load_tasks",
                                      return_value=[]), \
                    mock.patch.object(run_real, "Grid",
                                      return_value=fake_grid), \
                    mock.patch.object(run_real, "Car",
                                      return_value=fake_car), \
                    mock.patch.object(run_real, "Planner",
                                      return_value=fake_pl), \
                    mock.patch.object(run_real, "write_plan"), \
                    mock.patch.object(run_real, "write_paths"), \
                    mock.patch.object(run_real, "verify",
                                      return_value=rep), \
                    mock.patch.object(run_real, "OUT", d):
                with contextlib.redirect_stdout(io.StringIO()):
                    rc = run_real.main()
            with open(json_path, encoding="utf-8") as f:
                saved = json.load(f)
        return rc, saved

    def test_verify_errors_write_failed_state(self):
        rc, saved = self.run_main(["synthetic verification error"])
        self.assertEqual(rc, 2)
        self.assertEqual(saved["verification_state"], "failed")
        self.assertEqual(saved["errors"], ["synthetic verification error"])

    def test_clean_verify_writes_passed_state(self):
        rc, saved = self.run_main([])
        self.assertEqual(rc, 0)
        self.assertEqual(saved["verification_state"], "passed")


class ReleaseVerificationGateTests(unittest.TestCase):
    def test_missing_verification_state_is_not_pass(self):
        gate_dir = os.path.abspath(os.path.join(HERE, "..", "分析脚本"))
        if gate_dir not in sys.path:
            sys.path.insert(0, gate_dir)
        import check_release
        self.assertTrue(check_release.verification_passed(
            {"verification_state": "passed"}))
        for metrics in ({}, {"verification_state": "failed"},
                        {"verification_state": "skipped"},
                        {"verification_state": "unavailable"}):
            self.assertFalse(check_release.verification_passed(metrics), metrics)


class ReleaseGateTests(unittest.TestCase):
    def test_official_tag_requires_official_n(self):
        for tag in ("M10_3000_153agv", "M10_3000_225agv_official",
                    "M10_3000_153agv_final",
                    "M10_3000_153agv_official_home_bonus10",
                    "M10_3000_200agv_final_limit1",
                    "M10_3000_200agv_official_anything",
                    "M10_3000_200agv_final_extra"):
            with self.subTest(tag=tag):
                legal, _ = validate_case_tag(parse_case_tag(tag))
                self.assertFalse(legal)
        for tag in ("M10_3000_200agv_official", "M10_3000_200agv_final",
                    "M10_3000_200agv_official_home_bonus10",
                    "M10_3000_200agv_research-limit500"):
            legal, _ = validate_case_tag(parse_case_tag(tag))
            self.assertTrue(legal, tag)
        for tag in ("M10_3000_153agv_research-small",
                    "M10_3000_153agv_small"):
            legal, _ = validate_case_tag(parse_case_tag(tag))
            self.assertTrue(legal)

    def test_check_basic_rejects_nonofficial_official_tag(self):
        script = os.path.abspath(os.path.join(
            HERE, "..", "分析脚本", "check_basic.py"))
        for tag in ("M10_3000_153agv", "M10_3000_225agv_official"):
            with self.subTest(tag=tag):
                p = subprocess.run(
                    [sys.executable, script, "--tags", tag],
                    cwd=os.path.dirname(script), capture_output=True,
                    text=True, encoding="utf-8", errors="replace")
                self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
                self.assertIn("不在官方五档", p.stdout)

    def test_matrix_rejects_nonofficial_n_before_running(self):
        script = os.path.join(HERE, "run_matrix.py")
        p = subprocess.run(
            [sys.executable, script, "--agv", "153"], cwd=HERE,
            capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("official 只允许", p.stderr)

    def test_run_real_rejects_tag_parameter_mismatch(self):
        script = os.path.join(HERE, "run_real.py")
        p = subprocess.run(
            [sys.executable, script, "--map", "M10", "--case", "3000",
             "--agv", "200", "--tag", "M10_4500_200agv_official"],
            cwd=HERE, capture_output=True, text=True, encoding="utf-8",
            errors="replace")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("与实际参数", p.stderr)

    def test_run_real_without_verifier_returns_3(self):
        """用 import blocker 模拟交付包未附带 verifier；只跑 1 单。"""
        blocker = "\n".join([
            "import builtins, sys",
            "_orig = builtins.__import__",
            "def _block(name, *a, **k):",
            "    if name == 'verifier':",
            "        raise ImportError('blocked for test')",
            "    return _orig(name, *a, **k)",
            "builtins.__import__ = _block",
            "import run_real",
            "sys.exit(run_real.main())",
        ])
        tag = "M10_3000_200agv_research-verifygate_limit1"
        for extra in ([], ["--no-verify"]):
            with self.subTest(extra=extra):
                p = subprocess.run(
                    [sys.executable, "-c", blocker, "--map", "M10",
                     "--case", "3000", "--agv", "200", "--limit", "1",
                     "--tag", tag] + extra,
                    cwd=HERE, capture_output=True, text=True, encoding="utf-8",
                    errors="replace", timeout=120)
                self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
                self.assertIn("未校验", p.stdout)

    def test_cmp_ref_failure_is_nonzero(self):
        script = os.path.abspath(os.path.join(
            HERE, "..", "分析脚本", "cmp_ref.py"))
        code = "\n".join([
            "import sys",
            "sys.path.insert(0, %r)" % os.path.dirname(script),
            "import cmp_ref",
            "m=dict(window=4499,b0=45,b1=45,b2=0,single=300,last=4700,",
            "       dist=1000000,served=5195,total=5195,late=0,unknown=0,duplicate=0)",
            "cmp_ref.metrics=lambda tag: (tag, 'M10_4500', m)",
            "sys.exit(cmp_ref.main(['--tags', 'synthetic_failure']))",
        ])
        p = subprocess.run([sys.executable, "-c", code],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("window", p.stdout)


class CacheWindowTests(unittest.TestCase):
    def test_window_cache_matches_full_field_path(self):
        g = Grid(8, 6, [(3, 0), (3, 1), (3, 2)])
        start, goal = (0, 1), (7, 4)
        full = g.local_path(start, goal, radius=10, use_cache=False)
        cached = g.local_path(start, goal, radius=10, use_cache=True)
        again = g.local_path(start, goal, radius=10, use_cache=True)
        self.assertEqual(full, cached)
        self.assertEqual(full, again)
        self.assertEqual(g.local_cache_hits, 1)
        self.assertGreater(g.local_cache_bytes, 0)

    def test_cache_budget_evicts(self):
        g = Grid(8, 6, [])
        g.local_cache_budget = 1
        g.local_path((0, 0), (7, 5), radius=20, use_cache=True)
        self.assertEqual(len(g.local_cache), 0)  # 单条超预算不缓存
        g.local_cache_budget = 1024 * 1024
        for y in range(6):
            g.local_path((0, y), (7, 5 - y), radius=20, use_cache=True)
        self.assertLessEqual(g.local_cache_bytes, g.local_cache_budget)


if __name__ == "__main__":
    unittest.main(verbosity=2)
