"""验证未来批次隔离、事件时钟、证据完整性和陌生输入。"""
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest

from acceptance import evaluate_metrics, releases_ok, windows_ok
from arrival import ArrivalPlanner, event_source
from core import Car, Grid
from data_io import load_map, load_fleet
from selftest import build


class ArrivalTests(unittest.TestCase):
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
