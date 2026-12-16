# -*- coding: utf-8 -*-
import unittest

from charge_runner import ChargeScene, charge_seconds_to_full


class ChargeDurationTests(unittest.TestCase):
    def test_official_low_soc_durations(self):
        self.assertEqual(charge_seconds_to_full(0.15 * 14400), 1530)
        self.assertEqual(charge_seconds_to_full(0.18 * 14400), 1476)

    def test_already_full_needs_zero(self):
        self.assertEqual(charge_seconds_to_full(14400), 0)

    def test_charge_adds_energy_without_work_debit(self):
        scene = ChargeScene(10, 10, set(), horizon=2000)
        car = scene.add_car(0, "V1", "omni", 0, (1, 1), 0.5 * 14400)
        before = car.soc
        seconds = scene.charge_to_full(car)
        self.assertEqual(seconds, 900)
        self.assertAlmostEqual(car.soc, 14400)
        self.assertEqual(car.t, seconds)
        self.assertEqual(car.dist, 0)
        self.assertEqual(car.work, 0)

    def test_two_cars_cannot_occupy_same_charger(self):
        scene = ChargeScene(10, 10, set(), horizon=2000)
        v1 = scene.add_car(0, "V1", "omni", 0, (1, 1), 0.5 * 14400)
        v2 = scene.add_car(1, "V2", "omni", 0, (1, 2), 0.5 * 14400)
        scene.move_path(v1, [(1, 1), (1, 0)])
        scene.charge_to_full(v1)
        # V2 若尝试在同一时段进入已被 V1 占用的充电格，必须被拒绝。
        with self.assertRaises(Exception):
            scene.move_path(v2, [(1, 2), (1, 1), (1, 0)])


if __name__ == "__main__":
    unittest.main(verbosity=2)
