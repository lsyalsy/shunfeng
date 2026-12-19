"""回程距离和长线路驻车保护只改变候选顺序。"""
import unittest

from core import Car, Grid
from data_io import Scene, Task
from planner import Planner


class CycleDispatchTests(unittest.TestCase):
    def make_plan(self, mixed=False, **options):
        scene = Scene("T", 12, 3, [], {"A": (2, 0), "B": (4, 0)},
                      {"X": (10, 0), "Y": (6, 0)}, {}, [], [],
                      {"放笼耗时(秒)": 1, "取笼耗时(秒)": {"全向": 1, "差速": 1},
                       "旋转耗时(秒)": {"全向": 0, "差速": 1}})
        cars = [Car(i, f"V{i}", "omni", 1, pos, 14400)
                for i, pos in enumerate(((2, 1), (8, 0)))]
        tasks = [Task("L", 0, 100, (2, 0), (10, 0), "", "", "3", None),
                 Task("S", 0, 100, (4, 0), (6, 0), "", "", "3", None)]
        if mixed:
            tasks.append(Task("M", 30, 100, (2, 0), (6, 0), "", "", "3", None))
        plan = Planner(scene, Grid(12, 3, []), cars, tasks, horizon=120,
                       log=lambda *_: None, **options)
        plan.prepare()
        return plan

    def test_return_distance_breaks_nearest_pickup_preference(self):
        default = self.make_plan()
        self.assertEqual(default._candidates(default.tasks[1]), default.cars)
        plan = self.make_plan(cycle_weight=3)
        self.assertEqual(plan._candidates(plan.tasks[1]), plan.cars[::-1])
        plan.cars[1].t = 99
        self.assertEqual(plan._candidates(plan.tasks[1], on_time_only=True),
                         [plan.cars[0]])

    def test_long_route_vehicle_remains_available_for_other_stations(self):
        plan = self.make_plan(long_home_distance=8)
        self.assertEqual(plan._long_homes, {(2, 0)})
        self.assertEqual(plan._candidates(plan.tasks[0]), plan.cars)
        self.assertEqual(plan._candidates(plan.tasks[1]), plan.cars[::-1])
        plan.cars[1].t = plan.horizon
        self.assertEqual(plan._candidates(plan.tasks[1]), [plan.cars[0]])

    def test_mixed_routes_do_not_trigger_long_distance_protection(self):
        plan = self.make_plan(mixed=True, long_home_distance=8)
        self.assertFalse(plan._long_homes)
        self.assertEqual(plan._candidates(plan.tasks[1]), plan.cars)
