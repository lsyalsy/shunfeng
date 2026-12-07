# -*- coding: utf-8 -*-
"""
events.py —— 动态事件层：临时封路、车辆中途增减、外部日志接入

三类事件都用同一套时间语义：事件从 t_from 生效，到 t_to 结束（t_to=None 表示永久）。

CSV 格式（三种事件可写在同一个文件里，用「类型」列区分）：

    类型,起点时刻,终点时刻,目标,参数1,参数2
    封路,1200,1800,"150,80",
    封路,1200,1800,"151,80",
    增车,900,,V901,全向,"20,20"
    减车,2000,,V017,,

    · 封路：目标 = "x,y"
    · 增车：目标 = 车辆编号，参数1 = 车型，参数2 = "x,y"
    · 减车：目标 = 车辆编号

真实设备日志（另一种文件，供核对/校准，不参与调度）：

    AGV编号,时刻,横坐标,纵坐标,动作
    V001,0,9,4,start
    V001,1,10,4,move
    ...
"""
from __future__ import annotations

import csv
from dataclasses import dataclass, field


@dataclass
class Closure:
    cells: set[tuple[int, int]]
    t_from: int
    t_to: int | None = None

    def active(self, t: int) -> bool:
        return t >= self.t_from and (self.t_to is None or t <= self.t_to)


@dataclass
class FleetChange:
    t: int
    action: str            # "add" / "remove"
    agv_id: str
    kind: str = "全向"
    pos: tuple[int, int] | None = None


@dataclass
class Events:
    closures: list[Closure] = field(default_factory=list)
    fleet: list[FleetChange] = field(default_factory=list)
    # 便于快速查询：格 -> 生效区间
    _by_cell: dict[tuple[int, int], list[tuple[int, int | None]]] = field(default_factory=dict)

    def build_index(self):
        self._by_cell.clear()
        for c in self.closures:
            for cell in c.cells:
                self._by_cell.setdefault(cell, []).append((c.t_from, c.t_to))

    def blocked_at(self, cell, t: int) -> bool:
        for (a, b) in self._by_cell.get(cell, ()):
            if t >= a and (b is None or t <= b):
                return True
        return False

    def fleet_at(self, t: int) -> list[FleetChange]:
        return [f for f in self.fleet if f.t == t]


def _coord(s: str):
    s = (s or "").strip().strip('"')
    if not s:
        return None
    a, b = s.replace(";", ",").split(",")[:2]
    return (int(float(a)), int(float(b)))


def load_events(path: str) -> Events:
    ev = Events()
    if not path:
        return ev
    with open(path, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            kind = (r.get("类型") or "").strip()
            t0 = int(float(r.get("起点时刻") or 0))
            t1raw = (r.get("终点时刻") or "").strip()
            t1 = int(float(t1raw)) if t1raw else None
            target = (r.get("目标") or "").strip()
            p1 = (r.get("参数1") or "").strip()
            p2 = (r.get("参数2") or "").strip()

            if kind == "封路":
                cell = _coord(target)
                if cell:
                    ev.closures.append(Closure({cell}, t0, t1))
            elif kind == "增车":
                ev.fleet.append(FleetChange(t0, "add", target, p1 or "全向", _coord(p2)))
            elif kind == "减车":
                ev.fleet.append(FleetChange(t0, "remove", target))
    ev.build_index()
    return ev


def load_device_log(path: str) -> dict[str, list[tuple[int, int, int, str]]]:
    """读真实设备日志：返回 {车辆编号: [(t, x, y, 动作)]}"""
    out: dict[str, list] = {}
    with open(path, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            v = r["AGV编号"]
            out.setdefault(v, []).append(
                (int(float(r["时刻"])), int(float(r["横坐标"])),
                 int(float(r["纵坐标"])), (r.get("动作") or "").strip())
            )
    for v in out:
        out[v].sort()
    return out


def compare_log(plan_trace: dict[str, list[tuple[int, tuple[int, int], str]]],
                device: dict[str, list[tuple[int, int, int, str]]]):
    """把计划轨迹与真实日志对齐，统计位置偏差与到点差异。"""
    report = []
    for v, dev in device.items():
        plan = plan_trace.get(v)
        if not plan:
            report.append(dict(车辆=v, 状态="计划中没有这辆车", 抽样点=len(dev)))
            continue
        pmap = {}
        for (t, pos, _k) in plan:
            pmap[t] = pos
        common = [t for (t, x, y, a) in dev if t in pmap]
        if not common:
            report.append(dict(车辆=v, 状态="时间轴不重叠", 抽样点=len(dev)))
            continue
        diffs = []
        for (t, x, y, a) in dev:
            if t in pmap:
                px, py = pmap[t]
                diffs.append(abs(px - x) + abs(py - y))
        report.append(dict(车辆=v, 状态="可比对", 抽样点=len(common),
                           平均偏差=sum(diffs) / len(diffs) if diffs else 0,
                           最大偏差=max(diffs) if diffs else 0,
                           完全一致=sum(1 for d in diffs if d == 0)))
    return report
