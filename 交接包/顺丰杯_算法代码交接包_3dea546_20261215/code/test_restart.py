# -*- coding: utf-8 -*-
"""多起点重启的快照完整性测试。"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from core import Car, Grid  # noqa: E402
from data_io import Scene, Task  # noqa: E402
from planner import Planner  # noqa: E402


class RestartSnapshotTests(unittest.TestCase):
    def test_restore_recovers_plan_rows_and_segments(self):
        scene = Scene("T", 5, 3, [], {"U": (0, 0)}, {"D": (4, 0)}, {},
                      [], [], {"放笼耗时(秒)": 1,
                               "取笼耗时(秒)": {"全向": 1, "差速": 1},
                               "旋转耗时(秒)": {"全向": 0, "差速": 0}})
        grid = Grid(5, 3, [])
        car = Car(0, "V1", "omni", 3, (1, 1), 14400)
        task = Task("T1", 0, 1000, (0, 0), (4, 0), "", "", "3", None)
        pl = Planner(scene, grid, [car], [task], horizon=1200,
                     return_mode="none")
        pl.prepare()
        pl._static_park = frozenset()
        pl.fD[(4, 0)] = grid.field((4, 0))
        pl._tmin[task.tid] = 7
        pl._must[task.tid] = task.deadline - 7
        base = pl._snapshot()
        ok = pl.serve(car, task, pl._u_free(task))
        self.assertTrue(ok, pl.fail_reasons)
        self.assertEqual(len(pl.plan_rows), 1)
        self.assertGreater(len(car.segs), 0)
        done_snap = pl._snapshot()

        pl._restore(base)
        self.assertEqual(pl.plan_rows, [])
        self.assertEqual(car.jobs, 0)
        pl._restore(done_snap)
        self.assertEqual(len(pl.plan_rows), 1)
        self.assertGreater(len(car.segs), 0)
        self.assertEqual(car.jobs, 1)
        self.assertEqual(len(pl.res.car_intervals[0]) > 0, True)


class BudgetAndEnergyTests(unittest.TestCase):
    def make_planner(self, soc=14400, **kwargs):
        scene = Scene("T", 5, 3, [], {"U": (0, 0)}, {"D": (4, 0)}, {},
                      [], [], {"放笼耗时(秒)": 1,
                               "取笼耗时(秒)": {"全向": 1, "差速": 1},
                               "旋转耗时(秒)": {"全向": 0, "差速": 0},
                               "满电容量(千瓦时)": 4,
                               "低电量触发(%)": 20})
        grid = Grid(5, 3, [])
        car = Car(0, "V1", "omni", 1, (1, 1), soc)
        task = Task("T1", 0, 100000, (0, 0), (4, 0), "", "", "3", None)
        task.horizon_limit = 100000
        opts = dict(return_mode="none", dispatch_time_s=0)
        opts.update(kwargs)
        pl = Planner(scene, grid, [car], [task], horizon=100000, **opts)
        pl.prepare()
        pl._static_park = frozenset()
        pl.fD[(4, 0)] = grid.field((4, 0))
        pl._tmin[task.tid] = 7
        pl._must[task.tid] = task.deadline - 7
        return pl, car, task

    def test_low_soc_is_rejected_not_committed(self):
        pl, car, task = self.make_planner(soc=2000)
        self.assertFalse(pl.serve(car, task, pl._u_free(task)))
        self.assertEqual(pl.plan_rows, [])
        self.assertEqual(car.jobs, 0)
        self.assertTrue(any("电量" in k for k in pl.fail_reasons))

    def test_explicit_zero_budget_is_not_a_timeout(self):
        pl, _car, _task = self.make_planner(dispatch_time_s=0)
        self.assertFalse(pl._dispatch_budget_exhausted())

    def test_restart_zero_wall_clock_budget_means_unlimited(self):
        from unittest import mock
        pl, _car, task = self.make_planner(
            restart_rounds=1, restart_time_s=0)
        pl._run_started = 0.0
        with mock.patch.object(pl, "_dispatch_once", side_effect=[0, 1]) as run, \
                mock.patch.object(pl, "_restore") as restore, \
                mock.patch.object(pl, "_snapshot", return_value="snap"):
            done = pl.dispatch()
        self.assertEqual(done, 1)
        self.assertEqual(run.call_count, 2)
        # 每次重启前和恢复最优快照时都会调用 _restore。
        self.assertGreaterEqual(restore.call_count, 2)
        self.assertEqual(len(pl.plan_rows), 0)
        self.assertIn(task.tid, [t.tid for t in pl.tasks])


class NearReturnTests(unittest.TestCase):
    def test_near_return_initializes_retired_state(self):
        scene = Scene("T", 7, 5, [], {"U": (0, 2)}, {"D": (6, 2)}, {},
                      [], [], {"放笼耗时(秒)": 1,
                               "取笼耗时(秒)": {"全向": 1, "差速": 1},
                               "旋转耗时(秒)": {"全向": 0, "差速": 0}})
        grid = Grid(7, 5, [])
        car = Car(0, "V1", "omni", 3, (1, 2), 14400)
        task = Task("T1", 0, 1000, (0, 2), (6, 2), "", "", "3", None)
        task.horizon_limit = 1200
        pl = Planner(scene, grid, [car], [task], horizon=1200,
                     return_mode="near", near_radius=3, near_max=4)
        pl.prepare()
        ok = pl.serve(car, task, pl._u_free(task))
        self.assertTrue(ok, pl.fail_reasons)
        self.assertEqual(len(pl.plan_rows), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
