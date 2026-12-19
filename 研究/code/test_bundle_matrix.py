import unittest

from bundle_matrix import (CASES, OFFICIAL_NS, validate_profiles, check_run,
                           check_peak_profiles)


class BundleTests(unittest.TestCase):
    def test_peak_requires_shared_policy_and_two_identical_repeats_per_map(self):
        profiles = [dict(case=c, n=200, overrides={"parking": "peak"},
                         data_sha256=c) for c in CASES]
        repeats = [p.copy() for p in profiles if p["case"].endswith("_4500")] * 2
        check_peak_profiles(profiles, repeats)
        with self.assertRaisesRegex(ValueError, "次数"):
            check_peak_profiles(profiles, repeats[:-1])
        with self.assertRaisesRegex(ValueError, "次数"):
            check_peak_profiles(profiles, [dict(repeats[0], n=300)] + repeats[1:])
        with self.assertRaisesRegex(ValueError, "五例"):
            check_peak_profiles([dict(profiles[0], overrides={})] + profiles[1:],
                                repeats)

    def test_selection_requires_exactly_one_official_fleet_per_case(self):
        profiles = [dict(case=c, n=200) for c in CASES]
        validate_profiles(profiles, selection=True)
        for bad in (profiles[:-1], profiles + profiles[:1],
                    profiles[:-1] + profiles[:1],
                    profiles[:-1] + [dict(case=CASES[-1], n=250)]):
            with self.assertRaises(ValueError):
                validate_profiles(bad, selection=True)
        with self.assertRaises(ValueError):
            validate_profiles(profiles)

    def test_duplicate_case_does_not_cover_missing_configuration(self):
        profiles = [dict(case=c, n=n) for c in CASES for n in OFFICIAL_NS]
        validate_profiles(profiles)
        profiles[-1] = profiles[0]
        with self.assertRaises(ValueError):
            validate_profiles(profiles)

    def test_cannot_mix_different_parameters_or_data(self):
        p = dict(case="M10_3000", n=200, overrides={}, data_sha256="expected")
        m = dict(map="M10", case="3000", agv=200, tasks=3695, fleet_kind="original",
                 planner_overrides={"tail_guard": 50}, dataset={"sha256": "other"})
        with self.assertRaisesRegex(ValueError, "参数不匹配"):
            check_run(m, p)
        m["planner_overrides"] = {}
        with self.assertRaisesRegex(ValueError, "输入不匹配"):
            check_run(m, p)

    def test_missing_tasks_cannot_hide_invalid_trajectory(self):
        p = dict(case="M10_3000", n=100, overrides={}, data_sha256="same")
        m = dict(map="M10", case="3000", agv=100, tasks=3695, fleet_kind="original",
                 planner_overrides={}, dataset={"sha256": "same"}, served=3694,
                 energy_checked=True, charge_compliance="passed", backlog_final=1,
                 cell_conflicts=0, edge_conflicts=0, late=0, beyond_horizon=0,
                 verification_state="failed", errors=["任务缺失 1 单", "转向错误"])
        with self.assertRaisesRegex(ValueError, "非预期错误"):
            check_run(m, p)
