# -*- coding: utf-8 -*-
"""官方练习 P01–P05 泛化基准：临时转换字段，不改官方数据。

用法（在 研究/code 或任意目录）：
    python ../分析脚本/generalization_bench.py --cases P01 --agv 100
    python ../分析脚本/generalization_bench.py --cases P01,P02,P03,P04,P05

输出写入 研究/泛化实验/<run-id>/。这些回合用于检验不同货流，不属于
正式五档结果；默认要求全部按时且零冲突，未完成任务会明确记为失败。
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
RES = os.path.abspath(os.path.join(HERE, ".."))
CODE = os.path.join(RES, "code")
MAT = os.path.join(RES, "赛题1.3配套材料")
sys.path.insert(0, CODE)

import data_io  # noqa: E402
from core import Car, Grid  # noqa: E402
from planner import Planner  # noqa: E402
from run_real import write_paths, write_plan  # noqa: E402
from verifier import verify  # noqa: E402

OUT_ROOT = os.path.join(RES, "泛化实验")


def prepare_data(work: str):
    os.makedirs(work, exist_ok=True)
    with open(os.path.join(MAT, "赛题二_地图.json"), encoding="utf-8") as f:
        mp = json.load(f)
    mp["充电位"], mp["等候格"] = [], []
    map_path = os.path.join(work, "MAP01.json")
    with open(map_path, "w", encoding="utf-8") as f:
        json.dump(mp, f, ensure_ascii=False)

    with open(os.path.join(MAT, "赛题二_搬运任务.csv"),
              encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    fields = ["任务编号", "到达时刻(秒)", "发车时刻(秒)", "上料点", "下料点",
              "发运卡位", "流向编号", "优先级", "最晚完成时刻(秒)"]
    for case in sorted({r["算例编号"] for r in rows}):
        picked = [r for r in rows if r["算例编号"] == case]
        path = os.path.join(work, f"{case}_tasks.csv")
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
            w.writeheader()
            w.writerows(picked)

    fleet_path = os.path.join(work, "fleet.csv")
    with open(os.path.join(MAT, "练习验证", "练习_车辆初态.csv"),
              encoding="utf-8-sig", newline="") as f:
        fleet = list(csv.DictReader(f))
    with open(fleet_path, "w", encoding="utf-8-sig", newline="") as f:
        fields = ["AGV编号", "车型", "横坐标", "纵坐标", "初始朝向",
                  "初始电量百分比"]
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in fleet:
            r["横坐标"] = r["初始横坐标"]
            r["纵坐标"] = r["初始纵坐标"]
            w.writerow(r)
    return map_path, fleet_path


def run_case(case: str, agv: int, map_path: str, fleet_path: str,
             work: str, overrides: dict):
    tp = os.path.join(work, f"{case}_tasks.csv")
    sc = data_io.load_map(map_path)
    sc = data_io.load_fleet(sc, fleet_path, max_n=agv)
    tasks = data_io.load_tasks(sc, tp)
    grid = Grid(sc.nx, sc.ny, sc.blocked)
    cars = [Car(i, sc.agv_id[i], sc.kinds[i], sc.headings[i], sc.starts[i],
                int(round(4.0 * 3600 * sc.soc0[i])))
            for i in range(len(sc.starts))]
    pl = Planner(sc, grid, cars, tasks, horizon=3600, **overrides)
    t0 = time.perf_counter()
    pl.prepare()
    pl.dispatch()
    solve_s = time.perf_counter() - t0
    outdir = os.path.join(OUT_ROOT, case)
    os.makedirs(outdir, exist_ok=True)
    pp = os.path.join(outdir, "plan.csv")
    qp = os.path.join(outdir, "paths.csv")
    write_plan(pp, sc.name, case, pl.plan_rows)
    write_paths(qp, cars)
    rep = verify(map_path, tp, pp, qp, horizon=3600, warm=0, win_end=3600,
                 fleet_path=fleet_path, fleet_n=agv)
    rep["solve_s"] = round(solve_s, 2)
    rep["unserved"] = len(pl.unserved)
    rep["fail_reasons"] = pl.fail_reasons
    return rep


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", default="P01")
    ap.add_argument("--agv", type=int, default=100)
    ap.add_argument("--set", action="append", default=[],
                    help="Planner 参数，如 order=must")
    ap.add_argument("--run-id", default=None)
    args = ap.parse_args()
    overrides = {}
    for item in args.set:
        k, _, v = item.partition("=")
        overrides[k] = v
    # 简单类型转换；未识别参数交给 Planner 报错。
    from run_real import planner_overrides
    overrides = planner_overrides(args.set)
    run_id = args.run_id or time.strftime("%Y%m%d_%H%M%S")
    work = os.path.join(OUT_ROOT, "_data")
    map_path, fleet_path = prepare_data(work)
    summary = []
    for case in args.cases.split(","):
        rep = run_case(case, args.agv, map_path, fleet_path, work, overrides)
        keep = {k: rep.get(k) for k in
                ("tasks", "served", "late", "cell_conflicts",
                 "edge_conflicts", "last_finish", "distance", "solve_s",
                 "unserved", "errors")}
        print(case, json.dumps(keep, ensure_ascii=False), flush=True)
        summary.append({"case": case, **rep})
    path = os.path.join(OUT_ROOT, f"summary_{run_id}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=1)
    print("保存", path)
    ok = all(r["served"] == r["tasks"] and r["late"] == 0
             and r["cell_conflicts"] == 0 and r["edge_conflicts"] == 0
             and not r["errors"] for r in summary)
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
