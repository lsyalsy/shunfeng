# -*- coding: utf-8 -*-
"""SIPP 安全区间与轨迹展开的小型不变量测试。"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from core import Car, Grid, Reservation  # noqa: E402
from data_io import Scene  # noqa: E402
from planner import Planner  # noqa: E402


def make_planner():
    scene = Scene("T", 5, 3, [], {"U": (0, 0)}, {"D": (4, 0)}, {},
                  [], [], {"放笼耗时(秒)": 2,
                           "取笼耗时(秒)": {"全向": 2, "差速": 2},
                           "旋转耗时(秒)": {"全向": 0, "差速": 2}})
    grid = Grid(5, 3, [])
    car = Car(0, "V1", "omni", 1, (0, 0), 14400)
    pl = Planner(scene, grid, [car], [], horizon=100,
                 spacetime_fallback=True, sipp_time_ms=1000)
    pl.fD[(4, 0)] = grid.field((4, 0))
    return pl, car


class SIPPTests(unittest.TestCase):
    def test_safe_intervals_complement_occupancy_and_park(self):
        pl, _ = make_planner()
        r = pl.res
        r.add([(3, (1, 0)), (4, (1, 0)), (8, (1, 0))], me=7)
        r.set_park((1, 0), 20, 8)
        iv = pl._safe_intervals((1, 0), me=0, horizon=12)
        self.assertEqual(iv, [(0, 2), (5, 7)])
        # 本车旧预约不应阻塞自己。
        own = pl._safe_intervals((1, 0), me=7, horizon=12)
        self.assertEqual(own, [(0, 7)])

    def test_safe_intervals_since_departure_equal_clipped_full_intervals(self):
        pl, _ = make_planner()
        cell = (1, 0)
        pl.res.add([(t, cell) for t in (1, 2, 3, 6, 9)], me=7)
        pl.res.add([(t, cell) for t in (4, 7)], me=0)
        pl.res.set_park(cell, 8, 10)
        for me in (0, 7, 8, 9):
            full = pl._safe_intervals(cell, me, 12)
            for start in range(14):
                expected = [(max(a, start), b) for a, b in full if b >= start]
                self.assertEqual(pl._safe_intervals(cell, me, 12, start), expected)

    def test_safe_interval_cache_invalidates_on_every_reservation_mutation(self):
        pl, _ = make_planner()
        first = pl._safe_intervals((1, 0), me=0, horizon=12)
        self.assertEqual(first, [(0, 12)])
        self.assertEqual(pl._safe_intervals((1, 0), me=0, horizon=12), first)
        self.assertGreaterEqual(pl.safe_interval_cache_hits, 1)
        # 不经过 Planner._reservation_rev 的直接预约新增也必须失效。
        pl.res.add([(3, (1, 0)), (4, (1, 0))], me=7)
        self.assertEqual(pl._safe_intervals((1, 0), me=0, horizon=12),
                         [(0, 2), (5, 12)])
        pl.res.set_park((1, 0), 8, 8)
        self.assertEqual(pl._safe_intervals((1, 0), me=0, horizon=12),
                         [(0, 2), (5, 7)])
        pl.res.clear_park((1, 0), 8)
        self.assertEqual(pl._safe_intervals((1, 0), me=0, horizon=12),
                         [(0, 2), (5, 12)])

    def test_deterministic_task_state_budget_stops_only_sipp_fallback(self):
        from types import SimpleNamespace
        from unittest import mock
        pl, _ = make_planner()
        pl.spacetime_fallback = True
        pl.sipp_attempt_states = 7
        pl.sipp_task_states = 10
        pl._active_task = SimpleNamespace(tid="T-budget")
        pl._dispatch_round = 0
        path_fn = lambda cur, av, head: [cur, (1, 0)]
        calls = []

        def fake_sipp(*args, **kwargs):
            calls.append(pl.sipp_max_states)
            pl._sipp_last_states = pl.sipp_max_states
            return None

        with mock.patch.object(pl, "_plan_leg_greedy", return_value=None), \
                mock.patch.object(pl, "_plan_leg_sipp", side_effect=fake_sipp):
            kwargs = dict(route_kind="empty", max_wait=1)
            pl.plan_leg((0, 0), 1, "omni", 0, (1, 0), path_fn, 0, **kwargs)
            pl.plan_leg((0, 0), 1, "omni", 0, (1, 0), path_fn, 0, **kwargs)
            pl.plan_leg((0, 0), 1, "omni", 0, (1, 0), path_fn, 0, **kwargs)
        self.assertEqual(calls, [7, 3])
        self.assertGreater(pl._sipp_state_budget_exhausted, 0)

    def test_sipp_avoids_temporary_occupancy(self):
        pl, car = make_planner()
        pl.res.add([(2, (1, 0)), (3, (1, 0)), (4, (1, 0))], me=1)
        r = pl._plan_leg_sipp((0, 0), 1, "omni", 0, (2, 0), 0, hold=0)
        self.assertIsNotNone(r)
        occ, arrival, head = r
        for t, cell, act, h in occ:
            if cell == (1, 0):
                self.assertFalse(2 <= t <= 4, "SIPP 驶入了已占用区间")
        self.assertEqual(arrival, occ[-1][0])
        self.assertEqual(occ[-1][1], (2, 0))
        # 父链回溯必须逐秒连续，且等待/转向不能改变位置。
        previous = (0, 0)
        for expected_t, (t, cell, act, _h) in enumerate(occ, start=1):
            self.assertEqual(t, expected_t)
            if act == "move":
                self.assertEqual(
                    abs(cell[0] - previous[0]) + abs(cell[1] - previous[1]), 1)
            else:
                self.assertEqual(cell, previous)
            previous = cell

    def test_sipp_rejects_permanently_blocked_target(self):
        pl, _ = make_planner()
        pl.res.set_park((2, 0), 1, 0)  # 1 号车从 t=0 起永久占用
        r = pl._plan_leg_sipp((0, 0), 1, "omni", 0, (2, 0), 0, hold=0)
        self.assertIsNone(r)

    def test_sipp_can_leave_on_last_safe_second(self):
        pl, _ = make_planner()
        # 当前格 (0,0) 只在 t=4 被他车占用，故 ego 的区间末端为 3；
        # 目标格 (1,0) 在 t=1..3 被占，最早只能 t=4 到达。合法动作是
        # t=3 离开 (0,0)、t=4 到达 (1,0)，t=4 不再占用旧格。
        pl.res.add([(4, (0, 0))], me=1)
        pl.res.add([(1, (1, 0)), (2, (1, 0)), (3, (1, 0))], me=2)
        r = pl._plan_leg_sipp((0, 0), 1, "omni", 0, (1, 0), 3, hold=0)
        self.assertIsNotNone(r)
        occ, arrival, _ = r
        self.assertEqual(arrival, 4)
        self.assertEqual(occ[-1], (4, (1, 0), "move", 1))
    def test_axis_path_cache_does_not_reuse_static_path(self):
        pl, _ = make_planner()
        pl.axis_routing = True
        start, target, head, kind = (0, 0), (4, 2), 1, "omni"
        # 模拟 serve() 开头的普通预估寻路：它会先写 static 缓存。
        pl._static_paths[(start, target, head, kind, "static")] = (
            (0, 0), (1, 0), (2, 0), (3, 0), (4, 0), (4, 1), (4, 2))
        calls = []

        def path_fn(cur, av, hd):
            calls.append(cur)
            return [(0, 0), (0, 1), (1, 1), (2, 1), (3, 1), (4, 1), (4, 0)]

        r = pl.plan_leg(start, head, kind, 0, target, path_fn, 0,
                        route_kind="empty")
        self.assertIsNotNone(r)
        # 无 av 时轴序包装直接返回自身路径，不调用原始 fn；empty 先
        # y 后 x，首步应为 (0,1)，而不是 static 缓存的 x 优先路径。
        self.assertEqual(r[0][0][1], (0, 1), "首步应执行 empty 的 y 轴序")
        axis_key = (start, target, head, kind, "axis:empty")
        self.assertIn(axis_key, pl._static_paths)
        self.assertNotIn("axis:loaded", pl._static_paths)
        # static 五元组必须能被普通 greedy 命中；serve() 写入使用同一键。
        static_key = (start, target, head, kind, "static")
        pl._static_paths[static_key] = ((0, 0), (1, 0), (2, 0), (3, 0),
                                        (4, 0), (4, 1), (4, 2))
        before = pl.path_cache_hits
        cached = pl._plan_leg_greedy(start, head, kind, 0, target, path_fn, 0)
        self.assertIsNotNone(cached)
        self.assertEqual(pl.path_cache_hits, before + 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
