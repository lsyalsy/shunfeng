# -*- coding: utf-8 -*-
"""逐项对标官方参照方案：任何一项都不能比参照差。"""
from __future__ import annotations

import csv
import glob
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CODE = os.path.join(HERE, "..", "code")
sys.path.insert(0, CODE)

from data_io import (find_base, load_map, load_tasks, parse_case_tag,
                     resolve_paths)  # noqa: E402

OUT = os.path.join(CODE, "output")
WARM, WIN_END, SIM_END = 600, 4200, 4800

# 官方参照方案指标（来自《赛题要求全景.md》第四节）
REF = {
    "M05_4500": dict(window=4500, b0=45, b1=45, single=338, last=4762, dist=1461399),
    "M10_3000": dict(window=3000, b0=45, b1=45, single=338, last=4767, dist=1450112),
    "M10_4500": dict(window=4500, b0=45, b1=45, single=371, last=4762, dist=1450112),
    "M10_6000": dict(window=6000, b0=45, b1=45, single=338, last=4767, dist=1450112),
    "M20_4500": dict(window=4500, b0=45, b1=45, single=601, last=4764, dist=1439895),
}


def metrics(plan_csv: str):
    tag = os.path.basename(plan_csv)[len("plan_"):-len(".csv")]
    parsed = parse_case_tag(tag)
    if parsed is None:
        raise ValueError(f"非标准结果标签：{tag}")
    mp_name, case, _, _ = parsed
    key = f"{mp_name}_{case}"
    base = find_base(CODE, mp_name, case)
    mp, tp, _ = resolve_paths(base, mp_name, case)
    sc = load_map(mp)
    tasks = {t.tid: t for t in load_tasks(sc, tp)}

    fin = {}
    with open(plan_csv, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            fin[r["任务编号"]] = int(r["放笼完成时刻(秒)"])

    served = len(fin)
    window = sum(1 for t, f in fin.items() if WARM < f <= WIN_END)
    b0 = sum(1 for t in tasks.values() if t.arrive <= WARM < fin.get(t.tid, 10 ** 9))
    b1 = sum(1 for t in tasks.values() if t.arrive <= WIN_END < fin.get(t.tid, 10 ** 9))
    b2 = sum(1 for t in tasks.values() if t.arrive <= SIM_END < fin.get(t.tid, 10 ** 9))
    single = max((fin[t] - tasks[t].arrive for t in fin), default=0)
    last = max(fin.values(), default=0)
    late = sum(1 for t, f in fin.items() if f > tasks[t].deadline)
    return tag, key, dict(window=window, b0=b0, b1=b1, b2=b2, single=single,
                          last=last, served=served, total=len(tasks), late=late)


def main():
    rows = []
    for p in sorted(glob.glob(os.path.join(OUT, "plan_*.csv"))):
        tag = os.path.basename(p)[len("plan_"):-len(".csv")]
        if parse_case_tag(tag) is None:
            continue
        tag, key, m = metrics(p)
        if key not in REF:
            continue
        rows.append((tag, key, m))

    print(f"{'方案':<26}{'窗内':>12}{'期初':>10}{'期末':>10}{'终点':>8}"
          f"{'最长单笼':>14}{'最后放笼':>14}{'超时':>8}{'缺失':>8}")
    for tag, key, m in rows:
        r = REF[key]
        def cell(v, ref, better_lower=True, w=10):
            ok = (v <= ref) if better_lower else (v >= ref)
            return f"{v:>6}{'✓' if ok else '✗'}{'':<3}"
        print(f"{tag:<26}"
              f"{cell(m['window'], r['window'], False):>12}"
              f"{cell(m['b0'], r['b0']):>10}"
              f"{cell(m['b1'], r['b1']):>10}"
              f"{m['b2']:>8}"
              f"{cell(m['single'], r['single']):>14}"
              f"{cell(m['last'], r['last']):>14}"
              f"{m['late']:>8}{m['total'] - m['served']:>8}")
    print()
    print("参照值：")
    for k, r in REF.items():
        print(f"  {k:<12}窗内 {r['window']:>5}  期初/期末 {r['b0']}/{r['b1']}  "
              f"最长单笼 {r['single']:>4}  最后放笼 {r['last']:>5}  里程 {r['dist']:,}")


if __name__ == "__main__":
    main()
