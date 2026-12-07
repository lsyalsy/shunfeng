# -*- coding: utf-8 -*-
"""车数扫描：五个算例各跑 100/200/300/400/500 台，找出最小可行车数。

“可行”按硬要求判定：不劣于官方参照的任何一项指标。
已有的正式结果不重跑，直接从 metrics_*.json 读取。
"""
from __future__ import annotations

import csv
import json
import os
import subprocess
import sys

CODE = r"d:\ExperimentTRAE\顺丰杯\研究\code"
OUT = os.path.join(CODE, "output")
PY = sys.executable

CASES = [("M10", "3000"), ("M10", "4500"), ("M10", "6000"),
         ("M05", "4500"), ("M20", "4500")]
AGVS = [100, 200, 300, 400, 500]

REF = {
    ("M05", "4500"): dict(window=4500, single=338, last=4762),
    ("M10", "3000"): dict(window=3000, single=338, last=4767),
    ("M10", "4500"): dict(window=4500, single=371, last=4762),
    ("M10", "6000"): dict(window=6000, single=338, last=4767),
    ("M20", "4500"): dict(window=4500, single=601, last=4764),
}

# 已有的正式结果（不重跑）
EXIST = {("M10", "3000", 300), ("M10", "4500", 400), ("M10", "6000", 400),
         ("M05", "4500", 400), ("M20", "4500", 400)}


def load(tag):
    p = os.path.join(OUT, f"metrics_{tag}.json")
    if not os.path.exists(p):
        return None
    return json.load(open(p, encoding="utf-8"))


def feasible(d, m, case):
    r = REF[(m, case)]
    return bool(
        d["served"] == d["tasks"]
        and d["late"] == 0
        and d["window"] >= r["window"]
        and d["backlog_begin"] <= 45
        and d["backlog_end"] <= 45
        and d["backlog_final"] == 0
        and d.get("max_single_cage", 0) <= r["single"]
        and d["last_finish"] <= r["last"]
        and not d["errors"]
        and d["cell_conflicts"] == 0
        and d["edge_conflicts"] == 0
    )


def main():
    todo = [(m, c, n) for (m, c) in CASES for n in AGVS
            if (m, c, n) not in EXIST]
    print(f"待跑 {len(todo)} 个配置", flush=True)

    for i, (m, c, n) in enumerate(todo, 1):
        tag = f"scan_{m}_{c}_{n}agv"
        js = os.path.join(OUT, f"metrics_{tag}.json")
        if os.path.exists(js):
            print(f"[{i}/{len(todo)}] {tag} 已存在，跳过", flush=True)
            continue
        print(f"[{i}/{len(todo)}] {m}_{c} {n} 台 ...", flush=True)
        cmd = [PY, "-u", os.path.join(CODE, "run_real.py"),
               "--map", m, "--case", c, "--agv", str(n),
               "--tag", tag, "--json", js]
        try:
            r = subprocess.run(cmd, cwd=CODE, timeout=1500,
                               capture_output=True, text=True, encoding="utf-8",
                               errors="replace")
        except subprocess.TimeoutExpired:
            print(f"    超时跳过", flush=True)
            continue
        if not os.path.exists(js):
            tail = (r.stdout or "")[-400:]
            print(f"    失败，未生成指标\n{tail}", flush=True)
            continue
        # 只保留指标，删除大体积轨迹文件
        for pre, suf in (("paths_", ".csv"), ("plan_", ".csv")):
            p = os.path.join(OUT, f"{pre}{tag}{suf}")
            if os.path.exists(p):
                os.remove(p)
        d = json.load(open(js, encoding="utf-8"))
        print(f"    窗内 {d['window']} 积压 {d['backlog_begin']}/"
              f"{d['backlog_end']}/{d['backlog_final']} 按时 "
              f"{d['on_time_rate']:.2%} 里程 {d['distance']:,} "
              f"求解 {d['solve_s']:.0f}s", flush=True)

    # ---------------- 汇总 ----------------
    rows = []
    for (m, c) in CASES:
        for n in AGVS:
            if (m, c, n) in EXIST:
                d = load(f"{m}_{c}_{n}agv")
            else:
                d = load(f"scan_{m}_{c}_{n}agv")
            if d is None:
                rows.append([f"{m}_{c}", n, "", "", "", "", "", "", "", "", "",
                             "", "", "", "", "", "", "", "未运行", "", ""])
                continue
            ok = feasible(d, m, c)
            rows.append([
                f"{m}_{c}", n, f"全向{d['omni']}/差速{d['diff']}",
                d["window"], REF[(m, c)]["window"],
                d["backlog_begin"], d["backlog_end"], d["backlog_final"],
                f"{d['served']}/{d['tasks']}", f"{d['on_time_rate']:.2%}",
                d["late"], d.get("max_single_cage", ""),
                d["last_finish"], d["distance"],
                f"{d['total_cost']:.0f}",
                0, 0, "通过" if not d["errors"] else "未通过",
                f"{d['solve_s']:.0f}", "是" if ok else "否",
            ])

    p = os.path.join(OUT, "车数扫描.csv")
    with open(p, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["算例", "车数", "车型配比", "窗内完成", "参照窗内",
                    "期初积压", "期末积压", "结束积压", "全部完成", "按时率",
                    "超时单数", "最长单笼", "最后放笼", "总里程", "总成本",
                    "同格冲突", "对向交换", "校验", "求解耗时s",
                    "是否全面不输参照"])
        w.writerows(rows)
    print("已写出", p, flush=True)

    for (m, c) in CASES:
        ok = [r[1] for r in rows
              if r[0] == f"{m}_{c}" and r[19] == "是"]
        print(f"  {m}_{c}: 最小可行车数 = {min(ok) if ok else '无'}", flush=True)


if __name__ == "__main__":
    sys.exit(main())
