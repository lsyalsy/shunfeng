# -*- coding: utf-8 -*-
"""收尾：只读已导出的 plan/paths，重新校验、出指标 JSON、图表、回放页与实验矩阵。

不重新求解，因此结果与导出文件严格一致。
"""
from __future__ import annotations

import csv
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CODE = os.path.join(HERE, "..", "code")
sys.path.insert(0, CODE)

from core import Car                                            # noqa: E402
from data_io import (find_base, load_fleet, load_map,           # noqa: E402
                     load_tasks, resolve_paths)
from verifier import verify                                     # noqa: E402

OUT = os.path.join(CODE, "output")
SIM_END, WARM, WIN_END = 4800, 600, 4200

# 求解耗时与单步决策耗时来自各次实跑日志（校验器无法从导出文件反推）
SOLVE = {
    "M10_3000_300agv": (76.2, 18, 358),
    "M10_4500_400agv": (93.3, 17, 350),
    "M10_6000_400agv": (111.7, 15, 439),
    "M05_4500_400agv": (75.8, 13, 337),
    "M20_4500_400agv": (94.9, 16, 581),
}
REF = {
    "M05_4500": dict(window=4500, b0=45, b1=45, single=338, last=4762, dist=1461399),
    "M10_3000": dict(window=3000, b0=45, b1=45, single=338, last=4767, dist=1450112),
    "M10_4500": dict(window=4500, b0=45, b1=45, single=371, last=4762, dist=1450112),
    "M10_6000": dict(window=6000, b0=45, b1=45, single=338, last=4767, dist=1450112),
    "M20_4500": dict(window=4500, b0=45, b1=45, single=601, last=4764, dist=1439895),
}
CASES = ["M10_3000_300agv", "M10_4500_400agv", "M10_6000_400agv",
         "M05_4500_400agv", "M20_4500_400agv"]


def build(tag):
    parts = tag.split("_")
    mp_name, case, agv = parts[0], parts[1], int(parts[2].replace("agv", ""))
    base = find_base(CODE, mp_name, case)
    mp, tp, fp = resolve_paths(base, mp_name, case)
    sc = load_map(mp)
    sc = load_fleet(sc, fp, max_n=agv)
    tasks = {t.tid: t for t in load_tasks(sc, tp)}
    plan_csv = os.path.join(OUT, f"plan_{tag}.csv")
    path_csv = os.path.join(OUT, f"paths_{tag}.csv")

    plan_rows, fin = [], {}
    with open(plan_csv, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            s, p, e = (int(r["开始空驶时刻(秒)"]), int(r["开始取笼时刻(秒)"]),
                       int(r["放笼完成时刻(秒)"]))
            plan_rows.append(dict(agv=r["AGV编号"], tid=r["任务编号"],
                                  start=s, pick=p, finish=e))
            fin[r["任务编号"]] = e

    segs: dict = {}
    kinds: dict = {}
    with open(path_csv, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            a = r["AGV编号"]
            segs.setdefault(a, []).append(
                (int(r["起始时刻"]), int(r["结束时刻"]),
                 (int(r["横坐标"]), int(r["纵坐标"])), r["动作"], int(r["朝向"])))
            kinds[a] = "omni" if r["车型"] == "全向" else "diff"
    cars = []
    for i, a in enumerate(sorted(segs)):
        c = Car(i, a, kinds[a], 0, segs[a][0][2], 14400)
        c.segs = sorted(segs[a])
        cars.append(c)

    rep = verify(mp, tp, plan_csv, path_csv, horizon=SIM_END,
                 warm=WARM, win_end=WIN_END, limit=None,
                 fleet_path=fp, fleet_n=agv,
                 expected_case=f"{mp_name}_{case}")
    single = max((fin[t] - tasks[t].arrive for t in fin), default=0)
    n_omni = sc.kinds.count("omni")
    n_diff = sc.kinds.count("diff")
    dep = (120000 * n_omni + 100000 * n_diff) * (SIM_END / 3600.0) / 12000.0
    e_cost = rep["energy_kwh"] * 0.8
    util = rep["work_seconds"] / (SIM_END * max(len(cars), 1))
    solve_s, step_mean, step_max = SOLVE[tag]
    key = f"{mp_name}_{case}"
    r = REF[key]
    rep.update(dict(
        map=mp_name, case=case, agv=agv, omni=n_omni, diff=n_diff,
        max_single_cage=single, solve_s=solve_s,
        step_mean_ms=step_mean, step_max_ms=step_max,
        depreciation=dep, electricity=e_cost, total_cost=e_cost + dep,
        utilization=util, plan_csv=plan_csv, path_csv=path_csv,
        ref_window=r["window"], ref_backlog=[r["b0"], r["b1"]],
        ref_max_single=r["single"], ref_last_finish=r["last"],
        ref_distance=r["dist"],
        distance_drop=(r["dist"] - rep["distance"]) / r["dist"]))
    with open(os.path.join(OUT, f"metrics_{tag}.json"), "w",
              encoding="utf-8") as f:
        json.dump(rep, f, ensure_ascii=False, indent=1)
    return sc, cars, plan_rows, rep, key, single


def main():
    rows = []
    for tag in CASES:
        sc, cars, plan_rows, rep, key, single = build(tag)
        r = REF[key]
        ok = (rep["window"] >= r["window"] and rep["backlog_begin"] <= r["b0"]
              and rep["backlog_end"] <= r["b1"] and rep["backlog_final"] == 0
              and single <= r["single"] and rep["last_finish"] <= r["last"]
              and rep["late"] == 0 and not rep["errors"]
              and rep["cell_conflicts"] == 0 and rep["edge_conflicts"] == 0)
        rows.append((tag, rep, single, r, ok))
        print(f"{tag:<22}窗内 {rep['window']:>5}/{r['window']:<5}"
              f"积压 {rep['backlog_begin']}/{rep['backlog_end']}/{rep['backlog_final']}"
              f"  单笼 {single:>4}/{r['single']:<4}"
              f"  末放 {rep['last_finish']}/{r['last']}"
              f"  超时 {rep['late']}  冲突 {rep['cell_conflicts']}/"
              f"{rep['edge_conflicts']}  {'全部达标' if ok else '有未达标项'}")

        if tag == "M10_3000_300agv":
            from plotting import plot_gantt, plot_time_space
            from export_view import export_html
            plot_gantt(cars[:20], plan_rows,
                       os.path.join(OUT, f"fig_gantt_{tag}.png"),
                       f"甘特图（前 20 台，{tag}）")
            plot_time_space(cars[:20], os.path.join(OUT, f"fig_time_space_{tag}.png"),
                            f"时空路径图（前 20 台，{tag}）")
            export_html(os.path.join(OUT, f"viewer_{tag}.html"), sc, cars,
                        plan_rows, SIM_END, title=f"{tag} 动态回放")
            print(f"   已生成图表与回放页：fig_gantt / fig_time_space / viewer_{tag}.html")

    with open(os.path.join(OUT, "实验矩阵.csv"), "w",
              encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["算例", "车数", "车型配比", "窗内完成", "吞吐", "积压期初",
                    "积压期末", "积压结束", "全部完成", "按时率", "超时单数",
                    "最长单笼", "最后放笼", "总里程", "利用率", "电费", "折旧",
                    "总成本", "同格冲突", "对向交换", "校验", "求解耗时s",
                    "单步均值ms", "单步最大ms", "参照窗内", "参照最长单笼",
                    "参照最后放笼", "参照里程", "里程降幅", "是否全面不输参照"])
        for tag, rep, single, r, ok in rows:
            w.writerow([f"{rep['map']}_{rep['case']}", rep["agv"],
                        f"全向{rep['omni']}/差速{rep['diff']}",
                        rep["window"], f"{rep['throughput']:.0f}",
                        rep["backlog_begin"], rep["backlog_end"],
                        rep["backlog_final"],
                        f"{rep['served']}/{rep['tasks']}",
                        f"{rep['on_time_rate']:.2%}", rep["late"], single,
                        rep["last_finish"], rep["distance"],
                        f"{rep['utilization']:.1%}", f"{rep['electricity']:.0f}",
                        f"{rep['depreciation']:.0f}",
                        f"{rep['total_cost']:.0f}",
                        rep["cell_conflicts"], rep["edge_conflicts"],
                        "通过" if not rep["errors"] else "未通过",
                        f"{rep['solve_s']:.1f}", rep["step_mean_ms"],
                        rep["step_max_ms"], r["window"], r["single"], r["last"],
                        r["dist"], f"{rep['distance_drop']:.1%}",
                        "是" if ok else "否"])
    print("已写出 实验矩阵.csv")
    failed = sum(1 for row in rows if not row[-1])
    if failed:
        print(f"有 {failed} 套结果未全面达到参照要求，退出码 1")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
