"""H1 事务隔离、因果性、派单一致性和双路径收益。"""
import pickle
import unittest
from dataclasses import replace
from unittest.mock import patch

import test_arrival
from arrival import ArrivalPlanner, event_source
from pair_probe import compare_pair
from replay_pair import _Experiment


def state(p):
    return pickle.dumps((p.plan_rows, vars(p.res), p.cars, p._pos, p._return_rows,
                         p.preferred, p._owners, p._protected, p._unused, p._pressure,
                         p._cut_cache, p._cuts, p._safe_interval_cache_rev, p._reservation_rev,
                         p._idle_by_home_u, p._static_paths, p.g.local_cache, p._sipp_task_spent,
                         p._charger_dist_cache, p.sipp_stats, p.fail_reasons, p._empty_failure_cache,
                         p._issued, p._released, p._missed, p.exchanges))


def stable(report):
    return {k: v for k, v in report.items() if not k.endswith("_ms") and k != "ms"}


class PairTests(unittest.TestCase):
    def run_prefix(self, enabled=True, change=False, experiment=False, protect=False):
        reports = []
        p, tasks = test_arrival.ArrivalTests().make(pair_probe=reports.append if enabled else None)
        if experiment:
            p._pair_probe = _Experiment(reports.append)
        # 同一上料点同时到达，较紧的一单在编号排序中靠后。固定一组次优竞价结果。
        early = replace(tasks[0], tid="Z")
        late = replace(tasks[1], tid="A", arrive=10, pick=early.pick, u_id=early.u_id)
        tasks[:2] = [late, early]
        if change:
            tasks[2] = replace(tasks[2], drop=late.drop, card=late.card, d_id=late.d_id)
        original = p._match

        def match(batch):
            original(batch)
            return {early.tid: 1, late.tid: 0}

        p._match = match
        if protect:
            p._protect = lambda batch, now: p._protected.add(1)
        advance = event_source(tasks, p)
        for tick in range(21):
            advance(tick)
        return p, reports

    def test_both_paths_and_default_parity(self):
        baseline, _ = self.run_prefix(False)
        actual, (report,) = self.run_prefix()
        self.assertEqual(state(actual), state(baseline))
        self.assertEqual(report["tasks"], ["Z", "A"])
        self.assertTrue(report["matches"])
        a, b = report["original"], report["swapped"]
        self.assertEqual(a["finish"], [51, 73])
        self.assertEqual(b["finish"], [44, 66])
        self.assertEqual(report["reason"], "candidate")
        self.assertEqual(report["extra_seconds"], -24)
        self.assertEqual([r["agv"] for r in a["rows"]], [r["agv"] for r in reversed(b["rows"])])
        self.assertGreater(b["rows"][1]["pick"], b["rows"][0]["pick"] + 14)
        self.assertEqual(a["rows"], baseline.plan_rows)
        self.assertEqual(a["states"] + b["states"], 0)

    def test_second_failure_discards_first_reservation(self):
        serve = ArrivalPlanner.serve

        def fail_second(q, car, task, tu=None):
            if task.tid == "A" and car.i == 1:
                self.assertEqual(q.plan_rows[-1]["tid"], "Z")
                return False
            return serve(q, car, task, tu)

        def check(p, *args):
            before = state(p)
            with patch.object(ArrivalPlanner, "serve", fail_second):
                report = compare_pair(p, *args)
            self.assertEqual(state(p), before)
            self.assertEqual(report["swapped"]["failed"], "A")
            self.assertEqual(report["reason"], "path_failed")
            return report

        with patch("pair_probe.compare_pair", check):
            _, reports = self.run_prefix()
        self.assertEqual(len(reports), 1)

    def test_future_destination_is_invisible(self):
        first, (a,) = self.run_prefix()
        second, (b,) = self.run_prefix(change=True)
        self.assertEqual(state(first), state(second))
        self.assertEqual(stable(a), stable(b))

    def test_protected_car_is_excluded(self):
        _, (r,) = self.run_prefix(protect=True)
        self.assertEqual(r["reason"], "no_eligible_pair")

    def test_different_prefix_invalidates_the_choice(self):
        def change_owner(p, pair, ids, horizon):
            p._unused.remove(ids[0])
            try:
                with patch.object(ArrivalPlanner, "serve", side_effect=AssertionError):
                    return compare_pair(p, pair, ids, horizon)
            finally:
                p._unused.add(ids[0])

        with patch("pair_probe.compare_pair", change_owner):
            _, (r,) = self.run_prefix()
        self.assertEqual(r["reason"], "prefix_changed")

    def test_time_limit_keeps_original_assignment(self):
        def exhausted(p, *args):
            r = compare_pair(p, *args)
            p.match_times[-1] = 100.
            return r

        with patch("pair_probe.compare_pair", exhausted):
            p, (r,) = self.run_prefix(experiment=True)
        self.assertEqual(r["reason"], "time_limit")
        self.assertNotIn("experiment", r)
        self.assertEqual(p.plan_rows, r["original"]["rows"])

    def test_wrong_path_cannot_be_counted_as_a_gain(self):
        def mismatch(p, *args):
            r = compare_pair(p, *args)
            r["original"]["path_sha256"] = "mismatch"
            return r

        with patch("pair_probe.compare_pair", mismatch):
            _, (r,) = self.run_prefix()
        self.assertFalse(r["matches"])
        self.assertEqual(r["reason"], "baseline_mismatch")

    def test_experiment_reproduces_read_only_paths(self):
        before, (a,) = self.run_prefix()
        after, (b,) = self.run_prefix(experiment=True)
        self.assertTrue(b["experiment"] and b["matches"])
        self.assertEqual(after.plan_rows, a["swapped"]["rows"])
        self.assertEqual(before.plan_rows, a["original"]["rows"])
        self.assertEqual(b["swapped"]["path_sha256"], a["swapped"]["path_sha256"])
        self.assertFalse(any((v, u, t) in after.res.edges for u, v, t in after.res.edges))
