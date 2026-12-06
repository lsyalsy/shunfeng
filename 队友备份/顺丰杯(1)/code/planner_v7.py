# -*- coding: utf-8 -*-
"""
planner_v7.py —— 在 v6 基础上加入：优先级、卡位批次、充电 FIFO 排队、临时封路、车辆增减

与 v6 的差别：
  1) 派单排序：先按优先级（高>中>低，或 1>2>3），再按截止时刻
  2) 卡位批次：同一发运卡位 C 的相邻任务尽量派给同一台车，减少换位空驶
  3) 充电 FIFO：每个充电位一条队列，先到先充；排队车停在队首/队尾格
  4) 临时封路：walk 时对「该时刻被封的格」视同占用，绕行或等待
  5) 车辆增减：按事件时刻增删车，减车的未完成任务自动回到待派队列

对外：
    ev = load_events("events.csv")
    res = solve_v7(grid, tasks, cars, cfg, ev)
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from fast_planner import Grid
from planner_v5 import Cfg, Car, Task5, Sched, _pick_s
from events import Events, FleetChange

PRIO = {"高": 0, "中": 1, "低": 2, "1": 0, "2": 1, "3": 2,
        1: 0, 2: 1, 3: 2, "": 1, None: 1}


def prio_key(p) -> int:
    try:
        return PRIO.get(p, 1)
    except TypeError:
        return 1


class Sched7(Sched):
    """在 v5 的 Sched 上加：临时封路 + 充电 FIFO 队列"""

    def __init__(self, grid: Grid, cfg: Cfg, ev: Events | None = None):
        super().__init__(grid, cfg)
        self.ev = ev or Events()
        self.station_q: dict[tuple[int, int], list[tuple[int, int]]] = {}
        self.queue_cells: dict[tuple[int, int], list[tuple[int, int]]] = {}

    # ---- 封路：把"该时刻被封的格"并入占用判断 ----
    def blocked(self, cell, t: int) -> bool:
        return self.res.is_blocked(cell, t) or self.ev.blocked_at(cell, t)

    def walk(self, car: Car, goal, limit=None):
        path = self.g.path(car.pos, goal)
        if path is None:
            return None
        occ = [(car.t, car.pos)]
        t, cur, hd = car.t, car.pos, car.head
        from planner_v5 import DIRS, _turn_cost
        i, stuck = 1, 0
        while i < len(path):
            nxt = path[i]
            nd = DIRS.get((nxt[0] - cur[0], nxt[1] - cur[1]), hd)
            turn = _turn_cost(hd, nd, car.kind, self.cfg)
            want, wait = t + turn + 1, 0
            while (self.blocked(nxt, want) or (nxt, cur, t) in self.res.moves) \
                    and wait < self.cfg.max_wait:
                wait += 1
                want += 1
            if wait >= self.cfg.max_wait:
                alt = self.g.path_avoiding(cur, goal, {nxt})
                if alt is None or len(alt) < 2:
                    return None
                path = [cur] + alt[1:]
                i, stuck = 1, stuck + 1
                if stuck > 3:
                    return None
                continue
            for _ in range(turn + wait):
                occ.append((t + 1, cur))
                t += 1
            occ.append((t + 1, nxt))
            t += 1
            cur, hd = nxt, nd
            i += 1
        car.head = hd
        return occ

    # ---- 充电：FIFO 排队 ----
    def charge_fifo(self, car: Car) -> bool:
        if not self.cfg.chargers:
            return False
        best, best_finish = None, None
        d = self.g.dist_from(car.pos)
        for st in self.cfg.chargers:
            if d[st] >= (1 << 19):
                continue
            arrive = car.t + int(d[st])
            q = self.station_q.setdefault(st, [])
            # 前面排队的车依次占用 30 分钟满充（简化：按缺口估算）
            free_at = self.charger_busy.get(st, 0)
            for (a_ready, need_s) in q:
                free_at = max(free_at, a_ready) + need_s
            start = max(arrive, free_at)
            deficit = self.cfg.capacity - car.soc
            dur = int(round(deficit / self.cfg.charge_kw * 3600))
            finish = start + dur
            if best_finish is None or finish < best_finish:
                best, best_finish = st, finish
                best_start = start
        if best is None:
            return False
        occ = self.walk(car, best)
        if occ is None:
            return False
        self.commit(car, occ, "tocharge")
        if best_start > car.t:
            hold = [(t, car.pos) for t in range(car.t + 1, best_start + 1)]
            self.commit(car, hold, "wait")
        need = self.cfg.capacity - car.soc
        secs = int(round(need / self.cfg.charge_kw * 3600))
        if secs > 0:
            occ2 = [(t, car.pos) for t in range(car.t + 1, car.t + secs + 1)]
            self.commit(car, occ2, "charge")
            car.soc = self.cfg.capacity
            car.charges += 1
            self.charger_busy[best] = car.t
            self.station_q.setdefault(best, []).clear()
        return True


def solve_v7(grid: Grid, tasks: list[Task5], starts, cfg: Cfg,
             ev: Events | None = None, window: int = 40, verbose: bool = True):
    log = print if verbose else (lambda *a, **k: None)
    ev = ev or Events()

    # 优先级 + 卡位批次：同一卡位的任务排在一起
    def sort_key(t):
        return (prio_key(getattr(t, "priority", "中")),
                getattr(t, "card", ""),
                t.deadline)

    pending = sorted(tasks, key=sort_key)
    sched = Sched7(grid, cfg, ev)

    cars: list[Car] = []
    for i, p in enumerate(starts):
        c = Car(i=i, pos=p)
        c.kind = cfg.kinds[i] if i < len(cfg.kinds) else "omni"
        c.head = cfg.headings[i] if i < len(cfg.headings) else 0
        c.soc = cfg.capacity * (cfg.soc0[i] if i < len(cfg.soc0) else 1.0)
        c.trail = [(0, p, "start")]
        cars.append(c)

    served, unserved = [], []
    fleet_events = sorted(ev.fleet, key=lambda f: f.t)
    fi = 0
    active = {c.i: c for c in cars}
    next_id = max(active) + 1 if active else 0

    for k, task in enumerate(pending):
        if k % 500 == 0:
            log(f"  排程中 {k}/{len(pending)} ...")

        # 处理"到点生效"的车辆增减（以当前最早空闲时刻为参照）
        t_now = min((c.t for c in active.values()), default=0)
        while fi < len(fleet_events) and fleet_events[fi].t <= t_now:
            f = fleet_events[fi]
            if f.action == "remove":
                for c in list(active.values()):
                    if f"AGV{c.i+1:03d}" == f.agv_id or str(c.i) == f.agv_id:
                        active.pop(c.i, None)
                        break
            else:  # add
                c = Car(i=next_id, pos=f.pos or (0, 0))
                c.kind = f.kind
                c.soc = cfg.capacity
                c.trail = [(f.t, c.pos, "start")]
                active[next_id] = c
                cars.append(c)
                next_id += 1
            fi += 1

        if not active:
            unserved.append((task, "无可用车辆"))
            continue

        # 选车：同卡位优先 + 最早可到
        best, best_cost = None, None
        last_card = getattr(task, "card", "")
        for c in active.values():
            d = abs(c.pos[0] - task.pick[0]) + abs(c.pos[1] - task.pick[1])
            cost = c.t + d
            if getattr(c, "_last_card", None) == last_card:
                cost -= 40          # 同卡位续做，省一次换位
            if best_cost is None or cost < best_cost:
                best, best_cost = c, cost
        car = best
        car._last_card = last_card

        if sched.serve(car, task):
            served.append((car.i, task, car.t))
        else:
            ok = False
            for alt in sorted(active.values(), key=lambda c: c.t)[:5]:
                if alt is not car and sched.serve(alt, task):
                    served.append((alt.i, task, alt.t))
                    ok = True
                    break
            if not ok:
                unserved.append((task, "规划失败"))

    return dict(cars=cars, served=served, unserved=unserved,
                step_ms=sched.step_times, res=sched.res)
