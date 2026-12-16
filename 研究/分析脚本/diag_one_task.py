# -*- coding: utf-8 -*-
"""诊断单个未完成任务：打印第一轮每台候选车的失败原因与状态。

用法（在 研究/code 下）：
    python ../分析脚本/diag_one_task.py --case 3000 --agv 153 \
        --set tail_guard=50 --set window_boost=60 --tid T01371

不改变 Planner 行为，只读取其公开属性。
"""
from __future__ import annotations

import argparse
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
RES = os.path.abspath(os.path.join(HERE, ".."))
CODE = os.path.join(RES, "code")
sys.path.insert(0, CODE)

from data_io import find_base, load_map, load_fleet, load_tasks, resolve_paths  # noqa: E402
from core import Car, Grid  # noqa: E402
from planner import Planner  # noqa: E402
from run_real import planner_overrides  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--map", default="M10")
    ap.add_argument("--case", default="3000")
    ap.add_argument("--agv", type=int, default=153)
    ap.add_argument("--tid", required=True)
    ap.add_argument("--set", action="append", default=[])
    ap.add_argument("--summary", action="store_true",
                    help="只输出候选失败原因汇总和少量样例")
    args = ap.parse_args()

    base = find_base(CODE, args.map, args.case)
    mp, tp, fp = resolve_paths(base, args.map, args.case)
    sc = load_map(mp)
    sc = load_fleet(sc, fp, max_n=args.agv)
    tasks = load_tasks(sc, tp)
    target = next(t for t in tasks if t.tid == args.tid)

    grid = Grid(sc.nx, sc.ny, sc.blocked)
    cars = [Car(i, sc.agv_id[i], sc.kinds[i], sc.headings[i], sc.starts[i],
                int(round(4.0 * 3600 * sc.soc0[i])))
            for i in range(len(sc.starts))]
    opts = planner_overrides(args.set)
    pl = Planner(sc, grid, cars, tasks, horizon=4800, **opts)
    pl.prepare()

    # 按默认顺序派单，但在目标任务处停下，逐台诊断。
    # 直接复用 _dispatch_once 的排序逻辑代价高，这里采用等价的 arrive 排序：
    # 目标之前到达的任务先派；同批按 must/priority 排序。
    pending = sorted(tasks, key=lambda t: (t.arrive, pl._must[t.tid],
                                           pl._priority_rank(t)))
    idx = next(i for i, t in enumerate(pending) if t.tid == args.tid)
    before = pending[:idx]
    print(f"目标 {args.tid} 之前有 {len(before)} 单，arrive={target.arrive} "
          f"deadline={target.deadline} must={pl._must[target.tid]:.0f}")

    # 正常派发前序任务（失败也继续，保持与真实第一轮一致）
    for k, t in enumerate(before):
        tu = pl._u_free(t)
        pool = pl._candidates(t, len(pl.cars), True, tu)
        for car in pool:
            if pl.serve(car, t, tu):
                break

    tu = pl._u_free(target)
    pool = pl._candidates(target, len(pl.cars), True, tu)
    print(f"候选车 {len(pool)} 台；U 点最早空出 tu[ps]={tu[14] if 14 in tu else tu}")
    if args.summary:
        import collections
        reasons = collections.Counter()
        leg_reasons = collections.Counter()
        samples = []
        ok = False
        for car in pool:
            before_counts = dict(pl.fail_reasons)
            before_leg = dict(pl._legfail)
            if pl.serve(car, target, tu):
                print("首个成功候选", car.i, car.agv, "car.t", car.t,
                      "pos", car.pos)
                ok = True
                break
            new = {k: v - before_counts.get(k, 0)
                   for k, v in pl.fail_reasons.items()
                   if v - before_counts.get(k, 0) > 0}
            newleg = {k: v - before_leg.get(k, 0)
                      for k, v in pl._legfail.items()
                      if v - before_leg.get(k, 0) > 0}
            reasons.update(new)
            leg_reasons.update(newleg)
            if len(samples) < 12:
                samples.append((car.i, car.kind, car.t, car.pos, car.jobs,
                                new, newleg))
        print("失败原因汇总", dict(reasons))
        print("路径细节汇总", dict(leg_reasons))
        print("样例")
        for row in samples:
            print(row)
        if not ok:
            print("全部候选失败；未提交目标任务")
        return
    print(f"{'车':>5} {'车型':>4} {'car.t':>6} {'pos':>10} {'jobs':>4} "
          f"{'空驶距':>6} {'失败原因（本次新增）'}")
    for car in pool:
        before_counts = dict(pl.fail_reasons)
        before_leg = dict(pl._legfail)
        started = time.perf_counter()
        ok = pl.serve(car, target, tu)
        elapsed_ms = (time.perf_counter() - started) * 1000
        if ok:
            print(f"{car.i:>5} {car.kind:>4} {car.t:>6} {str(car.pos):>10} "
                  f"{car.jobs:>4} {elapsed_ms:7.1f}ms 成功")
            break
        new = {k: v - before_counts.get(k, 0)
               for k, v in pl.fail_reasons.items()
               if v - before_counts.get(k, 0) > 0}
        newleg = {k: v - before_leg.get(k, 0)
                  for k, v in pl._legfail.items()
                  if v - before_leg.get(k, 0) > 0}
        print(f"{car.i:>5} {car.kind:>4} {car.t:>6} {str(car.pos):>10} "
              f"{car.jobs:>4} {elapsed_ms:7.1f}ms {new} {newleg}")


if __name__ == "__main__":
    main()
