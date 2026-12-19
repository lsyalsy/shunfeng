# -*- coding: utf-8 -*-
"""确认无静态停车避让时，载货 fallback 复用的是同一距离场。"""
from __future__ import annotations

import unittest

import numpy as np

from core import Car, Grid, Reservation
from data_io import Scene, Task
from planner import Planner


class LoadedFallbackFieldTests(unittest.TestCase):
    def test_mixed_coordinate_types_reuse_one_compiled_signature(self):
        try:
            import numba
        except ImportError:
            self.skipTest("可选 Numba 不可用")
        g = Grid(60, 8, [(20, 3)])
        g.use_numba = g.use_numba_path = True
        g.warm_numba_path()
        reference = Grid(60, 8, [(20, 3)])
        expected = reference.path((1, 3), (55, 3), reference.field((55, 3)), 1)
        for dtype in (int, np.int32, np.int64):
            start, goal = (dtype(1), dtype(3)), (dtype(55), dtype(3))
            field = g.field(goal, box=(0, 0, 60, 8), src=start)
            path = g.path(start, goal, field, dtype(1))
            self.assertEqual(path, expected)
            self.assertTrue(all(type(x) is int for xy in path for x in xy))
            if dtype is int and not numba.config.DISABLE_JIT:
                signatures = (list(g._numba_bfs.signatures), list(g._numba_path.signatures))
            if not numba.config.DISABLE_JIT:
                self.assertEqual(signatures, (g._numba_bfs.signatures, g._numba_path.signatures))

    def test_fd_field_equals_plain_field_without_static_park(self):
        g = Grid(12, 9, {(5, 4), (5, 5)})
        goal = (9, 6)
        cached = g.field(goal, frozenset())
        plain = g.field(goal)
        np.testing.assert_array_equal(cached, plain)

    def test_field_with_extra_avoid_is_not_reused_as_plain(self):
        g = Grid(12, 9, set())
        goal = (9, 6)
        plain = g.field(goal)
        blocked = g.field(goal, frozenset({(7, 6)}))
        self.assertFalse(np.array_equal(plain, blocked))


class FreeWindowEquivalenceTests(unittest.TestCase):
    def make_planner(self, horizon=100):
        scene = Scene("T", 5, 3, [], {}, {}, {}, [], [], {
            "放笼耗时(秒)": 1,
            "取笼耗时(秒)": {"全向": 1, "差速": 1},
            "旋转耗时(秒)": {"全向": 0, "差速": 0},
        })
        car = Car(0, "V1", "omni", 1, (0, 0), 14400)
        return Planner(scene, Grid(5, 3, []), [car], [], horizon=horizon)

    @staticmethod
    def reference_free_window(res, cell, t_from, dur, me, horizon):
        """逐秒参考实现：与优化前的正式代码语义一致。"""
        t = t_from
        p = res.park.get(cell)
        if p is not None and p[0] != me and t >= p[1]:
            return horizon + 1
        while t <= horizon:
            if p is not None and p[0] != me and t >= p[1]:
                return horizon + 1
            if p is not None and p[0] != me and t < p[1] and t + dur >= p[1]:
                t = p[1]
                continue
            row = res.occ.get(cell)
            if row is not None:
                end = min(horizon, t + dur)
                bad = row.find(b"\x01", t, end + 1)
                if bad < 0:
                    if t + dur <= horizon:
                        return t
                    return horizon + 1
                t = bad + 1
            elif t + dur <= horizon:
                return t
            else:
                return horizon + 1
        return horizon + 1

    def test_future_park_inside_hold_window_is_rejected(self):
        pl = self.make_planner(horizon=200)
        cell = (2, 1)
        pl.res.set_park(cell, 1, 100)
        # 原实现只检查 t_from=90 时的 park，忽略 [90,100] 内生效的占位。
        self.assertEqual(pl._free_window(cell, 90, 10, 0), 201)
        # 90..99 的保持窗口不跨越 100，可以完整使用。
        self.assertEqual(pl._free_window(cell, 90, 9, 0), 90)
        # 本车自己的 park 不阻塞。
        pl.res.set_park(cell, 0, 100)
        self.assertEqual(pl._free_window(cell, 90, 10, 0), 90)

    def test_random_intervals_and_parking_match_reference(self):
        import random
        rng = random.Random(731)
        cell = (2, 1)
        for trial in range(100):
            pl = self.make_planner()
            res = pl.res
            for t in range(0, 101):
                if rng.random() < 0.35:
                    res.add([(t, cell)])
            if trial % 3 == 0:
                res.set_park(cell, 1, rng.randrange(0, 101))
            for t0 in (0, 1, 7, 23, 60, 99, 101):
                for dur in (0, 1, 2, 14, 30):
                    expected = self.reference_free_window(
                        res, cell, t0, dur, 0, pl.horizon)
                    actual = pl._free_window(cell, t0, dur, 0)
                    self.assertEqual(actual, expected, (trial, t0, dur))


class DeadlineLowerBoundTests(unittest.TestCase):
    def make_planner(self, enabled):
        scene = Scene("T", 5, 1, [], {}, {}, {}, [], [], {
            "放笼耗时(秒)": 1,
            "取笼耗时(秒)": {"全向": 1, "差速": 1},
            "旋转耗时(秒)": {"全向": 0, "差速": 0},
        })
        car = Car(0, "V1", "omni", 1, (0, 0), 14400)
        return Planner(scene, Grid(5, 1, []), [car], [], horizon=100,
                       deadline_lower_bound=enabled)

    def test_global_static_distance_does_not_prune_feasible_arrival(self):
        pl = self.make_planner(True)
        g = pl.g
        field = g.field((4, 0))
        path = g.path((0, 0), (4, 0), field, 1)
        result = pl.plan_leg((0, 0), 1, "omni", 0, (4, 0),
                             lambda *_: path, 0, latest_target=4,
                             remaining_field=field)
        self.assertIsNotNone(result)
        self.assertEqual(result[1], 4)

    def test_impossible_arrival_is_rejected_at_intermediate_cell(self):
        pl = self.make_planner(True)
        g = pl.g
        field = g.field((4, 0))
        path = g.path((0, 0), (4, 0), field, 1)
        result = pl.plan_leg((0, 0), 1, "omni", 0, (4, 0),
                             lambda *_: path, 0, latest_target=3,
                             remaining_field=field)
        self.assertIsNone(result)
        self.assertFalse(pl.res.edges)

    def test_next_cell_deadline_does_not_prune_alternative_route(self):
        # 从 (0,0) 经 (1,0) 到 (2,0) 只需 2 秒。若在 (1,0) 发现
        # t=2 + 剩余1 > latest=2，也不能否决：车辆已经到达目标。
        # 该测试锁定“只能对当前格做整段下界否决”的语义。
        pl = self.make_planner(True)
        result = pl.plan_leg((0, 0), 1, "omni", 0, (2, 0),
                             lambda *_: [(0, 0), (1, 0), (2, 0)],
                             0, latest_target=2)
        self.assertIsNotNone(result)
        self.assertEqual(result[1], 2)


class CandidateOptimisticBoundTests(unittest.TestCase):
    def test_diff_car_with_aligned_head_is_not_pruned_by_four_second_guess(self):
        scene = Scene("T", 5, 5, [], {"U": (0, 0)}, {"D": (0, 4)}, {},
                      [], [], {"放笼耗时(秒)": 1,
                               "取笼耗时(秒)": {"全向": 1, "差速": 1},
                               "旋转耗时(秒)": {"全向": 0, "差速": 2}})
        grid = Grid(5, 5, [])
        # 车头朝西，空驶首步也是向西，实际转向为 0；载货首次仅转 90°。
        # 旧候选公式给空驶固定 +4s，会在 deadline=9 时错误剔除这台车。
        car = Car(0, "V1", "diff", 3, (1, 0), 14400)
        task = Task("T1", 0, 10000, (0, 0), (0, 4), "", "", "高", 9)
        task.horizon_limit = 10000
        pl = Planner(scene, grid, [car], [task], horizon=100,
                     energy_guard=False)
        pl.prepare()
        tu = pl._u_free(task)
        pool = pl._candidates(task, None, True, tu)
        self.assertEqual([c.i for c in pool], [0])
        self.assertTrue(pl.serve(car, task, tu), pl.fail_reasons)
        self.assertEqual(pl.plan_rows[0]["finish"], 9)


class CandidateWindowGuardTests(unittest.TestCase):
    def make_planner(self, deadline):
        scene = Scene("T", 5, 5, [], {"U": (0, 0)}, {"D": (0, 4)}, {},
                      [], [], {"放笼耗时(秒)": 1,
                               "取笼耗时(秒)": {"全向": 1, "差速": 1},
                               "旋转耗时(秒)": {"全向": 0, "差速": 2}})
        grid = Grid(5, 5, [])
        car = Car(0, "V1", "omni", 3, (1, 0), 14400)
        task = Task("T1", 0, 10000, (0, 0), (0, 4), "", "", "高", deadline)
        task.horizon_limit = 10000
        pl = Planner(scene, grid, [car], [task], horizon=300,
                     energy_guard=False, candidate_window_guard=True)
        pl.prepare()
        return pl, car, task

    def test_feasible_windows_remain_candidates(self):
        pl, car, task = self.make_planner(7)
        pool = pl._candidates(task, None, True, pl._u_free(task))
        self.assertEqual([c.i for c in pool], [0])

    def test_occupied_pick_window_past_deadline_is_not_a_candidate(self):
        pl, car, task = self.make_planner(100)
        pl.res.add([(t, task.pick) for t in range(1, 101)], me=1)
        pool = pl._candidates(task, None, True, pl._u_free(task))
        self.assertEqual(pool, [])

    def test_occupied_drop_window_past_deadline_is_not_a_candidate(self):
        pl, car, task = self.make_planner(100)
        pl.res.add([(t, task.drop) for t in range(1, 101)], me=1)
        pool = pl._candidates(task, None, True, pl._u_free(task))
        self.assertEqual(pool, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
