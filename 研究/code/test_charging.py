# -*- coding: utf-8 -*-
"""充电站点解析与 FIFO 回执测试。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import charging

RES = HERE.parent
SPECIAL = RES / "赛题1.3配套材料" / "充电专项"
FORMAL_MAP = RES / "赛题1.3配套材料" / "正式实验" / "地图" / "M10.json"
SPECIAL_MAP = SPECIAL.parent / "赛题二_地图.json"
SPECIAL_STATIONS = SPECIAL / "站点与等候区.csv"


class ChargingBayTests(unittest.TestCase):
    def test_official_special_eight_bays_and_two_slots(self):
        bays = charging.load_charging_bays(
            SPECIAL.parent / "赛题二_地图.json", SPECIAL / "站点与等候区.csv")
        self.assertEqual(len(bays), 8)
        for i in range(1, 9):
            bay = bays[f"E{i}"]
            self.assertEqual(bay.queue_capacity, 2)
            self.assertEqual(len(bay.exits), 2)
        self.assertEqual(bays["E1"].charger, (10, 10))
        self.assertEqual(bays["E1"].waits, ((10, 11), (11, 11)))
        self.assertEqual(bays["E1"].exits, ((10, 9), (9, 10)))

    def test_formal_map_single_wait_slot_preserved(self):
        bays = charging.load_charging_bays(FORMAL_MAP)
        self.assertEqual(len(bays), 8)
        self.assertEqual(bays["E1"].charger, (128, 8))
        self.assertEqual(bays["E1"].waits, ((129, 8),))

    def test_all_official_maps_have_unambiguous_layout(self):
        maps = [SPECIAL_MAP] + [
            RES / "赛题1.3配套材料" / "正式实验" / "地图" / f"{name}.json"
            for name in ("M05", "M10", "M20")]
        for map_path in maps:
            with self.subTest(map=map_path.name):
                raw = json.loads(map_path.read_text(encoding="utf-8-sig"))
                stations = SPECIAL_STATIONS if map_path == SPECIAL_MAP else None
                bays = charging.load_charging_bays(map_path, stations)
                self.assertEqual(
                    charging.validate_charging_layout(raw, bays), [])

    def test_layout_validator_reports_unknown_station_and_duplicate_wait(self):
        raw = {"充电位": [{"编号": "E1", "横坐标": 10, "纵坐标": 10}],
               "等候格": [
                   {"充电位": "E404", "横坐标": 12, "纵坐标": 12},
                   {"充电位": "E1", "横坐标": 10, "纵坐标": 11},
                   {"充电位": "E1", "横坐标": 10, "纵坐标": 11}]}
        # 直接构造最小模型，避免为纯布局测试写临时地图。
        bays = {"E1": charging.ChargingBay("E1", (10, 10), ((10, 11),))}
        errors = charging.validate_charging_layout(raw, bays)
        joined = "\n".join(errors)
        self.assertIn("wait_station_unknown", joined)
        self.assertIn("E404", joined)
        self.assertIn("wait_cell_ambiguous", joined)
        self.assertIn("(10, 11)", joined)

    def test_fifo_detects_overtaking_and_allows_order(self):
        def receipt(v, arrival, start, order):
            return charging.ChargeReceipt(
                station="E1", vehicle=v, arrive_queue_t=arrival,
                join_order=order, charge_start_t=start)

        good = [receipt("V1", 1, 20, 0), receipt("V2", 2, 100, 1)]
        self.assertEqual(charging.validate_fifo_order(good), [])
        bad = [receipt("V1", 1, 100, 0), receipt("V2", 2, 20, 1)]
        errors = charging.validate_fifo_order(bad)
        self.assertEqual(len(errors), 1)
        self.assertIn("V2", errors[0])
        self.assertIn("V1", errors[0])

    def test_same_second_receipts_use_natural_vehicle_number_not_join_order(self):
        late_id = charging.ChargeReceipt(
            station="E1", vehicle="AGV010", arrive_queue_t=5,
            join_order=0, charge_start_t=2)
        early_id = charging.ChargeReceipt(
            station="E1", vehicle="AGV002", arrive_queue_t=5,
            join_order=1, charge_start_t=20)
        errors = charging.validate_fifo_order([late_id, early_id])
        self.assertEqual(len(errors), 1)
        self.assertIn("同秒编号插队", errors[0])
        self.assertIn("AGV010", errors[0])
        self.assertIn("t=2", errors[0])
        self.assertEqual(charging.vehicle_sort_key("V02"),
                         charging.vehicle_sort_key("V2"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
