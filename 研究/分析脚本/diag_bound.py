# -*- coding: utf-8 -*-
"""最后放笼时刻的理论下限：任何方案都不可能低于它。

下限 = max over 任务 (到达时刻 + 最短取笼耗时 + U→D 最短路 + 放笼耗时)
前提是车在任务到达时刻就已经停在取笼点上（空驶 0、零等待）。
"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CODE = os.path.join(HERE, "..", "code")
sys.path.insert(0, CODE)

from core import Grid                                        # noqa: E402
from data_io import (find_base, load_map, load_tasks,        # noqa: E402
                     resolve_paths)

REF_LAST = {"M05_4500": 4762, "M10_3000": 4767, "M10_4500": 4762,
            "M10_6000": 4767, "M20_4500": 4764}
CASES = [("M10", "3000"), ("M10", "4500"), ("M10", "6000"),
         ("M05", "4500"), ("M20", "4500")]

for mp_name, case in CASES:
    base = find_base(CODE, mp_name, case)
    mp, tp, _ = resolve_paths(base, mp_name, case)
    sc = load_map(mp)
    tasks = load_tasks(sc, tp)
    grid = Grid(sc.nx, sc.ny, sc.blocked)
    ds = int(sc.params["放笼耗时(秒)"])
    ps_min = min(int(v) for v in sc.params["取笼耗时(秒)"].values())
    fD = {}
    for t in tasks:
        if t.drop not in fD:
            fD[t.drop] = grid.field(t.drop)
    rows = []
    for t in tasks:
        d = int(fD[t.drop][t.pick[0], t.pick[1]])
        rows.append((t.arrive + ps_min + d + ds, t.tid, t.arrive, d, t.u_id))
    rows.sort(reverse=True)
    key = f"{mp_name}_{case}"
    bound = rows[0][0]
    last_arr = max(t.arrive for t in tasks)
    print(f"{key:<11} 理论下限 {bound:.0f}  参照 {REF_LAST[key]}"
          f"  差 {bound - REF_LAST[key]:+.0f}  最晚到达 {last_arr:.0f}")
    print("   决定下限的任务（服务时间最长的 5 单）:")
    for fin, tid, arr, d, u in rows[:5]:
        print(f"     {tid} {u} 到达 {arr:.0f} U→D {d} 格 → 最早完成 {fin:.0f}")
    # 最后一批（到达时刻等于最晚到达）里的最坏情况
    tail = [r for r in rows if r[2] == last_arr]
    print(f"   最后一批（到达 {last_arr:.0f}）共 {len(tail)} 单，"
          f"其中最坏 {tail[0][0]:.0f}（{tail[0][1]}，U→D {tail[0][3]} 格）")
