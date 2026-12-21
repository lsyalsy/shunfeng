# -*- coding: utf-8 -*-
"""verifier/check_basic 的故障注入回归测试。

运行：python test_verifier.py
小图和命令行回归均在临时目录输出，命令行检查另需正式输入。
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
from data_io import (parse_case_tag, validate_case_tag, Task,  # noqa: E402
                     load_tasks)

MAP = {
    "列数": 3, "行数": 3, "障碍物坐标": [],
    "上料点": [{"编号": "U1", "横坐标": 0, "纵坐标": 0}],
    "下料点": [{"编号": "D1", "横坐标": 2, "纵坐标": 0,
               "所属发运卡位": "C1"}],
    "发运卡位": [{"编号": "C1", "横坐标": 2, "纵坐标": 2}],
    "充电位": [], "等候格": [],
    "运行参数": {"单笼时限(秒)": 1200, "放笼耗时(秒)": 10,
               "取笼耗时(秒)": {"全向": 16, "差速": 14},
               "旋转耗时(秒)": {"全向": 5, "差速": 2}},
}
TASK_HEADER = ["任务编号", "到达批次", "发车批次", "到达时刻(秒)", "发车时刻(秒)",
               "上料点", "下料点", "发运卡位", "流向编号", "优先级",
               "最晚完成时刻(秒)"]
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
                       [["T1", "B1", "F1", 0, depart, "U1", "D1", "C1",
                         "C1", "中", ""]])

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

    def write_fleet(self, x, y, head, soc=100):
        self.write_csv(self.fleet_p, FLEET_HEADER,
                       [["V001", "全向", x, y, head, soc]])

    def rewrite_task(self, **changes):
        with open(self.task_p, encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            rows = list(reader)
            fields = reader.fieldnames
        rows[0].update(changes)
        self.write_csv(self.task_p, fields, [[r[k] for k in fields] for r in rows])

    def run_verify(self, **kwargs):
        opts = dict(horizon=40, warm=5, win_end=35,
                    fleet_path=self.fleet_p, fleet_n=1)
        opts.update(kwargs)
        return verify(self.map_p, self.task_p, self.plan_p, self.path_p, **opts)

    def assert_has_error(self, needle):
        rep = self.run_verify()
        self.assertTrue(rep["errors"], "预期校验失败，但 errors 为空")
        self.assertTrue(any(needle in e for e in rep["errors"]),
                        f"未找到 {needle!r}：{rep['errors']}")

    def test_card_is_impassable(self):
        scene = dict(MAP, 发运卡位=[dict(编号="C1", 横坐标=1, 纵坐标=0)])
        with open(self.map_p, "w", encoding="utf-8") as f:
            json.dump(scene, f)
        self.assert_has_error("穿障碍")

    def test_empty_departure_before_release(self):
        self.rewrite_task(**{"到达时刻(秒)": "0.5"})
        self.assert_has_error("任务到达前开始空驶")

    def test_valid_sample_passes(self):
        rep = self.run_verify()
        self.assertEqual(rep["errors"], [], rep["errors"])
        self.assertEqual(rep["served"], 1)
        self.assertEqual(rep["late"], 0)

    def test_out_of_bounds_before_flattening(self):
        for xy in [(0, 3), (2, -3), (3, 0)]:
            with self.subTest(xy=xy):
                trace = self.trace.copy()
                trace[18] = (*xy, "move", 0)  # 前两组编码后与 (1, 0) 相同
                self.write_paths(trace)
                self.assert_has_error("坐标越界")

    def test_unknown_heading_and_false_start(self):
        for action, heading, needle in [("wait", 4, "朝向"), ("start", 0, "start")]:
            with self.subTest(action=action):
                self.trace[30] = (2, 0, action, heading)
                self.write_paths(self.trace)
                self.assert_has_error(needle)

    def test_no_instant_rotation_during_wait_or_service(self):
        for when in [3, 25, 30]:
            with self.subTest(when=when):
                self.write_paths([(x, y, a, int(t >= when))
                                  for t, (x, y, a, _) in enumerate(self.trace)])
                self.assert_has_error("转向")

    def test_turn_requires_contiguous_paid_seconds(self):
        for kind, head, secs in [("全向", 1, 5), ("差速", 1, 2), ("差速", 2, 4)]:
            for bad in (False, True):
                with self.subTest(kind=kind, head=head, bad=bad):
                    self.write_csv(self.fleet_p, FLEET_HEADER, [
                        ["V001", "全向", 0, 1, "N", 100],
                        ["V002", kind, 1, 1, "N", 100]])
                    rows = [["V001", "全向", t, t, *row]
                            for t, row in enumerate(self.trace)]
                    rows.extend([["V002", kind, 0, 0, 1, 1, "start", 0],
                                 ["V002", kind, 1, 1, 1, 1, "wait" if bad else "turn", 0],
                                 ["V002", kind, 2, secs, 1, 1, "turn", 0],
                                 ["V002", kind, secs+1, secs+1, 2 if head == 1 else 1,
                                  1 if head == 1 else 2, "move", head]])
                    self.write_csv(self.path_p, PATH_HEADER, rows)
                    errors = self.run_verify(fleet_n=2)["errors"]
                    if bad:
                        self.assertTrue(any("转向" in e for e in errors), errors)
                    else:
                        self.assertEqual(errors, [])

    def test_turn_completion_can_be_recorded_on_last_turn_second(self):
        self.write_paths(self.trace[:30] + [(2, 0, "turn", 0)] * 4
                         + [(2, 0, "turn", 1), (2, 0, "wait", 1)])
        self.assertEqual(self.run_verify()["errors"], [])

    def test_clipped_return_avoids_dangling_turn_and_preserves_occupancy(self):
        from planner import clip_return
        occ = [(t, (2, 0), "turn", 0) for t in range(36, 41)]
        occ.append((41, (1, 0), "move", 3))
        for horizon in (36, 40, 41):
            clipped = clip_return(occ, horizon)
            self.assertEqual([e[:2] for e in clipped], [e[:2] for e in occ if e[0] <= horizon])
            self.assertEqual(clipped, occ if horizon == 41 else
                             [(t, (2, 0), "wait", 0) for t in range(36, horizon+1)])
        self.write_paths(self.trace[:36] + [(2, 0, "turn", 0)] * 5)
        self.assert_has_error("转向")
        self.write_paths(self.trace[:36] + [(*cell, a, h) for _, cell, a, h
                                          in clip_return(occ, 40)])
        self.assertEqual(self.run_verify()["errors"], [])

    def test_unplanned_handling_is_rejected_even_on_idle_vehicle(self):
        for action in ("pick", "drop"):
            with self.subTest(action=action):
                self.trace[35] = (2, 0, action, 0)
                self.write_paths(self.trace)
                self.assert_has_error("未匹配计划")
        self.write_paths(self.make_trace())
        self.write_csv(self.fleet_p, FLEET_HEADER, [
            ["V001", "全向", 0, 1, "N", 100], ["V002", "全向", 2, 2, "N", 100]])
        with open(self.path_p, "a", encoding="utf-8", newline="") as f:
            csv.writer(f).writerows([["V002", "全向", 0, 0, 2, 2, "start", 0],
                                     ["V002", "全向", 1, 16, 2, 2, "pick", 0]])
        errors = self.run_verify(fleet_n=2)["errors"]
        self.assertTrue(any("V002" in e and "未匹配计划" in e for e in errors), errors)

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

    def test_tampered_pick_witness_is_error(self):
        # 轨迹仍在 t=1 到达 U、t=2..17 取笼；把见证改成取笼中间的 t=5。
        self.write_plan([["T", "T1", "V001", 0, 5, 29]])
        self.assert_has_error("见证时刻与轨迹不符")

    def test_tampered_finish_witness_is_error(self):
        self.write_plan([["T", "T1", "V001", 0, 1, 28]])
        self.assert_has_error("见证时刻与轨迹不符")

    def test_next_task_cannot_start_before_previous_drop_finish(self):
        self.rewrite_task(**{"任务编号": "T2"})
        with open(self.task_p, encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            rows = list(reader)
            fields = reader.fieldnames
        rows.append(dict(rows[0], 任务编号="T1"))
        self.write_csv(self.task_p, fields,
                       [[r[k] for k in fields] for r in rows])
        row1 = ["T", "T1", "V001", 0, 1, 29]
        row2 = ["T", "T2", "V001", 20, 1, 29]
        self.write_plan([row1, row2])
        self.assert_has_error("提前开启下一任务")

    def test_flow_card_mismatch_is_error(self):
        self.rewrite_task(**{"流向编号": "C999"})
        self.assert_has_error("流向")

    def test_drop_card_ownership_mismatch_is_error(self):
        self.rewrite_task(**{"发运卡位": "C999", "流向编号": "C999"})
        # C999 本身不存在，也必须在归属/卡位检查中失败。
        self.assert_has_error("发运卡位")

    def test_arrival_batch_mismatch_is_error(self):
        header = TASK_HEADER
        row = ["T1", "B1", "F1", 0, 1000, "U1", "D1", "C1", "C1", "中", ""]
        row2 = ["T2", "B1", "F2", 1, 1000, "U1", "D1", "C1", "C1", "中", ""]
        self.write_csv(self.task_p, header, [row, row2])
        self.write_plan([["T", "T1", "V001", 0, 1, 29]])
        self.assert_has_error("到达批次")

    def test_low_soc_without_charge_is_error(self):
        # 初始 1%，仅取放就耗尽；正式规则不允许无充电见证。
        self.write_fleet(0, 1, "N", soc=1)
        self.assert_has_error("低电后未充电")

    def test_moving_second_cannot_be_labelled_wait_to_hide_energy(self):
        trace = [list(item) for item in self.trace]
        trace[1] = (0, 0, "wait", 0)  # t=1 实际 (0,1)->(0,0)，却标 wait
        self.write_paths(trace)
        self.assert_has_error("动作与位移不一致")

    def test_same_cell_cannot_be_labelled_move(self):
        trace = [list(item) for item in self.trace]
        trace[30] = (2, 0, "move", 0)
        self.write_paths(trace)
        self.assert_has_error("动作与位移不一致")

    def test_charge_cell_coordinates_use_xy_not_flat_index(self):
        with open(self.map_p, encoding="utf-8") as f:
            mp = json.load(f)
        mp["充电位"] = [{"编号": "E1", "横坐标": 0, "纵坐标": 0}]
        mp["运行参数"]["低电量触发(%)"] = 0
        with open(self.map_p, "w", encoding="utf-8") as f:
            json.dump(mp, f, ensure_ascii=False)
        trace = [(x, y, a, h) for x, y, a, h in self.trace]
        # 只验证充电位置把 flat cell 正确还原为 (x,y)；其他能量/任务
        # 错误不是本测试的断言对象，满电离开由官方专项轨迹覆盖。
        trace = [(0, 0, "charge" if 1 <= t <= 4 else a, h)
                 for t, (x, y, a, h) in enumerate(trace)]
        self.write_fleet(0, 0, "N", soc=100)
        self.write_paths(trace)
        rep = self.run_verify()
        self.assertFalse(any("充电动作不在充电格" in e for e in rep["errors"]),
                         rep["errors"])

    def test_soc_over_100_is_input_error(self):
        self.write_fleet(0, 1, "N", soc=101)
        self.assert_has_error("初始电量百分比非法")

    def test_dispatch_reserve_is_checked_at_start_zero(self):
        with open(self.map_p, encoding="utf-8") as f:
            mp = json.load(f)
        mp["充电位"] = [{"编号": "E1", "横坐标": 0, "纵坐标": 2}]
        mp["运行参数"]["满电容量(千瓦时)"] = 0.02  # 72 kWs
        mp["运行参数"]["低电量触发(%)"] = 0       # 只隔离派单 reserve 检查
        with open(self.map_p, "w", encoding="utf-8") as f:
            json.dump(mp, f, ensure_ascii=False)
        # 45% = 32.4 kWs，任务实际作业 29 秒后仍剩 3.4；但少于
        # 29 + D(2,0) 到 E1(0,2) 的 4 米预留 = 33 kWs。
        self.write_fleet(0, 1, "N", soc=45)
        rep = self.run_verify()
        self.assertTrue(any("派单电量不足" in e for e in rep["errors"]),
                        rep["errors"])
        self.assertFalse(any("低电后未充电" in e for e in rep["errors"]),
                         rep["errors"])

    def test_case_id_mismatch_is_error(self):
        rep = self.run_verify(expected_case="OTHER")
        self.assertTrue(any("算例编号" in e for e in rep["errors"]), rep["errors"])

    def test_missing_path_vehicle_still_occupies_initial_cell(self):
        # 第二台官方车没有 path 行，应按 (0,0) 全程静止占位。V001 在 t=1
        # 驶入 (0,0)，必须与这台“隐形停放车”报同格冲突。
        self.write_csv(
            self.fleet_p, FLEET_HEADER,
            [["V001", "全向", 0, 1, "N", 100],
             ["V002", "全向", 0, 0, "N", 100]])
        rep = self.run_verify(fleet_n=2)
        self.assertGreater(rep["cell_conflicts"], 0, rep["errors"])

    def test_energy_unchecked_without_fleet_is_explicit(self):
        rep = self.run_verify(fleet_path=None)
        self.assertFalse(rep["energy_checked"])
        self.assertIsNone(rep["min_soc_pct"])

    def test_failed_verification_marks_json_failed(self):
        import run_real
        from unittest import mock
        with tempfile.TemporaryDirectory(prefix="sf_real_state_") as d:
            json_path = os.path.join(d, "metrics.json")
            fake_scene = type("Scene", (), dict(
                name="M10", nx=3, ny=3, blocked=[], starts=[(0, 0)], params={},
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
                path_cache_evictions=0, path_cache_hits=0, field_cache_hits=0))()
            fake_args = type("Args", (), dict(
                base=None, map="M10", case="3000", agv=200,
                fleet_kind="original", limit=1, viz=0,
                tag="M10_3000_200agv_research-verifygate_limit1",
                json=json_path, no_verify=False, set=[]))()
            bad_rep = dict(
                tasks=1, planned=1, served=1, window=0, warm=0, tail=0,
                throughput=0, backlog_begin=0, backlog_end=0,
                backlog_final=0, on_time=1, on_time_rate=1, late=0,
                beyond_horizon=0, last_finish=1, distance=0,
                work_seconds=0, energy_kwh=0, energy_checked=True,
                min_soc_pct=100, charge_seconds=0, blocked_cells=0,
                cell_conflicts=0, edge_conflicts=0, errors=["synthetic"])
            argv = ["run_real.py", "--map", "M10", "--case", "3000",
                    "--agv", "200", "--limit", "1",
                    "--tag", fake_args.tag, "--json", json_path, "--output-dir", d]
            with mock.patch.object(sys, "argv", argv), \
                    mock.patch.object(run_real, "dataset_identity",
                                      return_value={"sha256": "test", "files": {}}), \
                    mock.patch.object(run_real, "find_base", return_value=d), \
                    mock.patch.object(run_real, "resolve_paths",
                                      return_value=("m", "t", "f")), \
                    mock.patch.object(run_real, "dataset_identity",
                                      return_value={"sha256": "test"}), \
                    mock.patch.object(run_real.os.path, "exists", return_value=True), \
                    mock.patch.object(run_real, "load_map", return_value=fake_scene), \
                    mock.patch.object(run_real, "load_fleet", return_value=fake_scene), \
                    mock.patch.object(run_real, "load_tasks", return_value=[]), \
                    mock.patch.object(run_real, "Grid", return_value=fake_grid), \
                    mock.patch.object(run_real, "Car", return_value=fake_car), \
                    mock.patch("arrival.ArrivalPlanner", return_value=fake_pl), \
                    mock.patch.object(run_real, "write_plan"), \
                    mock.patch.object(run_real, "write_paths"), \
                    mock.patch.object(run_real, "trajectory_identity",
                                      return_value={"plan": {"sha256": "test", "path": "p"},
                                                    "paths": {"sha256": "test", "path": "q"}}), \
                    mock.patch.object(run_real, "trajectory_identity",
                                      return_value={"plan": {"sha256": "test"},
                                                    "paths": {"sha256": "test"}}), \
                    mock.patch.object(run_real, "verify", return_value=bad_rep), \
                    mock.patch.object(run_real, "OUT", d):
                rc = run_real.main()
            self.assertEqual(rc, 2)
            with open(json_path, encoding="utf-8") as f:
                saved = json.load(f)
            self.assertEqual(saved["verification_state"], "failed")
            self.assertEqual(saved["errors"], ["synthetic"])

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
                agv_id=["V001"], kinds=["omni"], headings=[0], soc0=[1.0],
                params={"满电容量(千瓦时)": 4.0}))()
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
                    "--offline-research",
                    "--tag", tag, "--json", json_path]
            with mock.patch.object(sys, "argv", argv), \
                    mock.patch.object(run_real, "dataset_identity",
                                      return_value={"sha256": "test", "files": {}}),\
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
                    mock.patch("charge_audit.audit_paths", return_value={"passed": True, "errors": []}), \
                    mock.patch.object(run_real, "write_plan"), \
                    mock.patch.object(run_real, "write_paths"), \
                    mock.patch.object(run_real, "trajectory_identity", return_value={}), \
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
        # 此测试使用离线模拟，在线发布和计时验收仍应拒绝放行。
        self.assertEqual(rc, 4)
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
            with self.subTest(extra=extra), tempfile.TemporaryDirectory() as output:
                p = subprocess.run(
                    [sys.executable, "-c", blocker, "--map", "M10",
                     "--case", "3000", "--agv", "200", "--limit", "1",
                     "--tag", tag, "--output-dir", output] + extra,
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


class StrictInputTests(unittest.TestCase):
    def test_unknown_point_does_not_silently_drop_task(self):
        import tempfile
        from data_io import Scene
        sc = Scene(name="X", nx=3, ny=3, blocked=[], upoints={"U1": (0, 0)},
                   dpoints={"D1": (2, 0)}, cards={}, chargers=[], waits=[],
                   params={"单笼时限(秒)": 1200})
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "tasks.csv")
            with open(p, "w", encoding="utf-8-sig", newline="") as f:
                w = csv.writer(f)
                w.writerow(TASK_HEADER)
                w.writerow(["T1", "B1", "F1", 0, 200, "U1", "MISSING",
                            "C1", "C1", "中", ""])
            with self.assertRaises(ValueError):
                load_tasks(sc, p)

    def test_deadline_uses_map_time_limit(self):
        t = Task("T", 10, 500, (0, 0), (1, 1), "", "", "中", None)
        t.horizon_limit = 300
        self.assertEqual(t.deadline, 310)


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
