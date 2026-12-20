"""从充电专项原始表独立生成搬运和排队轨迹，忽略基准承运车。"""
import argparse
import csv
import json
from pathlib import Path
import sys
import time

from acceptance import RES, sha256_file
from arrival import ArrivalPlanner, event_source
from charge_audit import audit_paths
from charging import load_charging_bays
from core import Car, Grid
from data_io import load_fleet, load_map, load_tasks
from run_real import simulate_windows, write_paths, write_plan
from verifier import verify


def normalize(src, dst, fields, convert):
    with src.open(encoding="utf-8-sig", newline="") as f, dst.open(
            "w", encoding="utf-8-sig", newline="") as g:
        writer = csv.writer(g)
        writer.writerow(fields.split())
        for r in csv.DictReader(f):
            writer.writerow(convert(r))


def run(base, out):
    out.mkdir(parents=True, exist_ok=False)
    src = base / "充电专项"
    mp, station = base / "赛题二_地图.json", src / "站点与等候区.csv"
    fp, tp = out / "fleet.csv", out / "tasks.csv"
    normalize(src / "车辆初态.csv", fp, "AGV编号 车型 横坐标 纵坐标 初始朝向 初始电量百分比",
              lambda r: [r[k] for k in ("车辆", "车型", "x", "y", "朝向", "初始电量百分比")])
    normalize(src / "专项搬运任务.csv", tp,
              "任务编号 到达批次 发车批次 到达时刻(秒) 发车时刻(秒) 上料点 下料点 发运卡位 流向编号 优先级 最晚完成时刻(秒)",
              lambda r: [r["任务"]] * 3 + [r["到达时刻"], r["发车时刻"], r["上料点"],
                          r["下料点"], r["发运卡位"], r["发运卡位"], "中", r["最晚完成时刻"]])
    sc = load_fleet(load_map(mp), fp)
    sc.charge_bays = load_charging_bays(mp, station)
    tasks = load_tasks(sc, tp)
    capacity = sc.params["满电容量(千瓦时)"] * 3600
    cars = [Car(i, vid, sc.kinds[i], sc.headings[i], sc.starts[i], round(capacity * sc.soc0[i]))
            for i, vid in enumerate(sc.agv_id)]
    pl = ArrivalPlanner(sc, Grid(sc.nx, sc.ny, sc.blocked), cars, horizon=3600)
    pl.prepare()
    advance = event_source(tasks, pl)
    windows = simulate_windows(cars, pl.horizon, time.perf_counter(), advance)
    plan, paths = out / "plan.csv", out / "paths.csv"
    write_plan(plan, sc.name, "mixed", pl.plan_rows)
    write_paths(paths, cars)
    rep = verify(mp, tp, plan, paths, horizon=pl.horizon, warm=0, win_end=pl.horizon,
                 fleet_path=fp, fleet_n=len(cars), expected_case=sc.name + "_mixed")
    audit = audit_paths(str(paths), str(mp), str(station), str(fp), str(plan), horizon=pl.horizon,
                        target_fleet_csv=str(src / "车辆初态.csv"))
    dep = sum(120000 if c.kind == "omni" else 100000 for c in cars) / 12000
    audit["plan_csv"] = plan.name
    step = max(pl.initial_max_ms, max(pl.task_step_ms.values(), default=0),
               max(pl.step_ms + pl.match_times or [0]), max(pl.attempt_ms or [0]))
    passed = (not rep["errors"] and rep["energy_checked"] and rep["late"] == 0
              and rep["served"] == len(tasks) and audit["passed"] and not pl.charge_blocked
              and step <= 100 and sum(w["elapsed_s"] for w in windows) <= 120
              and all(sum(w[k] for w in windows) == rep[k]
                      for k in ("served", "distance", "work_seconds")))
    rep.update(passed=passed, agv=len(cars), charge_audit=audit,
               charge_receipts=pl.charge_receipts, charge_blocked=pl.charge_blocked,
               decision_max_ms=step, release_events=pl.events, observed_events=pl.observed,
               max_hold_s=pl.max_hold, simulation_windows=windows,
               depreciation=dep, electricity=rep["energy_kwh"] * 0.8,
               sha256={p.name: sha256_file(p) for p in
                       (mp, station, src / "车辆初态.csv", src / "专项搬运任务.csv", plan, paths, fp, tp)})
    (out / "metrics.json").write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
    print(rep["served"], "/", len(tasks), "充电次数", len(pl.charge_receipts),
          "通过", passed, rep["errors"][:2], audit["errors"][:2])
    return int(not passed)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--base", type=Path, default=RES / "赛题1.3配套材料")
    ap.add_argument("--output", type=Path, required=True)
    args = ap.parse_args()
    sys.exit(run(args.base, args.output))
