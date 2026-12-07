# -*- coding: utf-8 -*-
"""实验矩阵：按赛题要求批量跑算例，汇总成一张表。

    python run_matrix.py                 # 车辆压缩后的 small 矩阵
    python run_matrix.py --fleet safe    # 余量更大的推荐配置
    python run_matrix.py --fleet baseline  # 原 200/300/400 性能基线
    python run_matrix.py --only 3000     # 只跑强度 3000 档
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

# 车辆压缩实验的极限低点；每项附带经过完整验证的调度参数。
# 153/225 的最长单笼接近示例上限，正式交付可优先使用 FLEET_SAFE。
FLEET_SMALL = [
    ("M10", "3000", 153, {"tail_guard": 50, "window_boost": 60}),
    ("M10", "4500", 225,
     {"tail_guard": 50, "window_boost": 60, "home_bonus": 20}),
    ("M10", "6000", 335, {"tail_guard": 50, "window_boost": 60}),
    ("M05", "4500", 220,
     {"tail_guard": 50, "window_boost": 60, "home_bonus": 20}),
    ("M20", "4500", 261, {"tail_guard": 50, "window_boost": 60}),
]

# 余量更大的推荐减车配置；均有达标记录，部分经过三个哈希种子复跑。
FLEET_SAFE = [
    ("M10", "3000", 160, {}),
    ("M10", "4500", 227, {"tail_guard": 50, "window_boost": 60}),
    ("M10", "6000", 340, {"tail_extra": 2}),
    ("M05", "4500", 221, {"tail_guard": 50, "window_boost": 60}),
    ("M20", "4500", 263, {"tail_guard": 50, "window_boost": 60}),
]

# 减车实验共用的边界参数；home_bonus 只在低障碍地图按算例启用。
SMALL_COMMON = {"tail_guard": 50, "window_boost": 60}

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
    ap.add_argument("--fleet", choices=["baseline", "small", "safe"],
                    default="small", help="选择原车数/极限减车/推荐减车矩阵")
    args = ap.parse_args()
    os.makedirs(OUT, exist_ok=True)
    rows = []
    matrix = {"baseline": [(m, c, n, {}) for m, c, n in MATRIX],
              "small": FLEET_SMALL, "safe": FLEET_SAFE}[args.fleet]
    for (m, case, n, overrides) in matrix:
        if args.only and case != args.only:
            continue
        tag = f"{m}_{case}_{n}agv"
        if args.fleet != "baseline":
            tag += f"_{args.fleet}"
        js = os.path.join(OUT, f"metrics_{tag}.json")
        cmd = [PY, os.path.join(HERE, "run_real.py"), "--map", m,
               "--case", case, "--agv", str(n), "--tag", tag, "--json", js]
        for key, value in overrides.items():
            cmd += ["--set", f"{key}={value}"]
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

    suffix = "" if args.fleet == "baseline" else f"_{args.fleet}"
    out = os.path.join(OUT, f"实验矩阵{suffix}.csv")
    with open(out, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(COLS)
        w.writerows(rows)
    print("=" * 70)
    print("汇总：", out)
    for r in rows:
        print(" | ".join(str(x) for x in r[:11]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
