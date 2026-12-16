# -*- coding: utf-8 -*-
"""混合电量充电场景的最小可执行规划器。

优先保证合法与可审计：车辆按站 FIFO，沿现有 Grid/Reservation 前往队列
和充电位，充电至满电后退出。它不承担数千个搬运任务的全局分派；任务
协同由 Planner 在后续接入。失败必须显式抛出，不输出缺电路线。
"""
from __future__ import annotations

from dataclasses import dataclass

from core import Car, Grid, Reservation


class ChargePlanningError(RuntimeError):
    pass


@dataclass
class ChargePlan:
    vehicle: str
    bay: str
    start: int
    full: int
    leave: int
    occ: list


def charge_seconds_to_full(soc_ws: float, capacity_ws: float = 14400.0,
                           rate_ws: float = 8.0) -> int:
    if rate_ws <= 0:
        raise ChargePlanningError("充电功率必须为正")
    return max(0, int((capacity_ws - soc_ws + rate_ws - 1e-9) // rate_ws))


class ChargeScene:
    """无任务分配的充电场景；所有车辆共享一张逐秒预约表。"""

    def __init__(self, nx: int, ny: int, blocked, horizon: int = 3600):
        self.grid = Grid(nx, ny, blocked)
        self.res = Reservation(horizon=horizon)
        self.horizon = horizon
        self.cars: dict[str, Car] = {}

    def add_car(self, index: int, vid: str, kind: str, head: int,
                pos, soc_ws: float):
        car = Car(index, vid, kind, head, pos, soc_ws)
        self.cars[vid] = car
        self.res.set_park(pos, car.i, 0)
        car.occupy(0, 0, pos, "start", head)
        return car

    def wait_until(self, car: Car, t: int):
        if t < car.t:
            raise ChargePlanningError(f"{car.agv} 不能回到过去：{car.t} -> {t}")
        if t == car.t:
            return []
        occ = [(s, car.pos, "wait", car.head) for s in range(car.t + 1, t + 1)]
        self._commit(car, occ)
        return occ

    def _commit(self, car: Car, occ):
        # 与 Planner 相同的提交前硬检查；避免充电场景绕过冲突闸门。
        for t, cell, _act, _head in occ:
            if not (0 <= t <= self.horizon):
                raise ChargePlanningError(f"{car.agv} 超出仿真时长")
            if self.res.blocked(cell, t, car.i):
                raise ChargePlanningError(
                    f"{car.agv} t={t} 路径占用冲突 {cell}")
        self.res.add([(t, c) for t, c, _, _ in occ],
                     prev=(car.t, car.pos), me=car.i)
        for t, cell, act, head in occ:
            car.occupy(t, t, cell, act, head)
            if act in ("move", "turn", "pick", "drop"):
                car.soc -= 1
        if occ:
            car.t = occ[-1][0]
            car.pos = occ[-1][1]
            car.head = occ[-1][3]

    def move_path(self, car: Car, path, max_wait: int = 120):
        """沿给定相邻坐标路径逐秒提交；等待/转向规则由调用方路径给出。

        这里使用与 Grid.path 相同的全向车移动语义；专项低电车均为全向。
        """
        occ = []
        t = car.t
        head = car.head
        cur = car.pos
        for nxt in path[1:]:
            delta = (nxt[0] - cur[0], nxt[1] - cur[1])
            if abs(delta[0]) + abs(delta[1]) != 1:
                raise ChargePlanningError(f"{car.agv} 非法移动 {cur}->{nxt}")
            nd = {(0, -1): 0, (1, 0): 1, (0, 1): 2, (-1, 0): 3}[delta]
            te = t + 1
            # 简单安全等待：目标格被占时逐秒等待；对向边由 res.edges 检查。
            while self.res.blocked(nxt, te, car.i) or (cur, nxt, te - 1) in self.res.edges:
                if te - t > max_wait:
                    raise ChargePlanningError(f"{car.agv} 等待 {nxt} 超时")
                occ.append((te, cur, "wait", head))
                te += 1
            occ.append((te, nxt, "move", nd))
            t, cur, head = te, nxt, nd
        self._commit(car, occ)
        return occ

    def charge_to_full(self, car: Car):
        seconds = charge_seconds_to_full(car.soc)
        if car.t + seconds > self.horizon:
            raise ChargePlanningError(f"{car.agv} 充电超出 horizon")
        occ = [(t, car.pos, "charge", car.head)
               for t in range(car.t + 1, car.t + seconds + 1)]
        # _commit 对 charge 不扣工作电量，另加充电能量。
        before = car.soc
        self._commit(car, occ)
        car.soc = min(14400.0, before + seconds * 8.0)
        return seconds
