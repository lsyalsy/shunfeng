# -*- coding: utf-8 -*-
"""调度与轨迹规划。

设计要点
--------
1. 停车位预置：任务松紧度极紧（最紧的单只留 33 秒给空驶+等待），因此空闲车
   不停在放笼点，而是停在取笼点旁「背货侧」的停车格，空驶几乎为 0。
2. 回程不占时限：放笼完成后才回停车位，回程距离不消耗单笼截止。
3. 全向车保持朝向平移（官方口径转向 0 耗时），差速车按 90°/2 秒转向。
4. 严格到达约束：到达 U 的时刻不早于任务到达时刻，之后才开始取笼。
5. 逐秒无冲突：时空预约表同时管「有限时段占用」「无限期停车占位」「对向边」。
   所有寻路距离场都把停车格当作障碍，避免车流穿过停车带；走不通就等待，
   超过阈值改道，仍不行则换车；整单全部规划成功才提交，失败不留半截状态。
"""
from __future__ import annotations

import time
from collections import OrderedDict

import numpy as np

from core import Car, DIRS, DIR_OF, Grid, INF, Reservation, rot_seconds

Coord = tuple[int, int]


class Planner:
    def __init__(self, scene, grid: Grid, cars: list, tasks: list,
                 horizon: int = 4800, log=print,
                 max_wait: int = 20, max_wait_target: int = 200,
                 max_reroute: int = 4, cand: int = 16,
                 use_astar: bool = False, local_cache: bool = True,
                 python_small: bool = False, return_mode: str = "home",
                 return_avoid_u: bool = True, field_cache: bool = False,
                 avoid_keep: int = 0, path_cache: bool = True,
                 numba_bfs: bool = True, numba_path: bool = False,
                 reserve_tail: bool = True, single_limit: int = 0,
                 order: str = "arrive", tail_guard: int = 300,
                 single_hard: bool = False, detour_radius: int = 6,
                 wait_empty: int = 60, wait_loaded: int = 90,
                 allow_late_fallback: bool = False,
                 energy_guard: bool = True,
                 repair_rounds: int = 3,
                 spacetime_fallback: bool = False,
                 wait_return: int = 180, order_window: int = 300,
                 parking: str = "count", trace_failures: bool = False,
                 near_radius: int = 8, near_max: int = 10,
                 tail_extra: int = 0, window_boost: int = 0,
                 home_bonus: int = 0, path_cache_size: int = 20000,
                 local_cache_mb: int = 128,
                 dispatch_mode: str = "batch",
                 sipp_max_states: int = 20000,
                 sipp_time_ms: int = 250,
                 sipp_weight: float = 1.0,
                 axis_routing: bool = False,
                 event_lookahead: int = 0,
                 event_must_window: int = 120,
                 event_cand: int = 0,
                 event_expand: bool = False,
                 restart_rounds: int = 0,
                 restart_jitter: int = 60,
                 restart_time_s: float = 90.0,
                 dispatch_time_s: float = 0.0,
                 candidate_order: str = "finish",
                 destroy_rounds: int = 0,
                 destroy_size: int = 4,
                 sipp_boost_only: bool = False,
                 early_home: int = 0,
                 initial_affinity: int = 0,
                 home_near_fallback: bool = False,
                 urgent_reserve: int = 0,
                 batch_lookahead: int = 0,
                 urgent_boost: int = 0,
                 portfolio: bool = False,
                 tail_late_boost: int = 0,
                 window_boost_all: bool = False):
        self.sc = scene
        self.g = grid
        self.cars = cars
        self.tasks = tasks
        self.rt = scene.params
        self.horizon = horizon
        self.log = log
        self.max_wait = max_wait
        self.max_wait_target = max_wait_target
        self.max_reroute = max_reroute
        self.cand = cand
        self.use_astar = use_astar
        self.local_cache = local_cache
        self.python_small = python_small
        self.return_mode = return_mode
        self.return_avoid_u = return_avoid_u
        self.field_cache = field_cache
        self.avoid_keep = avoid_keep
        self.path_cache = path_cache
        self.path_cache_size = max(0, path_cache_size)
        if dispatch_mode not in ("batch", "event"):
            raise ValueError("dispatch_mode 只能是 batch 或 event")
        self.dispatch_mode = dispatch_mode
        self.sipp_max_states = max(100, sipp_max_states)
        # 0 表示不使用墙钟截断，只由 sipp_max_states 限定搜索；用于需要
        # 跨 CPU 负载复现的实验。默认仍保留 250 ms 保护性上限。
        self.sipp_time_s = (0.0 if sipp_time_ms <= 0
                            else max(0.01, sipp_time_ms / 1000.0))
        self.sipp_weight = max(1.0, float(sipp_weight))
        self.axis_routing = axis_routing
        self.event_lookahead = max(0, event_lookahead)
        self.event_must_window = max(0, event_must_window)
        self.event_cand = max(0, event_cand)
        self.event_expand = event_expand
        self.restart_rounds = max(0, restart_rounds)
        self.restart_jitter = max(0, restart_jitter)
        self.restart_time_s = max(0.0, restart_time_s)
        # 单次完整派单的可选墙钟上限。默认 0 保持确定性结果，不因机器
        # 负载截断；发布的性能结论必须另看实测总耗时。设置正数时，超时
        # 只停止开启新任务并保留 unserved，绝不会放行迟到或冲突任务。
        self.dispatch_time_s = max(0.0, dispatch_time_s)
        if candidate_order not in ("finish", "distance", "arrival"):
            raise ValueError("candidate_order 只能是 finish/distance/arrival")
        self.candidate_order = candidate_order
        self.destroy_rounds = max(0, destroy_rounds)
        self.destroy_size = max(1, destroy_size)
        self.sipp_boost_only = sipp_boost_only
        self.early_home = max(0, early_home)
        self.initial_affinity = max(0, initial_affinity)
        self.home_near_fallback = home_near_fallback
        self.urgent_reserve = max(0, urgent_reserve)
        self.batch_lookahead = max(0, batch_lookahead)
        self.urgent_boost = max(0, urgent_boost)
        self.portfolio = portfolio
        self.tail_late_boost = max(0, tail_late_boost)
        self._urgent_by_u: dict[Coord, list] = {}
        self.priority_boost: set[str] = set()
        self.restart_seed = 0
        self._run_started = time.perf_counter()
        self.g.local_cache_budget = max(0, local_cache_mb) * 1024 * 1024
        self.reserve_tail = reserve_tail
        self.single_limit = single_limit
        self.single_hard = single_hard
        self.window_boost_all = window_boost_all
        self.order = order
        self.tail_guard = tail_guard
        self.detour_radius = detour_radius
        self.wait_empty = wait_empty
        self.wait_loaded = wait_loaded
        self.wait_return = wait_return
        self.allow_late_fallback = allow_late_fallback
        self.energy_guard = energy_guard
        self._capacity_ws = float(self.rt.get("满电容量(千瓦时)", 4.0)) * 3600.0
        self._reserve_ws = self._capacity_ws * float(
            self.rt.get("低电量触发(%)", 20.0)) / 100.0
        self.repair_rounds = max(0, repair_rounds)
        self.spacetime_fallback = spacetime_fallback
        self.order_window = order_window
        self.parking_mode = parking
        self.trace_failures = trace_failures
        self.near_radius = near_radius
        self.near_max = near_max
        self.tail_extra = tail_extra
        self.window_boost = window_boost
        self.home_bonus = home_bonus
        self.task_trace: dict = {}
        self.failure_trace: dict = {}
        self._last_reason_counts: dict = {}
        self.g.use_numba = numba_bfs
        self.g.use_numba_path = numba_path
        self._static_paths: OrderedDict = OrderedDict()
        self.path_cache_hits = 0
        self.path_cache_evictions = 0
        self.attempt_ms: list = []
        self.slow_steps: list = []
        self._reroute_fields: dict = {}
        self.field_cache_hits = 0

        self.res = Reservation(horizon=horizon)
        self._reservation_rev = 0
        self._failed_attempts: set[tuple] = set()
        self.fU: dict = {}
        self.fD: dict = {}
        self.fP: dict = {}
        self.parking: set = set()
        self.standby_cells: dict = {}
        self.special = (set(scene.upoints.values()) | set(scene.dpoints.values())
                        | set(scene.cards.values()) | set(scene.chargers)
                        | set(scene.waits))
        self.Ucells = set(scene.upoints.values())
        self._legfail: dict = {}
        # 仅观测 SIPP 的搜索成本与成功率，不参与路径/派单决策。
        self.sipp_stats: dict[str, dict] = {}
        self.plan_rows: list = []
        # 每单提交后的车辆/预约检查点，供局部任务链撤销。键为 tid。
        self.task_checkpoints: dict[str, dict] = {}
        self.step_ms: list = []
        self.unserved: list = []
        self.fail_reasons: dict = {}
        self.stage_stats: dict = {}
        self.stage_time: dict = {}
        self.allow_late = False
        self._park: frozenset = frozenset()
        self._static_park: frozenset = frozenset()
        self.tail_cars: dict = {}
        self._tmin: dict = {}
        self._must: dict = {}
        self._pos = np.array([[c.pos[0], c.pos[1]] for c in cars], dtype=np.int32)
        self._initial_pos = {c.i: c.pos for c in cars}

    def _fail(self, why: str):
        self.fail_reasons[why] = self.fail_reasons.get(why, 0) + 1
        return False

    def _dispatch_budget_exhausted(self) -> bool:
        return (self.dispatch_time_s > 0 and time.perf_counter() - self._run_started
                > self.dispatch_time_s)

    @staticmethod
    def _priority_rank(task) -> int:
        """数值 1 最高；中文高/中/低同样映射到 0/1/2。未知值按普通级。"""
        value = str(getattr(task, "priority", "中")).strip()
        if value in ("1", "高", "H", "high", "HIGH"):
            return 0
        if value in ("2", "中", "M", "medium", "MEDIUM"):
            return 1
        if value in ("3", "低", "L", "low", "LOW"):
            return 2
        return 1

    def _stage(self, name: str, seconds: float = 0.0):
        self.stage_stats[name] = self.stage_stats.get(name, 0) + 1
        self.stage_time[name] = self.stage_time.get(name, 0.0) + seconds

    # ------------------------------------------------------------------ 预处理
    def prepare(self):
        self._assign_parking()
        park = frozenset(self.parking)
        self._park = park
        t0 = time.perf_counter()
        for c in set(t.pick for t in self.tasks):
            self.fU[c] = self.g.field(c)
        for c in set(t.drop for t in self.tasks):
            # 距离场只把“初始确有车辆停放”的车位作为静态障碍。空车位是否
            # 可走由逐秒预约决定，不能把全部规划车位在整个时域永久封死。
            # home 只是车辆当前的停放点，不是永久道路障碍。实际占用由
            # Reservation 的逐秒 occ/park 管理；静态距离场若绕开全部 home，
            # 会在车辆离开后仍无故缩小路网，窄通道场景尤其容易改道耗尽。
            self._static_park = frozenset()
            self.fD[c] = self.g.field(c, self._static_park)
        ds = int(self.rt["放笼耗时(秒)"])
        psd = int(self.rt["取笼耗时(秒)"]["差速"])
        fixed = 0
        for t in self.tasks:
            f = self.fD[t.drop]
            d = int(f[t.pick[0], t.pick[1]])
            if d >= INF:                            # 停车带把路堵死，退回不避让的场
                f = self.g.field(t.drop)
                self.fD[t.drop] = f
                d = int(f[t.pick[0], t.pick[1]])
                fixed += 1
            self._tmin[t.tid] = psd + d + ds
            self._must[t.tid] = t.deadline - self._tmin[t.tid]
        self.log(f"  距离场：U {len(self.fU)} + D {len(self.fD)}"
                 f"（载货场避让 {len(park)} 个停车格，回退 {fixed} 次），"
                 f"耗时 {time.perf_counter() - t0:.1f}s")
        self._reposition()
        self._initial_snapshot = (
            self._snapshot()
            if self.restart_rounds > 0 or self.destroy_rounds > 0 else None)
        self.log(f"  累计 BFS {self.g.bfs_count} 次 / {self.g.bfs_time:.1f}s")

    # -------------------------------------------------------------- 停车位分配
    def _park_pool(self, u: Coord, side: int, R: int = 4):
        """取笼点旁的候选停车格，只放在背货侧、且不占取笼点所在列。"""
        out = []
        for dx in range(-R, R + 1):
            if dx == 0 or (dx > 0) == (side > 0):
                continue
            for dy in range(-(R - abs(dx)), R - abs(dx) + 1):
                x, y = u[0] + dx, u[1] + dy
                if not (0 <= x < self.g.nx and 0 <= y < self.g.ny):
                    continue
                if not self.g.free[x, y] or (x, y) in self.special:
                    continue
                open4 = 0
                for ddx, ddy in DIRS:
                    xx, yy = x + ddx, y + ddy
                    if (0 <= xx < self.g.nx and 0 <= yy < self.g.ny
                            and self.g.free[xx, yy]):
                        open4 += 1
                score = (abs(dx) + abs(dy)) + (0 if open4 == 4 else 2.0)
                out.append((score, (x, y)))
        out.sort()
        return [c for _, c in out]

    def _assign_parking(self):
        n = len(self.cars)
        cnt: dict = {}
        for t in self.tasks:
            cnt[t.pick] = cnt.get(t.pick, 0) + 1
        total = max(len(self.tasks), 1)
        if self.parking_mode == "work":
            weight = {}
            for t in self.tasks:
                loaded = abs(t.pick[0] - t.drop[0]) + abs(t.pick[1] - t.drop[1])
                weight[t.pick] = weight.get(t.pick, 0) + loaded + 40
            total_weight = max(sum(weight.values()), 1)
            need = {u: max(1, int(round(n * w / total_weight)))
                    for u, w in weight.items()}
        elif self.parking_mode == "count0":
            need = {u: int(n * c / total) for u, c in cnt.items()}
        else:
            need = {u: max(1, int(round(n * c / total))) for u, c in cnt.items()}
        while sum(need.values()) > n:
            u = max((u for u in need if need[u] > (0 if self.parking_mode == "count0" else 1)),
                    key=lambda k: need[k], default=None)
            if u is None:
                u = max(need, key=lambda k: need[k])
            need[u] -= 1
        while sum(need.values()) < n:
            u = max(need, key=lambda k: need[k])
            need[u] += 1

        # 车 → 取笼点：按曼哈顿距离贪心匹配
        pairs = []
        for car in self.cars:
            sx, sy = car.pos
            for u in need:
                pairs.append((abs(sx - u[0]) + abs(sy - u[1]), car.i, u))
        pairs.sort()
        left = dict(need)
        for d, ci, u in pairs:
            if left.get(u, 0) <= 0:
                continue
            car = self.cars[ci]
            if car.home_u is not None:
                continue
            car.home_u = u
            left[u] -= 1
        for car in self.cars:
            if car.home_u is None:
                car.home_u = max(need, key=lambda k: need[k])

        # 每个取笼点的出货方向：货主要往东发，停车格就放西侧
        acc: dict = {}
        for t in self.tasks:
            a = acc.setdefault(t.pick, [0, 0])
            a[0] += t.drop[0] - t.pick[0]
            a[1] += 1
        side = {u: (1 if v[0] >= 0 else -1) for u, v in acc.items()}

        starts = {c.pos for c in self.cars}
        # 停车格半径随车数自适应：车越多停车带越密，密到一定程度车就回不到
        # 自己的取笼点，所以按「每个取笼点摊到几台车」放大搜索半径。
        per_u = n / max(len(need), 1)
        R = 4 if per_u <= 3.0 else int(-(-(per_u / 0.12) ** 0.5 // 1))
        self.log(f"  停车格半径 R={R}（每个取笼点约 {per_u:.1f} 台车）")
        used: set = set()

        def clash(cell, d=1):
            for dx in range(-d, d + 1):
                for dy in range(-(d - abs(dx)), d - abs(dx) + 1):
                    if (cell[0] + dx, cell[1] + dy) in used:
                        return True
            return False

        pools: dict = {}
        for car in self.cars:
            u = car.home_u
            if u not in pools:
                pools[u] = self._park_pool(u, side.get(u, 1), R)
            pool = pools[u]
            cell = None
            if car.pos in pool and not clash(car.pos):
                cell = car.pos                    # 起点本身合格，原地当停车位
            else:
                # 停车格之间保持至少 1 格间隔，保证每台车都有路回到自己的取笼点
                for c in pool:
                    if c not in used and c not in starts and not clash(c):
                        cell = c
                        break
                if cell is None:
                    for c in pool:
                        if c not in used and c not in starts:
                            cell = c
                            break
                if cell is None:
                    for c in pool:
                        if c not in used:
                            cell = c
                            break
            if cell is None:
                cell = car.pos
            used.add(cell)
            car.home = cell
        self.parking = used

    def _box(self, cur: Coord, goal: Coord, m: int = 20):
        """改道用的局部搜索窗口：cur/goal 包围盒外扩 m 格。"""
        return (max(0, min(cur[0], goal[0]) - m),
                max(0, min(cur[1], goal[1]) - m),
                min(self.g.nx, max(cur[0], goal[0]) + m + 1),
                min(self.g.ny, max(cur[1], goal[1]) + m + 1))

    def _field_for(self, cache: dict, goal: Coord, base_avoid, extra=frozenset(),
                   cur: Coord | None = None, m: int = 20):
        """取到 goal 的距离场；带改道时只在局部窗口内重算并提前收工。"""
        if not extra:
            f = cache.get(goal)
            if f is None:
                f = self.g.field(goal, base_avoid)
                cache[goal] = f
            return f
        if self.field_cache:
            key = (goal, base_avoid, frozenset(extra))
            f = self._reroute_fields.get(key)
            if f is not None:
                self.field_cache_hits += 1
                return f
            f = self.g.field(goal, base_avoid | extra)
            if len(self._reroute_fields) >= 4000:
                self._reroute_fields.clear()
            self._reroute_fields[key] = f
            return f
        return self.g.field(goal, base_avoid | extra, self._box(cur, goal, m), cur)

    def _free_window(self, cell: Coord, t_from: int, dur: int, me: int) -> int:
        """返回最小的 t >= t_from，使 cell 在 [t, t+dur] 内对本车可用。"""
        t = t_from
        # 停车格是无限期占位，先单独处理（与 Reservation.blocked 语义一致）。
        p = self.res.park.get(cell)
        if p is not None and p[0] != me and t >= p[1]:
            return self.horizon + 1
        while t <= self.horizon:
            row = self.res.occ.get(cell)
            if row is not None:
                # 找 [t, t+dur] 内第一个已占用时刻；bytes.find 由 C 实现。
                end = min(self.horizon, t + dur)
                bad = row.find(b"\x01", t, end + 1)
                if bad < 0:
                    if t + dur <= self.horizon:
                        return t
                    return self.horizon + 1
                t = bad + 1
            else:
                if t + dur <= self.horizon:
                    return t
                return self.horizon + 1
        return self.horizon + 1

    # ---------------------------------------------------------------- 初始归位
    def _reposition(self):
        """t=0 时每台车从官方初态格开到自己的停车格。"""
        for car in self.cars:
            self.res.set_park(car.pos, car.i, 0)
            if car.home != car.pos:
                self.res.set_park(car.home, car.i, 0)
            car.occupy(0, 0, car.pos, "start", car.head)
        park = frozenset(self.parking)
        moved = 0
        done = []
        for car in self.cars:
            if car.pos == car.home:
                car.t = 0
                continue
            u = car.home_u

            def fn(cur, av, hd, uu=u):
                f = self._field_for(self.fU, uu, frozenset(), av, cur)
                p = self.g.path(cur, uu, f, hd)
                if p is None and av:
                    p = self.g.path(cur, uu, self.g.field(uu, av), hd)
                return p

            r = self.plan_leg(car.pos, car.head, car.kind, car.i, u, fn, 0)
            if r is None:
                self.res.clear_park(car.home, car.i)
                car.home = car.pos
                car.t = 0
                continue
            occ_a, t_u, head_a = r
            other = park - {car.home}

            def fn2(cur, av, hd, hm=car.home, o=other):
                return self.g.local_path(cur, hm, 10, o | av, hd)

            r = self.plan_leg(u, head_a, car.kind, car.i, car.home, fn2, t_u)
            if r is None:
                self.res.clear_park(car.home, car.i)
                car.home = car.pos
                car.t = 0
                continue
            occ_b, t_home, head_b = r
            if (self.energy_guard and car.soc - sum(
                    1 for _t, _c, a, _h in occ_a + occ_b if a != "wait")
                    < self._reserve_ws):
                # 归位不是任务，但同样不能把低电车开到无法执行回充的位置。
                self.res.clear_park(car.home, car.i)
                car.home = car.pos
                car.t = 0
                continue
            self.commit(car, occ_a + occ_b, prev=(0, car.pos))
            car.head = head_b
            done.append((car, car.segs[0][2], t_home))
            moved += 1
        for car, start, t_home in done:
            self.res.clear_park(start, car.i)
            self.res.add([(0, start)])
            car.pos = car.home
            car.t = t_home
            self.res.set_park(car.home, car.i, t_home)
        for car in self.cars:
            self._pos[car.i, 0] = car.pos[0]
            self._pos[car.i, 1] = car.pos[1]
        self.log(f"  初始归位：{moved} 台车移动到停车格")

    def _nearby_standby(self, D: Coord, car: Car, park: frozenset,
                        occupied: frozenset):
        """在 D 附近找不挡装卸的临时等待格；只返回当前明确空闲的格子。"""
        R = self.near_radius
        x0, y0 = max(0, D[0] - R), max(0, D[1] - R)
        x1, y1 = min(self.g.nx, D[0] + R + 1), min(self.g.ny, D[1] + R + 1)
        out = []
        for x in range(x0, x1):
            for y in range(y0, y1):
                c = (x, y)
                if c == D or c in self.special or c in park or c in occupied:
                    continue
                if not self.g.free[x, y]:
                    continue
                if self.res.park.get(c) is not None:
                    continue
                out.append((abs(x - D[0]) + abs(y - D[1]), c))
        out.sort()
        return out[:self.near_max]

    # ------------------------------------------------------------------ 轨迹段
    def _plan_leg_greedy(self, start: Coord, head: int, kind: str, me: int,
                         target: Coord, path_fn, t0: int, hold: int = 0,
                         max_wait: int | None = None, route_kind=None,
                         cache_tag: str = "static"):
        """沿 path_fn(当前格, avoid) 给出的路径行走，遇阻等待、超时改道。

        hold 表示到达 target 后还要在该格连续占用多少秒（取笼/放笼），
        最后一步会连同这段占位一起检查。
        返回 (occ, 到达时刻, 到达朝向)，occ 覆盖 t0+1..到达。
        """
        res = self.res
        next_free = res.next_free
        occ_get = res.occ.get
        park_get = res.park.get
        edges = res.edges
        horizon = self.horizon
        cur, t = start, t0
        cur_row = occ_get(cur)
        cur_park = park_get(cur)
        occ: list = []
        avoid: set = set()
        reroutes = 0
        mw = self.max_wait if max_wait is None else max_wait
        # static 与 serve() 的预估算路径共享；axis:<路段> 必须独立，
        # 否则同起终点的普通路径会绕过轴序包装 path_fn。
        cache_key = ((start, target, head, kind, cache_tag)
                     if self.path_cache else None)
        path = self._static_paths.get(cache_key) if cache_key else None
        if path is not None:
            self.path_cache_hits += 1
            self._static_paths.move_to_end(cache_key)
            path = list(path)
        else:
            path = path_fn(start, frozenset(), head)
            if path is None:
                return None
            if cache_key is not None and self.path_cache_size > 0:
                self._static_paths[cache_key] = tuple(path)
                self._static_paths.move_to_end(cache_key)
                while len(self._static_paths) > self.path_cache_size:
                    self._static_paths.popitem(last=False)
                    self.path_cache_evictions += 1
        i = 1
        while i < len(path):
            nxt = path[i]
            nxt_row = occ_get(nxt)
            nxt_park = park_get(nxt)
            nd = DIR_OF[(nxt[0] - cur[0], nxt[1] - cur[1])]
            turn = 0 if kind == "omni" else rot_seconds(head, nd, "diff", self.rt)
            te = t + turn + 1
            last = (nxt == target)
            wmax = self.max_wait_target if last else mw
            ok = False
            w = 0
            while w <= wmax:
                if ((nxt_row is not None and te <= horizon and nxt_row[te])
                        or (nxt_park is not None and te >= nxt_park[1]
                            and nxt_park[0] != me)):
                    # 跳过目标格被连续占用的若干秒；等待时长与逐秒重试等价。
                    nf = next_free(nxt, te + 1, me, horizon)
                    if nf > horizon:
                        te += 1
                        w += 1
                    else:
                        step = max(1, nf - te)
                        te += step
                        w += step
                    continue
                if (nxt, cur, te - 1) not in edges:
                    good = True
                    k0, k1 = t + 1, te - 1
                    if k0 <= k1:
                        if (cur_park is not None and cur_park[0] != me
                                and k1 >= cur_park[1]):
                            good = False
                        elif cur_row is not None and k0 <= horizon:
                            if cur_row.find(b"\x01", k0,
                                            min(horizon, k1) + 1) >= 0:
                                good = False
                    if good and last and hold:
                        k1 = te + hold
                        if (nxt_park is not None and nxt_park[0] != me
                                and k1 >= nxt_park[1]):
                            good = False
                        elif nxt_row is not None and te <= horizon:
                            if nxt_row.find(b"\x01", te,
                                            min(horizon, k1) + 1) >= 0:
                                good = False
                    if good:
                        ok = True
                        break
                te += 1
                w += 1
            if not ok:
                if last:
                    self._legfail["终点被占"] = self._legfail.get("终点被占", 0) + 1
                    return None
                reroutes += 1
                if reroutes > self.max_reroute:
                    self._legfail["改道耗尽"] = self._legfail.get("改道耗尽", 0) + 1
                    return None
                # 先做局部绕行：小窗口内绕开阻塞格，再接回原路径。
                # 整段重算的窗口在长距离载货段上几乎等于全图，代价高一个量级。
                j = min(i + self.detour_radius, len(path) - 1)
                if j > i:
                    det = self.g.local_path(cur, path[j], self.detour_radius,
                                             avoid | {nxt}, head,
                                             use_cache=self.local_cache,
                                             python_small=self.python_small)
                    if det is not None and len(det) > 1:
                        path = [cur] + det[1:] + path[j + 1:]
                        i = 1
                        continue
                avoid.add(nxt)
                if self.avoid_keep > 0 and len(avoid) > self.avoid_keep:
                    # 只保留最近几个阻塞格：它们只是某一时刻被占，并非永久障碍。
                    avoid = set(list(avoid)[-self.avoid_keep:])
                if self.use_astar:
                    p2 = self.g.astar_path(
                        cur, target, avoid,
                        self._box(cur, target, 20), head)
                else:
                    p2 = path_fn(cur, frozenset(avoid), head)
                if p2 is None or len(p2) < 2:
                    self._legfail["改道无路"] = self._legfail.get("改道无路", 0) + 1
                    return None
                path = p2
                i = 1
                continue
            wait = te - (t + turn + 1)
            nh = nd if kind != "omni" else head     # 全向车保持朝向平移
            for k in range(t + 1, t + 1 + wait):
                occ.append((k, cur, "wait", head))
            for k in range(t + 1 + wait, te):
                occ.append((k, cur, "turn", head))
            occ.append((te, nxt, "move", nh))
            t, cur, head = te, nxt, nh
            cur_row, cur_park = nxt_row, nxt_park
            i += 1
        return occ, t, head

    def _axis_path(self, start: Coord, target: Coord, kind: str):
        """统一的正交轴序路径，不读取任务编号或点位历史。

        empty/return 先 y 后 x，loaded 先 x 后 y；若任一格被障碍占用，
        返回 None，由距离场绕行，避免在非网格地图上生造非法路径。
        """
        if kind == "loaded":
            axes = (0, 1)
        else:
            axes = (1, 0)
        path = [start]
        x, y = start
        for axis in axes:
            goal = target[axis]
            if (x, y)[axis] == goal:
                continue
            step = 1 if goal > (x, y)[axis] else -1
            n = abs(goal - (x, y)[axis])
            for _ in range(n):
                if axis == 0:
                    x += step
                else:
                    y += step
                if not (0 <= x < self.g.nx and 0 <= y < self.g.ny
                        and self.g.free[x, y]):
                    return None
                path.append((x, y))
        return path

    def plan_leg(self, start: Coord, head: int, kind: str, me: int,
                 target: Coord, path_fn, t0: int, hold: int = 0,
                 max_wait: int | None = None, route_kind: str | None = None,
                 tid: str | None = None):
        """先跑快速贪心；失败时用完整时空 A* 兜底。

        两种方法使用同一 Reservation 约束。A* 只是寻找另一条合法的等待/
        绕行序列，不会降低截止、占用或对向边标准。
        """
        axis_active = False
        if self.axis_routing and route_kind:
            axis = self._axis_path(start, target, route_kind)
            if axis is not None and len(axis) > 1:
                original_fn = path_fn

                def path_fn(cur, av, hd, p=axis, fn=original_fn):
                    # 初始路径使用统一轴序；需要绕开具体阻塞时仍回到
                    # 距离场，不能让轴序规则忽略 av 中的实际占用。
                    if av:
                        return fn(cur, av, hd)
                    return list(p)

                axis_active = True
        r = self._plan_leg_greedy(
            start, head, kind, me, target, path_fn, t0, hold, max_wait,
            route_kind=route_kind if axis_active else None,
            cache_tag=f"axis:{route_kind}" if axis_active else "static")
        sipp_allowed = self.spacetime_fallback and not (
            self.sipp_boost_only and me >= 0
            and tid not in self.priority_boost)
        if r is not None or not sipp_allowed:
            return r
        stats = self.sipp_stats.setdefault(
            route_kind or "other",
            dict(calls=0, ok=0, fail=0, timeout=0, states=0, seconds=0.0,
                 max_ms=0.0, max_states=0))
        stats["calls"] += 1
        self._sipp_last_states = 0
        self._sipp_last_timeout = False
        started = time.perf_counter()
        sr = self._plan_leg_sipp(start, head, kind, me, target, t0, hold,
                                 route_kind=route_kind)
        call_ms = (time.perf_counter() - started) * 1000.0
        stats["seconds"] += call_ms / 1000.0
        stats["max_ms"] = max(stats["max_ms"], round(call_ms, 3))
        stats["states"] += self._sipp_last_states
        stats["max_states"] = max(stats["max_states"], self._sipp_last_states)
        if self._sipp_last_timeout:
            stats["timeout"] += 1
        if sr is None:
            stats["fail"] += 1
        else:
            stats["ok"] += 1
        return sr

    def _safe_intervals(self, cell: Coord, me: int, horizon: int):
        """返回 cell 对 me 开放的连续整数区间 [a,b]（含端点）。

        他车 occ 的 1 与 park 的永久占位是阻塞；本车旧预约不阻塞。区间
        由已有 car_intervals 生成，避免每次扫描数千字节的完整 horizon。
        """
        blocked = []
        for a, b, other in self.res.interval_index.get(cell, ()):
            if other != me and b >= 0 and a <= horizon:
                blocked.append((max(0, a), min(horizon, b)))
        p = self.res.park.get(cell)
        if p is not None and p[0] != me and p[1] <= horizon:
            blocked.append((max(0, p[1]), horizon))
        if not blocked:
            return [(0, horizon)]
        blocked.sort()
        merged = []
        for a, b in blocked:
            if merged and a <= merged[-1][1] + 1:
                if b > merged[-1][1]:
                    merged[-1] = (merged[-1][0], b)
            else:
                merged.append((a, b))
        free = []
        cur = 0
        for a, b in merged:
            if cur < a:
                free.append((cur, a - 1))
            cur = max(cur, b + 1)
            if cur > horizon:
                break
        if cur <= horizon:
            free.append((cur, horizon))
        return free

    def _plan_leg_sipp(self, start: Coord, head: int, kind: str, me: int,
                       target: Coord, t0: int, hold: int = 0,
                       route_kind: str | None = None):
        """有界 SIPP：以 (cell, 安全区间, 朝向) 为状态。

        等待可以在同一安全区间内完成，因此不必逐秒扩展。转向占用当前格，
        移动在 nt 时刻到达新格；对向边按离开时刻 nt-1 检查。父链保存
        实际等待/转向秒数，最终展开成与 greedy 相同的逐秒 occ。
        """
        import heapq

        self._sipp_last_states = 0
        self._sipp_last_timeout = False
        deadline = min(self.horizon, int(getattr(self, "_active_deadline",
                                                  self.horizon)))
        horizon = deadline
        if t0 > horizon:
            return None
        started = time.perf_counter()
        # 长距离路段仍允许全程搜索，但状态数/墙钟有硬上限。距离启发式
        # 使用静态场；没有目标场时退化为曼哈顿距离。
        f = self.fD.get(target)
        if f is None:
            f = self.fU.get(target)
        if f is None:
            f = self.g.field(target)

        def h(cell):
            v = int(f[cell[0], cell[1]])
            return v if v < INF else abs(cell[0] - target[0]) + abs(cell[1] - target[1])

        intervals = {}

        def safe(cell):
            out = intervals.get(cell)
            if out is None:
                out = self._safe_intervals(cell, me, horizon)
                intervals[cell] = out
            return out

        def containing(cell, t):
            for a, b in safe(cell):
                if a <= t <= b:
                    return (a, b)
            return None

        start_iv = containing(start, t0)
        if start_iv is None:
            return None
        # state=(cell, head, iv_a, iv_b)；值为最早到达时间。同一状态保留
        # 多个到达时间没有必要：更早到达可等待到任意较晚可行出发时刻。
        s0 = (start, head, start_iv[0], start_iv[1])
        best = {s0: t0}
        # 父链必须区分同一状态的不同到达时刻。后继可能先于前驱被更新而
        # 展开；若只以 state 为键，前驱后来取得更早 arr 会改写父链，使
        # 已生成后继的 tprev 与上一步 arr 脱节。
        parent = {}
        w = self.sipp_weight
        heap = [(t0 + w * h(start), t0, start, head,
                 start_iv[0], start_iv[1])]
        explored = 0
        target_state = None
        target_key = None
        max_states = self.sipp_max_states

        while heap and explored < max_states:
            _, t, cur, hd, ia, ib = heapq.heappop(heap)
            state = (cur, hd, ia, ib)
            if best.get(state) != t:
                continue
            explored += 1
            if cur == target:
                # 到达后还需连续 hold 秒。当前区间必须覆盖整个占用；若
                # 区间不够，不能寄希望于“目标格被占时继续装卸”。
                if t + hold <= ib and t + hold <= horizon:
                    target_state = state
                    target_key = (state, t)
                    break
            if (self.sipp_time_s > 0
                    and time.perf_counter() - started > self.sipp_time_s):
                self._sipp_last_timeout = True
                self._legfail["SIPP超时"] = self._legfail.get("SIPP超时", 0) + 1
                break
            for nd, (dx, dy) in enumerate(DIRS):
                nx, ny = cur[0] + dx, cur[1] + dy
                if not (0 <= nx < self.g.nx and 0 <= ny < self.g.ny):
                    continue
                if not self.g.free[nx, ny]:
                    continue
                nxt = (nx, ny)
                nh = hd
                extra = 0
                if kind == "diff" and nd != hd:
                    extra = int(rot_seconds(hd, nd, "diff", self.rt))
                    nh = nd
                # arr0 是到达邻格的最早时刻，arr0-1 是当前格最后被占用
                # 的时刻。安全区间包含 ib，所以 arr0-1 == ib 仍可离开；
                # 例如无转向、t=ib 时可在 ib 出发、ib+1 到达邻格。
                leave = max(t + 1, ia)
                arr0 = leave + extra
                if arr0 - 1 > ib:
                    # 当前安全区间内无法完成转向/离开；等待到下一区间也
                    # 不能在已阻塞的当前格中进行，因此该方向无解。
                    continue
                # 在到达格的安全区间内选择最早到达时刻，同时满足对向边。
                # 可以在当前格安全区间内继续等待，直到 leave 接近 ib。
                for na, nb in safe(nxt):
                    arr = max(arr0, na)
                    if arr > nb or arr > horizon:
                        continue
                    # 若 na > arr0，等待发生在当前格。当前格在离开前一时
                    # 刻 arr-1 仍被占用，因此必须落在同一安全区间内。
                    dep = arr - extra
                    if dep < t or arr - 1 > ib:
                        continue
                    if (nxt, cur, arr - 1) in self.res.edges:
                        # 对向边只在该离开时刻冲突；尝试当前区间内更晚
                        # 的到达时刻，而不是立刻放弃整个安全区间。
                        arr += 1
                        while arr <= nb and arr - 1 <= ib:
                            if (nxt, cur, arr - 1) not in self.res.edges:
                                break
                            arr += 1
                        else:
                            continue
                    if arr > nb or arr - 1 > ib:
                        continue
                    nstate = (nxt, nh, na, nb)
                    if arr >= best.get(nstate, horizon + 1):
                        continue
                    best[nstate] = arr
                    parent[(nstate, arr)] = (
                        (state, t), t, arr, extra, cur, nxt, hd, nh)
                    heapq.heappush(heap, (arr + w * h(nxt), arr, nxt,
                                          nh, na, nb))
                    break
        self._sipp_last_states = explored
        if target_state is None:
            self._legfail["SIPP失败"] = self._legfail.get("SIPP失败", 0) + 1
            return None

        # 回溯：每一步给出上一状态的到达时刻 t、本状态到达 arr、转向秒数。
        steps = []
        key = target_key
        while key in parent:
            prev_key, tprev, arr, extra, cur, nxt, hd, nh = parent[key]
            steps.append((tprev, arr, extra, cur, nxt, hd, nh))
            key = prev_key
        steps.reverse()
        expected_t = t0
        for tprev, arr, *_ in steps:
            if tprev != expected_t or arr <= tprev:
                self._legfail["SIPP父链断裂"] = (
                    self._legfail.get("SIPP父链断裂", 0) + 1)
                return None
            expected_t = arr
        occ = []
        for tprev, arr, extra, cur, nxt, hd, nh in steps:
            # arr-extra 为移动前最后时刻；tprev+1..arr-1 在当前格等待/转向。
            move_te = arr
            for tt in range(tprev + 1, move_te):
                act = "turn" if extra > 0 and tt >= arr - extra else "wait"
                # 与 greedy 一致：转向过程中保持旧朝向，移动到新格时才
                # 记录新朝向；验证器据此核对最后 extra 秒均为 turn。
                occ.append((tt, cur, act, hd))
            occ.append((move_te, nxt, "move", nh))
        return occ, best[target_state], target_state[1]

    def _plan_leg_spacetime(self, start: Coord, head: int, kind: str, me: int,
                            target: Coord, t0: int, hold: int = 0):
        """在 (x,y,朝向/时间) 上做有界 A*，允许等待、转向和四邻接移动。

        状态按时间分层；同一格子、同一朝向保留最早到达即可，因为更早到达
        总能通过等待重现较晚状态。搜索上限为 horizon，不读取任何算例常数。
        """
        import heapq

        res = self.res
        # 只在局部邻域和本任务截止时间内搜索。全图、整轮的时空 A* 状态数
        # 不可控；这里的职责是解决“一小段路被其他任务短暂占用”，而不是
        # 在数千台车间做全局路径规划。
        radius = 24
        x0 = max(0, min(start[0], target[0]) - radius)
        y0 = max(0, min(start[1], target[1]) - radius)
        x1 = min(self.g.nx, max(start[0], target[0]) + radius + 1)
        y1 = min(self.g.ny, max(start[1], target[1]) + radius + 1)
        horizon = min(self.horizon, int(getattr(self, "_active_deadline",
                                                self.horizon)))
        if not (x0 <= target[0] < x1 and y0 <= target[1] < y1):
            return None
        rt = self.rt
        ps_turn = int(rt["旋转耗时(秒)"]["全向" if kind == "omni" else "差速"])
        # 候选距离用静态曼哈顿下界；障碍地图只会增加真实代价。
        h0 = abs(start[0] - target[0]) + abs(start[1] - target[1])
        start_state = (t0, start, head)
        # 时间是状态的一部分：晚到的同一格/朝向可能对应不同的被占用窗口，
        # 不能仅保留最早到达而丢弃。父链保存完整状态。
        best = {start_state: 0}
        parent = {}
        heap = [(t0 + h0, t0, start, head)]
        target_state = None
        explored = 0
        max_states = 20000

        def cell_free(cell, t_from, t_to, allow_me=True):
            if t_from < 0 or t_to > horizon:
                return False
            row = res.occ.get(cell)
            if row is not None:
                end = min(horizon, t_to)
                if t_from <= end and row.find(b"\x01", t_from, end + 1) >= 0:
                    return False
            p = res.park.get(cell)
            if (p is not None and (allow_me and p[0] != me)
                    and t_to >= p[1]):
                return False
            return True

        while heap and explored < max_states:
            item = heapq.heappop(heap)
            _, t, cur, hd = item
            if not isinstance(hd, int):
                raise RuntimeError(f"bad heap item={item!r}")
            state = (t, cur, hd)
            if state not in best:
                continue
            explored += 1
            if cur == target:
                # 到达目标后，hold 时段必须一直可占用。
                if cell_free(target, t, t + hold, allow_me=False):
                    target_state = state
                    break
            if t >= horizon:
                continue
            # 普通等待/转向同样占用当前格，不能因为不移动就跳过检查。
            if not cell_free(cur, t + 1, t + 1):
                continue

            # 等待一秒；原地转向作为连续等待处理，不改变位置。
            # event=(类型, 旧格, 新格, 旧朝向, 新朝向)。
            candidates = [(cur, hd, t + 1, ("wait", cur, cur, hd, hd))]
            for nd, (dx, dy) in enumerate(DIRS):
                nx_, ny_ = cur[0] + dx, cur[1] + dy
                if not (x0 <= nx_ < x1 and y0 <= ny_ < y1):
                    continue
                if not self.g.free[nx_, ny_]:
                    continue
                nt = t + 1
                nh = hd
                if kind == "diff" and nd != hd:
                    nt += ps_turn * min(abs(nd - hd), 4 - abs(nd - hd))
                    nh = nd
                nxt = (nx_, ny_)
                if nt > horizon:
                    continue
                # 当前格在转向/等待期间持续占用，目标格在到达时刻占用。
                if not cell_free(cur, t + 1, nt):
                    continue
                if not cell_free(nxt, nt, nt):
                    continue
                # 对向边按实际离开当前格的时刻 t_move 检查，而不是转向前
                # 的 t；移动事件的前一时刻为 nt-1。
                t_move = nt - 1
                if (nxt, cur, t_move) in res.edges:
                    continue
                candidates.append((nxt, nh, nt, ("move", cur, nxt, hd, nh)))

            for nxt, nh, nt, event in candidates:
                nstate = (nt, nxt, nh)
                if nstate in best:
                    continue
                best[nstate] = len(best)
                parent[nstate] = (state, event)
                h = abs(nxt[0] - target[0]) + abs(nxt[1] - target[1])
                heapq.heappush(heap, (nt + h, nt, nxt, nh))

        if target_state is None:
            self._legfail["时空搜索失败"] = self._legfail.get("时空搜索失败", 0) + 1
            return None

        # 回溯事件并展开成逐秒 (t, cell, action, head)。
        events = []
        key = target_state
        while key in parent:
            prev_key, event = parent[key]
            events.append((prev_key[0], key[0], event))
            key = prev_key
        events.reverse()
        occ = []
        arrival = t0
        final_head = target_state[2]
        for t_before, t_after, event in events:
            kind_event, old_cell, cell, old_head, nh = event
            if kind_event == "wait":
                act = "turn" if nh != old_head else "wait"
                for tt in range(t_before + 1, t_after + 1):
                    occ.append((tt, old_cell, act, nh))
            else:
                # t_before+1 .. t_after-1 为差速转向，最后一秒移动。
                for tt in range(t_before + 1, t_after):
                    occ.append((tt, old_cell, "turn", old_head))
                occ.append((t_after, cell, "move", nh))
            arrival = t_after
        return occ, arrival, final_head

    def _park_future_free(self, cell: Coord, t0: int, me: int) -> bool:
        """检查车辆从 t0 起持续停在 cell 是否撞上车他已承诺的轨迹。

        park 表示无限期占位。只检查本次回程最后一秒是不够的：先提交的
        其他车辆可能已经预约该格的未来时刻，必须拒绝这种永久占位。
        """
        if not (0 <= t0 <= self.horizon):
            return False
        p0 = self.res.park.get(cell)
        if p0 is not None and p0[0] != me and self.horizon >= p0[1]:
            return False
        for a, b, other in self.res.interval_index.get(cell, ()):
            if other != me and b >= t0:
                return False
        return True

    def commit(self, car: Car, occ: list, prev=None, me=None):
        self.res.add([(t, c) for t, c, _, _ in occ], prev,
                     me=car.i if me is None else me)
        for t, c, a, h in occ:
            car.occupy(t, t, c, a, h)
            if a == "move":
                car.dist += 1
            if a != "wait":
                car.work += 1
                car.soc -= 1

    def _path_turn(self, path, head: int, kind: str) -> int:
        tot, h = 0, head
        for i in range(1, len(path)):
            nd = DIR_OF[(path[i][0] - path[i - 1][0], path[i][1] - path[i - 1][1])]
            if kind != "omni":
                tot += rot_seconds(h, nd, "diff", self.rt)
            h = nd
        return tot

    # -------------------------------------------------------------------- 派单
    def _reserve_tail(self):
        """为最后一批任务预留专车。

        最后一批任务到达时，停在它取笼点的车往往都在忙别的，空驶延误能到
        100 秒以上，直接决定「最后放笼时刻」。这里给最后一批涉及的每个取笼点
        按任务数预留车，并禁止它们接会拖到最后的活，保证任务到达时车就在旁边。
        """
        self.tail_cars: dict = {}
        if not self.tasks:
            return
        last_arr = max(t.arrive for t in self.tasks)
        need: dict = {}
        for t in self.tasks:
            if t.arrive == last_arr:
                need[t.pick] = need.get(t.pick, 0) + 1
        used: set = set()
        for u, k in sorted(need.items(), key=lambda z: -z[1]):
            cand = []
            for car in self.cars:
                if car.i in used:
                    continue
                d = abs(car.home[0] - u[0]) + abs(car.home[1] - u[1])
                cand.append((0 if car.home_u == u else 1, d, car.i))
            cand.sort()
            for _, _, i in cand[:k + self.tail_extra]:
                used.add(i)
                self.tail_cars[i] = last_arr
        self.log(f"  尾批预留：{len(self.tail_cars)} 台车专供到达 "
                 f"{last_arr:.0f} 的 {sum(need.values())} 单")

    def _u_free(self, task) -> dict:
        """取笼点最早什么时候能空出 ps 秒（按取笼耗时分两档）。每单只算一次。"""
        U = task.pick
        out: dict = {}
        for ps in set(int(v) for v in self.rt["取笼耗时(秒)"].values()):
            out[ps] = self._free_window(U, int(task.arrive), ps, -1)
        return out

    def _candidates(self, task, limit: int | None = None,
                    on_time_only: bool = False, tu: dict | None = None,
                    single_only: bool = False, cars=None) -> list:
        """候选车按「能否按时」排序；on_time_only 时直接剔除注定超时的车。"""
        U, D = task.pick, task.drop
        fU, fD = self.fU[U], self.fD[D]
        d = fU[self._pos[:, 0], self._pos[:, 1]]
        loaded = int(fD[U[0], U[1]])
        ds = int(self.rt["放笼耗时(秒)"])
        tu = tu or self._u_free(task)
        out = []
        for car in (self.cars if cars is None else cars):
            if car.t >= self.horizon:
                continue          # 已退役：回程来不及，原地待命到仿真结束
            dd = int(d[car.i])
            if dd >= INF:
                continue
            ps = int(self.rt["取笼耗时(秒)"][
                "全向" if car.kind == "omni" else "差速"])
            turn = 0 if car.kind == "omni" else 4
            arr = max(car.t + dd + turn, tu[ps])
            if arr > self.horizon:
                continue          # 取笼开始就已超出仿真时长，必然无法完成
            fin = arr + ps + loaded + ds
            tl = self.tail_cars.get(car.i)
            if tl is not None and task.arrive < tl and fin + self.tail_guard > tl:
                continue          # 尾批专车：不接会拖到最后的活
            late = fin > task.deadline
            if late and on_time_only:
                continue
            if self.urgent_reserve > 0 and car.jobs == 0:
                reserved = False
                for urgent in self._urgent_by_u.get(car.home_u, ()):
                    if urgent.tid == task.tid or urgent.arrive < task.arrive:
                        continue
                    if not (0 <= urgent.arrive - task.arrive <= 30):
                        continue
                    # 只预留该 U 点最近的一台未接单车辆，且仅当当前任务
                    # 的预计完成已经超过紧急单最晚开始时刻。
                    mates = [c for c in self.cars
                             if c.home_u == urgent.pick and c.jobs == 0]
                    if not mates:
                        continue
                    nearest = min(mates, key=lambda c: (
                        abs(c.pos[0] - urgent.pick[0])
                        + abs(c.pos[1] - urgent.pick[1]), c.i))
                    if (nearest.i == car.i
                            and task.arrive <= urgent.arrive
                            and fin > urgent.arrive + 30):
                        reserved = True
                        break
                if reserved:
                    continue
            over_single = (self.single_limit > 0
                           and fin - task.arrive > self.single_limit)
            if over_single and single_only:
                continue
            effective_fin = fin
            if self.restart_jitter > 0 and self.restart_seed > 0:
                # 确定性的候选优先级扰动：同一任务/车/种子可复现，不使用
                # 全局随机状态，也不改变可行性和 deadline 判定。
                import hashlib
                digest = hashlib.blake2b(
                    f"{self.restart_seed}:{task.tid}:{car.i}".encode("ascii"),
                    digest_size=4).digest()
                effective_fin += int.from_bytes(digest, "little") % (
                    self.restart_jitter + 1)
            if self.initial_affinity > 0 and car.jobs == 0:
                # 首次接单优先使用初始驻留点旁的车。只在预计按时的候选
                # 内生效，不把任务交给必然迟到的车。
                ip = self._initial_pos[car.i]
                initial_d = abs(ip[0] - U[0]) + abs(ip[1] - U[1])
                effective_fin -= self.initial_affinity * max(0, 3 - initial_d)
            if self.home_bonus > 0 and car.home_u == U:
                effective_fin -= self.home_bonus
            if self.single_limit > 0:
                out.append((late, over_single, effective_fin, dd, car))
            else:
                out.append((late, False, effective_fin, dd, car))
        if self.candidate_order == "distance":
            out.sort(key=lambda z: (z[0], z[3], z[2], z[4].i))
        elif self.candidate_order == "arrival":
            # z[2] 是预计完成，不能直接当取笼时刻；以 car.t+dd 作为
            # 粗略到达键，最终仍由 serve 检查真实到达和截止。
            out.sort(key=lambda z: (z[0], z[4].t + z[3], z[3], z[2]))
        elif self.single_limit > 0:
            out.sort(key=lambda z: (z[0], z[1], z[2], z[3]))
        else:
            # 默认仍是原实现：是否超时、预计完成、空驶距离。
            out.sort(key=lambda z: (z[0], z[2], z[3]))
        chosen = out[:limit or self.cand]
        if self.initial_affinity > 0 and not single_only:
            # 候选上限之外补入最近的未接单车辆，避免近车在“预计完成”
            # 排序阶段就被远端车挤出尝试池。
            unused = [z for z in out if z[4].jobs == 0]
            unused.sort(key=lambda z: (
                abs(self._initial_pos[z[4].i][0] - U[0])
                + abs(self._initial_pos[z[4].i][1] - U[1]), z[4].i))
            have = {z[4].i for z in chosen}
            for z in unused[:4]:
                if z[4].i not in have:
                    chosen.append(z)
        return [z[4] for z in chosen]

    def serve(self, car: Car, task, tu: dict | None = None) -> bool:
        rt = self.rt
        kind = car.kind
        ps = int(rt["取笼耗时(秒)"]["全向" if kind == "omni" else "差速"])
        ds = int(rt["放笼耗时(秒)"])
        U, D = task.pick, task.drop
        previous_deadline = getattr(self, "_active_deadline", self.horizon)
        # 与稳定版一致：空驶/载货的时空搜索以本单截止为界；回程前再放宽
        # 到仿真 horizon，因为截止只约束放笼完成，不约束回程。
        self._active_deadline = min(self.horizon, int(task.deadline))
        park = frozenset(self.parking)
        other = park - {car.home}
        home = car.home
        start, shead = car.pos, car.head
        # 若上一单没有回程，车停在放笼点 D，那里有一个临时 park 占位；
        # 本单出发时释放它，后续 occ 会登记离开前的等待段。
        old_standby = self.standby_cells.get(car.i)
        # 注意：start 的 park 必须等整单成功后再释放；提前释放会让失败
        # 候选车的真实停留位置在预约表中变成空位。
        # 1) 停车格 → U → 取笼（先小窗口寻路，失败再退到全域距离场）
        def fn1(cur, av, hd):
            if abs(cur[0] - U[0]) + abs(cur[1] - U[1]) <= 14:
                for R in (10, 20):
                    p = self.g.local_path(cur, U, R, av, hd,
                                          use_cache=self.local_cache,
                                          python_small=self.python_small)
                    if p is not None:
                        return p
            p = self.g.path(cur, U, self._field_for(self.fU, U, frozenset(), av, cur), hd)
            if p is None:
                p = self.g.path(cur, U, self.fU[U], hd)
            return p

        cache_key = ((start, U, shead, kind, "static")
                     if self.path_cache else None)
        cached = self._static_paths.get(cache_key) if cache_key else None
        if cached is not None:
            self._static_paths.move_to_end(cache_key)
            path = list(cached)
        else:
            path = fn1(start, frozenset(), shead)
            if path is not None and cache_key is not None and self.path_cache_size > 0:
                # serve 开头的这次寻路只用于估算空驶距离；紧接着 plan_leg
                # 会以相同参数再找一次。写入同一个 LRU，避免每个候选车都
                # 重复跑一遍局部 BFS/距离场下降。
                self._static_paths[cache_key] = tuple(path)
                self._static_paths.move_to_end(cache_key)
                while len(self._static_paths) > self.path_cache_size:
                    self._static_paths.popitem(last=False)
                    self.path_cache_evictions += 1
        if path is None:
            return self._fail("停车格到取笼点无路")
        d = len(path) - 1
        # 取笼点最早什么时候能空出 ps 秒：车按这个时刻抵达，不做无谓的原地等待
        t_tgt = max(int(task.arrive), (tu or self._u_free(task))[ps])
        t_dep = t_tgt - d - self._path_turn(path, shead, kind)
        if t_dep < car.t:
            t_dep = car.t
        r = None
        _ts = time.perf_counter()
        for _ in range(6):
            r = self.plan_leg(start, shead, kind, car.i, U, fn1, t_dep,
                              hold=ps, max_wait=self.wait_empty,
                              route_kind="empty", tid=task.tid)
            if r is None:
                self._stage("empty_fail", time.perf_counter() - _ts)
                return self._fail("空驶段规划失败")
            if r[1] >= t_tgt:
                break
            t_dep += t_tgt - r[1]
        else:
            self._stage("arrival_fail", time.perf_counter() - _ts)
            return self._fail("到达约束无法满足")
        self._stage("empty_ok", time.perf_counter() - _ts)
        occ1, t_arr, head1 = r
        loaded = int(self.fD[D][U[0], U[1]])
        if not self.allow_late and t_arr + ps + loaded + ds > task.deadline:
            return self._fail("超时")
        pick_occ = [(t, U, "pick", head1)
                    for t in range(t_arr + 1, t_arr + ps + 1)]

        # 2) U → D → 放笼（载货距离场绕开停车带）
        def fn2(cur, av, hd):
            f = self._field_for(self.fD, D, self._static_park, av, cur)
            p = self.g.path(cur, D, f, hd)
            if p is None and av:
                p = self.g.path(cur, D, self._field_for(
                    self.fD, D, self._static_park, av, cur, m=45), hd)
            if p is None:
                p = self.g.path(cur, D, self._field_for(
                    self.fD, D, frozenset(), av, cur, m=45), hd)
            if p is None:        # 车被停车格围死：不避让停车格，靠等待与改道
                p = self.g.path(cur, D, self.g.field(D), hd)
            return p

        # 放笼点若被长期占用，直接判失败，不必先花时间规划载货段
        t_d = self._free_window(D, t_arr + ps + loaded, ds, -1)
        if not self.allow_late and t_d + ds > task.deadline:
            return self._fail("放笼点被占")
        _ts = time.perf_counter()
        r = self.plan_leg(U, head1, kind, car.i, D, fn2, t_arr + ps,
                          hold=ds, max_wait=self.wait_loaded,
                          route_kind="loaded", tid=task.tid)
        if r is None:
            self._stage("loaded_fail", time.perf_counter() - _ts)
            return self._fail("载货段规划失败")
        self._stage("loaded_ok", time.perf_counter() - _ts)
        occ2, t_darr, head2 = r
        drop_occ = [(t, D, "drop", head2)
                    for t in range(t_darr + 1, t_darr + ds + 1)]
        finish = t_darr + ds
        if finish > self.horizon:
            return self._fail("超出仿真时长")
        if not self.allow_late and finish > task.deadline:
            return self._fail("超时")
        if (self.single_limit > 0 and self.single_hard
                and not self.allow_late
                and finish - task.arrive > self.single_limit):
            return self._fail("超单笼示例时长")

        # 3) D → 停车格（回程：避开其他车停车格与全部取笼点，避免与出货车流对冲）
        self._active_deadline = self.horizon
        near_done = False
        return_failed = False
        retired = False

        def try_near():
            nonlocal occ3, t_home, head3, home, near_done
            occupied = {c.pos for c in self.cars if c.i != car.i}
            for _, spot in self._nearby_standby(D, car, park, occupied):
                if self.res.blocked(spot, finish + 1, car.i):
                    continue

                def fn_near(cur, av, hd, spot=spot):
                    return self.g.local_path(cur, spot, self.near_radius,
                                             (park - {home}) | av, hd)

                r = self.plan_leg(D, head2, kind, car.i, spot, fn_near,
                                  finish, max_wait=30, tid=task.tid)
                if (r is not None and r[1] <= self.horizon
                        and self._park_future_free(spot, r[1], car.i)):
                    occ3, t_home, head3 = r
                    home = spot
                    near_done = True
                    return True
            return False

        use_near = self.return_mode == "near" and not (
            self.early_home > 0 and task.arrive < self.early_home)
        if use_near:
            try_near()
        if near_done:
            pass
        elif self.return_mode == "none":
            # 不规划回程：车停在 D，下一单直接从 D 空驶到 U。这里不写
            # “60 秒后自动释放”的虚假空档；commit 后由 park 从 finish
            # 起持续占位，直到下一单成功提交并释放 start。
            occ3 = []
            t_home, head3 = finish, head2
            home = D
            retired = False
        else:
            base = (self._static_park - {home})
            if self.return_avoid_u:
                base = base | self.Ucells

            def fn3(cur, av, hd):
                f = self._field_for(self.fP, home, base, av, cur)
                p = self.g.path(cur, home, f, hd)
                if p is None and av:
                    p = self.g.path(cur, home, self._field_for(
                        self.fP, home, base, av, cur, m=45), hd)
                if p is None:        # 车被围死：退回不避让的场
                    p = self.g.path(cur, home, self.g.field(home), hd)
                return p

            _ts = time.perf_counter()
            r = self.plan_leg(D, head2, kind, car.i, home, fn3, finish,
                              max_wait=self.wait_return, tid=task.tid)
            if r is None:
                if self.home_near_fallback and try_near():
                    self._stage("return_near_fallback",
                                time.perf_counter() - _ts)
                else:
                    # 回程失败时不能在共享 D 点“就地永久停车”：其他车辆
                    # 可能已预约该格的未来时段，强制占位会产生冲突。整个
                    # 候选保持未提交状态，任务可在后续修复轮重新安排。
                    self._stage("return_fail", time.perf_counter() - _ts)
                    return self._fail("回程段规划失败")
            else:
                self._stage("return_ok", time.perf_counter() - _ts)
                occ3, t_home, head3 = r
            return_failed = False
            retired = False
            if t_home > self.horizon:
                # 回程来不及在仿真结束前走完：把回程截断到 horizon。
                # 官方《回放练习.py》要求每台车的全部动作都在仿真时长内结束，
                # 超出 4800 秒的轨迹会被判违规。
                # 不能改成「原地待命到结束」——那样会用一段超长等待永久占死放笼点，
                # 让别的车无法在此卡点完成（实测会丢单）。
                occ3 = [x for x in occ3 if x[0] <= self.horizon]
                last = occ3[-1] if occ3 else (finish, D, "wait", head2)
                home, head3 = last[1], last[3]
                # 车辆轨迹最后一个真实时刻是 last[0]，不能把 car.t 直接推到
                # horizon，否则导出文件补等待的位置与预约位置可能不一致。
                t_home = min(self.horizon, last[0])
                retired = True

        # 全部规划成功才提交（等待段一并提交，保证段间移动边也登记）。
        # 出发前的等待不是“免费”的：若 start 在该时段已被其他车辆预约，
        # 必须拒绝当前候选，不能在 commit 时覆盖出两车同格。
        if t_dep > car.t:
            row = self.res.occ.get(start)
            if row is not None and row.find(
                    b"\x01", car.t + 1, min(self.horizon, t_dep) + 1) >= 0:
                return self._fail("出发等待位被占")
            p0 = self.res.park.get(start)
            if (p0 is not None and p0[0] != car.i
                    and t_dep >= p0[1] and p0[1] > car.t):
                return self._fail("出发车位被占")
        all_occ = []
        if t_dep > car.t:
            all_occ += [(t, start, "wait", shead)
                        for t in range(car.t + 1, t_dep + 1)]
        all_occ += occ1 + pick_occ + occ2 + drop_occ + occ3
        # 原子提交前最后一道硬闸门：本次新增的每个 (t,cell) 都必须未被
        # 其他车辆占用。不能只依赖各段规划时的局部检查——出发前等待、
        # 截断回程和相邻段拼接都可能绕过它。发现冲突则整单不提交。
        for t, cell, _act, _head in all_occ:
            if not (0 <= t <= self.horizon):
                return self._fail("提交前时刻越界")
            p0 = self.res.park.get(cell)
            if (p0 is not None and p0[0] != car.i and t >= p0[1]):
                return self._fail("提交前停车占位冲突")
            row = self.res.occ.get(cell)
            if row is not None and row[t]:
                # occ 位是包含本车旧预约的快速汇总。正常候选在 car.t 之后
                # 没有本车未来区间；若测试桩或特殊状态存在本车旧预约，
                # 再查区间索引区分，保持原判定完全一致。无冲突时不再逐
                # 秒扫描该格的全部历史区间。
                occupied_by_other = any(
                    other != car.i and t0 <= t <= t1
                    for t0, t1, other in self.res.interval_index.get(cell, ()))
                if occupied_by_other:
                    return self._fail("提交前车辆占用冲突")
        # 任务结束后的待命位置也要与已有未来轨迹相容。否则后提交的
        # “永久停车”会与先提交车辆经过该格的未来时段冲突。
        # 无论回家、就近还是就地待命，commit 后都会登记 home 的无限期
        # park，因此所有模式都必须检查 home 之后的他车未来轨迹。
        if home is not None:
            if not self._park_future_free(home, t_home, car.i):
                return self._fail("停车位置与他车未来轨迹冲突")
        if self.energy_guard:
            # 当前版本没有接入充电站选择、排队和满电离开，因此不能假装
            # 可以在任务途中回充。保守拒绝会跌破 20% 的候选，而不是生成
            # 缺电轨迹后靠“有充电规则”绕过。能量单位为 kWs。
            reserve = self._reserve_ws
            added_work = sum(1 for _t, _c, a, _h in all_occ if a != "wait")
            if car.soc < reserve or car.soc - added_work < reserve:
                return self._fail("电量低于安全储备且未实现回充")
        self.commit(car, all_occ, prev=(car.t, start), me=car.i)
        self._reservation_rev += 1
        self._failed_attempts.clear()
        # 车辆已离开原 home（或本段不回 home）：原车位不再是从 t=0 起的
        # 永久占位。all_occ 已覆盖离开前的真实停留，因此不会释放仍在使用
        # 的时段；其他车只能预约该车实际离开之后的空闲区间。
        if start != home:
            self.res.clear_park(start, car.i)
        car.pos, car.t, car.head = home, t_home, head3
        if old_standby is not None and old_standby != home:
            self.res.clear_park(old_standby, car.i)
            self.standby_cells.pop(car.i, None)
        if near_done:
            self.standby_cells[car.i] = home
        if retired:
            # 车停在回程途中，不再回原停车格：释放旧 home，并在实际终点
            # 保持占用，直到下一单成功离开。
            self.res.clear_park(car.home, car.i)
            self.res.set_park(home, car.i, t_home)
        else:
            # 包括 return_mode=none 和回程失败：车辆实际停在 home/D，必须
            # 持续占位。下一单成功离开后才释放 start；若下一单规划失败，
            # 预约仍保留，不能让其他车以为这里是空位。
            self.res.set_park(home, car.i, t_home)
        self._pos[car.i, 0] = home[0]
        self._pos[car.i, 1] = home[1]
        car.jobs += 1
        self.plan_rows.append(dict(
            agv=car.agv, tid=task.tid, start=t_dep,
            pick=t_arr, finish=finish, home_t=t_home))
        self._active_deadline = previous_deadline
        return True

    def _snapshot(self):
        """保存派单状态，供局部 destroy-and-repair 原子回滚。

        大数组 occ 使用 copy-on-write 思路：快照只在恢复时复制，试验期间
        不做全图深拷贝；车辆分段与计划行采用不可变长度标记，回滚时截断。
        """
        return {
            "occ": {c: bytes(row) for c, row in self.res.occ.items()},
            "park": dict(self.res.park),
            "edges": set(self.res.edges),
            "car_intervals": {k: list(v) for k, v in
                              self.res.car_intervals.items()},
            "plan_len": len(self.plan_rows),
            "plan_rows": [dict(r) for r in self.plan_rows],
            "unserved": list(self.unserved),
            "cars": [(c.pos, c.t, c.head, c.home, c.home_u, c.jobs,
                      c.dist, c.work, c.soc, len(c.segs)) for c in self.cars],
            "car_segs": [list(c.segs) for c in self.cars],
            "pos": self._pos.copy(),
            "tail_cars": dict(self.tail_cars),
            "standby_cells": dict(self.standby_cells),
        }

    def _restore(self, snap):
        self.res.occ = {c: bytearray(row) for c, row in snap["occ"].items()}
        self.res.park = dict(snap["park"])
        self.res.edges = set(snap["edges"])
        self.res.car_intervals = {k: list(v) for k, v in
                                  snap.get("car_intervals", {}).items()}
        self.res.rebuild_index()
        self._reservation_rev += 1
        self._failed_attempts.clear()
        if "plan_rows" in snap:
            self.plan_rows = [dict(r) for r in snap["plan_rows"]]
        else:
            del self.plan_rows[snap["plan_len"]:]
        self.unserved = list(snap["unserved"])
        for c, segs in zip(self.cars, snap.get("car_segs", [])):
            c.segs = list(segs)
        for c, state in zip(self.cars, snap["cars"]):
            (c.pos, c.t, c.head, c.home, c.home_u, c.jobs, c.dist,
             c.work, c.soc, _seg_len) = state
        self._pos[:] = snap["pos"]
        self.tail_cars = dict(snap["tail_cars"])
        self.standby_cells = dict(snap.get("standby_cells", {}))

    def _dispatch_event(self, urgency):
        """事件驱动的空闲车派单（实验性通用模式）。

        每次只允许 car.t <= now 的车接单；now 取最早可分配时刻，而不是把
        未来任务一次性串到同一辆车上。失败任务保留到下一个事件时刻重试，
        所有成功提交仍经过 serve() 的截止与原子冲突闸门。
        """
        pending = sorted(self.tasks, key=urgency)
        unscheduled = list(pending)
        done = 0
        now = 0
        max_events = max(1, len(self.tasks) * 4 + len(self.cars) * 4)

        def next_event_time():
            times = [c.t for c in self.cars if c.t > now]
            # 前瞻只决定能否提前派单，不能限制时钟跳转；否则所有车空闲、
            # 下一批任务尚在前瞻窗口之外时会被误判为“没有下一事件”。
            times += [int(t.arrive) for t in unscheduled if t.arrive > now]
            return min(times) if times else None

        for _event in range(max_events):
            if not unscheduled:
                break
            if self._dispatch_budget_exhausted():
                self._fail("求解墙钟预算耗尽，剩余任务未派单")
                break
            ready = [c for c in self.cars if c.t <= now and c.t < self.horizon]
            if not ready:
                nxt = next_event_time()
                if nxt is None or nxt > self.horizon:
                    break
                now = nxt
                continue
            # 同一事件时刻按优先级完整扫描；每提交一单就从 ready 中移除
            # 该车，但不回到队首重复尝试失败任务。
            hit_any = False
            available_tasks = sorted(
                (t for t in unscheduled
                 if t.arrive <= now
                 or (self.event_lookahead > 0
                     and t.arrive <= now + self.event_lookahead
                     and self._must[t.tid] <= now + self.event_must_window)),
                key=urgency)
            for task in available_tasks:
                if not ready:
                    break
                tu = self._u_free(task)
                # 只有当所有可用车自身的空闲时刻都晚于静态最晚开始时间，
                # 才跳过本轮；now 可能只是事件时钟，空闲车仍可从更早的
                # car.t 出发，不能用 now 代替每辆车的实际可出发时刻。
                if all(c.t > self._must[task.tid] for c in ready):
                    # 乐观下界已来不及，本事件不必再试；但不能永久删除，
                    # 因为其他车辆的 car.t/位置可能更有利，下一事件重试。
                    continue
                quick_limit = self.event_cand or len(ready)
                for pool_round in range(2):
                    if pool_round == 1 and not (
                            self.event_expand and self.event_cand
                            and quick_limit < len(ready)):
                        break
                    limit = len(ready) if pool_round else quick_limit
                    pool = self._candidates(
                        task, limit, True, tu,
                        single_only=(self.single_limit > 0 and self.single_hard),
                        cars=ready)
                    if self.trace_failures and not pool and pool_round == 0:
                        all_pool = self._candidates(task, len(ready), False, tu,
                                                    cars=ready)
                        self.failure_trace.setdefault(task.tid, []).append({
                            "event": now, "ready": len(ready), "pool": 0,
                            "estimated": len(all_pool),
                            "must": self._must[task.tid],
                            "earliest_car_t": min((c.t for c in ready), default=None),
                        })
                    assigned = False
                    for car in pool:
                        # attempt_key 不包含 now：车辆未提交新任务时，serve
                        # 的出发时刻由 car.t 和任务到达决定。
                        attempt_key = (task.tid, car.i, self._reservation_rev,
                                       car.t, car.pos)
                        if attempt_key in self._failed_attempts:
                            continue
                        if self.serve(car, task, tu):
                            done += 1
                            if done % 100 == 0:
                                self.log(f"  事件排程 {done}/{len(self.tasks)}，"
                                         f"now={now}，遗留 {len(unscheduled) - 1}")
                            hit_any = True
                            unscheduled.remove(task)
                            ready = [c for c in ready if c.i != car.i]
                            assigned = True
                            break
                        self._failed_attempts.add(attempt_key)
                    if assigned:
                        break
            nxt = next_event_time()
            if nxt is None:
                break
            if nxt <= now:
                nxt = now + 1
            if nxt > self.horizon:
                break
            now = nxt
        self.allow_late = False
        self.unserved = unscheduled
        return done

    def _dispatch_once(self):
        """截止期驱动的多轮修复；默认绝不提交超时方案。

        第一轮按“优先级 + 最晚必须开始 + 到达”排单。失败任务在后续轮次
        重新评估车辆当前状态和预约，而不是在同一轮末尾无条件延后；每轮
        都重新按紧迫度排序。只有显式设置 allow_late_fallback 才保留旧的
        诊断兜底，正式结果不得使用。
        """
        done = 0
        if self.reserve_tail:
            self._reserve_tail()
        self._urgent_by_u = {}
        if self.urgent_reserve > 0:
            for t in self.tasks:
                # 只预留“到达时间很近且总时限紧”的单，避免把每个普通
                # 未来任务都变成长期锁车指令。
                if t.deadline - t.arrive <= self.urgent_reserve:
                    self._urgent_by_u.setdefault(t.pick, []).append(t)

        def urgency(t):
            if self.priority_boost:
                # 邻域修复轮只在同一到达批次内提前失败单。
                return (t.arrive,
                        0 if t.tid in self.priority_boost else 1,
                        self._must[t.tid], self._priority_rank(t))
            # 与正式冻结版本一致：最晚必须开始时刻优先。
            return (self._must[t.tid], self._priority_rank(t), t.arrive)

        if self.order in ("deadline", "must"):
            pending = sorted(self.tasks,
                             key=lambda t: (self._must[t.tid],
                                            self._priority_rank(t), t.arrive))
        elif self.order == "window":
            # 只把「最晚开始」已进入当前到达时刻附近的任务提前，
            # 其余任务仍按到达批次处理，避免全局未来任务挤占当前运力。
            pending = sorted(
                self.tasks,
                key=lambda t: (t.arrive // self.order_window,
                               self._must[t.tid]))
        elif self.order == "long":
            pending = sorted(self.tasks,
                             key=lambda t: (t.arrive,
                                            -int(self.fD[t.drop][t.pick[0], t.pick[1]]),
                                            self._must[t.tid]))
        elif self.order == "arrive_priority":
            pending = sorted(self.tasks,
                             key=lambda t: (t.arrive, self._priority_rank(t),
                                            self._must[t.tid]))
        else:
            # 滚动到达顺序：先按到达批次，批次内按截止余量与优先级。
            # 不把很远未来的紧急任务一次性提到当前，避免它们占住车辆和
            # 通道；失败任务在修复轮才提升到队首。
            if self.urgent_boost > 0:
                pending = sorted(self.tasks, key=lambda t: (
                    t.arrive,
                    self._must[t.tid] - (
                        self.urgent_boost
                        if t.deadline - t.arrive <= 300 else 0),
                    self._priority_rank(t)))
            else:
                pending = sorted(
                    self.tasks,
                    key=lambda t: (t.arrive, self._must[t.tid],
                                   self._priority_rank(t)))
        if self.batch_lookahead > 0 and self.tasks:
            # 将每个短到达窗口内“最晚必须开始”很近的任务提到该窗口
            # 最前；窗口之外的任务保持原顺序。serve 仍禁止到货前取笼。
            base_arrive = min(t.arrive for t in self.tasks)
            window = max(1, self.batch_lookahead)
            pending.sort(key=lambda t: (
                int((t.arrive - base_arrive) // window),
                0 if t.deadline - t.arrive <= 300 else 1,
                self._must[t.tid] if t.deadline - t.arrive <= 300
                else t.arrive,
                t.arrive))
        if self.window_boost > 0:
            # 只在同一到达批次内部，把可能在 4200 后完成的任务提前；
            # 不跨批次，避免重演全局排序导致的流水紊乱。
            new_pending = []
            i = 0
            while i < len(pending):
                j = i + 1
                while j < len(pending) and pending[j].arrive == pending[i].arrive:
                    j += 1
                group = pending[i:j]
                if (self.window_boost_all and group[0].arrive <= 4200) or (
                        not self.window_boost_all
                        and 4080 <= group[0].arrive <= 4200):
                    # 默认只处理原实现的晚到批次；显式开启 window_boost_all
                    # 后，也覆盖 3840 到达但静态最早 4210 完成的长任务。
                    group.sort(key=lambda t: (
                        0 if t.arrive + self._tmin[t.tid] > 4200 - self.window_boost else 1,
                        self._must[t.tid]))
                new_pending.extend(group)
                i = j
            pending = new_pending
        if self.tail_late_boost > 0:
            # 尾部疏通：只把静态最短完成时间已超过 4200-boost 的任务
            # 提到其到达批次之前的少量位置；不改变截止或强行提交。
            threshold = 4200 - self.tail_late_boost
            late_tasks = {t.tid for t in self.tasks
                          if t.arrive >= 3600
                          and t.arrive + self._tmin[t.tid] > threshold}
            if late_tasks:
                head = [t for t in pending if t.tid in late_tasks]
                rest = [t for t in pending if t.tid not in late_tasks]
                pending = head + rest
        if self.priority_boost:
            # 只在每个到达批次占据的那些序列位置内部重排，不移动该组
            # 之外的任务。这样首批失败单可以插到同批普通单之前，而不会
            # 把过去批次的任务插到未来货流前面。
            positions = {}
            for i, t in enumerate(pending):
                positions.setdefault(t.arrive, []).append(i)
            for arrive, idx in positions.items():
                if not any(pending[i].tid in self.priority_boost for i in idx):
                    continue
                group = [pending[i] for i in idx]
                group.sort(key=lambda t: (
                    0 if t.tid in self.priority_boost else 1,
                    self._must[t.tid], self._priority_rank(t)))
                for i, t in zip(idx, group):
                    pending[i] = t
        if self.dispatch_mode == "event":
            return self._dispatch_event(urgency)
        rounds = 4 if self.allow_late_fallback else 1 + self.repair_rounds
        for rnd in range(rounds):
            done_at_round_start = done
            self.allow_late = bool(self.allow_late_fallback and rnd == rounds - 1)
            left = []
            budget_exhausted = False
            for k, task in enumerate(pending):
                if k > 0 and self._dispatch_budget_exhausted():
                    self._fail("求解墙钟预算耗尽，剩余任务未派单")
                    left.extend(pending[k:])
                    budget_exhausted = True
                    break
                t0 = time.perf_counter()
                attempt_base = len(self.attempt_ms)
                tu = self._u_free(task)
                pool = self._candidates(
                    task, len(self.cars), not self.allow_late, tu,
                    single_only=(self.single_limit > 0 and self.single_hard
                                 and rnd < 3))
                hit = False
                round_before_reasons = (dict(self.fail_reasons)
                                         if self.trace_failures else None)
                # 每台车在同一单里只试一次。serve 失败不会提交预约，
                # 因此重复遍历前一档候选只会做完全相同的无效规划。
                first_reason = None
                for car in pool:
                    if self._dispatch_budget_exhausted():
                        self._fail("候选车尝试达到墙钟上限，本单停止搜索")
                        break
                    attempt_t0 = time.perf_counter()
                    before_reasons = (dict(self.fail_reasons)
                                      if self.trace_failures else None)
                    ok = self.serve(car, task, tu)
                    self.attempt_ms.append((time.perf_counter() - attempt_t0) * 1000)
                    if not ok and first_reason is None and before_reasons is not None:
                        for key, value in self.fail_reasons.items():
                            if value > before_reasons.get(key, 0):
                                first_reason = key
                                break
                    if ok:
                        hit = True
                        if self.trace_failures:
                            self.task_trace[task.tid] = dict(
                                round=rnd, car=car.i, arrive=task.arrive,
                                must=self._must[task.tid], reason=first_reason)
                        break
                self.step_ms.append((time.perf_counter() - t0) * 1000)
                elapsed_ms = self.step_ms[-1]
                if elapsed_ms > 50:
                    self.slow_steps.append({
                        "task": task.tid, "round": rnd,
                        "ms": round(elapsed_ms, 2), "t_arrive": task.arrive,
                        "candidates": len(pool),
                        "attempts": len(self.attempt_ms) - attempt_base,
                        "hit": hit,
                    })
                if hit:
                    done += 1
                else:
                    if self.trace_failures:
                        self.failure_trace.setdefault(task.tid, []).append({
                            "round": rnd, "candidates": len(pool),
                            "attempts": len(self.attempt_ms) - attempt_base,
                            "arrive": task.arrive, "deadline": task.deadline,
                            "must": self._must[task.tid],
                            "first_reason": first_reason,
                            "reasons": {
                                k: v - round_before_reasons.get(k, 0)
                                for k, v in self.fail_reasons.items()
                                if v - round_before_reasons.get(k, 0) > 0
                            } if round_before_reasons is not None else {},
                        })
                    left.append(task)
                if rnd == 0 and (k + 1) % 500 == 0:
                    self.log(f"  排程 {k + 1}/{len(pending)}，已完成 {done}")
            if not left:
                pending = []
                break
            if done == done_at_round_start and not self.allow_late_fallback:
                # 本轮没有任何遗留单成功插入，所有失败候选均未提交，状态
                # 与轮初相同。正式严格模式下继续重试不会产生新解；保留
                # allow_late_fallback 最后一轮，不改变历史诊断兜底语义。
                pending = left
                self.log(f"  第 {rnd + 1} 轮无新增完成，停止重复修复")
                break
            if budget_exhausted or self._dispatch_budget_exhausted():
                pending = left
                self.log(f"  求解预算停止：遗留 {len(left)} 单未完成")
                break
            self.log(f"  第 {rnd + 1} 轮遗留 {len(left)} 单，按紧迫度重排")
            pending = sorted(left, key=urgency)
        self.allow_late = False
        self.unserved = pending
        return done

    def dispatch(self):
        """确定性多起点优先规划；只保留完成单数最多的一次运行。

        重启从初始归位后的同一快照开始，候选扰动只改变车辆优先顺序，
        不改变截止校验或占用约束。时间预算从 prepare 后开始计算。
        """
        if self.restart_rounds == 0 and self.destroy_rounds == 0:
            self.best_restart_seed = 0
            return self._dispatch_once()
        best_snap = None
        best_done = -1
        best_seed = 0
        best_unserved = []
        attempted = max(1, self.restart_rounds + 1 + self.destroy_rounds)
        for seed in range(attempted):
            if (seed > 0 and self.restart_time_s > 0
                    and time.perf_counter() - self._run_started
                    > self.restart_time_s):
                break
            if seed > 0:
                self._restore(self._initial_snapshot)
            if seed > self.restart_rounds:
                # 邻域轮：把上一最优解中的未完成单在各自到达批次内提前。
                self.priority_boost = {t.tid for t in best_unserved}
                self.restart_seed = 0
            else:
                self.priority_boost = set()
                self.restart_seed = seed
            done = self._dispatch_once()
            if done > best_done:
                best_done = done
                best_seed = seed
                best_snap = self._snapshot()
                best_unserved = list(self.unserved)
            if done == len(self.tasks):
                break
        if best_snap is not None:
            self._restore(best_snap)
        self.unserved = list(best_unserved)
        self.restart_seed = best_seed
        self.best_restart_seed = best_seed
        return best_done
