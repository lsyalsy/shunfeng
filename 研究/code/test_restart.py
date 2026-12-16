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
                     return_mode="none", energy_guard=False)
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

    def test_low_soc_is_rejected_when_recharge_unavailable(self):
        pl, car, task = self.make_planner(soc=2000)
        # 测试 Scene 没有充电站；低电车不能绕过回充直接接单。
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


class QualityRestartTests(unittest.TestCase):
    def test_complete_solution_with_better_tail_wins_only_when_enabled(self):
        from unittest import mock
        pl, _car, task = BudgetAndEnergyTests().make_planner(
            restart_rounds=1, restart_accept_best=True, restart_time_s=0,
            quality_last=100, quality_single=100, quality_window=0)
        pl._run_started = 0.0

        def run_once():
            # 两个种子都完成同一单；种子 1 的末放更早。
            finish = 200 if pl.restart_seed == 0 else 120
            pl.plan_rows = [{"tid": task.tid, "agv": "V1",
                             "finish": finish}]
            pl.unserved = []
            return 1

        with mock.patch.object(pl, "_dispatch_once", side_effect=run_once), \
                mock.patch.object(pl, "_restore"), \
                mock.patch.object(pl, "_snapshot", return_value="snap"):
            done = pl.dispatch()
        self.assertEqual(done, 1)
        self.assertEqual(pl.best_restart_seed, 1)
        self.assertEqual(len(pl.restart_history), 2)
        self.assertEqual(pl.restart_history[1]["last_finish"], 120)


class RouteAffinityTests(unittest.TestCase):
    def test_recent_same_flow_success_only_reorders_candidates(self):
        import numpy as np
        pl, car, task = BudgetAndEnergyTests().make_planner(
            route_success_affinity=120)
        car2 = Car(1, "V2", "omni", 1, (2, 1), 14400)
        pl.cars.append(car2)
        pl._pos = np.array([[c.pos[0], c.pos[1]] for c in pl.cars],
                           dtype="int32")
        tu = pl._u_free(task)
        baseline = [c.i for c in pl._candidates(task, len(pl.cars), True, tu)]
        pl._route_success_at[(car2.i, task.pick, task.drop)] = task.arrive
        reordered = [c.i for c in pl._candidates(task, len(pl.cars), True, tu)]
        self.assertEqual(set(baseline), set(reordered))
        self.assertEqual(reordered[0], car2.i)
        # 超出时间窗后不再获得奖励，但候选仍在。
        pl._route_success_at[(car2.i, task.pick, task.drop)] = (
            task.arrive - pl.route_success_window - 1)
        expired = [c.i for c in pl._candidates(task, len(pl.cars), True, tu)]
        self.assertEqual(expired, baseline)


class NextUrgentReserveTests(unittest.TestCase):
    def test_reserved_car_remains_available_to_urgent_task(self):
        pl, car, task = BudgetAndEnergyTests().make_planner(
            reserve_next_urgent=True, reserve_urgent_slack=300,
            reserve_horizon=180)
        urgent = Task("T-URGENT", 60, 300, task.pick, task.drop,
                      "", "", "1", None)
        urgent.horizon_limit = 1200
        pl.tasks.append(urgent)
        pl.prepare()
        pl._urgent_by_u = {task.pick: [urgent]}
        pl._idle_by_home_u = {car.home_u: [car.i]}
        car.t = 400  # 当前任务若交给它，预计完成会晚于紧急单静态 must。
        tu = pl._u_free(task)
        # 当前普通任务预计完成晚于紧急单最晚开始，最近的空闲车被预留。
        self.assertNotIn(car.i, [c.i for c in pl._candidates(
            task, len(pl.cars), False, tu)])
        urgent_pool = pl._candidates(urgent, len(pl.cars), False,
                                     pl._u_free(urgent))
        self.assertIn(car.i, [c.i for c in urgent_pool])


class HomeMatchWindowTests(unittest.TestCase):
    def test_slow_home_car_is_not_promoted_outside_window(self):
        import numpy as np
        pl, car, task = BudgetAndEnergyTests().make_planner(
            home_bonus=1_000_000)
        car2 = Car(1, "V2", "omni", 1, (1, 1), 14400)
        pl.cars.append(car2)
        pl._pos = np.array([[c.pos[0], c.pos[1]] for c in pl.cars],
                           dtype="int32")
        car.home_u = task.pick
        car2.home_u = (4, 0)
        car.t = 100
        tu = pl._u_free(task)
        strong = [c.i for c in pl._candidates(task, 2, False, tu)]
        self.assertEqual(strong[0], car.i)
        pl.home_match_window = 10
        bounded = [c.i for c in pl._candidates(task, 2, False, tu)]
        self.assertEqual(bounded[0], car2.i)
        # 放宽到覆盖 100 秒差距后，同组车仍可获得奖励；候选一个不少。
        pl.home_match_window = 101
        relaxed = [c.i for c in pl._candidates(task, 2, False, tu)]
        self.assertEqual(relaxed[0], car.i)
        self.assertEqual(set(relaxed), {0, 1})


class SingleCageOrderTests(unittest.TestCase):
    def test_quality_limit_changes_only_must_rank_not_task_deadline(self):
        pl, _car, task = BudgetAndEnergyTests().make_planner()
        original_deadline = task.deadline
        official_must = task.deadline - pl._tmin[task.tid]
        pl.single_deadline_order = True
        pl.single_order_limit = 338
        pl.prepare()
        expected = min(official_must,
                       task.arrive + 338 - pl._tmin[task.tid])
        self.assertEqual(pl._must[task.tid], expected)
        self.assertLess(pl._must[task.tid], official_must)
        self.assertEqual(task.deadline, original_deadline)
        self.assertFalse(pl.allow_late_fallback)

    def test_worst_pickup_allowance_only_tightens_quality_order(self):
        pl, _car, task = BudgetAndEnergyTests().make_planner()
        pl.single_deadline_order = True
        pl.single_order_limit = 338
        pl.single_order_worst_pickup = True
        pl.prepare()
        pickup_worst = max(int(v) for v in pl.rt["取笼耗时(秒)"].values())
        pickup_fast = min(int(v) for v in pl.rt["取笼耗时(秒)"].values())
        expected = (task.arrive + 338 - pl._tmin[task.tid]
                    - pickup_worst + pickup_fast)
        self.assertEqual(pl._must[task.tid], expected)
        self.assertEqual(task.deadline, task.arrive + task.horizon_limit)


class TailReservationMatchTests(unittest.TestCase):
    def test_reserved_car_for_same_u_is_first_without_removing_others(self):
        import numpy as np
        pl, car, task = BudgetAndEnergyTests().make_planner(
            tail_match_first=True)
        car2 = Car(1, "V2", "omni", 1, (2, 1), 14400)
        pl.cars.append(car2)
        pl._pos = np.array([[c.pos[0], c.pos[1]] for c in pl.cars],
                           dtype="int32")
        pl._tail_reserve_from = task.arrive
        pl.tail_reserved_u[car2.i] = task.pick
        tu = pl._u_free(task)
        ordered = [c.i for c in pl._candidates(task, len(pl.cars), True, tu)]
        self.assertEqual(set(ordered), {car.i, car2.i})
        self.assertEqual(ordered[0], car2.i)
        # 非尾批任务不享受该优先，避免改变其他到达批次。
        task.arrive = -1
        task._deadline_cache = None
        before = [c.i for c in pl._candidates(task, len(pl.cars), True, tu)]
        self.assertNotEqual(before[0], car2.i)

    def test_restore_recovers_tail_reservation_mapping(self):
        pl, _car, _task = BudgetAndEnergyTests().make_planner()
        pl.tail_cars[3] = 4620
        pl.tail_reserved_u[3] = (10, 24)
        pl._tail_reserve_from = 4620
        snap = pl._snapshot()
        pl.tail_cars.clear()
        pl.tail_reserved_u.clear()
        pl._tail_reserve_from = 0
        pl._restore(snap)
        self.assertEqual(pl.tail_cars, {3: 4620})
        self.assertEqual(pl.tail_reserved_u, {3: (10, 24)})
        self.assertEqual(pl._tail_reserve_from, 4620)


class TaskAttemptBudgetTests(unittest.TestCase):
    def test_budget_pauses_and_later_round_clears_cursor_on_success(self):
        from unittest import mock
        pl, car, task = BudgetAndEnergyTests().make_planner(
            task_attempt_budget_ms=0.001, repair_rounds=1)
        # 候选池只有一台车；让第一次失败后仍有“下一台”的假象需要两台。
        car2 = Car(1, "V2", "omni", 1, (2, 1), 14400)
        pl.cars.append(car2)
        pl._pos = __import__("numpy").array(
            [[c.pos[0], c.pos[1]] for c in pl.cars], dtype="int32")
        calls = []

        def fake_serve(c, t, tu=None):
            calls.append(c.i)
            if len(calls) == 1:
                return pl._fail("测试失败")
            # 第二次由后续轮次成功，避免依赖真实路径规划。
            pl.plan_rows.append({"tid": t.tid, "agv": c.agv})
            return True

        with mock.patch.object(pl, "serve", side_effect=fake_serve):
            done = pl._dispatch_once()
        self.assertGreaterEqual(len(calls), 2)
        self.assertEqual(done, 1)
        self.assertNotIn(task.tid, pl._task_attempt_cursor)
        self.assertTrue(pl.task_budget_pauses)

    def test_batch_slice_continues_before_later_arrivals(self):
        from unittest import mock
        import numpy as np
        pl, car, task = BudgetAndEnergyTests().make_planner(
            task_attempt_budget_ms=0.001, repair_rounds=0,
            batch_slice_continue=True)
        car2 = Car(1, "V2", "omni", 1, (2, 1), 14400)
        pl.cars.append(car2)
        pl._pos = np.array([[c.pos[0], c.pos[1]] for c in pl.cars],
                           dtype="int32")
        calls = []

        def fake_serve(c, t, tu=None):
            calls.append(c.i)
            if len(calls) == 1:
                return pl._fail("测试失败")
            pl.plan_rows.append({"tid": t.tid, "agv": c.agv})
            return True

        with mock.patch.object(pl, "serve", side_effect=fake_serve):
            done = pl._dispatch_once()
        self.assertEqual(done, 1)
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(pl.plan_rows), 1)
        self.assertEqual(pl._task_attempted_ids, {})
        self.assertEqual(pl.unserved, [])

    def test_slice_deferred_to_arrival_end_resumes_without_duplicate(self):
        from unittest import mock
        import numpy as np
        pl, car, task = BudgetAndEnergyTests().make_planner(
            task_attempt_slice=1, repair_rounds=0,
            batch_slice_to_arrival_end=True)
        car2 = Car(1, "V2", "omni", 1, (2, 1), 14400)
        pl.cars.append(car2)
        pl._pos = np.array([[c.pos[0], c.pos[1]] for c in pl.cars],
                           dtype="int32")
        task2 = Task("T2", task.arrive, task.depart, task.pick, task.drop,
                     "", "", "3", None)
        task2.horizon_limit = task.horizon_limit
        pl.tasks.append(task2)
        pl._must[task2.tid] = pl._must[task.tid]
        calls = []

        def fake_serve(c, t, tu=None):
            calls.append((t.tid, c.i))
            if t.tid == task.tid and c.i == 0:
                return pl._fail("测试失败")
            pl.plan_rows.append({"tid": t.tid, "agv": c.agv})
            return True

        with mock.patch.object(pl, "serve", side_effect=fake_serve):
            done = pl._dispatch_once()
        self.assertEqual(done, 2)
        self.assertEqual(calls, [(task.tid, 0), (task2.tid, 0),
                                 (task.tid, 1)], calls)
        self.assertEqual([r["tid"] for r in pl.plan_rows].count(task.tid), 1)
        self.assertEqual(len(pl.plan_rows), 2)
        self.assertEqual(pl.unserved, [])

    def test_batch_retry_runs_after_other_tasks_in_same_arrival_batch(self):
        from unittest import mock
        pl, car, task = BudgetAndEnergyTests().make_planner(
            batch_repair_rounds=1, repair_rounds=0)
        task2 = Task("T2", task.arrive, task.depart, task.pick, task.drop,
                     "", "", "3", None)
        task2.horizon_limit = task.horizon_limit
        pl.tasks.append(task2)
        pl._must[task2.tid] = pl._must[task.tid]
        calls = []

        def fake_serve(c, t, tu=None):
            calls.append(t.tid)
            if t.tid == task.tid and calls.count(task.tid) == 1:
                return pl._fail("首次失败")
            pl.plan_rows.append({"tid": t.tid, "agv": c.agv})
            return True

        with mock.patch.object(pl, "serve", side_effect=fake_serve):
            done = pl._dispatch_once()
        self.assertEqual(done, 2)
        self.assertEqual(calls, [task.tid, task2.tid, task.tid])
        self.assertEqual(pl.unserved, [])

    def test_count_slice_applies_per_round_not_across_all_history(self):
        from unittest import mock
        import numpy as np
        pl, _car, task = BudgetAndEnergyTests().make_planner(
            task_attempt_slice=2, repair_rounds=3)
        for i, pos in enumerate(((2, 1), (3, 1), (4, 1)), start=1):
            pl.cars.append(Car(i, f"V{i + 1}", "omni", 1, pos, 14400))
        pl._pos = np.array([[c.pos[0], c.pos[1]] for c in pl.cars],
                           dtype="int32")
        calls = []

        def fake_serve(c, t, tu=None):
            calls.append((pl._dispatch_round, c.i))
            if c.i == 3:
                pl.plan_rows.append({"tid": t.tid, "agv": c.agv})
                return True
            return pl._fail("测试失败")

        with mock.patch.object(pl, "serve", side_effect=fake_serve):
            done = pl._dispatch_once()
        self.assertEqual(done, 1)
        self.assertEqual(calls, [(0, 0), (0, 1), (1, 2), (1, 3)])
        self.assertEqual(pl._task_attempted_ids, {})

    def test_round_end_clears_cursor_when_pool_has_no_untried_car(self):
        from unittest import mock
        pl, car, task = BudgetAndEnergyTests().make_planner(
            task_attempt_slice=1, repair_rounds=3)
        calls = []

        def fake_serve(c, t, tu=None):
            calls.append(c.i)
            return pl._fail("测试失败")

        with mock.patch.object(pl, "serve", side_effect=fake_serve):
            done = pl._dispatch_once()
        self.assertEqual(done, 0)
        self.assertEqual(calls, [car.i])
        self.assertEqual(pl._task_attempt_cursor, {})
        self.assertEqual(pl._task_attempted_ids, {})
        self.assertEqual([t.tid for t in pl.unserved], [task.tid])

    def test_all_failed_candidates_are_exhausted_without_stale_cursor(self):
        from unittest import mock
        import numpy as np
        pl, car, task = BudgetAndEnergyTests().make_planner(
            task_attempt_budget_ms=0.001, repair_rounds=0)
        for i, pos in enumerate(((2, 1), (3, 1)), start=1):
            pl.cars.append(Car(i, f"V{i + 1}", "omni", 1, pos, 14400))
        pl._pos = np.array([[c.pos[0], c.pos[1]] for c in pl.cars],
                           dtype="int32")
        calls = []

        def fake_serve(c, t, tu=None):
            calls.append(c.i)
            return pl._fail("测试失败")

        with mock.patch.object(pl, "serve", side_effect=fake_serve):
            done = pl._dispatch_once()
        self.assertEqual(done, 0)
        self.assertEqual(sorted(calls), [0, 1, 2])
        self.assertEqual(len(calls), len(set(calls)))
        self.assertEqual(pl._task_attempt_cursor, {})
        self.assertEqual(pl._task_attempted_ids, {})
        self.assertEqual([t.tid for t in pl.unserved], [task.tid])


class TimingSnapshotTests(unittest.TestCase):
    def test_restore_recovers_best_seed_timing_and_diagnostics(self):
        pl, _car, _task = BudgetAndEnergyTests().make_planner()
        pl.step_ms = [12.0]
        pl.attempt_ms = [8.0]
        pl.task_step_ms["T1"] = 200.0
        pl.task_round_step_ms[("T1", 0)] = 200.0
        pl.task_step_counts["T1"] = 3
        pl.slow_steps = [{"task": "T1", "ms": 200.0}]
        pl.fail_reasons = {"best": 1}
        snap = pl._snapshot()
        pl.step_ms = [1.0]
        pl.attempt_ms = [1.0]
        pl.task_step_ms["T1"] = 1.0
        pl.task_round_step_ms[("T1", 0)] = 1.0
        pl.task_step_counts["T1"] = 1
        pl.slow_steps = []
        pl.fail_reasons = {}
        pl._restore(snap)
        self.assertEqual(pl.step_ms, [12.0])
        self.assertEqual(pl.attempt_ms, [8.0])
        self.assertEqual(pl.task_step_ms["T1"], 200.0)
        self.assertEqual(pl.task_round_step_ms[("T1", 0)], 200.0)
        self.assertEqual(pl.task_step_counts["T1"], 3)
        self.assertEqual(pl.slow_steps[0]["ms"], 200.0)
        self.assertEqual(pl.fail_reasons, {"best": 1})


class DynamicBatchOrderTests(unittest.TestCase):
    def test_reordering_current_batch_does_not_skip_tasks(self):
        from unittest import mock
        pl, _car, task = BudgetAndEnergyTests().make_planner(
            dynamic_constrained_order=True, repair_rounds=0)
        task2 = Task("T2", task.arrive, task.depart, task.pick, task.drop,
                     "", "", "3", None)
        task2.horizon_limit = task.horizon_limit
        pl.tasks.extend([task2])
        pl._must[task2.tid] = pl._must[task.tid] + 10
        pl._official_must[task2.tid] = pl._must[task2.tid]
        calls = []

        def fake_serve(c, t, tu=None):
            calls.append(t.tid)
            pl.plan_rows.append({"tid": t.tid, "agv": c.agv})
            return True

        with mock.patch.object(pl, "serve", side_effect=fake_serve):
            done = pl._dispatch_once()
        self.assertEqual(done, 2)
        self.assertEqual(set(calls), {task.tid, task2.tid})
        self.assertEqual(pl.unserved, [])


class EmptyFailureCacheTests(unittest.TestCase):
    def test_same_revision_failure_is_reused_but_deadline_is_part_of_key(self):
        from unittest import mock
        pl, _car, _task = BudgetAndEnergyTests().make_planner(
            reuse_empty_failures=True)
        path_fn = lambda cur, av, head: [cur, (0, 0)]
        with mock.patch.object(pl, "_plan_leg_greedy", return_value=None) as greedy:
            pl._prune_detail = None
            kwargs = dict(route_kind="empty", latest_target=900)
            self.assertIsNone(pl.plan_leg(
                (1, 1), 1, "omni", 0, (0, 0), path_fn, 0,
                max_wait=60, **kwargs))
            self.assertIsNone(pl.plan_leg(
                (1, 1), 1, "omni", 0, (0, 0), path_fn, 0,
                max_wait=60, **kwargs))
            self.assertEqual(greedy.call_count, 1)
            self.assertEqual(pl.empty_failure_cache_hits, 1)
            pl._reservation_rev += 1
            self.assertIsNone(pl.plan_leg(
                (1, 1), 1, "omni", 0, (0, 0), path_fn, 0,
                max_wait=60, **kwargs))
            self.assertEqual(greedy.call_count, 2)
            self.assertIsNone(pl.plan_leg(
                (1, 1), 1, "omni", 0, (0, 0), path_fn, 0,
                max_wait=60, latest_target=901))
            self.assertEqual(greedy.call_count, 3)

    def test_resource_failure_cache_never_reuses_deadline_prune(self):
        from unittest import mock
        pl, _car, _task = BudgetAndEnergyTests().make_planner(
            reuse_resource_failures=True)
        path_fn = lambda cur, av, head: [cur, (0, 0)]
        with mock.patch.object(pl, "_plan_leg_greedy", return_value=None) as greedy:
            pl._prune_detail = (0, 0, 0, 0, 0, 1, True, True)
            kwargs = dict(route_kind="loaded", max_wait=60,
                          latest_target=900)
            self.assertIsNone(pl.plan_leg(
                (1, 1), 1, "omni", 0, (0, 0), path_fn, 0, **kwargs))
            self.assertEqual(pl._empty_failure_cache, {})
            pl._prune_detail = None
            self.assertIsNone(pl.plan_leg(
                (1, 1), 1, "omni", 0, (0, 0), path_fn, 0, **kwargs))
            self.assertEqual(len(pl._empty_failure_cache), 1)
            self.assertIsNone(pl.plan_leg(
                (1, 1), 1, "omni", 0, (0, 0), path_fn, 0,
                route_kind="loaded", latest_target=12345, max_wait=60))
            self.assertEqual(greedy.call_count, 2)
            self.assertEqual(pl.empty_failure_cache_hits, 1)

    def test_sipp_success_does_not_leave_failure_cache(self):
        from unittest import mock
        pl, _car, _task = BudgetAndEnergyTests().make_planner(
            reuse_empty_failures=True, spacetime_fallback=True)
        path_fn = lambda cur, av, head: [cur, (0, 0)]
        with mock.patch.object(pl, "_plan_leg_greedy", return_value=None), \
                mock.patch.object(pl, "_plan_leg_sipp",
                                  return_value=([], 5, 1)) as sipp:
            kwargs = dict(route_kind="empty", latest_target=900,
                          max_wait=60)
            self.assertIsNotNone(pl.plan_leg(
                (1, 1), 1, "omni", 0, (0, 0), path_fn, 0, **kwargs))
            self.assertEqual(pl._empty_failure_cache, {})
            self.assertIsNotNone(pl.plan_leg(
                (1, 1), 1, "omni", 0, (0, 0), path_fn, 0, **kwargs))
            self.assertEqual(sipp.call_count, 2)


class EventQualityMustTests(unittest.TestCase):
    def test_event_skip_uses_official_must_not_quality_rank(self):
        pl, car, task = BudgetAndEnergyTests().make_planner(
            dispatch_mode="event", single_deadline_order=True,
            single_order_limit=1)
        pl._official_must[task.tid] = 10000
        pl._must[task.tid] = -100
        calls = []
        with __import__("unittest").mock.patch.object(
                pl, "serve", side_effect=lambda *a, **k: calls.append(1) or True):
            pl._dispatch_event(lambda t: t.arrive)
        self.assertTrue(calls)


class SippCandidateThresholdTests(unittest.TestCase):
    def test_sipp_disabled_before_threshold_and_enabled_after(self):
        from unittest import mock
        pl, _car, _task = BudgetAndEnergyTests().make_planner(
            spacetime_fallback=True, sipp_after_candidates=3)
        path_fn = lambda cur, av, head: [cur, (0, 0)]
        with mock.patch.object(pl, "_plan_leg_greedy", return_value=None), \
                mock.patch.object(pl, "_plan_leg_sipp",
                                  return_value=([], 5, 1)) as sipp:
            pl._active_attempt_index = 1
            self.assertIsNone(pl.plan_leg(
                (1, 1), 1, "omni", 0, (0, 0), path_fn, 0,
                route_kind="empty"))
            sipp.assert_not_called()
            pl._active_attempt_index = 3
            self.assertEqual(pl.plan_leg(
                (1, 1), 1, "omni", 0, (0, 0), path_fn, 0,
                route_kind="empty"), ([], 5, 1))
            sipp.assert_called_once()


class SippRepairOnlyTests(unittest.TestCase):
    def test_sipp_is_skipped_in_first_round_and_allowed_in_repair(self):
        from unittest import mock
        pl, _car, _task = BudgetAndEnergyTests().make_planner(
            spacetime_fallback=True, sipp_repair_only=True)
        path_fn = lambda cur, av, head: [cur, (0, 0)]
        with mock.patch.object(pl, "_plan_leg_greedy", return_value=None), \
                mock.patch.object(pl, "_plan_leg_sipp",
                                  return_value=([], 5, 1)) as sipp:
            pl._dispatch_round = 0
            self.assertIsNone(pl.plan_leg(
                (1, 1), 1, "omni", 0, (0, 0), path_fn, 0,
                route_kind="empty"))
            sipp.assert_not_called()
            pl._dispatch_round = 1
            self.assertEqual(pl.plan_leg(
                (1, 1), 1, "omni", 0, (0, 0), path_fn, 0,
                route_kind="empty"), ([], 5, 1))
            sipp.assert_called_once()


class SafeDropStandbyTests(unittest.TestCase):
    def make_planner(self, enabled):
        scene = Scene("T", 7, 5, [], {"U": (0, 2)}, {"D": (6, 2)}, {},
                      [], [], {"放笼耗时(秒)": 1,
                               "取笼耗时(秒)": {"全向": 1, "差速": 1},
                               "旋转耗时(秒)": {"全向": 0, "差速": 0}})
        grid = Grid(7, 5, [])
        car = Car(0, "V1", "omni", 3, (1, 2), 14400)
        task = Task("T1", 0, 1000, (0, 2), (6, 2), "", "", "3", None)
        task.horizon_limit = 1200
        pl = Planner(scene, grid, [car], [task], horizon=1200,
                     safe_drop_standby=enabled, energy_guard=False)
        pl.prepare()
        return pl, car, task

    def test_return_failure_can_use_future_free_drop_cell(self):
        from unittest import mock
        pl, car, task = self.make_planner(True)
        original = pl.plan_leg

        def no_return(*args, **kwargs):
            if kwargs.get("route_kind") == "return":
                return None
            return original(*args, **kwargs)

        with mock.patch.object(pl, "plan_leg", side_effect=no_return):
            self.assertTrue(pl.serve(car, task, pl._u_free(task)),
                            pl.fail_reasons)
        self.assertEqual(car.pos, task.drop)
        self.assertEqual(pl.res.park[task.drop][0], car.i)
        self.assertEqual(len(pl.plan_rows), 1)

    def test_return_failure_still_rejects_reserved_future_drop_cell(self):
        from unittest import mock
        pl, car, task = self.make_planner(True)
        # 模拟他车已经预约 D 的未来区间；永久待命会冲突，不能提交本单。
        pl.res.add([(100, task.drop, "wait", 0)], me=1)
        original = pl.plan_leg

        def no_return(*args, **kwargs):
            if kwargs.get("route_kind") == "return":
                return None
            return original(*args, **kwargs)

        with mock.patch.object(pl, "plan_leg", side_effect=no_return):
            self.assertFalse(pl.serve(car, task, pl._u_free(task)))
        self.assertEqual(car.jobs, 0)
        self.assertEqual(pl.plan_rows, [])
        self.assertNotIn(task.drop, pl.res.park)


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
                     return_mode="near", near_radius=3, near_max=4,
                     energy_guard=False)
        pl.prepare()
        ok = pl.serve(car, task, pl._u_free(task))
        self.assertTrue(ok, pl.fail_reasons)
        self.assertEqual(len(pl.plan_rows), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
