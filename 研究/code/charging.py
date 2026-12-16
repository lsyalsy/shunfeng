# -*- coding: utf-8 -*-
"""充电站、等待队列和充电轨迹的共享规则。

本模块不依赖 Planner，既能被规划器使用，也能被独立校验器导入。坐标沿用
官方地图：(x=横坐标, y=纵坐标)，内部栅格索引在需要时再转换。
"""
from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

Coord = tuple[int, int]


@dataclass(frozen=True)
class ChargingBay:
    station: str
    charger: Coord
    waits: tuple[Coord, ...]
    exits: tuple[Coord, ...] = ()

    @property
    def queue_capacity(self) -> int:
        return len(self.waits)


@dataclass
class ChargeReceipt:
    station: str
    vehicle: str
    arrive_queue_t: int | None = None
    join_order: int | None = None
    reach_queue_front_t: int | None = None
    charge_start_t: int | None = None
    charge_end_t: int | None = None
    full_t: int | None = None
    leave_t: int | None = None
    exit_cell: Coord | None = None
    soc_start: float | None = None
    soc_end: float | None = None
    metadata: dict = field(default_factory=dict)


def vehicle_sort_key(vehicle: str):
    """AGV 编号的自然排序：AGV2 在 AGV10 前，纯数字也按数值比较。"""
    text = str(vehicle).strip()
    parts = re.split(r"(\d+)", text)
    return tuple((0, int(part)) if part.isdigit() else (1, part)
                 for part in parts if part != "")


def load_charging_bays(map_path: str | Path,
                       station_csv: str | Path | None = None) -> dict[str, ChargingBay]:
    """读取地图充电位/等待格；专项 CSV 可补充队尾和退出坐标。

    正式地图的等待格对象使用“所属充电位”和单个横纵坐标；赛题二地图使用
    “充电位”和“按次序坐标”。两种格式都规范化为有序 waits。
    """
    raw = json.loads(Path(map_path).read_text(encoding="utf-8-sig"))
    chargers = {}
    for obj in raw.get("充电位", []):
        cid = str(obj.get("编号") or obj.get("站点") or "")
        if cid:
            chargers[cid] = (int(obj["横坐标"]), int(obj["纵坐标"]))
    waits: dict[str, list[Coord]] = {cid: [] for cid in chargers}
    for obj in raw.get("等候格", []):
        cid = str(obj.get("所属充电位") or obj.get("充电位") or "")
        if cid not in chargers:
            continue
        if "按次序坐标" in obj:
            coords = [(int(x), int(y)) for x, y in obj["按次序坐标"]]
        else:
            coords = [(int(obj["横坐标"]), int(obj["纵坐标"]))]
        waits[cid].extend(coords)

    exits: dict[str, list[Coord]] = {cid: [] for cid in chargers}
    if station_csv:
        with open(station_csv, encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                cid = str(row.get("站点") or row.get("充电位") or "")
                if cid not in chargers:
                    continue
                # CSV 明确给出队首/队尾时，以其顺序为准，避免地图对象
                # 枚举顺序与队列次序不一致。
                queue = []
                for prefix in ("队首", "队尾"):
                    x, y = row.get(prefix + "x"), row.get(prefix + "y")
                    if x not in (None, "") and y not in (None, ""):
                        cell = (int(x), int(y))
                        if cell not in queue:
                            queue.append(cell)
                if queue:
                    waits[cid] = queue
                for prefix in ("先车退出", "后车退出"):
                    x, y = row.get(prefix + "x"), row.get(prefix + "y")
                    if x not in (None, "") and y not in (None, ""):
                        exits[cid].append((int(x), int(y)))
    return {cid: ChargingBay(cid, cell, tuple(waits[cid]), tuple(exits[cid]))
            for cid, cell in chargers.items()}


def validate_charging_layout(raw_map: dict,
                             bays: dict[str, ChargingBay]) -> list[str]:
    """检查站点编号、等候格归属和跨站几何歧义。

    ``load_charging_bays`` 的兼容读取会跳过未知站点的等候格；独立审计不能
    因此把“无法归属”误当成“没有等候格”。本函数只报告可由原始地图直接
    证明的配置错误，不判断运行时预约容量或道路是否动态可用。
    """
    errors = []
    charger_ids = set()
    charger_cells: dict[Coord, str] = {}
    for index, obj in enumerate(raw_map.get("充电位", []), 2):
        cid = str(obj.get("编号") or obj.get("站点") or "").strip()
        if not cid:
            errors.append(f"[charger_station_invalid] 充电位第 {index} 行缺编号")
            continue
        if cid in charger_ids:
            errors.append(f"[charger_station_duplicate] {cid} 编号重复")
        charger_ids.add(cid)
        cell = (int(obj["横坐标"]), int(obj["纵坐标"]))
        if cell in charger_cells and charger_cells[cell] != cid:
            errors.append(f"[charger_station_duplicate] {cell} 同时属于 "
                          f"{charger_cells[cell]} 与 {cid}")
        charger_cells[cell] = cid

    wait_owner: dict[Coord, tuple[str, int]] = {}
    for index, obj in enumerate(raw_map.get("等候格", []), 2):
        cid = str(obj.get("所属充电位") or obj.get("充电位") or "").strip()
        if cid not in bays:
            errors.append(f"[wait_station_unknown] 等候格第 {index} 行 "
                          f"归属未知充电位 {cid!r}")
            continue
        if "按次序坐标" in obj:
            coords = [(int(x), int(y)) for x, y in obj["按次序坐标"]]
        else:
            coords = [(int(obj["横坐标"]), int(obj["纵坐标"]))]
        for order, cell in enumerate(coords, 1):
            if cell == bays[cid].charger:
                errors.append(f"[wait_charger_overlap] {cid} 等候格 {cell} "
                              f"与充电位相同（对象第 {index} 行/次序 {order}）")
            if cell in charger_cells and charger_cells[cell] != cid:
                errors.append(f"[wait_charger_overlap] {cid} 等候格 {cell} "
                              f"也是 {charger_cells[cell]} 的充电位")
            if cell in wait_owner:
                other, other_index = wait_owner[cell]
                errors.append(f"[wait_cell_ambiguous] {cell} 同时属于 {other}"
                              f"（对象第 {other_index} 行）与 {cid}"
                              f"（对象第 {index} 行/次序 {order}）")
            else:
                wait_owner[cell] = (cid, index)

    for cid, bay in bays.items():
        local = set()
        for cell in bay.exits:
            if cell == bay.charger or cell in bay.waits:
                errors.append(f"[exit_cell_ambiguous] {cid} 退出格 {cell} "
                              "与本站充电位/等候格重合")
            if cell in local:
                errors.append(f"[exit_cell_duplicate] {cid} 退出格 {cell} 重复")
            local.add(cell)
    return errors


def load_charge_receipts(path: str | Path) -> list[ChargeReceipt]:
    """读取公开充电回执；规划器内部事件不是唯一证据来源。"""
    receipts = []
    with open(path, encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            def integer(key):
                value = (row.get(key) or "").strip()
                return int(float(value)) if value else None

            def coord(prefix):
                x, y = row.get(prefix + "x"), row.get(prefix + "y")
                return (int(x), int(y)) if x not in (None, "") and y not in (None, "") else None

            receipts.append(ChargeReceipt(
                station=row["station"], vehicle=row["vehicle"],
                arrive_queue_t=integer("arrive_queue_t"),
                join_order=integer("join_order"),
                reach_queue_front_t=integer("reach_queue_front_t"),
                charge_start_t=integer("charge_start_t"),
                charge_end_t=integer("charge_end_t"),
                full_t=integer("full_t"), leave_t=integer("leave_t"),
                exit_cell=coord("exit_"),
                soc_start=(float(row["soc_start"]) if row.get("soc_start") else None),
                soc_end=(float(row["soc_end"]) if row.get("soc_end") else None),
            ))
    return receipts


def validate_fifo_order(receipts: list[ChargeReceipt]) -> list[str]:
    """只依据公开时间/编号检查同站 FIFO，不依赖 Planner 内部队列。

    不同秒按到队时刻；同一秒按 AGV 自然编号。``join_order`` 仅保留为公开
    回执诊断字段，不能覆盖从 paths 独立重建的同秒编号顺序。
    """
    errors = []
    by_station: dict[str, list[ChargeReceipt]] = {}
    for receipt in receipts:
        by_station.setdefault(receipt.station, []).append(receipt)
    for station, items in by_station.items():
        active = [r for r in items if r.arrive_queue_t is not None]
        by_arrival = sorted(active, key=lambda r: (
            r.arrive_queue_t, vehicle_sort_key(r.vehicle), r.vehicle))
        for i, earlier in enumerate(by_arrival):
            if earlier.charge_start_t is None:
                continue
            for later in by_arrival[i + 1:]:
                if later.charge_start_t is None:
                    continue
                if later.charge_start_t < earlier.charge_start_t:
                    same_second = later.arrive_queue_t == earlier.arrive_queue_t
                    category = "同秒编号插队" if same_second else "FIFO 插队"
                    errors.append(
                        f"[{category}] {station} t={later.charge_start_t} "
                        f"{later.vehicle} start={later.charge_start_t} "
                        f"先于更早到队的 {earlier.vehicle} "
                        f"start={earlier.charge_start_t}")
        if len({r.vehicle for r in items}) != len(items):
            errors.append(f"{station}: 同一车辆存在重复充电回执，需拆分为独立事件")
    return errors
