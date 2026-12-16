# -*- coding: utf-8 -*-
"""Planner 充电执行与派单能量门槛的回归测试。"""
from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from charging import ChargingBay  # noqa: E402
from core import Car, Grid  # noqa: E402
from data_io import Scene, Task  # noqa: E402
from planner import Planner  # noqa: E402


class PlannerChargeTests(unittest.TestCase):
    def make_scene(self, chargers=True):
        bays = {}
        if chargers:
            bays["E1"] = ChargingBay(
                "E1", (4, 1), ((3, 1), (2, 1)), ((4, 0), (3, 1)))
        return Scene(
            "T", 7, 4, [], {"U": (0, 3)}, {"D": (6, 3)}, {},
            [bays["E1"].charger] if bays else [],
            [c for b in bays.values() for c in b.waits],
            {"放笼耗时(秒)": 1,
             "取笼耗时(秒)": {"全向": 1, "差速": 1},
             "旋转耗时(秒)": {"全向": 0, "差速": 0},
             "满电容量(千瓦时)": 4, "低电量触发(%)": 20,
             "充电功率(千瓦)": 8},
            charge_bays=bays)

    def make_planner(self, cars, tasks=(), chargers=True, horizon=3600):
        sc = self.make_scene(chargers)
        pl = Planner(sc, Grid(sc.nx, sc.ny, sc.blocked), cars, list(tasks),
                     horizon=horizon, return_mode="none")
        for car in cars:
            pl.res.set_park(car.pos, car.i, 0)
            car.occupy(0, 0, car.pos, "start", car.head)
        pl.fD[(6, 3)] = pl.g.field((6, 3))
        pl.fU[(0, 3)] = pl.g.field((0, 3))
        return pl

    def test_two_cars_fifo_full_charge_and_leave(self):
        a = Car(0, "V1", "omni", 1, (3, 1), 2160)
        b = Car(1, "V2", "omni", 1, (2, 1), 2592)
        pl = self.make_planner([a, b])
        self.assertTrue(pl.charge_car(a, pl.sc.charge_bays["E1"]))
        self.assertTrue(pl.charge_car(b, pl.sc.charge_bays["E1"]))
        self.assertEqual(len(pl.charge_receipts), 2)
        r1, r2 = pl.charge_receipts
        self.assertLess(r1["charge_start_t"], r2["charge_start_t"])
        self.assertGreaterEqual(r2["charge_start_t"], r1["leave_t"])
        self.assertGreaterEqual(a.soc, 14400 - 8)
        self.assertGreaterEqual(b.soc, 14400 - 8)
        self.assertNotEqual(a.pos, (4, 1))
        self.assertNotEqual(b.pos, (4, 1))
        # 导出段中 charge 秒不扣工作电，且没有未满电离开。
        for car in (a, b):
            charging = [s for s in car.segs if s[3] == "charge"]
            self.assertTrue(charging)
            self.assertGreater(sum(s[1] - s[0] + 1 for s in charging), 1400)

    def test_unreachable_or_no_station_is_explicit_blocked(self):
        car = Car(0, "V1", "omni", 1, (0, 0), 100)
        pl = self.make_planner([car])
        pl.initial_charge_targets = {0: "E1"}
        # 人为把车辆 SOC 降到无法完成到站；不得生成缺电路线。
        car.soc = 0
        done = pl._initial_charge_pass()
        self.assertEqual(done, 0)
        self.assertTrue(pl.charge_blocked)
        self.assertEqual(pl.plan_rows, [])

    def test_dispatch_requires_task_and_charge_reserve(self):
        car = Car(0, "V1", "omni", 1, (0, 3), 5000)
        task = Task("T1", 0, 100000, (0, 3), (6, 3), "", "", "3", None)
        task.horizon_limit = 100000
        pl = self.make_planner([car], [task])
        # 5000 kWs 足够本单，但不够 D 到 E1 的静态余量时拒绝；构造
        # 一个明确低于总需求的 SOC，确保不提交任何轨迹。
        car.soc = 14400
        pl._nearest_charge_distance = lambda cell: 20000
        before = len(car.segs)
        self.assertFalse(pl.serve(car, task, {1: 0}))
        self.assertEqual(len(car.segs), before)
        self.assertEqual(pl.plan_rows, [])
        self.assertTrue(any("电量" in k for k in pl.fail_reasons))

    def test_low_soc_recharges_before_dispatch(self):
        car = Car(0, "V1", "omni", 1, (3, 1), 2160)
        task = Task("T1", 0, 100000, (0, 3), (6, 3), "", "", "3", None)
        task.horizon_limit = 100000
        pl = self.make_planner([car], [task])
        # 先停在队首并完成回充，再执行任务；不允许带着 15% 电量接单。
        self.assertTrue(pl.serve(car, task, {1: 0}), pl.fail_reasons)
        self.assertEqual(len(pl.charge_receipts), 1)
        self.assertGreaterEqual(pl.charge_receipts[0]["charge_end_t"], 1)
        charge_end = pl.charge_receipts[0]["charge_end_t"]
        task_row = pl.plan_rows[0]
        self.assertGreaterEqual(task_row["start"], charge_end)
        self.assertGreaterEqual(car.soc, 0)

    def test_charge_failure_is_atomic_and_blocks_dispatch(self):
        car = Car(0, "V1", "omni", 1, (3, 1), 2160)
        task = Task("T1", 0, 100000, (0, 3), (6, 3), "", "", "3", None)
        task.horizon_limit = 100000
        pl = self.make_planner([car], [task])

        def fail_charge(*args, **kwargs):
            return False

        pl.charge_car = fail_charge
        before = len(car.segs)
        self.assertFalse(pl.serve(car, task, {1: 0}))
        self.assertEqual(len(car.segs), before)
        self.assertEqual(pl.plan_rows, [])
        self.assertTrue(pl.charge_blocked)
        self.assertTrue(any("低电回充失败" in k for k in pl.fail_reasons))

    @staticmethod
    def _state(pl, car):
        return (
            list(car.segs), car.soc, car.t, car.pos, car.head, car.home,
            car.work, car.dist, car.jobs, car.charges,
            dict(pl.res.park), set(pl.res.edges),
            {cell: list(intervals)
             for cell, intervals in pl.res.interval_index.items()},
        )

    def _low_soc_task(self, car, **kwargs):
        task = Task("T1", 0, 100000, (0, 3), (6, 3), "", "", "3", None)
        task.horizon_limit = 100000
        pl = self.make_planner([car], [task], **kwargs)
        return pl, task

    def test_all_charger_and_wait_slots_full_block_atomically(self):
        car = Car(0, "V1", "omni", 1, (1, 1), 2160)
        pl, task = self._low_soc_task(car)
        for other, cell in enumerate(((4, 1), (3, 1), (2, 1)), 90):
            pl.res.set_park(cell, other, 0)
        before = self._state(pl, car)

        self.assertFalse(pl.serve(car, task, {1: 0}))
        self.assertEqual(self._state(pl, car), before)
        self.assertEqual(pl.plan_rows, [])
        self.assertEqual(len(pl.charge_receipts), 0)
        self.assertTrue(any(x["vehicle"] == "V1" and x["station"] == "E1"
                            for x in pl.charge_blocked))
        self.assertTrue(any("低电回充失败" in k for k in pl.fail_reasons))

    def test_charger_unavailable_through_horizon_is_blocked_without_half_charge(self):
        car = Car(0, "V1", "omni", 1, (3, 1), 2160)
        pl, _task = self._low_soc_task(car)
        # 另一车在充电位上留下覆盖整个 horizon 的真实占用，等价于本次
        # 仿真内不可用；不是修改官方障碍或伪造“已恢复”。
        pl.res.add([(t, (4, 1), "wait", 1)
                    for t in range(1, pl.horizon + 1)], me=99)
        before = self._state(pl, car)

        self.assertFalse(pl.charge_car(car, pl.sc.charge_bays["E1"]))
        self.assertEqual(self._state(pl, car), before)
        self.assertEqual(pl.charge_receipts, [])
        self.assertFalse(any(a == "charge" for _t0, _t1, _c, a, _h in car.segs))

    def test_exit_permanently_blocked_rejects_dispatch_atomically(self):
        car = Car(0, "V1", "omni", 1, (4, 1), 2160)
        pl, task = self._low_soc_task(car)
        pl.res.set_park((4, 0), 99, 0)
        before = self._state(pl, car)

        self.assertFalse(pl.serve(car, task, {1: 0}))
        self.assertEqual(self._state(pl, car), before)
        self.assertEqual(pl.plan_rows, [])
        self.assertEqual(pl.charge_receipts, [])
        self.assertTrue(any(x["vehicle"] == "V1" and x["station"] == "E1"
                            for x in pl.charge_blocked))

    def test_physically_isolated_car_cannot_reach_station_blocked(self):
        car = Car(0, "V1", "omni", 1, (0, 0), 2160)
        pl, task = self._low_soc_task(car)
        # (0,0) 只有两个邻居；封闭它们后与充电站在静态路网上断开。
        pl.g.free[1, 0] = False
        pl.g.free[0, 1] = False
        pl.g._fields.clear()
        before = self._state(pl, car)

        self.assertFalse(pl.serve(car, task, {1: 0}))
        self.assertEqual(self._state(pl, car), before)
        self.assertEqual(pl.plan_rows, [])
        self.assertEqual(pl.charge_receipts, [])
        self.assertTrue(pl.charge_blocked)

    def test_no_station_low_soc_is_rejected_without_trajectory_change(self):
        car = Car(0, "V1", "omni", 1, (0, 3), 2160)
        pl, task = self._low_soc_task(car, chargers=False)
        before = self._state(pl, car)

        self.assertFalse(pl.serve(car, task, {1: 0}))
        self.assertEqual(self._state(pl, car), before)
        self.assertEqual(pl.plan_rows, [])
        self.assertFalse(pl.charge_blocked)
        self.assertTrue(any("电量" in reason for reason in pl.fail_reasons))

    def test_station_reopened_then_explicit_retry_completes_charge_and_task(self):
        car = Car(0, "V1", "omni", 1, (3, 1), 2160)
        pl, task = self._low_soc_task(car)
        pl.res.set_park((4, 1), 99, 0)
        before = self._state(pl, car)
        self.assertFalse(pl.charge_car(car, pl.sc.charge_bays["E1"]))
        self.assertEqual(self._state(pl, car), before)

        # 外部故障撤除后，由调用方显式重试 charge_car；不经过会永久记住
        # 失败车辆的 _recharge_before_dispatch，因此不宣称自动恢复。
        pl.res.clear_park((4, 1), 99)
        self.assertTrue(pl.charge_car(car, pl.sc.charge_bays["E1"]))
        self.assertEqual(len(pl.charge_receipts), 1)
        self.assertGreaterEqual(car.soc, 14400 - 8)
        self.assertTrue(pl.serve(car, task, {1: 0}), pl.fail_reasons)
        self.assertEqual(len(pl.plan_rows), 1)
        self.assertEqual(car.jobs, 1)

    def test_temporary_charger_blockage_waits_then_completes_task(self):
        car = Car(0, "V1", "omni", 1, (3, 1), 14320)
        pl, task = self._low_soc_task(car)
        # t=1..100 充电位被其他车辆的已承诺轨迹占用，之后开放。一次
        # charge_car 必须通过真实等待/移动完成，不能瞬移或覆盖预约。
        pl.res.add([(t, (4, 1), "wait", 1) for t in range(1, 101)], me=99)
        self.assertTrue(pl.charge_car(car, pl.sc.charge_bays["E1"]))
        receipt = pl.charge_receipts[-1]
        self.assertGreaterEqual(receipt["charge_start_t"], 102)
        self.assertGreaterEqual(car.soc, 14400 - 8)
        self.assertNotEqual(car.pos, (4, 1))
        self.assertTrue(pl.serve(car, task, {1: 0}), pl.fail_reasons)
        self.assertEqual(len(pl.plan_rows), 1)
        self.assertEqual(car.jobs, 1)

    def test_runtime_failure_retries_after_reservation_revision_changes(self):
        car = Car(0, "V1", "omni", 1, (3, 1), 2160)
        pl, _task = self._low_soc_task(car)
        pl.res.set_park((4, 1), 99, 0)
        self.assertFalse(pl._recharge_before_dispatch(car))
        self.assertIn(car.i, pl._charge_failed_ids)
        # 同一预约版本不重复完全相同的失败尝试。
        self.assertFalse(pl._recharge_before_dispatch(car))
        self.assertEqual(len(pl.charge_receipts), 0)
        # 模拟其他车辆提交导致预约变化；撤除障碍后应自动重试并成功。
        pl.res.clear_park((4, 1), 99)
        pl._reservation_rev += 1
        self.assertTrue(pl._recharge_before_dispatch(car))
        self.assertEqual(len(pl.charge_receipts), 1)
        self.assertNotIn(car.i, pl._charge_failed_ids)

    def test_successful_charge_invalidates_task_empty_failure_cache(self):
        car = Car(0, "V1", "omni", 1, (3, 1), 2160)
        pl, _task = self._low_soc_task(car)
        pl.reuse_empty_failures = True
        pl._remember_empty_failure(("stale-before-charge",))
        old_rev = pl._reservation_rev
        self.assertTrue(pl.charge_car(car, pl.sc.charge_bays["E1"]))
        self.assertGreater(pl._reservation_rev, old_rev)
        self.assertEqual(pl._empty_failure_cache, {})

    def test_runtime_failure_is_not_auto_retried_without_state_change(self):
        car = Car(0, "V1", "omni", 1, (3, 1), 2160)
        pl, _task = self._low_soc_task(car)
        pl.res.set_park((4, 1), 99, 0)
        self.assertFalse(pl._recharge_before_dispatch(car))
        self.assertIn(car.i, pl._charge_failed_ids)

        pl.res.clear_park((4, 1), 99)
        before = self._state(pl, car)
        self.assertFalse(pl._recharge_before_dispatch(car))
        self.assertEqual(self._state(pl, car), before)
        self.assertEqual(pl.charge_receipts, [])
        # 这是已知限制：恢复后必须由上层清除失败记忆/显式重试，当前
        # Planner 本身不会自动重试，更不会继续带低 SOC 接单。


if __name__ == "__main__":
    unittest.main(verbosity=2)
