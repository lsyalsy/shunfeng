# -*- coding: utf-8 -*-
"""交付前核对：一号的硬要求逐项核验。

1. 每笼都送到（不漏单）
2. 不超时（每笼放笼完成 <= min(到达+1200, 发车时刻, 最晚完成)）
3. 不半路没电（每车累计耗电 < 满电 - 20% 阈值）
只读导出文件，不复用求解器状态。
"""
from __future__ import annotations

import csv
import glob
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CODE = os.path.join(HERE, "..", "code")
sys.path.insert(0, CODE)

from data_io import (find_base, load_fleet, load_map,        # noqa: E402
                     load_tasks, resolve_paths)

OUT = os.path.join(CODE, "output")
BAT_KWH = 4.0
BAT_WS = BAT_KWH * 3600.0          # 14400 千瓦秒
LOW = 0.20                          # 20% 触发回充


def check(tag):
    parts = tag.split("_")
    mp_name, case, agv = parts[0], parts[1], int(parts[2].replace("agv", ""))
    base = find_base(CODE, mp_name, case)
    mp, tp, fp = resolve_paths(base, mp_name, case)
    sc = load_map(mp)
    sc = load_fleet(sc, fp, max_n=agv)
    tasks = {t.tid: t for t in load_tasks(sc, tp)}

    plan_csv = os.path.join(OUT, f"plan_{tag}.csv")
    path_csv = os.path.join(OUT, f"paths_{tag}.csv")

    # 1) 每笼都送到 + 2) 不超时
    done, late = {}, []
    with open(plan_csv, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            tid = r["任务编号"]
            fin = int(r["放笼完成时刻(秒)"])
            done[tid] = fin
            if fin > tasks[tid].deadline:
                late.append((tid, fin, tasks[tid].deadline))
    missing = [t for t in tasks if t not in done]
    dup = len(done) != sum(1 for _ in csv.DictReader(
        open(plan_csv, encoding="utf-8-sig", newline="")))

    # 3) 不半路没电：逐车累计作业秒数（非 wait 秒 = 耗电千瓦秒）
    work = {}
    with open(path_csv, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            if r["动作"] == "wait":
                continue
            a = r["AGV编号"]
            work[a] = work.get(a, 0) + (int(r["结束时刻"]) - int(r["起始时刻"]) + 1)
    worst_agv = max(work, key=work.get) if work else "-"
    worst_ws = work.get(worst_agv, 0)
    worst_kwh = worst_ws / 3600.0
    left_pct = (BAT_WS - worst_ws) / BAT_WS
    safe = left_pct > LOW

    print(f"{tag}")
    print(f"  送达      {len(done)}/{len(tasks)}"
          f"{'  ✓ 不漏单' if not missing else '  ✗ 缺 ' + str(missing[:3])}"
          f"{'' if not dup else '  (含重复行)'}")
    print(f"  超时      {len(late)} 单"
          f"{'  ✓ 全部按时' if not late else '  ✗ ' + str(late[:3])}")
    print(f"  电量      最耗电 {worst_agv} 作业 {worst_ws} 秒"
          f" = {worst_kwh:.2f} kWh，剩余 {left_pct:.1%}"
          f"（阈值 {LOW:.0%}）{'  ✓ 不会触发回充' if safe else '  ✗ 会没电'}")
    print(f"  电量余量  全车队最低剩余 {left_pct:.1%}，"
          f"按 1 kW 作业功率可再作业 {BAT_WS - worst_ws:.0f} 秒")
    return not missing and not late and safe and not dup


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--tags", default=None,
                    help="逗号分隔的完整标签，如 M10_3000_153agv；默认检查全部")
    args = ap.parse_args()
    only = set(args.tags.split(",")) if args.tags else None
    ok = True
    for p in sorted(glob.glob(os.path.join(OUT, "plan_*.csv"))):
        tag = os.path.basename(p)[len("plan_"):-len(".csv")]
        parts = tag.split("_")
        # 跳过 prof、limit 等非正式标签，只处理 地图_强度_车数agv。
        if len(parts) != 3 or not parts[2].endswith("agv"):
            continue
        if only is not None and tag not in only:
            continue
        ok &= check(tag)
    print()
    print("=" * 66)
    print("基础要求（不漏单 / 不超时 / 不缺电）：" + ("全部通过" if ok else "存在未通过项"))
