# -*- coding: utf-8 -*-
"""对比队友原始输出与当前主分支输出的实际指标。"""
from __future__ import annotations

import csv
import json
import os
import sys

CODE = r"d:\ExperimentTRAE\顺丰杯\研究\code"
sys.path.insert(0, CODE)
from data_io import find_base, load_map, load_tasks, resolve_paths  # noqa: E402

TEAM = r"d:\ExperimentTRAE\顺丰杯\研究\队友备份\顺丰杯(1)\code\output"
MINE = os.path.join(CODE, "output")
WARM, WIN_END, SIM_END = 600, 4200, 4800


def stats(fin: dict, tasks: dict):
    window = sum(1 for f in fin.values() if WARM < f <= WIN_END)
    b0 = sum(1 for t in tasks.values()
             if t.arrive <= WARM < fin.get(t.tid, 10 ** 9))
    b1 = sum(1 for t in tasks.values()
             if t.arrive <= WIN_END < fin.get(t.tid, 10 ** 9))
    b2 = sum(1 for t in tasks.values()
             if t.arrive <= SIM_END < fin.get(t.tid, 10 ** 9))
    on_time = sum(1 for tid, f in fin.items() if f <= tasks[tid].deadline)
    last = max(fin.values()) if fin else 0
    return dict(window=window, b0=b0, b1=b1, b2=b2, served=len(fin),
                on_time=on_time, late=len(fin) - on_time, last=last)


def load_tasks_of(mp, tp):
    sc = load_map(mp)
    return sc, {t.tid: t for t in load_tasks(sc, tp)}


def teammate(map_name, case, agv):
    base = find_base(CODE, map_name, case)
    mp, tp, _ = resolve_paths(base, map_name, case)
    sc, tasks = load_tasks_of(mp, tp)
    p = os.path.join(TEAM, f"plan_{map_name}_{case}_{agv}agv.csv")
    if not os.path.exists(p):
        return None, None
    fin = {}
    with open(p, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            fin[r["task_id"]] = int(r["finish_s"])
    return stats(fin, tasks), len(tasks)


def mine(map_name, case, agv):
    base = find_base(CODE, map_name, case)
    mp, tp, _ = resolve_paths(base, map_name, case)
    _, tasks = load_tasks_of(mp, tp)
    js = os.path.join(MINE, f"metrics_{map_name}_{case}_{agv}agv.json")
    if os.path.exists(js):
        d = json.load(open(js, encoding="utf-8"))
        return dict(window=d["window"], b0=d["backlog_begin"],
                    b1=d["backlog_end"], b2=d["backlog_final"],
                    served=d["served"], on_time=d["on_time"], late=d["late"],
                    last=d["last_finish"], dist=d["distance"],
                    solve=d["solve_s"], cost=d["total_cost"]), len(tasks)
    p = os.path.join(MINE, f"plan_{map_name}_{case}_{agv}agv.csv")
    if not os.path.exists(p):
        return None, None
    fin = {}
    with open(p, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            fin[r["任务编号"]] = int(r["放笼完成时刻(秒)"])
    return stats(fin, tasks), len(tasks)


def show(title, a, total):
    if a is None:
        print(f"{title}: 无数据")
        return
    print(f"{title}\n"
          f"  任务 {total}  已排 {a['served']}  窗内 {a['window']}\n"
          f"  积压 期初/期末/结束 {a['b0']}/{a['b1']}/{a['b2']}\n"
          f"  按时 {a['on_time']}/{a['served']} = "
          f"{a['on_time'] / max(a['served'], 1):.2%}  超时 {a['late']}\n"
          f"  最后放笼 {a['last']} s"
          + (f"  里程 {a['dist']:,}  成本 {a['cost']:.0f}  求解 {a['solve']:.0f}s"
             if "dist" in a else ""))


if __name__ == "__main__":
    print("=" * 70)
    print("队友 M10_3000 @400（README 报窗内 3019 / 86s）")
    show("队友", *teammate("M10", "3000", 400))
    print("=" * 70)
    print("主分支 M10_3000 @200")
    show("主分支", *mine("M10", "3000", 200))
    print("=" * 70)
    print("队友 M10_4500 @400（日志报窗内 4512 / 按时 96.30% / 里程 1,770,479）")
    show("队友", *teammate("M10", "4500", 400))
    print("=" * 70)
    print("主分支 M10_4500 @300")
    show("主分支", *mine("M10", "4500", 300))
