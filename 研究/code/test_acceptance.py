# -*- coding: utf-8 -*-
"""统一验收判定的故障注入测试；不运行求解。"""
from __future__ import annotations

import unittest

import acceptance


class AcceptanceTests(unittest.TestCase):
    def test_cost_floor_and_worst_of_repeats(self):
        from compare_strict import compare, reference_floor
        cost = reference_floor("M10_3000")
        self.assertAlmostEqual(cost, (351*120000+149*100000)/9000
                               + (1450112+3695*24)*0.8/3600)
        row = dict(case="M10_3000", agv=200, plan_sha256="a"*64, paths_sha256="b"*64,
                   total_cost=2683, distance=460327, served=3695, window=3005, late=0,
                   max_single_cage=280, task_step_total_max_ms=80, max_600s=19,
                   transport="pass", timing="pass", reference="pass", failures="")
        slow = dict(row, task_step_total_max_ms=101, timing="fail", failures="timing")
        result, = compare([row, slow])
        self.assertFalse(result["计时均通过"])
        self.assertEqual(result["整单累计峰值ms"], 101)
        with self.assertRaises(ValueError):
            list(compare([row, dict(row, paths_sha256="c"*64)]))

    def good(self):
        r = acceptance.REFERENCE["M10_3000"]
        return {
            "window": r["window"], "backlog_begin": r["b0"],
            "backlog_end": r["b1"], "backlog_final": 0,
            "served": 3695, "tasks": 3695, "late": 0,
            "max_single_cage": r["single"], "last_finish": r["last"],
            "distance": r["dist"], "cell_conflicts": 0, "edge_conflicts": 0,
            "errors": [], "beyond_horizon": 0,
            "verification_state": "passed", "energy_checked": True,
            "charge_compliance": "passed", "solve_s": 20,
            "step_max_ms": 80, "attempt_max_ms": 70,
            "task_step_total_max_ms": 90,
            "plan_sha256": "a" * 64, "paths_sha256": "b" * 64,
        } | self.simulation_fields(r, 3695)

    def simulation_fields(self, ref, tasks):
        return {"mode": "arrival", "initial_max_ms": 20,
                "release_events": [dict(time=12, released=tasks, assigned=tasks, first_start=12)],
                "work_seconds": ref["dist"], "simulation_windows": [
            dict(end=i*600, elapsed_s=21 if i == 1 else 0.1,
                 distance=ref["dist"] if i == 1 else 0,
                 work_seconds=ref["dist"] if i == 1 else 0,
                 served={1: tasks-ref["window"], 2: ref["window"]}.get(i, 0))
            for i in range(1, 9)]}

    def test_reference_miss_is_not_transport_failure(self):
        m = self.good()
        m["max_single_cage"] = 641
        v = self.assert_not_recommended(m, "fail")
        self.assertEqual((v["transport"], v["reference"], v["timing"]),
                         ("pass", "fail", "pass"))
        m["max_single_cage"] = 1201
        self.assertEqual(self.assert_not_recommended(m)["transport"], "fail")

    def test_solve_time_does_not_stand_in_for_simulation(self):
        m = self.good()
        del m["simulation_windows"]
        self.assertEqual(self.assert_not_recommended(m, "unverified")["timing"],
                         "unverified")
        for value in (120.001, float("nan"), -1, None):
            m = self.good()
            m["simulation_windows"][3]["elapsed_s"] = value
            self.assertEqual(self.assert_not_recommended(m, "fail")["timing"], "fail")
        m = self.good()
        m["simulation_windows"][1]["served"] -= 1
        self.assert_not_recommended(m, "fail")

    def test_partial_data_and_sliced_timing_do_not_pass(self):
        m = self.good()
        m["tasks"] = m["served"] = 3000
        self.assertIn("partial_dataset", self.assert_not_recommended(m)["failures"])
        m = self.good()
        for v in (float("nan"), 100.0001, -1):
            m["task_step_total_max_ms"] = v
            self.assert_not_recommended(m, "fail")
        m = self.good()
        m["planner_overrides"] = {"batch_slice_to_arrival_end": True, "task_attempt_slice": 64}
        self.assertIn("task_round_step_max_ms", self.assert_not_recommended(m)["missing"])

    def assert_not_recommended(self, metrics, status=None):
        verdict = acceptance.evaluate_metrics("M10_3000", metrics)
        self.assertFalse(verdict["recommended"], verdict)
        if status:
            self.assertEqual(verdict["status"], status, verdict)
        return verdict

    def test_complete_evidence_passes(self):
        verdict = acceptance.evaluate_metrics("M10_3000", self.good())
        self.assertEqual(verdict["status"], "pass", verdict)
        self.assertTrue(verdict["recommended"])
        self.assertEqual(verdict["official_step_definition"], "single_agv_decision_faq9.3")

    def test_offline_or_legacy_cannot_be_recommended(self):
        m = self.good()
        del m["mode"]
        self.assert_not_recommended(m, "unverified")
        m["mode"] = "offline-research"
        self.assert_not_recommended(m, "fail")

    def test_missing_metrics_is_unverified_not_pass(self):
        verdict = acceptance.evaluate_metrics("M10_3000", None)
        self.assertEqual(verdict["status"], "unverified")
        self.assertIn("metrics", verdict["missing"])

    def test_missing_errors_field_is_not_empty_errors(self):
        m = self.good()
        del m["errors"]
        verdict = self.assert_not_recommended(m, "unverified")
        self.assertIn("errors", verdict["missing"])

    def test_timeout_and_error_are_not_pass(self):
        for status in ("timeout", "error", "stopped"):
            verdict = acceptance.evaluate_metrics(
                "M10_3000", self.good(), run_status=status)
            self.assertEqual(verdict["status"], status)
            self.assertFalse(verdict["recommended"])

    def test_step_and_attempt_limits_are_independent(self):
        for field in ("step_max_ms", "attempt_max_ms"):
            with self.subTest(field=field):
                m = self.good()
                m[field] = 100.01
                verdict = self.assert_not_recommended(m, "fail")
                self.assertIn(field, verdict["failures"])

    def test_missing_performance_blocks_recommendation(self):
        for field in ("step_max_ms", "attempt_max_ms"):
            with self.subTest(field=field):
                m = self.good()
                del m[field]
                verdict = self.assert_not_recommended(m, "unverified")
                self.assertIn(field, verdict["missing"])

    def test_continued_slices_must_report_and_pass_cumulative_task_time(self):
        m = self.good()
        m["planner_overrides"] = {
            "batch_slice_continue": True, "task_attempt_slice": 64}
        verdict = self.assert_not_recommended(m, "unverified")
        self.assertIn("task_round_step_max_ms", verdict["missing"])
        m["task_round_step_max_ms"] = 100.01
        verdict = self.assert_not_recommended(m, "fail")
        self.assertIn("task_round_step_max_ms", verdict["failures"])
        m["task_round_step_max_ms"] = 99.99
        self.assertEqual(acceptance.evaluate_metrics(
            "M10_3000", m)["status"], "pass")

    def test_charge_and_energy_are_required(self):
        for field in ("energy_checked", "charge_compliance"):
            with self.subTest(field=field):
                m = self.good()
                del m[field]
                verdict = self.assert_not_recommended(m, "unverified")
                self.assertIn(field, verdict["missing"])

    def test_failed_verification_and_conflicts_are_failures(self):
        for field, value in (("verification_state", "failed"),
                             ("cell_conflicts", 1), ("late", 1),
                             ("served", 3694), ("solve_s", -1), ("initial_max_ms", 100.1)):
            with self.subTest(field=field):
                m = self.good()
                m[field] = value
                verdict = self.assert_not_recommended(m, "fail")
                self.assertTrue(verdict["failures"])

    def test_missing_trajectory_hash_blocks_release(self):
        m = self.good()
        del m["plan_sha256"]
        del m["paths_sha256"]
        verdict = self.assert_not_recommended(m, "unverified")
        self.assertIn("plan_sha256", verdict["missing"])
        self.assertIn("paths_sha256", verdict["missing"])

    def test_each_case_has_reference_and_original_tasks(self):
        expected_tasks = {"M10_3000": 3695, "M10_4500": 5195,
                          "M10_6000": 6695, "M05_4500": 5195,
                          "M20_4500": 5195}
        for case in acceptance.CASES:
            m = self.good()
            m["tasks"] = expected_tasks[case]
            m["served"] = expected_tasks[case]
            ref = acceptance.REFERENCE[case]
            m.update(self.simulation_fields(ref, expected_tasks[case]))
            m.update(window=ref["window"], backlog_begin=ref["b0"],
                     backlog_end=ref["b1"], max_single_cage=ref["single"],
                     last_finish=ref["last"], distance=ref["dist"])
            self.assertEqual(acceptance.evaluate_metrics(case, m)["status"], "pass")


if __name__ == "__main__":
    unittest.main(verbosity=2)
