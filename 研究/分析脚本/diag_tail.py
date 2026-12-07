# -*- coding: utf-8 -*-
"""诊断「最后放笼时刻」：尾部任务离理论下限还有多少差距。"""
from __future__ import annotations

import csv
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CODE = os.path.join(HERE, "..", "code")
sys.path.insert(0, CODE)

from core import Grid                                        # noqa: E402
from data_io import (find_base, load_fleet, load_map,        # noqa: E402
                     load_tasks, resolve_paths)

OUT = os.path.join(CODE, "output")


def tail(plan_csv: str, n: int = 12):
    tag = os.path.basename(plan_csv)[len("plan_"):-len(".csv")]
    parts = tag.split("_")
    mp_name, case, agv = parts[-3], parts[-2], int(parts[-1].replace("agv", ""))
    base = find_base(CODE, mp_name, case)
    mp, tp, fp = resolve_paths(base, mp_name, case)
    sc = load_map(mp)
    sc = load_fleet(sc, fp, max_n=agv)
    tasks = {t.tid: t for t in load_tasks(sc, tp)}
    kind = {a: k for a, k in zip(sc.agv_id, sc.kinds)}
    grid = Grid(sc.nx, sc.ny, sc.blocked)
    ds = int(sc.params["放笼耗时(秒)"])
    ps_map = sc.params["取笼耗时(秒)"]
    fD = {t.drop: grid.field(t.drop) for t in tasks.values()}

    rows = []
    with open(plan_csv, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            rows.append(r)
    rows.sort(key=lambda r: -int(r["放笼完成时刻(秒)"]))
    print(f"== {tag}  最后放笼 {rows[0]['放笼完成时刻(秒)']}  尾部 {n} 单 ==")
    print(f"{'任务':<9}{'车':<6}{'车型':<6}{'到达':>7}{'理论下限':>9}"
          f"{'开始空驶':>9}{'取笼':>7}{'放毕':>7}{'空驶延误':>9}{'载货多花':>9}")
    for r in rows[:n]:
        t = tasks[r["任务编号"]]
        k = kind[r["AGV编号"]]
        ps = int(ps_map["全向" if k == "omni" else "差速"])
        dist = int(fD[t.drop][t.pick[0], t.pick[1]])
        tmin = ps + dist + ds
        start, pick, fin = (int(r["开始空驶时刻(秒)"]), int(r["开始取笼时刻(秒)"]),
                            int(r["放笼完成时刻(秒)"]))
        print(f"{t.tid:<9}{r['AGV编号']:<6}{k:<6}{t.arrive:>7.0f}{tmin:>9}"
              f"{start:>9}{pick:>7}{fin:>7}"
              f"{pick - t.arrive:>9.0f}{(fin - pick) - tmin:>9}")
    # 全局：最后放笼的构成
    last_arrive = max(t.arrive for t in tasks.values())
    print(f"   最晚到达时刻 {last_arrive:.0f}；"
          f"最后放笼 {rows[0]['放笼完成时刻(秒)']}；"
          f"到达>=4500 的任务 {sum(1 for t in tasks.values() if t.arrive >= 4500)} 单")


if __name__ == "__main__":
    for name in sys.argv[1:] or ["plan_v2_M10_3000_200agv.csv"]:
        tail(os.path.join(OUT, name))
