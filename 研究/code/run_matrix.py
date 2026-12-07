# -*- coding: utf-8 -*-
"""实验矩阵：按赛题要求批量跑算例，汇总成一张表。

    python run_matrix.py                 # 全矩阵
    python run_matrix.py --only 3000     # 只跑某一档
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "output")
PY = sys.executable

# (地图, 强度档, 车数) —— 全部指标不劣于参照方案的最小配置
MATRIX = [
    ("M10", "3000", 200),
    ("M10", "4500", 300),
    ("M10", "6000", 400),
    ("M05", "4500", 300),
    ("M20", "4500", 300),
]

# 赛题给出的参照方案指标
BASE = {
    ("M05", "4500"): dict(window=4500, b0=45, b1=45, single=338, last=4762,
                          dist=1461399),
    ("M10", "3000"): dict(window=3000, b0=45, b1=45, single=338, last=4767,
                          dist=1450112),
    ("M10", "4500"): dict(window=4500, b0=45, b1=45, single=371, last=4762,
                          dist=1450112),
    ("M10", "6000"): dict(window=6000, b0=45, b1=45, single=338, last=4767,
                          dist=1450112),
    ("M20", "4500"): dict(window=4500, b0=45, b1=45, single=601, last=4764,
                          dist=1439895),
}

COLS = ["算例", "车数", "车型配比", "窗内完成", "吞吐", "积压期初",
        "积压期末", "积压结束", "全部完成", "按时率", "超时单数",
        "最长单笼", "最后放笼", "总里程", "利用率", "电费", "折旧",
        "总成本", "同格冲突", "对向交换", "校验", "求解耗时s",
        "单步均值ms", "单步最大ms", "参照窗内", "参照最长单笼",
        "参照最后放笼", "参照里程", "里程降幅", "是否全面不输参照"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default=None)
    ap.add_argument("--base", default=None)
    args = ap.parse_args()
    os.makedirs(OUT, exist_ok=True)
    rows = []
    for (m, case, n) in MATRIX:
        if args.only and case != args.only:
            continue
        tag = f"{m}_{case}_{n}agv"
        js = os.path.join(OUT, f"metrics_{tag}.json")
        cmd = [PY, os.path.join(HERE, "run_real.py"), "--map", m,
               "--case", case, "--agv", str(n), "--json", js]
        if args.base:
            cmd += ["--base", args.base]
        print("=" * 70)
        print("运行", tag)
        r = subprocess.run(cmd, cwd=HERE)
        if r.returncode != 0 or not os.path.exists(js):
            print("  失败，跳过")
            continue
        d = json.load(open(js, encoding="utf-8"))
        b = BASE.get((m, case), {})
        single = d.get("max_single_cage", 0)
        ok = bool(b) and (
            d["window"] >= b["window"] and d["backlog_begin"] <= b["b0"]
            and d["backlog_end"] <= b["b1"] and d["backlog_final"] == 0
            and single <= b["single"] and d["last_finish"] <= b["last"]
            and d["distance"] <= b["dist"] and d["late"] == 0
            and d["served"] == d["tasks"] and not d["errors"]
            and d["cell_conflicts"] == 0 and d["edge_conflicts"] == 0)
        row = [
            f"{m}_{case}", n, f"全向{d['omni']}/差速{d['diff']}",
            d["window"], f"{d['throughput']:.0f}",
            d["backlog_begin"], d["backlog_end"], d["backlog_final"],
            f"{d['served']}/{d['tasks']}", f"{d['on_time_rate']:.2%}",
            d["late"], single, d["last_finish"], d["distance"],
            f"{d['utilization']:.1%}",
            f"{d['electricity']:.0f}", f"{d['depreciation']:.0f}",
            f"{d['total_cost']:.0f}", d["cell_conflicts"], d["edge_conflicts"],
            "通过" if not d["errors"] else "未通过",
            f"{d['solve_s']:.1f}",
            f"{d['step_mean_ms']:.0f}", f"{d['step_max_ms']:.0f}",
            b.get("window", ""), b.get("single", ""), b.get("last", ""),
            b.get("dist", ""),
            (f"{(1 - d['distance'] / b['dist']):.1%}" if b.get("dist") else ""),
            "是" if ok else "否",
        ]
        rows.append(row)

    out = os.path.join(OUT, "实验矩阵.csv")
    with open(out, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(COLS)
        w.writerows(rows)
    print("=" * 70)
    print("汇总：", out)
    for r in rows:
        print(" | ".join(str(x) for x in r[:11]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
