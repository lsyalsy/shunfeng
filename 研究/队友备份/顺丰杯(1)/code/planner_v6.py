# -*- coding: utf-8 -*-
"""
planner_v6.py —— 在 v5 基础上优化"空驶"，并预计算距离场

两处关键改动：
  1) 派单不再严格按截止时刻排队，而是"截止窗 + 就近"：
     在最紧急的前 M 单里，挑离车最近的那单去做 —— 大幅减少空驶
  2) 启动时预计算所有 U/D 的距离场，消除单步 100ms+ 的尖峰

对外：
    res = solve_v6(grid, tasks, starts, cfg)
    res["cars"], res["served"], res["unserved"], res["step_ms"], res["precompute_s"]
"""
from __future__ import annotations

import time

from fast_planner import Grid
from planner_v5 import Cfg, Car, Task5, Sched, _pick_s


def precompute_fields(grid: Grid, tasks: list[Task5], cfg=None, log=print):
    """预先算好所有 U、D 的距离场，避免规划时才现算。"""
    pts = set()
    for t in tasks:
        pts.add(t.pick)
        pts.add(t.drop)
    if cfg is not None:
        for c in cfg.chargers:
            pts.add(c)
    t0 = time.perf_counter()
    for p in pts:
        grid.dist_from(p)
    dt = time.perf_counter() - t0
    log(f"  预计算距离场：{len(pts)} 个目标点，耗时 {dt:.1f}s")
    return dt


def solve_v6(grid: Grid, tasks: list[Task5], starts: list[tuple[int, int]],
             cfg: Cfg, window: int = 40, verbose: bool = True):
    log = print if verbose else (lambda *a, **k: None)
    pre_s = precompute_fields(grid, tasks, cfg, log)

    sched = Sched(grid, cfg)
    cars: list[Car] = []
    for i, p in enumerate(starts):
        c = Car(i=i, pos=p)
        c.kind = cfg.kinds[i] if i < len(cfg.kinds) else "omni"
        c.head = cfg.headings[i] if i < len(cfg.headings) else 0
        c.soc = cfg.capacity * (cfg.soc0[i] if i < len(cfg.soc0) else 1.0)
        c.trail = [(0, p, "start")]
        cars.append(c)

    pending = sorted(tasks, key=lambda x: x.deadline)
    served, unserved = [], []

    idx_pending = 0
    while pending:
        # 候选窗：最紧急的 window 单
        cand = pending[:window]

        # 全局看哪台车最空闲，就在候选窗里给它挑最近的一单
        best_pair, best_cost = None, None
        for car in cars:
            for k, task in enumerate(cand):
                d = abs(car.pos[0] - task.pick[0]) + abs(car.pos[1] - task.pick[1])
                # 兼顾时效：把截止时刻的压力计入代价
                slack = task.deadline - (car.t + d + 75)
                penalty = 0 if slack >= 0 else (-slack) * 3
                cost = d + car.t * 0.15 + penalty
                if best_cost is None or cost < best_cost:
                    best_cost = cost
                    best_pair = (car, k)
        car, k = best_pair
        task = pending.pop(k)

        if sched.serve(car, task):
            served.append((car.i, task, car.t))
        else:
            # 换车重试前 5 台
            done = False
            for alt in sorted(cars, key=lambda c: abs(c.pos[0] - task.pick[0])
                              + abs(c.pos[1] - task.pick[1]))[:5]:
                if alt is not car and sched.serve(alt, task):
                    served.append((alt.i, task, alt.t))
                    done = True
                    break
            if not done:
                unserved.append((task, "规划失败"))

    return dict(cars=cars, served=served, unserved=unserved,
                step_ms=sched.step_times, precompute_s=pre_s,
                res=sched.res)
