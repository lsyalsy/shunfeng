# -*- coding: utf-8 -*-
"""底层构件：栅格与距离场、时空预约表、车辆状态。

时间口径（与官方《回放练习.py》逐秒对齐）：
  * 每台车在每个整数时刻恰好占一个格子；
  * 移动 1 格/秒，从 t 时刻所在格到 t+1 时刻所在格；
  * 取笼/放笼/转向/等待期间持续占格；
  * 差速车每 90° 转向占格 2 秒；全向车保持朝向平移，转向不耗时；
  * 取笼从「到达 U 的时刻」起算，放笼完成 = 到达 D + 10 秒。
"""
from __future__ import annotations

import numpy as np

Coord = tuple[int, int]
INF = 1 << 20

# 朝向编码：0=北(0,-1) 1=东(1,0) 2=南(0,1) 3=西(-1,0)
DIRS = [(0, -1), (1, 0), (0, 1), (-1, 0)]
DIR_OF = {d: i for i, d in enumerate(DIRS)}


def rot_seconds(head: int, nd: int, kind: str, rt: dict) -> int:
    """朝向从 head 实际变到 nd 需要的秒数（全向 5 秒/90°，差速 2 秒/90°）。"""
    if nd == head:
        return 0
    d = abs(nd - head)
    d = min(d, 4 - d)
    return d * int(rt["旋转耗时(秒)"]["全向" if kind == "omni" else "差速"])


class Grid:
    """栅格 + 缓存式 BFS 距离场（NumPy 向量化，一次算全域）。"""

    def __init__(self, nx: int, ny: int, blocked):
        self.nx, self.ny = nx, ny
        self.free = np.ones((nx, ny), dtype=bool)
        for (x, y) in blocked:
            if 0 <= x < nx and 0 <= y < ny:
                self.free[x, y] = False
        self._fields: dict = {}
        self.bfs_count = 0
        self.bfs_time = 0.0

    def field(self, goal: Coord, avoid=frozenset(), box=None):
        """到 goal 的最短步数场；avoid 中的格视为不可通行。

        box=(x0, y0, x1, y1) 时只在盒内做 BFS（盒外为 INF），用于改道这类
        局部重算，比全域 BFS 快一个数量级。
        """
        if box is None:
            key = (goal, avoid)
            f = self._fields.get(key)
            if f is not None:
                return f
            f = self._bfs(goal, avoid, None)
            if not avoid:
                self._fields[key] = f
            return f
        return self._bfs(goal, avoid, box)

    def _bfs(self, goal: Coord, avoid, box=None) -> np.ndarray:
        import time
        t0 = time.perf_counter()
        if box is None:
            x0, y0, x1, y1 = 0, 0, self.nx, self.ny
        else:
            x0, y0, x1, y1 = box
        walk = self.free[x0:x1, y0:y1].copy()
        for c in avoid:
            if x0 <= c[0] < x1 and y0 <= c[1] < y1:
                walk[c[0] - x0, c[1] - y0] = False
        gx, gy = goal[0] - x0, goal[1] - y0
        walk[gx, gy] = True
        sub = np.full(walk.shape, INF, dtype=np.int32)
        sub[gx, gy] = 0
        seen = np.zeros(walk.shape, dtype=bool)
        seen[gx, gy] = True
        frontier = seen.copy()
        step = 0
        while frontier.any():
            step += 1
            nxt = np.zeros_like(frontier)
            nxt[1:, :] |= frontier[:-1, :]
            nxt[:-1, :] |= frontier[1:, :]
            nxt[:, 1:] |= frontier[:, :-1]
            nxt[:, :-1] |= frontier[:, 1:]
            nxt &= walk
            nxt &= ~seen
            sub[nxt] = step
            seen |= nxt
            frontier = nxt
        if box is None:
            d = sub
        else:
            d = np.full((self.nx, self.ny), INF, dtype=np.int32)
            d[x0:x1, y0:y1] = sub
        self.bfs_count += 1
        self.bfs_time += time.perf_counter() - t0
        return d

    def field_window(self, goal: Coord, radius: int = 6) -> np.ndarray:
        """只在 goal 周围的小窗口内做 BFS，用于「最后几步」这类局部寻路。"""
        x0 = max(0, goal[0] - radius)
        x1 = min(self.nx, goal[0] + radius + 1)
        y0 = max(0, goal[1] - radius)
        y1 = min(self.ny, goal[1] + radius + 1)
        d = np.full((self.nx, self.ny), INF, dtype=np.int32)
        sub = self.free[x0:x1, y0:y1].copy()
        gx, gy = goal[0] - x0, goal[1] - y0
        sub[gx, gy] = True
        ds = np.full(sub.shape, INF, dtype=np.int32)
        ds[gx, gy] = 0
        frontier = np.zeros(sub.shape, dtype=bool)
        frontier[gx, gy] = True
        step = 0
        while frontier.any():
            step += 1
            nxt = np.zeros_like(frontier)
            nxt[1:, :] |= frontier[:-1, :]
            nxt[:-1, :] |= frontier[1:, :]
            nxt[:, 1:] |= frontier[:, :-1]
            nxt[:, :-1] |= frontier[:, 1:]
            nxt &= sub
            nxt &= (ds >= INF)
            ds[nxt] = step
            frontier = nxt
        d[x0:x1, y0:y1] = ds
        return d

    def local_path(self, start: Coord, goal: Coord, radius: int = 6,
                   avoid=frozenset(), head: int = 0):
        """在 start/goal 包围盒外扩 radius 的小窗口内寻路，避开 avoid 中的格。"""
        x0 = max(0, min(start[0], goal[0]) - radius)
        x1 = min(self.nx, max(start[0], goal[0]) + radius + 1)
        y0 = max(0, min(start[1], goal[1]) - radius)
        y1 = min(self.ny, max(start[1], goal[1]) + radius + 1)
        W, H = x1 - x0, y1 - y0
        free = np.zeros((W, H), dtype=bool)
        for x in range(x0, x1):
            for y in range(y0, y1):
                if self.free[x, y] and (x, y) not in avoid:
                    free[x - x0, y - y0] = True
        sx, sy = start[0] - x0, start[1] - y0
        gx, gy = goal[0] - x0, goal[1] - y0
        free[gx, gy] = True
        free[sx, sy] = True
        d = np.full((W, H), INF, dtype=np.int32)
        d[gx, gy] = 0
        frontier = np.zeros((W, H), dtype=bool)
        frontier[gx, gy] = True
        step = 0
        while frontier.any():
            step += 1
            nxt = np.zeros_like(frontier)
            nxt[1:, :] |= frontier[:-1, :]
            nxt[:-1, :] |= frontier[1:, :]
            nxt[:, 1:] |= frontier[:, :-1]
            nxt[:, :-1] |= frontier[:, 1:]
            nxt &= free
            nxt &= (d >= INF)
            d[nxt] = step
            frontier = nxt
        if d[sx, sy] >= INF:
            return None
        path = [start]
        cur, hd = (sx, sy), head
        while cur != (gx, gy):
            cx, cy = cur
            bd = d[cx, cy]
            best = None
            for i, (dx, dy) in enumerate(DIRS):
                x, y = cx + dx, cy + dy
                if 0 <= x < W and 0 <= y < H and d[x, y] < bd:
                    if best is None or (i == hd and best[0] != hd):
                        best = (i, (x, y))
            if best is None:
                return None
            hd = best[0]
            cur = best[1]
            path.append((cur[0] + x0, cur[1] + y0))
        return path

    def path(self, start: Coord, goal: Coord, field: np.ndarray, head: int = 0):
        """沿距离场贪心下降取一条最短路；同层优先保持当前朝向以减少转向。"""
        if field[start[0], start[1]] >= INF:
            return None
        path = [start]
        cur, hd = start, head
        while cur != goal:
            cx, cy = cur
            bd = field[cx, cy]
            best = None
            for i, (dx, dy) in enumerate(DIRS):
                x, y = cx + dx, cy + dy
                if 0 <= x < self.nx and 0 <= y < self.ny and self.free[x, y]:
                    if field[x, y] < bd:
                        if best is None or (i == hd and best[0] != hd):
                            best = (i, (x, y))
            if best is None:
                return None
            hd = best[0]
            cur = best[1]
            path.append(cur)
        return path


class Reservation:
    """时空预约表：有限时段的格占用 + 无限期的停车占位 + 已登记的移动边。"""

    def __init__(self):
        self.occ: dict = {}        # cell -> set(时刻)
        self.park: dict = {}       # cell -> (车号, 起始时刻)，占 [起始, ∞)
        self.edges: set = set()    # (from, to, 出发时刻)

    def blocked(self, cell: Coord, t: int, me: int) -> bool:
        s = self.occ.get(cell)
        if s is not None and t in s:
            return True
        p = self.park.get(cell)
        return p is not None and t >= p[1] and p[0] != me

    def edge_blocked(self, a: Coord, b: Coord, t: int) -> bool:
        """a->b 出发于 t 时刻；若已有车 b->a 出发于 t 则对向冲突。"""
        return (b, a, t) in self.edges

    def add(self, occ: list, prev=None):
        """登记一段逐秒占用；prev=(时刻, 格) 用于补上与上一段之间的移动边。"""
        for t, c in occ:
            s = self.occ.get(c)
            if s is None:
                self.occ[c] = {t}
            else:
                s.add(t)
        if prev is not None and occ and occ[0][1] != prev[1]:
            self.edges.add((prev[1], occ[0][1], prev[0]))
        for i in range(len(occ) - 1):
            t0, c0 = occ[i]
            t1, c1 = occ[i + 1]
            if c0 != c1:
                self.edges.add((c0, c1, t0))

    def set_park(self, cell: Coord, me: int, t: int):
        self.park[cell] = (me, t)

    def clear_park(self, cell: Coord, me: int):
        p = self.park.get(cell)
        if p is not None and p[0] == me:
            del self.park[cell]


class Car:
    __slots__ = ("i", "agv", "kind", "head", "pos", "t", "soc", "home", "home_u",
                 "segs", "dist", "work", "jobs", "charges", "_t_home")

    def __init__(self, i, agv, kind, head, pos, soc):
        self.i = i
        self.agv = agv
        self.kind = kind
        self.head = head
        self.pos = pos
        self.t = 0                 # 当前所在格被占用的最后一个时刻
        self.soc = soc             # 能量，单位「千瓦秒」，满电 14400
        self.home = pos
        self.home_u = None
        self.segs: list = []       # (t0, t1, cell, action, head)
        self.dist = 0              # 行驶格数（米）
        self.work = 0              # 作业秒数（行驶/转向/取放）
        self.jobs = 0
        self.charges = 0
        self._t_home = None

    def occupy(self, t0: int, t1: int, cell: Coord, action: str, head: int):
        """登记 [t0, t1] 时段占用 cell；可与上一段合并则合并。"""
        if t1 < t0:
            return
        if self.segs:
            p = self.segs[-1]
            if p[2] == cell and p[3] == action and p[4] == head and p[1] == t0 - 1:
                self.segs[-1] = (p[0], t1, cell, action, head)
                return
        self.segs.append((t0, t1, cell, action, head))
