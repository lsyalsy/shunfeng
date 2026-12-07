# -*- coding: utf-8 -*-
"""诊断：为什么有任务超时？从已有 plan_*.csv + 官方任务/地图反推每一单的时间构成。"""
from __future__ import annotations

import csv
import glob
import os
import sys
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
CODE = os.path.join(HERE, "..", "code")
sys.path.insert(0, CODE)

from core import Grid                      # noqa: E402
from data_io import (find_base, load_fleet, load_map, load_tasks,  # noqa: E402
                     resolve_paths)

OUT = os.path.join(CODE, "output")


def analyse(plan_csv: str):
    tag = os.path.basename(plan_csv)[len("plan_"):-len(".csv")]
    parts = tag.split("_")
    mp_name, case, agv = parts[0], parts[1], int(parts[2].replace("agv", ""))
    base = find_base(CODE, mp_name, case)
    mp, tp, fp = resolve_paths(base, mp_name, case)

    sc = load_map(mp)
    sc = load_fleet(sc, fp, max_n=agv)
    tasks = {t.tid: t for t in load_tasks(sc, tp)}
    kind = {a: k for a, k in zip(sc.agv_id, sc.kinds)}
    grid = Grid(sc.nx, sc.ny, sc.blocked)
    ds = int(sc.params["放笼耗时(秒)"])
    ps_map = sc.params["取笼耗时(秒)"]

    fD = {}
    for t in tasks.values():
        if t.drop not in fD:
            fD[t.drop] = grid.field(t.drop)

    rows = []
    with open(plan_csv, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            rows.append(r)

    late, neg, stats = [], [], []
    per_u_late = Counter()
    per_u_all = Counter()
    for r in rows:
        t = tasks[r["任务编号"]]
        k = kind[r["AGV编号"]]
        ps = int(ps_map["全向" if k == "omni" else "差速"])
        dist = int(fD[t.drop][t.pick[0], t.pick[1]])
        tmin = ps + dist + ds                    # 取笼开始 → 放笼完成 的理论下限
        start, pick, fin = (int(r["开始空驶时刻(秒)"]), int(r["开始取笼时刻(秒)"]),
                            int(r["放笼完成时刻(秒)"]))
        ideal = t.arrive + tmin
        slack = t.deadline - ideal               # 这单最多允许多少秒延误
        pick_delay = pick - t.arrive             # 空驶+等待造成的延误
        carry_ex = (fin - pick) - tmin           # 载货段比理论下限多花的秒数
        late_by = fin - t.deadline
        per_u_all[t.u_id] += 1
        rec = dict(tid=t.tid, u=t.u_id, d=t.d_id, agv=r["AGV编号"], kind=k,
                   arrive=t.arrive, deadline=t.deadline, dist=dist, ps=ps,
                   tmin=tmin, slack=slack, start=start, pick=pick, fin=fin,
                   pick_delay=pick_delay, carry_ex=carry_ex, late_by=late_by)
        stats.append(rec)
        if late_by > 0:
            late.append(rec)
            per_u_late[t.u_id] += 1
        if slack < 0:
            neg.append(rec)

    print("=" * 100)
    print(f"{tag}   任务 {len(tasks)}  已排 {len(rows)}  超时 {len(late)}  "
          f"理论不可行(slack<0) {len(neg)}")
    sl = sorted(s["slack"] for s in stats)
    if sl:
        n = len(sl)
        print(f"  全部任务 slack(秒)  最小 {sl[0]:.0f} / p5 {sl[n // 20]:.0f} / "
              f"中位 {sl[n // 2]:.0f} / 最大 {sl[-1]:.0f}")
        print(f"  slack<=10 的任务数 : {sum(1 for v in sl if v <= 10)}"
              f"   slack<=20: {sum(1 for v in sl if v <= 20)}"
              f"   slack<=30: {sum(1 for v in sl if v <= 30)}")
    if neg:
        print("  !! 理论不可行（任何车都做不到）:")
        for s in sorted(neg, key=lambda z: z["slack"])[:8]:
            print(f"     {s['tid']} U={s['u']} D={s['d']} 到达 {s['arrive']:.0f} "
                  f"截止 {s['deadline']:.0f} 理论下限 {s['tmin']} slack {s['slack']:.0f}")
    if late:
        pd = sorted(s["pick_delay"] for s in late)
        ce = sorted(s["carry_ex"] for s in late)
        print(f"  超时单 pick_delay  中位 {pd[len(pd) // 2]:.0f} / 最大 {pd[-1]:.0f}"
              f"   carry_excess 中位 {ce[len(ce) // 2]:.0f} / 最大 {ce[-1]:.0f}")
        print("  超时单明细（按超时秒数降序，前 12 条）:")
        for s in sorted(late, key=lambda z: -z["late_by"])[:12]:
            print(f"     {s['tid']} {s['agv']}({s['kind']}) U={s['u']} D={s['d']} "
                  f"dist={s['dist']} 到达 {s['arrive']:.0f} 截止 {s['deadline']:.0f} "
                  f"slack {s['slack']:.0f} | 空驶起 {s['start']} 取笼 {s['pick']} "
                  f"(延误 {s['pick_delay']:.0f}) 放毕 {s['fin']} "
                  f"(载货多花 {s['carry_ex']:.0f}) 超时 {s['late_by']:.0f}")
        top = per_u_late.most_common(6)
        print("  超时集中的取笼点: " + ", ".join(
            f"{u}:{c}/{per_u_all[u]}" for u, c in top))
    return tag, len(tasks), len(rows), len(late), len(neg)


if __name__ == "__main__":
    for p in sorted(glob.glob(os.path.join(OUT, "plan_*.csv"))):
        analyse(p)
