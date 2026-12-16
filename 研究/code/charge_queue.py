# -*- coding: utf-8 -*-
"""充电站 FIFO 状态机；只管理秩序，不负责全局路径规划。

时间 t 表示第 t 秒动作执行后的状态。调用方必须保证车辆已经到达相应
队列格，并且所有移动满足逐秒占用和对向边约束。状态机本身不瞬移车辆。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from charging import ChargingBay


class QueueError(ValueError):
    pass


@dataclass
class QueueVehicle:
    vehicle: str
    soc: float
    join_t: int
    order: int
    slot: int = 1                 # 0=充电位，1=队首，2=队尾
    charging: bool = False
    full: bool = False
    done: bool = False


class StationQueue:
    """一站两车的严格 FIFO；同秒申请按 (join_t, vehicle) 排序。"""

    def __init__(self, bay: ChargingBay, capacity: int | None = None):
        self.bay = bay
        self.capacity = max(1, capacity or (len(bay.waits) + 1))
        self.vehicles: dict[str, QueueVehicle] = {}
        self.order: list[str] = []
        self.active: str | None = None

    def join(self, vehicle: str, soc: float, t: int) -> QueueVehicle:
        if vehicle in self.vehicles:
            raise QueueError(f"{vehicle} 已在 {self.bay.station} 队列中")
        active = [v for v in self.vehicles.values() if not v.done]
        if len(active) >= self.capacity:
            raise QueueError(f"{self.bay.station} 队列已满")
        # 充电位上的车不计入等待格，但仍计入上面的全站容量。先检查再插入，
        # 避免自定义 capacity 大于显式等待格时 _reorder_waiting 抛错后留下
        # 半辆已登记车辆，导致后续 join 误报“已在队列”。
        waiting = [v for v in active if not v.charging]
        if len(waiting) >= len(self.bay.waits):
            raise QueueError(f"{self.bay.station} 等待格已满")
        # 同秒到站按车辆编号；不同秒按真实到站时刻。order 仅作稳定键。
        entry = QueueVehicle(vehicle, soc, t, len(self.order), slot=min(2, self.capacity - 1))
        old_slots = {vid: v.slot for vid, v in self.vehicles.items()}
        self.vehicles[vehicle] = entry
        self.order.append(vehicle)
        try:
            self._reorder_waiting()
        except Exception:
            self.vehicles.pop(vehicle, None)
            self.order.pop()
            for vid, slot in old_slots.items():
                self.vehicles[vid].slot = slot
            raise
        return entry

    def _reorder_waiting(self):
        waiting = sorted((v for v in self.vehicles.values()
                          if not v.done and not v.charging),
                         key=lambda v: (v.join_t, v.vehicle))
        for index, entry in enumerate(waiting, 1):
            entry.slot = index
            if index > len(self.bay.waits):
                raise QueueError(f"{self.bay.station} 等待车辆超出显式队列格")

    def can_start(self, vehicle: str, t: int) -> bool:
        entry = self.vehicles[vehicle]
        if entry.done or entry.full or entry.charging:
            return False
        if entry.slot != 1 or self.active is not None:
            return False
        waiting = [v for v in self.vehicles.values()
                   if not v.done and not v.charging and v.join_t <= t]
        first = min(waiting, key=lambda v: (v.join_t, v.vehicle))
        return first.vehicle == vehicle

    def start(self, vehicle: str, t: int):
        if not self.can_start(vehicle, t):
            raise QueueError(f"{vehicle} 不能在 t={t} 跳过 {self.bay.station} 队列")
        entry = self.vehicles[vehicle]
        entry.charging = True
        entry.slot = 0
        self.active = vehicle
        return {"event": "charge_start", "station": self.bay.station,
                "vehicle": vehicle, "t": t}

    def add_energy(self, vehicle: str, amount: float, capacity: float):
        entry = self.vehicles[vehicle]
        if not entry.charging:
            raise QueueError(f"{vehicle} 未在充电")
        entry.soc = min(capacity, entry.soc + amount)
        if entry.soc >= capacity - 1e-9:
            entry.full = True

    def finish(self, vehicle: str, t: int):
        entry = self.vehicles[vehicle]
        if not entry.charging or not entry.full:
            raise QueueError(f"{vehicle} 未满电，不能离开 {self.bay.station}")
        entry.charging = False
        entry.done = True
        if self.active == vehicle:
            self.active = None
        self._reorder_waiting()
        return {"event": "charge_leave", "station": self.bay.station,
                "vehicle": vehicle, "t": t}

    def advance_waiting(self):
        """充电车离开后，将队首车标记到充电位入口；实际移动由规划器完成。"""
        if self.active is not None:
            return []
        events = []
        for entry in sorted((v for v in self.vehicles.values()
                             if not v.done and not v.charging),
                            key=lambda v: v.slot):
            target_slot = entry.slot - 1
            if target_slot >= 1:
                entry.slot = target_slot
                events.append({"event": "queue_advance",
                               "station": self.bay.station,
                               "vehicle": entry.vehicle, "slot": target_slot})
            break
        return events
