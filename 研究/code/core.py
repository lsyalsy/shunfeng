# -*- coding: utf-8 -*-
"""底层构件：栅格与距离场、时空预约表、车辆状态。

时间口径（与官方《回放练习.py》逐秒对齐）：
  * 每台车在每个整数时刻恰好占一个格子；
  * 移动 1 格/秒，从 t 时刻所在格到 t+1 时刻所在格；
  * 取笼/放笼/转向/等待期间持续占格；
  * 每 90° 转向占格差速车 2 秒、全向车 5 秒；全向车可保持朝向平移；
  * 取笼从「到达 U 的时刻」起算，放笼完成 = 到达 D + 10 秒。
"""
from __future__ import annotations

import heapq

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
        self.astar_count = 0
        self.astar_time = 0.0
        self.local_cache = {}
        self.local_cache_hits = 0
        self.local_cache_miss = 0
        self.local_cache_evictions = 0
        self.local_cache_bytes = 0
        self.local_cache_budget = 128 * 1024 * 1024
        self.use_numba = False
        self.use_numba_path = False
        self.numba_path_min_dist = 40
        self._numba_bfs = None
        self._numba_path = None
        self._path_buf = None

    def field(self, goal: Coord, avoid=frozenset(), box=None, src=None,
              python_small: bool = False):
        """到 goal 的最短步数场；avoid 中的格视为不可通行。

        box=(x0, y0, x1, y1) 时只在盒内做 BFS（盒外为 INF），用于改道这类
        局部重算，比全域 BFS 快一个数量级。src 给定时一旦 BFS 波及 src 就
        提前收工——贪心下降只需要 src 到 goal 这一条走廊上的距离。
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
        if python_small and (box[2] - box[0]) * (box[3] - box[1]) <= 2500:
            return self._bfs_python(goal, avoid, box, src)
        return self._bfs(goal, avoid, box, src)

    def _bfs(self, goal: Coord, avoid, box=None, src=None) -> np.ndarray:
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
        sx = sy = -1
        if src is not None and x0 <= src[0] < x1 and y0 <= src[1] < y1:
            sx, sy = src[0] - x0, src[1] - y0
            walk[sx, sy] = True     # 起点必须可通行：改道拼接后当前格可能已在 avoid 里
        if self.use_numba:
            if self._numba_bfs is None:
                try:
                    from fast_kernels import bfs_field
                    self._numba_bfs = bfs_field
                except ImportError:
                    # 交付环境未安装 numba 时仍可运行，只是 BFS 慢一些。
                    self.use_numba = False
            if self.use_numba:
                # 局部改道的坐标可能来自 NumPy。统一标量类型，避免在派单中
                # 为 int32/int64 的不同组合重新编译同一距离场内核。
                sub = self._numba_bfs(walk, int(gx), int(gy), int(sx), int(sy), INF)
            else:
                sub = self._bfs_numpy(walk, gx, gy, sx, sy)
        else:
            sub = self._bfs_numpy(walk, gx, gy, sx, sy)
        if box is None:
            d = sub
        else:
            d = np.full((self.nx, self.ny), INF, dtype=np.int32)
            d[x0:x1, y0:y1] = sub
        self.bfs_count += 1
        self.bfs_time += time.perf_counter() - t0
        return d

    @staticmethod
    def _bfs_numpy(walk, gx: int, gy: int, sx: int = -1, sy: int = -1):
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
            if sx >= 0 and seen[sx, sy]:
                break
        return sub

    def _bfs_python(self, goal: Coord, avoid, box, src=None):
        """小窗口队列 BFS，返回与 _bfs 相同的全图 int32 距离场。

        局部改道窗口通常只有几十到几百个可达格；Python deque 只访问可达格，
        省去 NumPy 每轮 zeros_like、布尔运算和全窗口 any 的固定开销。
        """
        import time
        from collections import deque
        t0 = time.perf_counter()
        x0, y0, x1, y1 = box
        walk = self.free
        gx, gy = goal
        avoid_set = set(avoid)
        INF_LOCAL = INF
        dist = {}
        dist[goal] = 0
        q = deque([goal])
        found_src = False

        def passable(x, y, is_src=False):
            if not (x0 <= x < x1 and y0 <= y < y1):
                return False
            if not walk[x, y] and (x, y) != goal:
                return False
            if (x, y) in avoid_set and not is_src and (x, y) != goal:
                return False
            return True

        while q:
            x, y = q.popleft()
            nd = dist[(x, y)] + 1
            for dx, dy in DIRS:
                nx_, ny_ = x + dx, y + dy
                node = (nx_, ny_)
                if node in dist or not passable(nx_, ny_):
                    continue
                dist[node] = nd
                if src is not None and node == src:
                    found_src = True
                    q.clear()
                    break
                q.append(node)
            if found_src:
                break
        d = np.full((self.nx, self.ny), INF_LOCAL, dtype=np.int32)
        for (x, y), v in dist.items():
            d[x, y] = v
        self.bfs_count += 1
        self.bfs_time += time.perf_counter() - t0
        return d

    def astar_path(self, start: Coord, goal: Coord, avoid=frozenset(),
                   box=None, head: int = 0):
        """目标导向 A*，用于改道；返回最短格数路径或 None。

        与 BFS 使用相同的障碍、avoid 和局部窗口规则，启发函数为曼哈顿距离。
        start 即使位于 avoid 中也允许作为起点（改道拼接后可能出现这种情况）。
        """
        import time
        t0 = time.perf_counter()
        x0, y0, x1, y1 = box if box is not None else (
            0, 0, self.nx, self.ny)
        if not (x0 <= goal[0] < x1 and y0 <= goal[1] < y1):
            return None
        blocked = set(avoid)
        gx, gy = goal

        def passable(x, y, is_start=False):
            if not (x0 <= x < x1 and y0 <= y < y1):
                return False
            if not self.free[x, y] and (x, y) != goal:
                return False
            if (x, y) in blocked and not is_start and (x, y) != goal:
                return False
            return True

        if not passable(start[0], start[1], True):
            return None
        if start == goal:
            return [start]
        # 优先扩展 f 相同的节点中 h 更小者，减少堆内往返。
        heap = [(abs(start[0] - gx) + abs(start[1] - gy), 0,
                 start[0], start[1])]
        dist = {start: 0}
        parent = {start: None}
        self.astar_count += 1
        while heap:
            f, g, x, y = heapq.heappop(heap)
            if g != dist.get((x, y)):
                continue
            if (x, y) == goal:
                path = []
                cur = (x, y)
                while cur is not None:
                    path.append(cur)
                    cur = parent[cur]
                path.reverse()
                self.astar_time += time.perf_counter() - t0
                return path
            ng = g + 1
            for dx, dy in DIRS:
                nx_, ny_ = x + dx, y + dy
                if not passable(nx_, ny_):
                    continue
                node = (nx_, ny_)
                if ng >= dist.get(node, INF):
                    continue
                dist[node] = ng
                parent[node] = (x, y)
                h = abs(nx_ - gx) + abs(ny_ - gy)
                heapq.heappush(heap, (ng + h, ng, nx_, ny_))
        self.astar_time += time.perf_counter() - t0
        return None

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
                   avoid=frozenset(), head: int = 0, use_cache: bool = False,
                   python_small: bool = False):
        """在 start/goal 包围盒外扩 radius 的小窗口内寻路，避开 avoid 中的格。"""
        x0 = max(0, min(start[0], goal[0]) - radius)
        y0 = max(0, min(start[1], goal[1]) - radius)
        x1 = min(self.nx, max(start[0], goal[0]) + radius + 1)
        y1 = min(self.ny, max(start[1], goal[1]) + radius + 1)
        box = (x0, y0, x1, y1)
        key = None
        if use_cache:
            key = (box, goal, frozenset(avoid))
            cached = self.local_cache.get(key)
            if cached is not None:
                self.local_cache_hits += 1
                # 只保存窗口子数组；包装成与全图同形的只读视图供 path 下降。
                bx0, by0, bx1, by1, sub = cached
                return self.path(start, goal, sub, head,
                                 origin=(bx0, by0), box=(bx0, by0, bx1, by1))
            self.local_cache_miss += 1
        d = self.field(goal, avoid, box, None if use_cache else start,
                       python_small=python_small)
        if key is not None and d[start[0], start[1]] < INF:
            sub = d[x0:x1, y0:y1].copy()
            nbytes = sub.nbytes
            # FIFO 容量预算：避免几万条全图 int32 场把内存推到数 GB。
            while (self.local_cache and
                   self.local_cache_bytes + nbytes > self.local_cache_budget):
                _, old = self.local_cache.pop(next(iter(self.local_cache)))
                self.local_cache_bytes -= old[4].nbytes
                self.local_cache_evictions += 1
            if nbytes <= self.local_cache_budget:
                self.local_cache[key] = (x0, y0, x1, y1, sub)
                self.local_cache_bytes += nbytes
        return self.path(start, goal, d, head)

    def warm_numba_path(self):
        """在派单预处理阶段完成路径内核编译与工作区分配。

        这是与距离场预计算同类的初始化，计入 solve_s，不隐藏在某次候选
        serve 的计时里。Numba 不可用时保持纯 Python 路径实现。
        """
        if not self.use_numba_path or self._numba_path is not None:
            return
        try:
            from fast_kernels import greedy_path
        except ImportError:
            self.use_numba_path = False
            return
        self._numba_path = greedy_path
        if self._path_buf is None:
            self._path_buf = np.empty((self.nx * self.ny, 2), dtype=np.int32)
        field = np.zeros((self.nx, self.ny), dtype=np.int32)
        self._numba_path(self.free, field, 0, 0, 0, 0, 0, self._path_buf)

    def path(self, start: Coord, goal: Coord, field: np.ndarray, head: int = 0,
             origin=(0, 0), box=None):
        """沿距离场贪心下降取一条最短路；同层优先保持当前朝向以减少转向。

        origin/box 用于缓存的局部子数组；field 索引仍是窗口内坐标，输出的
        路径坐标转换回全图。默认 origin=(0,0) 对应全图距离场。
        """
        ox, oy = origin
        if box is not None and not (box[0] <= start[0] < box[2]
                                    and box[1] <= start[1] < box[3]):
            return None
        if (self.use_numba_path and origin == (0, 0)
                and abs(start[0] - goal[0]) + abs(start[1] - goal[1])
                >= self.numba_path_min_dist):
            if self._numba_path is None:
                try:
                    from fast_kernels import greedy_path
                    self._numba_path = greedy_path
                except ImportError:
                    self.use_numba_path = False
            if self.use_numba_path:
                if self._path_buf is None:
                    self._path_buf = np.empty((self.nx * self.ny, 2),
                                              dtype=np.int32)
                n = self._numba_path(
                    self.free, field, int(start[0]), int(start[1]),
                    int(goal[0]), int(goal[1]), int(head), self._path_buf)
                if n == 0:
                    return None
                # 一次性转换为原生整数，减少逐行构造 ndarray 和后续标量运算。
                return list(map(tuple, self._path_buf[:n].tolist()))
        sx, sy = start[0] - ox, start[1] - oy
        gx, gy = goal[0] - ox, goal[1] - oy
        if not (0 <= sx < field.shape[0] and 0 <= sy < field.shape[1]
                and 0 <= gx < field.shape[0] and 0 <= gy < field.shape[1]):
            return None
        if field[sx, sy] >= INF:
            return None
        path = [start]
        cx, cy = sx, sy
        hd = head
        nx_field, ny_field = field.shape
        free = self.free
        dirs = DIRS
        while cx != gx or cy != gy:
            bd = field[cx, cy]
            best_dir = -1
            best_x = best_y = -1
            for i in range(4):
                dx, dy = dirs[i]
                x, y = cx + dx, cy + dy
                if (0 <= x < nx_field and 0 <= y < ny_field
                        and free[x + ox, y + oy] and field[x, y] < bd):
                    if best_dir < 0 or (i == hd and best_dir != hd):
                        best_dir, best_x, best_y = i, x, y
            if best_dir < 0:
                return None
            hd = best_dir
            cx, cy = best_x, best_y
            path.append((cx + ox, cy + oy))
        return path


class Reservation:
    """时空预约表：有限时段的格占用 + 无限期的停车占位 + 已登记的移动边。

    每个被占用的格子使用长度 horizon+1 的 bytearray；查询是一次字节索引，
    连续等待/取放可以按区间批量登记，比 dict[cell] -> set(时刻) 更适合
    每秒数百万次的冲突查询。
    """

    def __init__(self, horizon: int = 4800):
        self.horizon = horizon
        self.occ: dict = {}        # cell -> bytearray，下标为时刻
        self.park: dict = {}       # cell -> (车号, 起始时刻)，占 [起始, ∞)
        self.edges: set = set()    # (from, to, 出发时刻)
        # 按车记录占用区间，供原子校验排除本车旧段和局部重排撤销使用。
        # 区间与 occ 同步增加，不随查询膨胀为逐秒 Python 对象。
        self.car_intervals: dict[int, list[tuple]] = {}
        self.interval_index: dict[Coord, list[tuple]] = {}
        # 任何占用、停车或索引重建都递增；供 SIPP 安全区间等派生缓存
        # 做精确失效，不能只依赖 Planner 的任务提交计数（充电/归位也会
        # 直接修改预约表）。
        self.revision = 0
        self.anonymous = set()

    def _row(self, cell: Coord):
        row = self.occ.get(cell)
        if row is None:
            row = bytearray(self.horizon + 1)
            self.occ[cell] = row
        return row

    def blocked(self, cell: Coord, t: int, me: int) -> bool:
        row = self.occ.get(cell)
        if row is not None and 0 <= t <= self.horizon and row[t]:
            return True
        p = self.park.get(cell)
        return p is not None and t >= p[1] and p[0] != me

    def next_free(self, cell: Coord, t: int, me: int, horizon: int = 4800) -> int:
        """返回 >=t 的第一个目标格未被占用时刻；用于跳过连续等待。

        只处理格点占用，不处理对向边和当前格占用；调用方仍需检查这两项。
        若被其他车辆无限期停车占位，返回 horizon+1。
        """
        p = self.park.get(cell)
        if p is not None and p[0] != me and t >= p[1]:
            return horizon + 1
        row = self.occ.get(cell)
        if row is None:
            return t
        if t < 0:
            t = 0
        if t > horizon:
            return horizon + 1
        if not row[t]:
            return t
        free = row.find(b"\x00", t, horizon + 1)
        return free if free >= 0 else horizon + 1

    def edge_blocked(self, a: Coord, b: Coord, t: int) -> bool:
        """a->b 出发于 t 时刻；若已有车 b->a 出发于 t 则对向冲突。"""
        return (b, a, t) in self.edges

    def add(self, occ: list, prev=None, me: int | None = None):
        """登记一段逐秒占用；prev=(时刻, 格) 用于补上与上一段之间的移动边。"""
        i = 0
        n = len(occ)
        last_cell = None
        last_t = None
        while i < n:
            t, c = occ[i][0], occ[i][1]
            j = i + 1
            # 同一格且时刻连续的段批量写入
            while (j < n and occ[j][1] == c
                   and occ[j][0] == occ[j - 1][0] + 1):
                j += 1
            if me is not None:
                interval = (t, occ[j - 1][0], me)
                self.car_intervals.setdefault(me, []).append(
                    (t, occ[j - 1][0], c))
                self.interval_index.setdefault(c, []).append(interval)
            else:
                self.anonymous.add(c)
            row = self._row(c)
            t1 = occ[j - 1][0]
            if t < 0 or t1 > self.horizon:
                # 正常规划不会越界；保留逐点写入以便暴露问题。
                for k in range(i, j):
                    tt = occ[k][0]
                    if 0 <= tt <= self.horizon:
                        row[tt] = 1
            else:
                row[t:t1 + 1] = b"\x01" * (t1 - t + 1)
            # 移动边只发生在相邻两段不同格的边界。原来遍历 occ 的每一秒
            # 才找到这些边界，等待/取放很长时绝大部分循环是冗余的。
            if last_cell is not None and c != last_cell:
                self.edges.add((last_cell, c, last_t))
            last_cell, last_t = c, t1
            i = j
        if prev is not None and occ and occ[0][1] != prev[1]:
            self.edges.add((prev[1], occ[0][1], prev[0]))
        if occ:
            self.revision += 1

    def set_park(self, cell: Coord, me: int, t: int):
        old = self.park.get(cell)
        value = (me, t)
        if old != value:
            self.park[cell] = value
            self.revision += 1

    def clear_park(self, cell: Coord, me: int):
        p = self.park.get(cell)
        if p is not None and p[0] == me:
            del self.park[cell]
            self.revision += 1

    def release_suffix(self, me, cut, cell):
        """撤销本车 cut 后的预约，保留 cut 时刻的格和所有已执行边。"""
        spans = self.car_intervals[me]
        while spans and spans[-1][1] > cut:
            a, b, pos = spans.pop()
            index = self.interval_index[pos]
            index.remove((a, b, me))
            lo = max(cut + 1, a)
            self.occ[pos][lo:b+1] = bytes(b - lo + 1)
            if a <= cut:
                spans.append((a, cut, pos))
                index.append((a, cut, me))
            else:
                prev = spans[-1][2] if spans and a > cut + 1 else cell
                if prev != pos:
                    self.edges.remove((prev, pos, a - 1))
        self.revision += 1

    def rebuild_index(self):
        """从 car_intervals 重建格→区间索引（回滚/撤销后使用）。"""
        self.interval_index = {}
        for me, intervals in self.car_intervals.items():
            for t0, t1, cell in intervals:
                self.interval_index.setdefault(cell, []).append((t0, t1, me))
        self.revision += 1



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
