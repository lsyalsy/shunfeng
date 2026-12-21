"""验证未来批次隔离、事件时钟、证据完整性和陌生输入。"""
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest

from acceptance import evaluate_metrics, releases_ok, windows_ok
from arrival import ArrivalPlanner, event_source
from core import Car, Grid, Reservation
from data_io import load_map, load_fleet
from selftest import build


class ArrivalTests(unittest.TestCase):
    def test_pending_exchange_is_atomic_and_never_changes_started_jobs(self):
        from unittest.mock import patch
        from planner import Planner
        pl, tasks = self.make()
        pl.release(10, [tasks[0]])
        urgent = replace(tasks[1], arrive=10, latest=110)
        pl._official_must[urgent.tid] = 70
        pl._tmin[urgent.tid] = 35
        def state():
            return ([(c.pos, c.t, c.head, c.jobs, c.soc, c.work, c.dist, list(c.segs))
                     for c in pl.cars], set(pl.res.edges), dict(pl.res.park),
                    {p: bytes(row) for p, row in pl.res.occ.items() if any(row)},
                    [dict(r) for r in pl.plan_rows], pl._pos.tolist())
        initial = state()
        self.assertFalse(pl._swap_pending(urgent, 11))
        with patch.object(Planner, "_candidates", return_value=[]):
            self.assertFalse(pl._swap_pending(urgent, 10))
        self.assertEqual(state(), initial)
        self.assertTrue(pl._swap_pending(urgent, 10))
        self.assertEqual(len(pl.exchanges), 1)
        self.assertEqual({r["tid"] for r in pl.plan_rows}, {urgent.tid, tasks[0].tid})
        self.assertEqual(sum(c.jobs for c in pl.cars), 2)
        self.assertTrue(all(r["start"] >= 10 for r in pl.plan_rows))

    def test_pressure_expires_without_future_observations(self):
        for last, expected in ((9, 1), (0, 0)):
            pl, tasks = self.make()
            pl._last_pressure, pl._cycle = last, 5
            pl.observe(10, [tasks[0]])
            self.assertEqual(pl.early_flushes, expected)
            self.assertEqual(len(pl.events), expected)

    def test_reassign_displaced_job_keeps_other_owners(self):
        pl, tasks = self.make()
        a, b, c = tasks[:3]
        pl.fragmented = True
        pl._unused = {0, 1, 2}
        pl.preferred = {a.tid: 0, b.tid: 1, c.tid: 2}
        pl._owners = {i: tid for tid, i in pl.preferred.items()}
        pl._bids = {b.tid: [20, 10, 15]}
        pl._rebalance(a, pl.cars[1])
        self.assertEqual(pl.preferred, {b.tid: 0, c.tid: 2})
        self.assertEqual(pl.reassignments, 1)

    def test_release_suffix_preserves_prefix_and_other_vehicle(self):
        r = Reservation(10)
        r.add([(1, (1, 0)), (2, (1, 0)), (3, (1, 0)), (4, (2, 0))],
              (0, (0, 0)), 0)
        r.add([(6, (2, 0))], (5, (1, 0)), 1)
        r.release_suffix(0, 2, (1, 0))
        self.assertEqual(r.car_intervals[0], [(1, 2, (1, 0))])
        self.assertEqual(r.edges, {((0, 0), (1, 0), 0), ((1, 0), (2, 0), 5)})
        self.assertFalse(r.occ[1, 0][3])
        self.assertTrue(r.occ[2, 0][6])

    def test_divert_rollback_and_reuse(self):
        pl, tasks = self.make()
        pl.release(10, [tasks[0]])
        car = next(c for c in pl.cars if c.jobs)
        finish = pl.plan_rows[-1]["finish"]
        pl.decision_time = next(a for a, _, _, act, _ in car.segs if a > finish and act == "turn")
        self.assertIsNone(pl._return_cut(car))
        now = next(a for a, _, _, act, _ in car.segs if a > pl.decision_time and act == "move")
        pl.decision_time = now
        cut = pl._return_cut(car)
        prefix = [seg for seg in car.segs if seg[1] <= now]
        def state():
            return (list(car.segs), car.soc, car.work, car.dist, car.pos, car.t, car.head,
                    set(pl.res.edges), dict(pl.res.park),
                    {cell: bytes(row) for cell, row in pl.res.occ.items() if any(row)})
        original = state()
        job = replace(tasks[1], arrive=now)
        self.assertFalse(pl._divert(car, replace(job, latest=now), cut))
        self.assertEqual(original, state())
        self.assertTrue(pl._divert(car, job, cut))
        self.assertEqual(car.segs[:len(prefix)], prefix)
        self.assertEqual(pl.plan_rows[0]["home_t"], now)
        self.assertGreaterEqual(pl.plan_rows[1]["start"], now)
        self.assertEqual(car.soc + car.work, 14400)

    def test_busy_fleet_breaks_hold_before_static_limit(self):
        pl, tasks = self.make()
        pl.observe(10, [tasks[0]])
        for car in pl.cars:
            car.t = 45
        job = replace(tasks[1], arrive=11, latest=45 + pl.max_hold * 2
                      + pl.rt["放笼耗时(秒)"] + 9)
        pl.observe(11, [job])
        self.assertFalse(pl.pending)
        self.assertEqual(pl.events[-1]["time"], 11)

    def test_accelerated_match_agrees_with_numpy(self):
        pl, tasks = self.make()
        native = pl._auction
        if native is None:
            self.skipTest("无 Numba")
        for size in (2, 3, 4, 10):
            batch = [replace(tasks[i % 2], tid=str(i)) for i in range(size)]
            pl._tmin = {t.tid: 40 for t in batch}
            pl._auction = None
            expected = pl._match(batch)
            pl._auction = native
            self.assertEqual(pl._match(batch), expected)

    def test_rolling_wait_and_flush(self):
        pl, tasks = self.make()
        pl.observe(10, [tasks[0]])
        pl.observe(11, [replace(tasks[1], arrive=11)])
        self.assertEqual(len(pl.events), 0)
        self.assertEqual(len(pl.pending), 2)
        pl.observe(12, [replace(tasks[2], arrive=12)])
        pl.observe(13, [])
        self.assertEqual(pl.events[-1]["released"], 3)
        self.assertGreaterEqual(pl.events[-1]["first_start"], 13)
        m = dict(observed_events=pl.observed, max_hold_s=pl.max_hold, tasks=3,
                 served=len(pl.plan_rows), release_events=pl.events)
        self.assertTrue(releases_ok(m))
        self.assertFalse(releases_ok(dict(m, max_hold_s=1)))
        self.assertFalse(releases_ok(dict(m, observed_events=pl.observed[:-1])))

    def test_urgent_order_breaks_hold(self):
        pl, tasks = self.make()
        pl.observe(10, [tasks[0]])
        pl.observe(11, [replace(tasks[1], arrive=11, latest=50)])
        self.assertFalse(pl.pending)
        self.assertEqual(pl.events[-1]["time"], 11)

    def test_stream_wait_bounded(self):
        pl, jobs = self.make()
        for t in range(10, 10 + pl.max_hold + 1):
            pl.observe(t, [replace(jobs[1], tid=str(t), arrive=t, depart=550)])
        self.assertEqual(len(pl.events), 1)
        self.assertFalse(pl.pending)
        self.assertEqual(pl.events[-1]["time"] - pl.events[-1]["oldest"], pl.max_hold)

    def make(self, **opts):
        sc, tasks = build()
        cars = [Car(i, vid, sc.kinds[i], sc.headings[i], sc.starts[i], 14400)
                for i, vid in enumerate(sc.agv_id)]
        pl = ArrivalPlanner(sc, Grid(sc.nx, sc.ny, sc.blocked), cars, horizon=600,
                            log=lambda *args: None, **opts)
        pl.prepare()
        return pl, tasks

    def test_future_destinations_do_not_change_prefix(self):
        prefixes = []
        for change in (False, True):
            pl, tasks = self.make()
            if change:
                tasks[2:] = [replace(tasks[2], tid="未来订单", drop=tasks[1].drop,
                                     card=tasks[1].card, d_id=tasks[1].d_id)]
            advance = event_source(tasks, pl)
            self.assertEqual(pl.tasks, [])
            for t in range(40):
                advance(t)
            self.assertEqual(pl._seen, {"T1", "T2"})
            self.assertEqual(len(pl.plan_rows), 2)
            prefixes.append((pl.events, pl.plan_rows, [(c.home, c.segs) for c in pl.cars]))
        self.assertEqual(prefixes[0], prefixes[1])

    def test_release_clock_duplicate_and_utf8(self):
        pl, tasks = self.make()
        job = replace(tasks[0], tid="笼车甲", arrive=10.1)
        with self.assertRaises(ValueError):
            pl.release(10, [job])
        self.assertEqual(pl.release(11, [job]), 1)
        self.assertGreaterEqual(pl.plan_rows[0]["start"], 11)
        with self.assertRaises(ValueError):
            pl.release(12, [replace(job, arrive=12)])
        with self.assertRaises(ValueError):
            pl.release(10, [tasks[0]])
        with self.assertRaises(ValueError):
            event_source([replace(job, arrive=600.01)], pl)
        with self.assertRaises(RuntimeError):
            pl.dispatch()

    def test_simultaneous_matching_order_and_overload(self):
        def run(reverse):
            pl, tasks = self.make()
            batch = [replace(t, arrive=10) for t in tasks]
            pl.release(10, batch[::-1] if reverse else batch)
            self.assertEqual(len(pl.preferred), len(set(pl.preferred.values())))
            self.assertEqual(len(pl.match_times), 1)
            self.assertEqual(len(pl.plan_rows) + len(pl.unserved), len(batch))
            return pl.preferred, pl.plan_rows
        self.assertEqual(run(False), run(True))

    def test_reject_offline_controls(self):
        for opts in (dict(parking="peak"), dict(reserve_tail=True), dict(restarts=2)):
            with self.assertRaises(ValueError):
                self.make(**opts)

    def test_fake_evidence_and_sliding_bound(self):
        event = dict(time=20, released=2, assigned=2, first_start=20)
        m = dict(mode="arrival", release_events=[event], served=2, tasks=2,
                 window=0, distance=0, work_seconds=0, solve_s=121,
                 simulation_windows=[dict(end=i*600, elapsed_s=16, distance=0,
                                          work_seconds=0, served=2 if i == 1 else 0)
                                     for i in range(1, 9)])
        self.assertTrue(releases_ok(m))
        self.assertTrue(windows_ok(m))
        event["first_start"] = 19
        self.assertFalse(releases_ok(m))
        m["simulation_windows"][1]["elapsed_s"] = 105
        self.assertFalse(windows_ok(m))
        self.assertFalse(evaluate_metrics("陌生算例", m)["recommended"])

    def test_invalid_map_fleet_and_card(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "map.json"
            p = dict(编号="U", 横坐标=0, 纵坐标=0)
            scene = dict(列数=3, 行数=2, 上料点=[p], 下料点=[dict(编号="D", 横坐标=1, 纵坐标=0)],
                         发运卡位=[dict(编号="C", 横坐标=2, 纵坐标=0)],
                         障碍物坐标=[], 充电位=[], 等候格=[], 运行参数={})
            path.write_text(json.dumps(scene), encoding="utf-8")
            sc = load_map(path)
            self.assertIn((2, 0), sc.blocked)
            fp = Path(tmp) / "fleet.csv"
            for row in ("车,未知,0,0,N,80", "车,全向,2,0,N,80", "车,差速,0,0,?,80",
                        "车,差速,0,0,N,nan"):
                fp.write_text("AGV编号,车型,横坐标,纵坐标,初始朝向,初始电量百分比\n" + row,
                              encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_fleet(sc, fp)
            p["横坐标"] = -1
            path.write_text(json.dumps(scene), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_map(path)
