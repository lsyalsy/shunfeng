"""按仿真时钟发布任务。事件源持有完整输入，求解器只接收当前已发布事件。"""
from __future__ import annotations

from collections import defaultdict
import math
from statistics import median

from planner import Planner


DEFAULTS = dict(cycle_weight=2.0, urgent_wait_empty=120, urgent_wait_slack=300.0,
                spacetime_fallback=True, sipp_weight=2.0, sipp_time_ms=0,
                sipp_max_states=2000, sipp_attempt_states=1000, sipp_task_states=2000,
                single_order_limit=300, order="arrive_must", reserve_tail=False,
                parking="map", single_deadline_order=True)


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
        self._seen = set()
        self._missed = []
        self._prepared = False

    def prepare(self):
        if self._prepared:
            raise RuntimeError("禁止重复初始化")
        if not self.Ucells or not self.sc.dpoints:
            raise ValueError("缺少上料点或下料点")
        if self.energy_guard and not self.sc.charge_bays:
            raise ValueError("缺少可用充电位，请检查地图和等候格，禁止静默拒绝全部任务")
        # 只预处理公开地图点位。没有未来 U-D 对应关系、任务密度或批次时间。
        points = sorted(self.Ucells)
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
            self._place_cars(need, {u: 1 for u in points})
        self._park = frozenset(self.parking)
        self.fU = {u: self.g.field(u) for u in points}
        self.fD = {d: self.g.field(d) for d in sorted(set(self.sc.dpoints.values()))}
        self._reposition()
        self._initial_charge_pass()
        self._prepared = True

    def dispatch(self):
        raise RuntimeError("逐批模式应由事件源调用 release")

    def release(self, now, batch):
        batch = list(batch)
        if (not self._prepared or not batch or not 0 <= now <= self.horizon
                or self.events and now <= self.decision_time):
            raise ValueError("批次为空、未初始化或仿真时钟非法")
        if any(math.ceil(t.arrive) != now for t in batch):
            raise ValueError("只允许在到达后的首个整数秒发布任务")
        ids = {t.tid for t in batch}
        if len(ids) != len(batch) or self._seen.intersection(ids):
            raise ValueError("重复发布任务")
        self._seen.update(ids)
        self.decision_time = now
        self.tasks = batch
        handling = min(self.rt["取笼耗时(秒)"].values()) + self.rt["放笼耗时(秒)"]
        for t in batch:
            duration = int(handling) + int(self.fD[t.drop][t.pick])
            self._tmin[t.tid] = duration
            self._official_must[t.tid] = t.deadline - duration
            bound = min(t.deadline, now + self.single_order_limit) if (
                self.single_deadline_order and self.single_order_limit) else t.deadline
            self._must[t.tid] = bound - duration
        before = len(self.plan_rows)
        done = self._dispatch_once(incremental=True)
        assigned = self.plan_rows[before:]
        if any(row["tid"] not in ids or row["start"] < now for row in assigned):
            raise RuntimeError("计划越过发布时刻")
        self._missed.extend(self.unserved)
        self.unserved = list(self._missed)
        self.events.append(dict(time=now, released=len(batch), assigned=done,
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
        batch = schedule.pop(t, None)
        if batch:
            planner.release(t, batch)
    return advance
