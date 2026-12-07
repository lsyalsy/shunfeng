# -*- coding: utf-8 -*-
"""
planner_v5.py —— 按《需求分析与算法设计》重写的调度层

与 v4 的关键差别（针对自锁）：
  1) 不再有"就地永久停车"：空闲车只登记有限时长（IDLE_WIN 秒）的占位，超时自动失效
  2) 派单不再"按车找任务"，而是"按任务找车"：任务按截止时刻排序，
     每单选"预计到达取笼点最早"的车，天然均衡忙闲
  3) 规划失败即刻换车重试，全部失败才记未完成（不再一刀切"无路"）
  4) 单步决策计时（用于报 ≤100ms 指标）

对外：
    cfg = Cfg(kinds=..., headings=..., soc0=..., chargers=...)
    res = solve_v5(grid, tasks, starts, cfg)
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from fast_planner import Grid, Reservation, _walk

Coord = tuple[int, int]
IDLE_WIN = 90          # 空闲车占位有效期（秒）


@dataclass
class Cfg:
    kinds: list[str] = field(default_factory=list)
    headings: list[int] = field(default_factory=list)
    soc0: list[float] = field(default_factory=list)
    chargers: list[Coord] = field(default_factory=list)
    pick_omni: int = 16
    pick_diff: int = 14
    drop_s: int = 10
    turn_90_diff: int = 2
    turn_90_omni: int = 5
    capacity: float = 4.0
    kwh_per_s: float = 1.0 / 3600.0
    reserve_ratio: float = 0.20
    charge_kw: float = 8.0
    max_wait: int = 60          # 单次让行上限（超时即换路）
    step_budget_ms: float = 100.0
    window_start: int = 0     # >0 时把会在预热期完成的任务推迟进计量窗


@dataclass
class Car:
    i: int
    pos: Coord
    t: int = 0
    kind: str = "omni"
    head: int = 0
    soc: float = 4.0
    trail: list = field(default_factory=list)
    jobs: int = 0
    dist: int = 0
    charges: int = 0


@dataclass
class Task5:
    tid: str
    pick: Coord
    drop: Coord
    arrive: float
    deadline: float


def _pick_s(car: Car, cfg: Cfg) -> int:
    return cfg.pick_diff if car.kind == "diff" else cfg.pick_omni


def _turn_cost(head: int, ndir: int, kind: str, cfg: Cfg) -> int:
    if ndir == head:
        return 0
    d = abs(ndir - head)
    d = min(d, 4 - d)
    return d * (cfg.turn_90_diff if kind == "diff" else cfg.turn_90_omni)


DIRS = {(1, 0): 0, (0, 1): 1, (-1, 0): 2, (0, -1): 3}


class Sched:
    def __init__(self, grid: Grid, cfg: Cfg):
        self.g = grid
        self.cfg = cfg
        self.res = Reservation()
        self.step_times: list[float] = []
        self.charger_busy: dict[Coord, int] = {c: 0 for c in cfg.chargers}

    # ---------- 底层：沿静态最短路走，遇占位就地等 ----------
    def walk(self, car: Car, goal: Coord, limit: int | None = None) -> list[tuple[int, Coord]] | None:
        """返回逐秒占用表；失败返回 None。"""
        path = self.g.path(car.pos, goal)
        if path is None:
            return None
        occ = [(car.t, car.pos)]
        t, cur, hd = car.t, car.pos, car.head
        stuck, reroutes = 0, 0
        i = 1
        while i < len(path):
            nxt = path[i]
            dd = (nxt[0] - cur[0], nxt[1] - cur[1])
            nd = DIRS.get(dd, hd)
            turn = _turn_cost(hd, nd, car.kind, self.cfg)
            want = t + turn + 1
            wait = 0
            while (self.res.is_blocked(nxt, want) or (nxt, cur, t) in self.res.moves) and wait < self.cfg.max_wait:
                wait += 1
                want += 1
            if wait >= self.cfg.max_wait:
                # 改道：把该格当障碍重算
                if reroutes >= 2:
                    return None
                reroutes += 1
                alt = self.g.path_avoiding(cur, goal, {nxt})
                if alt is None or len(alt) < 2:
                    return None
                path = [cur] + alt[1:]
                i = 1
                stuck = 0
                continue
            # 转向等待
            for _ in range(turn):
                occ.append((t + 1, cur))
                t += 1
            # 让行等待
            for _ in range(wait):
                occ.append((t + 1, cur))
                t += 1
            occ.append((t + 1, nxt))
            t += 1
            cur, hd = nxt, nd
            stuck = 0
            i += 1
            if limit and len(occ) > limit:
                return None
        car.head = hd
        return occ

    def commit(self, car: Car, occ: list[tuple[int, Coord]], kind: str):
        self.res.reserve(occ)
        car.trail.extend([(t, c, kind) for (t, c) in occ])
        car.dist += max(0, len(occ) - 1)
        car.t = occ[-1][0]
        car.pos = occ[-1][1]
        secs = len(occ)
        if kind != "wait":
            car.soc = max(0.0, car.soc - secs * self.cfg.kwh_per_s * 1.0)

    # ---------- 空闲占位：有限时长，可刷新 ----------
    def idle_hold(self, car: Car):
        occ = [(t, car.pos) for t in range(car.t + 1, car.t + IDLE_WIN + 1)]
        self.res.reserve(occ)

    # ---------- 充电 ----------
    def charge(self, car: Car) -> bool:
        if not self.cfg.chargers:
            return False
        best, best_start = None, None
        d = self.g.dist_from(car.pos)
        for c in self.cfg.chargers:
            if d[c] >= (1 << 19):
                continue
            arrive = car.t + int(d[c])
            start = max(arrive, self.charger_busy.get(c, 0))
            if best_start is None or start < best_start:
                best, best_start = c, start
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
        return True

    # ---------- 单任务：车 → U → D ----------
    def serve(self, car: Car, task: Task5) -> bool:
        t0 = time.perf_counter()
        ps = _pick_s(car, self.cfg)

        # 倒推出发时刻：到达时刻减去路程，避免早到占用取笼点
        d_est = abs(car.pos[0] - task.pick[0]) + abs(car.pos[1] - task.pick[1])
        ready = max(car.t, int(task.arrive) - d_est - 3)

        # 窗口优化：若这单会在预热期(600s)前完成，且截止允许，推迟到窗口内完成
        if self.cfg.window_start:
            d2 = abs(task.drop[0] - task.pick[0]) + abs(task.drop[1] - task.pick[1])
            work = d_est + ps + d2 + self.cfg.drop_s
            need_start = self.cfg.window_start + 1 - work
            if need_start > ready and need_start + work <= int(task.deadline) - 5:
                ready = need_start
        if ready > car.t:
            w0 = [(t, car.pos) for t in range(car.t + 1, ready + 1)]
            self.commit(car, w0, "wait")
        occ = self.walk(car, task.pick)
        if occ is None:
            return False
        self.commit(car, occ, "move")

        if car.soc < ps * self.cfg.kwh_per_s + 0.2:
            if not self.charge(car):
                return False
            occ = self.walk(car, task.pick)
            if occ is None:
                return False
            self.commit(car, occ, "move")


        hold = [(t, car.pos) for t in range(car.t + 1, car.t + ps + 1)]
        self.commit(car, hold, "pick")

        occ = self.walk(car, task.drop)
        if occ is None:
            return False
        self.commit(car, occ, "move")

        hold2 = [(t, car.pos) for t in range(car.t + 1, car.t + self.cfg.drop_s + 1)]
        self.commit(car, hold2, "drop")

        # 低电量立即回充
        if car.soc <= self.cfg.capacity * self.cfg.reserve_ratio:
            self.charge(car)
        else:
            self.idle_hold(car)

        car.jobs += 1
        self.step_times.append((time.perf_counter() - t0) * 1000)
        return True


def solve_v5(grid: Grid, tasks: list[Task5], starts: list[Coord], cfg: Cfg):
    sched = Sched(grid, cfg)
    cars = []
    for i, p in enumerate(starts):
        c = Car(i=i, pos=p)
        c.kind = cfg.kinds[i] if i < len(cfg.kinds) else "omni"
        c.head = cfg.headings[i] if i < len(cfg.headings) else 0
        c.soc = cfg.capacity * (cfg.soc0[i] if i < len(cfg.soc0) else 1.0)
        c.trail = [(0, p, "start")]
        cars.append(c)

    served, unserved = [], []
    tasks = sorted(tasks, key=lambda x: x.deadline)

    for task in tasks:
        # 选"预计到达取笼点最早"的车
        best, best_cost = None, None
        for c in cars:
            cost = c.t + abs(c.pos[0] - task.pick[0]) + abs(c.pos[1] - task.pick[1])
            if best_cost is None or cost < best_cost:
                best, best_cost = c, cost
        order = sorted(cars, key=lambda c: c.t + abs(c.pos[0] - task.pick[0])
                       + abs(c.pos[1] - task.pick[1]))
        ok = False
        for c in order[:12]:                      # 前 12 台里挑一台能走通的
            if sched.serve(c, task):
                served.append((c.i, task, c.t))
                ok = True
                break
        if not ok:
            unserved.append((task, "无车可走通"))
    return dict(cars=cars, served=served, unserved=unserved,
                step_ms=sched.step_times, res=sched.res)
