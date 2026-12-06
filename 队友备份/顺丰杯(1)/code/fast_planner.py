# -*- coding: utf-8 -*-
"""
fast_planner.py —— 高性能规划器（v2）

与 v1（agv_sim.py 的时空 A*）的区别：
  v1: 在 (格子, 时刻) 联合空间里搜，车一多预约表变密，搜索层数爆炸
  v2: 先算静态最短路（BFS 距离场，NumPy 向量化），再沿路"排队让行"——
      前方格子被占就在原地等 1 秒，等到通行；只在必要时局部绕行。
      复杂度从 O(格×时刻) 降到 O(路径长度)，300×200 规模可秒级出解。

接口：
  grid = Grid(nx, ny, blocked)
  res  = Reservation()
  plan = build_schedule(grid, res, jobs, kind_of=lambda i: "omni")
  metrics = evaluate(plan, grid, jobs)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from collections import deque
from typing import Callable, Iterable

import numpy as np

Coord = tuple[int, int]

INF = np.int32(1 << 20)


# ----------------------------------------------------------------------------
# 栅格：静态距离场（BFS，NumPy 向量化）
# ----------------------------------------------------------------------------
class Grid:
    def __init__(self, nx: int, ny: int, blocked: Iterable[Coord] = ()):
        self.nx, self.ny = nx, ny
        self.free = np.ones((nx, ny), dtype=bool)
        for (x, y) in blocked:
            if 0 <= x < nx and 0 <= y < ny:
                self.free[x, y] = False
        self._dist_cache: dict[Coord, np.ndarray] = {}
        # 动态障碍（停车的车占的格），变化时清缓存
        self.parked: set[Coord] = set()
        self._version = 0
        self._cache_version = -1

    def park(self, c: Coord):
        if c not in self.parked:
            self.parked.add(c)
            self._version += 1

    def unpark(self, c: Coord):
        if c in self.parked:
            self.parked.remove(c)
            self._version += 1

    def is_free(self, c: Coord) -> bool:
        x, y = c
        return (0 <= x < self.nx and 0 <= y < self.ny
                and self.free[x, y] and c not in self.parked)

    # --- 从 goal 出发的 BFS 距离场（向量化，一次算全域）---
    def dist_from(self, goal: Coord) -> np.ndarray:
        if self._cache_version != self._version:
            self._dist_cache.clear()
            self._cache_version = self._version
        # 说明：停车格不参与距离场（否则每次停车都要重算整张 BFS，300x200 会慢到分钟级）
        if goal in self._dist_cache:
            return self._dist_cache[goal]

        walkable = self.free
        if self.parked:
            walkable = walkable.copy()
            for (px, py) in self.parked:
                if 0 <= px < self.nx and 0 <= py < self.ny:
                    walkable[px, py] = False
        walkable[goal] = True          # 终点本身（自己的位置）必须可站

        d = np.full((self.nx, self.ny), INF, dtype=np.int32)
        if not walkable[goal]:
            self._dist_cache[goal] = d
            return d
        d[goal] = 0
        frontier = np.zeros((self.nx, self.ny), dtype=bool)
        frontier[goal] = True
        step = 0
        while frontier.any():
            step += 1
            nxt = np.zeros_like(frontier)
            nxt[1:, :] |= frontier[:-1, :]
            nxt[:-1, :] |= frontier[1:, :]
            nxt[:, 1:] |= frontier[:, :-1]
            nxt[:, :-1] |= frontier[:, 1:]
            nxt &= walkable
            nxt &= (d >= INF)
            d[nxt] = step
            frontier = nxt
        self._dist_cache[goal] = d
        return d

    def path_avoiding(self, start, goal, avoid):
        """临时把 avoid 中的格子当障碍，重算一条路（不写缓存）。"""
        from collections import deque
        blocked = set(self.parked) | set(avoid)
        d = {goal: 0}
        dq = deque([goal])
        while dq:
            cx, cy = dq.popleft()
            for nx_, ny_ in ((cx + 1, cy), (cx - 1, cy), (cx, cy + 1), (cx, cy - 1)):
                if not (0 <= nx_ < self.nx and 0 <= ny_ < self.ny):
                    continue
                if not self.free[nx_, ny_] or (nx_, ny_) in blocked:
                    continue
                if (nx_, ny_) in d:
                    continue
                d[(nx_, ny_)] = d[(cx, cy)] + 1
                dq.append((nx_, ny_))
        if start not in d:
            return None
        path, cur = [start], start
        while cur != goal:
            cx, cy = cur
            best, bd = None, d[cur]
            for nx_, ny_ in ((cx + 1, cy), (cx - 1, cy), (cx, cy + 1), (cx, cy - 1)):
                if (nx_, ny_) in d and d[(nx_, ny_)] < bd:
                    bd, best = d[(nx_, ny_)], (nx_, ny_)
            if best is None:
                return None
            path.append(best)
            cur = best
        return path

    # --- 沿距离场下降，贪心取一条最短路 ---
    def path(self, start: Coord, goal: Coord, tie_break: int = 0) -> list[Coord] | None:
        d = self.dist_from(goal)
        if not self.is_free(start) or d[start] >= INF:
            return None
        path = [start]
        cur = start
        nbrs = ((1, 0), (-1, 0), (0, 1), (0, -1))
        while cur != goal:
            cx, cy = cur
            best, best_d = None, d[cur]
            order = nbrs if tie_break == 0 else nbrs[tie_break:] + nbrs[:tie_break]
            for dx, dy in order:
                nx_, ny_ = cx + dx, cy + dy
                if 0 <= nx_ < self.nx and 0 <= ny_ < self.ny and self.free[nx_, ny_]:
                    if d[nx_, ny_] < best_d:
                        best_d = d[nx_, ny_]
                        best = (nx_, ny_)
            if best is None:
                return None
            path.append(best)
            cur = best
        return path


# ----------------------------------------------------------------------------
# 预约表：格子 -> 占用时刻集合
# ----------------------------------------------------------------------------
class Reservation:
    def __init__(self):
        self.occ: dict[Coord, set[int]] = {}
        self.moves: set[tuple[Coord, Coord, int]] = set()
        self.parked_from: dict[Coord, int] = {}

    def is_blocked(self, cell: Coord, t: int) -> bool:
        s = self.occ.get(cell)
        if s and t in s:
            return True
        since = self.parked_from.get(cell)
        return since is not None and t >= since

    def park_from(self, cell: Coord, t: int):
        """该车从 t 时刻起停在 cell，之后所有时刻都占用。"""
        self.parked_from[cell] = t

    def unpark(self, cell: Coord):
        self.parked_from.pop(cell, None)

    def reserve(self, occ: list[tuple[int, Coord]], hold_at_end: int = 0):
        """occ 为逐秒占用表 [(t, cell), ...]；同时登记禁行反向边。"""
        prev = None
        for (t, cell) in occ:
            self.occ.setdefault(cell, set()).add(t)
            if prev is not None and prev[1] != cell:
                self.moves.add((cell, prev[1], t - 1))
            prev = (t, cell)


# ----------------------------------------------------------------------------
# 任务与排程
# ----------------------------------------------------------------------------
@dataclass
class Job:
    agv: int
    pick: Coord
    drop: Coord
    deadline: int | None = None
    task_id: str = ""


@dataclass
class AgvState:
    id: int
    pos: Coord
    t: int = 0
    trail: list[tuple[int, Coord, str]] = field(default_factory=list)


def _walk(grid: Grid, res: Reservation, start: Coord, goal: Coord, t0: int,
          max_wait: int = 200) -> list[tuple[int, Coord]] | None:
    """沿静态最短路行走，遇占用则原地等待。
    返回**逐秒占用表** [(t, cell), ...]，从 t0 到结束，含等待的重复格。"""
    path = grid.path(start, goal)
    if path is None:
        return None
    occ: list[tuple[int, Coord]] = [(t0, start)]
    t = t0
    cur = start
    waits = 0
    for nxt in path[1:]:
        nt = t + 1
        while res.is_blocked(nxt, nt) or (nxt, cur, t) in res.moves:
            occ.append((t + 1, cur))      # 原地等 1 秒
            t += 1
            nt = t + 1
            waits += 1
            if waits > max_wait:
                return None
        occ.append((nt, nxt))
        cur, t = nxt, nt
    return occ


def build_schedule(grid: Grid, jobs: list[Job], n_agv: int,
                   starts: list[Coord],
                   pick_s: int = 16, drop_s: int = 10,
                   max_wait: int = 200):
    """按截止时间优先、就近派车，逐单排程。返回 (states, served, unserved)。"""
    res = Reservation()
    st = {i: AgvState(i, starts[i], 0, [(0, starts[i], "start")]) for i in range(n_agv)}
    served, unserved = [], []

    def commit(occ: list[tuple[int, Coord]], kind: str, agv_state: AgvState):
        res.reserve(occ)
        for (t, c) in occ:
            agv_state.trail.append((t, c, kind))
        agv_state.t = occ[-1][0]
        agv_state.pos = occ[-1][1]

    jobs = sorted(jobs, key=lambda j: (j.deadline if j.deadline else 1 << 30))

    for job in jobs:
        best_i, best_cost = None, None
        for i, s in st.items():
            cost = abs(s.pos[0] - job.pick[0]) + abs(s.pos[1] - job.pick[1]) + s.t
            if best_cost is None or cost < best_cost:
                best_i, best_cost = i, cost
        i = best_i
        s = st[i]

        # 该车要出发：先解除自己的停车占位
        grid.unpark(s.pos)

        leg1 = _walk(grid, res, s.pos, job.pick, s.t, max_wait)
        if leg1 is None:
            grid.park(s.pos)
            unserved.append((job, "取货段无路"))
            continue
        commit(leg1, "move", s)

        # 取笼：在取货点原地占用 pick_s 秒
        t_pick_end = s.t + pick_s
        hold = [(t, job.pick) for t in range(s.t + 1, t_pick_end + 1)]
        commit(hold, "pick", s)

        leg2 = _walk(grid, res, job.pick, job.drop, s.t, max_wait)
        if leg2 is None:
            grid.park(s.pos)
            unserved.append((job, "放货段无路"))
            continue
        commit(leg2, "move", s)

        t_drop_end = s.t + drop_s
        hold2 = [(t, job.drop) for t in range(s.t + 1, t_drop_end + 1)]
        commit(hold2, "drop", s)

        # 送完停在原地，登记为动态障碍，防止后车撞上
        grid.park(s.pos)
        res.park_from(s.pos, s.t)
        served.append((i, job, s.t))

    return st, served, unserved


# ----------------------------------------------------------------------------
# 指标
# ----------------------------------------------------------------------------
def evaluate(st: dict[int, AgvState], served, unserved,
             window: tuple[int, int] = (600, 4200)) -> dict:
    makespan = max(s.t for s in st.values()) if st else 0
    moves = sum(1 for s in st.values() for (_, _, k) in s.trail if k == "move")
    served_n = len(served)
    lo, hi = window
    in_win = sum(1 for (_, _, t_end) in served if lo < t_end <= hi)
    on_time = sum(1 for (_, job, t_end) in served
                  if job.deadline is None or t_end <= job.deadline)
    # 同格冲突校验
    occ: dict[tuple[int, Coord], set[int]] = {}
    for i, s in st.items():
        for (t, c, _k) in s.trail:
            occ.setdefault((t, c), set()).add(i)
    conflicts = sum(1 for v in occ.values() if len(v) > 1)

    return dict(makespan=makespan, served=served_n, unserved=len(unserved),
                on_time=on_time, conflicts=conflicts, moves=moves,
                in_window=in_win,
                throughput=in_win / ((hi - lo) / 3600) if hi > lo else 0)


