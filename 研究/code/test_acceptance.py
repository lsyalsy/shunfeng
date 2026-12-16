# -*- coding: utf-8 -*-
"""统一验收判定的故障注入测试；不运行求解。"""
from __future__ import annotations

import copy
import unittest

import acceptance


class AcceptanceTests(unittest.TestCase):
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
            "plan_sha256": "a" * 64, "paths_sha256": "b" * 64,
        }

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
        self.assertEqual(verdict["official_step_definition"], "pending_confirmation")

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
                             ("served", 3694), ("solve_s", 120.1)):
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
            m.update(window=ref["window"], backlog_begin=ref["b0"],
                     backlog_end=ref["b1"], max_single_cage=ref["single"],
                     last_finish=ref["last"], distance=ref["dist"])
            self.assertEqual(acceptance.evaluate_metrics(case, m)["status"], "pass")


if __name__ == "__main__":
    unittest.main(verbosity=2)
