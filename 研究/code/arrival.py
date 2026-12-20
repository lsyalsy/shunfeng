"""按仿真时钟发布任务。事件源持有完整输入，求解器只接收当前已发布事件。"""
from __future__ import annotations

from collections import defaultdict
import math
import time
import numpy as np
from statistics import median

from planner import Planner


DEFAULTS = dict(cycle_weight=1.0, urgent_wait_empty=120, urgent_wait_slack=300.0,
                spacetime_fallback=True, sipp_weight=2.0, sipp_time_ms=0,
                sipp_max_states=2000, sipp_attempt_states=1000, sipp_task_states=2000,
                single_order_limit=300, order="arrive_must", reserve_tail=False,
                parking="density", single_deadline_order=True, home_near_fallback=True)


def map_quota(points, n):
    """按公开上料点间距识别孤立点，每个孤立点留一台，其余在密集区均分。"""
    points = sorted(set(points))
    nearest = {p: min((abs(p[0] - q[0]) + abs(p[1] - q[1])
                       for q in points if q != p), default=0) for p in points}
    threshold = 2 * median(nearest.values())
    isolated = {u for u in points if nearest[u] > threshold} if n >= len(points) else set()
    dense = [u for u in points if u not in isolated]
    left = n - len(isolated)
    need = dict.fromkeys(sorted(isolated), 1)
    for i, u in enumerate(dense):
        need[u] = ((i + 1) * left + len(dense) // 2) // len(dense) - (
            i * left + len(dense) // 2) // len(dense)
    return need, isolated


class ArrivalPlanner(Planner):
    def __init__(self, scene, grid, cars, *, horizon=4800, log=print, **opts):
        unsupported = set(opts) - set(DEFAULTS)
        if unsupported:
            raise ValueError(f"逐批模式不支持以下离线参数：{sorted(unsupported)}")
        config = DEFAULTS | opts
        if config["parking"] not in ("map", "density") or config["reserve_tail"]:
            raise ValueError("逐批模式仅使用地图布车，禁止提前预留尾批")
        super().__init__(scene, grid, cars, [], horizon=horizon, log=log, **config)
        self.events = []
        self.match_times = []
        self._seen = set()
        self._missed = []
        self._prepared = False
        self.pending = []
        self.observed = []
        self.last_tick = -1
        self.max_hold = int(min(self.rt["取笼耗时(秒)"].values()))
        self.flush_by = horizon
        self.fragmented = False
        self.recent_gaps = []
        self._auction = None

    def prepare(self):
        if self._prepared:
            raise RuntimeError("禁止重复初始化")
        if not self.Ucells or not self.sc.dpoints:
            raise ValueError("缺少上料点或下料点")
        if self.energy_guard and not self.sc.charge_bays:
            raise ValueError("缺少可用充电位，请检查地图和等候格，禁止静默拒绝全部任务")
        # 只预处理公开地图点位。没有未来 U-D 对应关系、任务密度或批次时间。
        points = sorted(self.Ucells)
        if self.g.use_numba:
            try:
                from fast_kernels import auction
                auction(np.zeros((2, 2), dtype=np.int64), 4)
                self._auction = auction
            except ImportError:
                pass
        n = len(self.cars)
        def quota(i):
            return (n * i + len(points) // 2) // len(points)
        need = {u: quota(i + 1) - quota(i) for i, u in enumerate(points)}
        if self.parking_mode == "density":
            need, self._long_homes = map_quota(points, n)
        if any(car.soc < self._reserve_ws for car in self.cars):
            # 已有低电车辆排队时，保留初态车位，避免全车队归位占用站口。
            self.parking = {car.pos for car in self.cars}
            for car in self.cars:
                car.home = car.pos
                car.home_u = min(points, key=lambda u: abs(u[0] - car.pos[0])
                                 + abs(u[1] - car.pos[1]))
        else:
            # 避开靠近下料区的出车方向。
            def side(u):
                local = sorted(self.sc.dpoints.values(), key=lambda p: (abs(u[0]-p[0])+abs(u[1]-p[1]), p))
                return 1 if median(p[0] for p in local[:math.isqrt(len(local))]) > u[0] else -1
            self._place_cars(need, {u: side(u) for u in points})
        self._park = frozenset(self.parking)
        self.fU = {u: self.g.field(u) for u in points}
        self.fD = {d: self.g.field(d) for d in sorted(set(self.sc.dpoints.values()))}
        self._reposition()
        self._initial_charge_pass()
        self._prepared = True

    def dispatch(self):
        raise RuntimeError("逐批模式应由事件源调用 release")

    def _match(self, batch):
        """同秒任务竞价，分配首选车。未匹配或实路失败仍扫描其余车辆。"""
        if len(batch) < 2:
            return {}
        jobs = sorted(batch, key=lambda t: (t.deadline, t.tid))
        x, y = self._pos.T
        ready = np.array([max(c.t, self.decision_time) for c in self.cars])
        # 往返通常需在取、放两端各调转一次方向。
        turn = np.array([2*self.rt["旋转耗时(秒)"]["差速"] if c.kind == "diff" else 0
                         for c in self.cars])
        homes = [c.home_u for c in self.cars]
        cost = []
        for t in jobs:
            empty = self.fU[t.pick][x, y].astype(np.int64)
            back = self.fD[t.drop][x, y].astype(np.int64)
            eta = ready + empty + turn + self._tmin[t.tid]
            reserve = np.array([h in self._long_homes and h != t.pick for h in homes])
            # 等权最小化放笼时刻和回到待命位时刻。静态估计仅作排序。
            returned = eta + back + turn
            excess = (np.maximum(0, eta - self.decision_time - self.single_order_limit)
                      if self.single_order_limit else 0)
            cost.append(eta + returned + excess + (eta > t.deadline) * self.horizon
                        + reserve * self.horizon)
        budget = min(len(jobs) * len(homes), 8192)
        if self._auction is not None:
            winners = self._auction(np.asarray(cost, dtype=np.int64), budget)
            return {jobs[j].tid: i for i, j in enumerate(winners) if j >= 0}
        prices = np.zeros(len(homes), dtype=np.int64)
        owner = {}
        queue = list(reversed(range(len(jobs))))
        # 竞价仅给出首选车，限制拥堵时反复加价的工作量，未中标任务仍走候选搜索。
        for _ in range(budget):
            if not queue or len(owner) == len(homes):
                break
            j = queue.pop()
            bids = cost[j] + prices
            i = int(bids.argmin())
            best = bids[i]
            bids[i] = np.iinfo(np.int64).max
            if len(homes) > 1:
                prices[i] += bids.min() - best + 1
            if i in owner:
                queue.append(owner[i])
            owner[i] = j
        return {jobs[j].tid: i for i, j in owner.items()}

    def release(self, now, batch):
        return self.observe(now, batch, immediate=True)

    def observe(self, now, batch, *, immediate=False):
        """逐秒接收，首个空闲秒合并派单，紧急单及等待上限触发提前派单。"""
        batch = list(batch)
        if (not self._prepared or (immediate and not batch) or not 0 <= now <= self.horizon
                or now <= self.last_tick):
            raise ValueError("批次为空、未初始化或仿真时钟非法")
        if any(math.ceil(t.arrive) != now for t in batch):
            raise ValueError("只允许在到达后的首个整数秒发布任务")
        ids = {t.tid for t in batch}
        if len(ids) != len(batch) or self._seen.intersection(ids):
            raise ValueError("重复发布任务")
        self._seen.update(ids)
        self.last_tick = now
        if batch:
            # 冷启动时小批留出一秒观察，之后用最近一个取笼周期数量的样本
            # 区分连续来单和稀疏来单，不读取下一批发布时间。
            if not self.observed:
                self.fragmented = len(batch) ** 2 < len(self.cars)
            else:
                gap = now - self.observed[-1]["time"]
                self.recent_gaps.append(gap)
                self.recent_gaps = self.recent_gaps[-max(1, self.max_hold):]
                self.fragmented = min(gap, median(self.recent_gaps)) < self.max_hold
            self.observed.append(dict(time=now, count=len(batch)))
            self.pending.extend(batch)
            ready = np.array([max(now, c.t) for c in self.cars])
            x, y = self._pos.T
            for t in batch:
                lower = self.max_hold + self.rt["放笼耗时(秒)"] + int(self.fD[t.drop][t.pick])
                earliest = int((ready + self.fU[t.pick][x, y]).min())
                self.flush_by = min(self.flush_by, now + self.max_hold,
                                    now + math.floor(t.deadline - lower) - earliest - self.max_hold)
        if not self.pending or (self.fragmented and batch and not immediate and now < self.flush_by):
            return 0
        batch = sorted(self.pending, key=lambda t: t.tid)
        self.pending = []
        self.flush_by = self.horizon
        ids = {t.tid for t in batch}
        self.decision_time = now
        self.tasks = batch
        handling = min(self.rt["取笼耗时(秒)"].values()) + self.rt["放笼耗时(秒)"]
        wait = median(max(0, c.t - now) for c in self.cars)
        for t in batch:
            duration = int(handling) + int(self.fD[t.drop][t.pick])
            self._tmin[t.tid] = duration
            self._official_must[t.tid] = t.deadline - duration
            bound = min(t.deadline, now + self.single_order_limit) if (
                self.single_deadline_order and self.single_order_limit) else t.deadline
            self._must[t.tid] = bound - duration
        # 典型排队时间超过一单服务时间时，先保紧单，其余短作业优先。
        if wait > median(self._tmin[t.tid] for t in batch):
            for t in batch:
                if self._official_must[t.tid] > now + wait:
                    self._must[t.tid] = now + wait + self._tmin[t.tid]
        start = time.perf_counter()
        self.preferred = self._match(batch)
        self.match_times.append((time.perf_counter()-start)*1000)
        before = len(self.plan_rows)
        done = self._dispatch_once(incremental=True)
        assigned = self.plan_rows[before:]
        if any(row["tid"] not in ids or row["start"] < now for row in assigned):
            raise RuntimeError("计划越过发布时刻")
        self._missed.extend(self.unserved)
        self.unserved = list(self._missed)
        self.events.append(dict(time=now, released=len(batch), assigned=done,
                                oldest=min(math.ceil(t.arrive) for t in batch),
                                first_start=min((r["start"] for r in assigned), default=None)))
        return done


def event_source(tasks, planner):
    """隔离输入。队列只按发布时间分桶，调度器不能查看队列或未来批次。"""
    schedule = defaultdict(list)
    for task in tasks:
        at = math.ceil(task.arrive)
        if not 0 <= at <= planner.horizon:
            raise ValueError(f"{task.tid} 到达时刻超出仿真范围")
        schedule[at].append(task)

    def advance(t):
        planner.observe(t, schedule.pop(t, ()))
    return advance
