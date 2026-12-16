# -*- coding: utf-8 -*-
from __future__ import annotations

import csv
import json
import tempfile
import unittest
from pathlib import Path

import charge_audit
import charging

PLAN_FIELDS = ["算例编号", "任务编号", "AGV编号", "开始空驶时刻(秒)",
               "开始取笼时刻(秒)", "放笼完成时刻(秒)"]


class ChargeAuditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.map_path = self.root / "map.json"
        self.map_path.write_text(json.dumps({
            "地图编号": "T", "列数": 20, "行数": 20, "障碍物坐标": [],
            "上料点": [{"编号": "U1", "横坐标": 0, "纵坐标": 1}],
            "下料点": [{"编号": "D1", "横坐标": 2, "纵坐标": 0,
                        "所属发运卡位": "C1"}],
            "发运卡位": [{"编号": "C1", "横坐标": 2, "纵坐标": 1}],
            "充电位": [{"编号": "E1", "横坐标": 10, "纵坐标": 10}],
            "等候格": [{"充电位": "E1", "按次序坐标": [[10, 11], [11, 11]]}],
            "运行参数": {"取笼耗时(秒)": {"全向": 16, "差速": 14},
                         "放笼耗时(秒)": 10},
        }), encoding="utf-8")
        self.paths = self.root / "paths.csv"
        self.plan = self.root / "plan.csv"
        self.fleet = self.root / "fleet.csv"
        self.write_fleet([("V1", 50), ("V2", 50)])

    def tearDown(self):
        self.tmp.cleanup()

    def write_fleet(self, rows):
        with self.fleet.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["AGV编号", "初始电量百分比"])
            w.writeheader()
            for vid, soc in rows:
                w.writerow({"AGV编号": vid, "初始电量百分比": soc})

    def write_paths(self, rows, extra_fields=()):
        fields = ["AGV编号", "车型", "起始时刻", "结束时刻",
                  "横坐标", "纵坐标", "动作", "朝向"] + list(extra_fields)
        with self.paths.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fields)
            w.writeheader()
            for row in rows:
                base = dict(车型="全向", 朝向=0)
                base.update(row)
                w.writerow(base)

    def seg(self, vid, t0, t1, x, y, act):
        return dict(AGV编号=vid, 起始时刻=t0, 结束时刻=t1,
                    横坐标=x, 纵坐标=y, 动作=act)

    def write_timeline(self, states, vid="V1"):
        self.write_paths([
            self.seg(vid, t, t, x, y, act)
            for t, (x, y, act) in enumerate(states)
        ])

    def audit(self, require_plan=False, **kwargs):
        options = dict(fleet_csv=str(self.fleet), horizon=1000,
                       require_plan=require_plan)
        options.update(kwargs)
        return charge_audit.audit_paths(
            str(self.paths), str(self.map_path), **options)

    def write_station_csv(self):
        path = self.root / "stations.csv"
        fields = ["站点", "x", "y", "队首x", "队首y", "队尾x", "队尾y",
                  "先车退出x", "先车退出y", "后车退出x", "后车退出y"]
        with path.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fields)
            w.writeheader()
            w.writerow({"站点": "E1", "x": 10, "y": 10,
                        "队首x": 10, "队首y": 11,
                        "队尾x": 11, "队尾y": 11,
                        "先车退出x": 10, "先车退出y": 9,
                        "后车退出x": 9, "后车退出y": 10})
        return str(path)

    def write_plan(self, rows=None, fields=PLAN_FIELDS):
        if rows is None:
            rows = [dict(算例编号="T", 任务编号="T1", AGV编号="V1",
                         **{"开始空驶时刻(秒)": 0, "开始取笼时刻(秒)": 0,
                            "放笼完成时刻(秒)": 29})]
        with self.plan.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)

    def task_states(self):
        states = [(0, 1, "start")]
        states += [(0, 1, "pick")] * 16
        states += [(1, 1, "move"), (2, 1, "move"), (2, 0, "move")]
        states += [(2, 0, "drop")] * 10
        return states

    def audit_task(self, initial=70, capacity_kwh=0.02, low=0.0,
                   require_plan=True, **kwargs):
        self.write_fleet([("V1", initial)])
        self.write_timeline(self.task_states())
        self.write_plan()
        return self.audit(plan_csv=str(self.plan), capacity_kwh=capacity_kwh,
                          low_soc_fraction=low, require_plan=require_plan,
                          **kwargs)

    def assert_category(self, result, category, *tokens):
        matching = [e for e in result["errors"] if category in e]
        self.assertTrue(matching, f"缺少 {category}: {result['errors']}")
        for token in tokens:
            self.assertTrue(any(token in e for e in matching),
                            f"{category} 未指出 {token}: {matching}")

    # ---- 充电位、SOC 与 FIFO 故障 -------------------------------------
    def test_two_vehicles_same_station_conflict_detected(self):
        self.write_paths([
            self.seg("V1", 0, 0, 10, 10, "start"),
            self.seg("V1", 1, 100, 10, 10, "charge"),
            self.seg("V2", 0, 0, 10, 11, "start"),
            self.seg("V2", 1, 20, 10, 10, "charge"),
        ])
        result = self.audit()
        self.assert_category(result, "same_station_double_charge",
                             "E1", "t=1", "V1", "V2")

    def test_non_charger_and_unfull_leave_detected(self):
        self.write_paths([
            self.seg("V1", 0, 0, 10, 11, "start"),
            self.seg("V1", 1, 5, 10, 11, "charge"),
            self.seg("V1", 6, 6, 10, 11, "wait"),
        ])
        result = self.audit()
        self.assert_category(result, "charge_wrong_location", "V1", "t=1", "(10, 11)")
        self.assert_category(result, "unfull_charge_leave",
                             "V1", "t=6", "(10, 11)")

    def test_unfull_leave_at_real_charger_detected(self):
        self.write_paths([
            self.seg("V1", 0, 0, 10, 10, "start"),
            self.seg("V1", 1, 5, 10, 10, "charge"),
            self.seg("V1", 6, 6, 10, 11, "move"),
        ])
        result = self.audit()
        self.assert_category(result, "unfull_charge_leave",
                             "V1", "t=6", "E1")

    def test_full_then_charge_detected(self):
        self.write_paths([
            self.seg("V1", 0, 0, 10, 10, "start"),
            self.seg("V1", 1, 901, 10, 10, "charge"),
        ])
        result = self.audit()
        self.assert_category(result, "full_but_charging", "V1", "E1", "t=901")

    def test_fifo_overtaking_detected_from_wait_and_charge_times(self):
        self.write_paths([
            self.seg("V1", 1, 10, 10, 11, "wait"),
            self.seg("V1", 11, 900, 10, 10, "charge"),
            self.seg("V2", 2, 3, 11, 11, "wait"),
            self.seg("V2", 4, 900, 10, 10, "charge"),
        ])
        result = self.audit()
        self.assert_category(result, "FIFO 插队", "E1", "V1", "V2", "t=4")

    def test_same_second_vehicle_number_overtaking_detected(self):
        self.write_paths([
            self.seg("AGV002", 0, 0, 10, 12, "start"),
            self.seg("AGV002", 1, 1, 10, 11, "move"),
            self.seg("AGV002", 2, 903, 10, 11, "wait"),
            self.seg("AGV002", 904, 904, 10, 10, "move"),
            self.seg("AGV002", 905, 1804, 10, 10, "charge"),
            self.seg("AGV002", 1805, 1805, 10, 9, "move"),
            self.seg("AGV010", 0, 0, 12, 11, "start"),
            self.seg("AGV010", 1, 1, 11, 11, "move"),
            self.seg("AGV010", 2, 2, 10, 11, "move"),
            self.seg("AGV010", 3, 3, 10, 10, "move"),
            self.seg("AGV010", 4, 903, 10, 10, "charge"),
            self.seg("AGV010", 904, 904, 10, 9, "move"),
        ])
        with self.fleet.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["AGV编号", "初始电量百分比"])
            w.writeheader()
            w.writerows([{"AGV编号": "AGV002", "初始电量百分比": 50},
                         {"AGV编号": "AGV010", "初始电量百分比": 50}])
        result = self.audit(horizon=1900)
        self.assert_category(result, "同秒编号插队",
                             "E1", "AGV002", "AGV010", "t=4")

    def test_leaving_full_car_through_wait_is_not_new_queue_arrival(self):
        rows = [
            self.seg("V1", 0, 0, 10, 10, "start"),
            self.seg("V1", 1, 900, 10, 10, "charge"),
            self.seg("V1", 901, 901, 10, 11, "move"),
            self.seg("V1", 902, 902, 11, 11, "move"),
            self.seg("V1", 903, 903, 12, 11, "move"),
            self.seg("V1", 904, 949, 12, 11, "wait"),
            self.seg("V1", 950, 950, 11, 11, "move"),
            self.seg("V1", 951, 951, 10, 11, "move"),
            self.seg("V1", 952, 952, 10, 10, "move"),
            self.seg("V1", 953, 953, 10, 10, "charge"),
            self.seg("V1", 954, 954, 10, 9, "move"),
        ]
        self.write_paths(rows)
        result = self.audit(horizon=1000)
        self.assertEqual(result["errors"], [], result["errors"])
        arrivals = [(e["charge_start_t"], e["first_wait_t"])
                    for e in result["fifo_events"] if e["vehicle"] == "V1"]
        self.assertEqual(arrivals, [(1, 0), (953, 950)])

    def test_declared_exit_valid_after_full_charge_passes(self):
        rows = [self.seg("V1", 0, 0, 10, 10, "start")]
        # capacity=1kWh=3600kWs，初始 50%，需 1800/8=225 个 charge 秒。
        # 满电后不能在充电位 wait；经过本站等候格移位再到声明出口是合法
        # 的离站路径，不应误报为新排队或错误出口。
        rows.append(self.seg("V1", 1, 225, 10, 10, "charge"))
        rows.append(self.seg("V1", 226, 226, 10, 11, "move"))
        rows.append(self.seg("V1", 227, 231, 10, 11, "wait"))
        rows.append(self.seg("V1", 232, 232, 10, 10, "move"))
        rows.append(self.seg("V1", 233, 233, 10, 9, "move"))
        self.write_paths(rows)
        result = self.audit(station_csv=self.write_station_csv(),
                            capacity_kwh=1.0, low_soc_fraction=0.0)
        self.assertEqual(result["errors"], [], result["errors"])
        self.assertTrue(any(x.startswith("declared_exit_geometry_checked")
                            for x in result["notes"]))

    def test_wrong_declared_exit_detected_with_vehicle_station_time(self):
        rows = [self.seg("V1", 0, 0, 10, 10, "start"),
                self.seg("V1", 1, 225, 10, 10, "charge"),
                self.seg("V1", 226, 226, 11, 10, "move")]
        self.write_paths(rows)
        result = self.audit(station_csv=self.write_station_csv(),
                            capacity_kwh=1.0, low_soc_fraction=0.0)
        self.assert_category(result, "charge_exit_wrong_cell",
                             "E1", "V1", "t=226", "(11, 10)")

    def test_full_car_waiting_on_charger_without_exit_is_blocked_by_audit(self):
        rows = [self.seg("V1", 0, 0, 10, 10, "start"),
                self.seg("V1", 1, 225, 10, 10, "charge"),
                self.seg("V1", 226, 255, 10, 10, "wait")]
        self.write_paths(rows)
        result = self.audit(station_csv=self.write_station_csv(),
                            capacity_kwh=1.0, low_soc_fraction=0.0)
        # 通用占用检查与声明出口检查分别指出 t=226 和轨迹末仍未离开。
        self.assert_category(result, "charger_occupied_without_charge",
                             "E1", "V1", "t=226")
        self.assert_category(result, "charge_exit_missing",
                             "E1", "V1", "t=255", "charge_end=225")

    def test_unknown_wait_station_is_not_silently_ignored(self):
        raw = json.loads(self.map_path.read_text(encoding="utf-8"))
        raw["等候格"].append({"充电位": "E404", "横坐标": 12, "纵坐标": 12})
        self.map_path.write_text(json.dumps(raw), encoding="utf-8")
        self.write_paths([self.seg("V1", 0, 0, 0, 0, "start")])
        result = self.audit()
        self.assert_category(result, "wait_station_unknown", "E404")

    def test_shared_wait_cell_across_stations_is_ambiguous(self):
        raw = json.loads(self.map_path.read_text(encoding="utf-8"))
        raw["充电位"].append({"编号": "E2", "横坐标": 14, "纵坐标": 10})
        raw["等候格"].append({"充电位": "E2", "横坐标": 10, "纵坐标": 11})
        self.map_path.write_text(json.dumps(raw), encoding="utf-8")
        self.write_paths([self.seg("V1", 0, 0, 0, 0, "start")])
        result = self.audit()
        self.assert_category(result, "wait_cell_ambiguous", "E1", "E2",
                             "(10, 11)")

    def test_low_soc_fleet_vehicle_absent_from_paths_fails_closed(self):
        self.write_fleet([("V1", 90), ("V2", 10)])
        self.write_paths([self.seg("V1", 0, 10, 0, 0, "wait")])
        result = self.audit(low_soc_fraction=0.2)
        self.assert_category(result, "low_soc_without_charge", "V2",
                             "paths 完全没有该车轨迹")
        self.assertIn("vehicle_absent_from_paths:V2", result["unchecked"])

    def test_high_soc_fleet_vehicle_absent_is_explicitly_unchecked(self):
        self.write_fleet([("V1", 90), ("V2", 90)])
        self.write_paths([self.seg("V1", 0, 10, 0, 0, "wait")])
        result = self.audit(low_soc_fraction=0.2)
        self.assertEqual(result["errors"], [], result["errors"])
        self.assertIn("vehicle_absent_from_paths:V2", result["unchecked"])

    # ---- 缺输入、轨迹和能量账 -----------------------------------------
    def test_moving_through_wait_cell_is_not_a_queue_arrival(self):
        self.write_paths([
            self.seg("V1", 0, 0, 10, 12, "start"),
            self.seg("V1", 1, 1, 10, 11, "move"),
            self.seg("V1", 2, 2, 10, 10, "move"),
            self.seg("V1", 3, 3, 10, 9, "move"),
        ])
        result = self.audit()
        self.assertEqual(result["errors"], [], result["errors"])
        self.assertEqual(result["fifo_events"], [])

    def test_waiting_earlier_vehicle_is_overtaken_even_without_charge(self):
        self.write_paths([
            self.seg("V1", 0, 50, 10, 11, "wait"),
            self.seg("V2", 1, 5, 11, 11, "wait"),
            self.seg("V2", 6, 6, 10, 11, "move"),
            self.seg("V2", 7, 7, 10, 10, "move"),
            self.seg("V2", 8, 20, 10, 10, "charge"),
        ])
        result = self.audit()
        self.assert_category(result, "FIFO 插队", "E1", "V1", "V2", "t=8")

    def test_missing_columns_fail(self):
        self.paths.write_text("AGV编号,起始时刻\nV1,0\n", encoding="utf-8-sig")
        with self.assertRaises(ValueError):
            self.audit()

    def test_missing_fleet_fails_closed_and_is_unchecked(self):
        self.write_paths([self.seg("V1", 0, 0, 0, 0, "start")])
        result = self.audit(fleet_csv=None)
        self.assert_category(result, "initial_soc_missing", "V1")
        self.assertIn("initial_soc_missing:fleet_csv_not_provided",
                      result["unchecked"])

    def test_fleet_missing_soc_column_fails_closed(self):
        self.write_paths([self.seg("V1", 0, 0, 0, 0, "start")])
        self.fleet.write_text("AGV编号\nV1\n", encoding="utf-8-sig")
        result = self.audit()
        self.assert_category(result, "initial_soc_invalid")
        self.assertIn("initial_soc_missing:fleet_csv_invalid", result["unchecked"])

    def test_missing_plan_fails_closed(self):
        self.write_timeline(self.task_states())
        result = self.audit(require_plan=True)
        self.assert_category(result, "dispatch_reserve_unverified")
        self.assertIn("dispatch_reserve_plan_missing", result["unchecked"])

    def test_partial_fleet_soc_is_error_and_unchecked(self):
        self.write_paths([
            self.seg("V1", 0, 0, 0, 0, "start"),
            self.seg("V2", 0, 0, 1, 1, "start"),
        ])
        self.write_fleet([("V1", 50)])
        result = self.audit()
        self.assert_category(result, "initial_soc_missing", "V2")
        self.assertIn("initial_soc_partial", result["unchecked"])

    def test_duplicate_plan_task_is_error(self):
        self.write_timeline(self.task_states())
        row = dict(算例编号="T", 任务编号="T1", AGV编号="V1",
                   **{"开始空驶时刻(秒)": 0, "开始取笼时刻(秒)": 0,
                      "放笼完成时刻(秒)": 29})
        self.write_plan([row, row])
        result = self.audit(plan_csv=str(self.plan), capacity_kwh=0.02,
                            low_soc_fraction=0)
        self.assert_category(result, "dispatch_plan_duplicate_task", "T1", "V1")

    def test_empty_plan_fails_closed(self):
        self.write_timeline(self.task_states())
        self.write_plan([])
        result = self.audit(plan_csv=str(self.plan), require_plan=True)
        self.assert_category(result, "dispatch_reserve_unverified",
                             "没有可核验任务")
        self.assertIn("dispatch_reserve_no_valid_tasks", result["unchecked"])

    def test_plan_missing_required_field_fails_closed(self):
        self.write_timeline(self.task_states())
        self.write_plan(fields=["任务编号", "AGV编号"])
        result = self.audit(plan_csv=str(self.plan))
        self.assert_category(result, "dispatch_reserve_unverified", "plan 缺列")

    def test_trajectory_gap_is_error_and_task_not_checked_as_complete(self):
        states = self.task_states()
        rows = [self.seg("V1", t, t, x, y, act)
                for t, (x, y, act) in enumerate(states) if t != 7]
        self.write_paths(rows)
        self.write_plan()
        result = self.audit_task() if False else self.audit(
            plan_csv=str(self.plan), capacity_kwh=0.02, low_soc_fraction=0)
        self.assert_category(result, "trajectory_gap", "V1", "t0=8")
        self.assert_category(result, "dispatch_task_trajectory_gap", "T1", "V1")

    def test_coordinate_change_labelled_wait_cannot_hide_work(self):
        states = self.task_states()
        states[17] = (1, 1, "wait")
        self.write_timeline(states)
        self.write_plan()
        result = self.audit(plan_csv=str(self.plan), capacity_kwh=0.02,
                            low_soc_fraction=0)
        self.assert_category(result, "energy_work_underreported", "V1", "t=17")

    def test_reported_soc_mismatch_is_energy_not_conserved(self):
        states = self.task_states()
        rows = [self.seg("V1", t, t, x, y, act)
                for t, (x, y, act) in enumerate(states)]
        self.write_paths(rows, extra_fields=("期末电量(kWh)",))
        # 逐秒行中只给最后一秒填一个错误上报值。
        with self.paths.open(encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            fields = reader.fieldnames
            data = list(reader)
        for row in data:
            row["期末电量(kWh)"] = "99" if row["结束时刻"] == "29" else ""
        with self.paths.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fields)
            w.writeheader()
            w.writerows(data)
        self.write_fleet([("V1", 70)])
        self.write_plan()
        result = self.audit(plan_csv=str(self.plan), capacity_kwh=0.02,
                            low_soc_fraction=0)
        self.assert_category(result, "energy_not_conserved", "V1", "t=29")

    def test_assigned_station_mismatch_detected_independently(self):
        self.write_paths([
            self.seg("V1", 0, 0, 10, 10, "start"),
            self.seg("V1", 1, 900, 10, 10, "charge"),
            self.seg("V1", 901, 901, 10, 9, "move"),
        ])
        target = self.root / "targets.csv"
        target.write_text(
            "车辆,低电示例目标站\nV1,E2\n", encoding="utf-8-sig")
        result = self.audit(horizon=1000, target_fleet_csv=str(target))
        self.assert_category(result, "wrong_assigned_station",
                             "V1", "target=E2", "actual=E1")

    def test_missing_assigned_station_evidence_is_unchecked(self):
        self.write_timeline(self.task_states())
        result = self.audit_task(target_fleet_csv=None)
        self.assertTrue(any("assigned_station_not_checked" in x
                            for x in result["unchecked"]))

    # ---- 派单余量、低电与耗尽 -----------------------------------------
    def test_valid_actual_work_and_manhattan_reserve_passes(self):
        result = self.audit_task(initial=70)
        self.assertEqual(result["errors"], [], result["errors"])
        self.assertEqual(result["dispatch_tasks_checked"], 1)
        self.assertEqual(result["reserve_rule"].split(";")[0],
                         "actual_task_work_from_paths + "
                         "min_manhattan_D_to_charger * work_kw")
        self.assertTrue(any("manhattan_lower_bound" in x
                             for x in result["unchecked"]))

    def test_nearest_charger_distance_tie_uses_station_id_without_object_compare(self):
        bays = {
            "E2": charging.ChargingBay("E2", (12, 0), ()),
            "E1": charging.ChargingBay("E1", (10, 2), ()),
        }
        distance, bay = charge_audit._nearest_charger_match((10, 0), bays)
        self.assertEqual(distance, 2)
        self.assertEqual(bay.station, "E1")

    def test_dispatch_reserve_shortfall_detected_with_tid_vehicle_t(self):
        # 本单工作 29 kWs，D(2,0) 到 E(10,10) 的曼哈顿下界为 18；
        # 60% × 0.02kWh = 43.2，低于所需 47，但尚未耗尽。
        result = self.audit_task(initial=60)
        self.assert_category(result, "dispatch_reserve_insufficient",
                             "T1", "V1", "t=0", "47.000", "E1", "(2, 0)",
                             "(10, 10)")
        self.assertEqual(result["dispatch_min_margin"]["nearest_station"], "E1")
        self.assertFalse(any("energy_depleted" in e for e in result["errors"]))

    def test_low_soc_dispatch_detected(self):
        result = self.audit_task(initial=10, capacity_kwh=1.0, low=0.2)
        self.assert_category(result, "low_soc_dispatch", "T1", "V1", "t=0")

    def test_energy_depletion_after_dispatch_detected(self):
        result = self.audit_task(initial=20, capacity_kwh=0.02, low=0.0)
        self.assert_category(result, "energy_depleted", "V1", "t=15")

    def test_short_plan_cannot_hide_actual_pick_work(self):
        self.write_fleet([("V1", 70)])
        self.write_timeline(self.task_states())
        self.write_plan([dict(算例编号="T", 任务编号="T1", AGV编号="V1",
                               **{"开始空驶时刻(秒)": 0,
                                  "开始取笼时刻(秒)": 16,
                                  "放笼完成时刻(秒)": 29})])
        result = self.audit(plan_csv=str(self.plan), capacity_kwh=0.02,
                            low_soc_fraction=0)
        self.assert_category(result, "dispatch_plan_witness_invalid",
                             "T1", "V1", "短于取笼")


if __name__ == "__main__":
    unittest.main(verbosity=2)
