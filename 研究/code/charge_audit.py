# -*- coding: utf-8 -*-
"""从 plan/paths/车队/地图独立重建 SOC、派单下界、充电占用和 FIFO。

不读取 Planner 内部 SOC、队列或派单对象。能量单位使用 kWs：工作每秒 1、
充电每秒 8（默认参数下）。派单硬检查为“本单 paths 实际工作 + 放笼 D 到
最近充电位的曼哈顿距离 × 工作功率”。曼哈顿距离只是官方明文下界，不证明
存在静态可行进站路径，更不证明动态队列/车位可立即使用。
"""
from __future__ import annotations

import argparse
import csv
import json
import math
from collections import defaultdict
from pathlib import Path

from charging import (load_charging_bays, validate_charging_layout,
                      vehicle_sort_key)

WORK_ACTIONS = {"move", "turn", "pick", "drop"}
REQUIRED_PATH_FIELDS = {"AGV编号", "起始时刻", "结束时刻",
                        "横坐标", "纵坐标", "动作"}
REQUIRED_PLAN_FIELDS = {"任务编号", "AGV编号", "开始空驶时刻(秒)",
                        "开始取笼时刻(秒)", "放笼完成时刻(秒)"}


def _read_csv(path: str | Path | None, label: str):
    if not path:
        raise ValueError(f"未提供{label}")
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        return list(reader), set(reader.fieldnames or ())


def _fleet_soc(path: str | None) -> dict[str, float]:
    """读取初始 SOC；官方百分比列必需，歧义电量单位不静默猜测。"""
    rows, fields = _read_csv(path, "车队 CSV")
    id_field = "AGV编号" if "AGV编号" in fields else (
        "车辆" if "车辆" in fields else "")
    if not id_field:
        raise ValueError("车队 CSV 缺 AGV编号/车辆 列")
    percent_field = "初始电量百分比" if "初始电量百分比" in fields else ""
    if not percent_field:
        raise ValueError("车队 CSV 缺初始电量百分比列")
    out = {}
    for row in rows:
        vid = (row.get(id_field) or "").strip()
        raw = (row.get(percent_field) or "").strip().rstrip("%")
        if not vid or not raw:
            raise ValueError("车队存在空 AGV编号 或空初始电量百分比")
        value = float(raw)
        if not math.isfinite(value) or not 0 <= value <= 100:
            raise ValueError(f"{vid} 初始电量百分比非法：{value}")
        out[vid] = value / 100.0
    if not out:
        raise ValueError("车队 CSV 没有车辆")
    return out


def _load_paths(path: str, horizon: int | None):
    """返回 vehicles[v][t]=(x,y,act)，按段展开并检查重叠/断档。

    文件末尾早于 horizon 不在这里补段：通用 verifier 会把尾部补为等待；
    充电审计只对实际观察到的末尾负责，充电中截断另行报错。
    """
    segments = defaultdict(list)
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        missing = REQUIRED_PATH_FIELDS - set(reader.fieldnames or ())
        if missing:
            raise ValueError("paths 缺列：" + ",".join(sorted(missing)))
        for line_no, row in enumerate(reader, 2):
            try:
                vid = row["AGV编号"].strip()
                t0, t1 = int(row["起始时刻"]), int(row["结束时刻"])
                x, y = int(row["横坐标"]), int(row["纵坐标"])
                kind = (row.get("车型") or "").strip()
            except (TypeError, ValueError) as exc:
                raise ValueError(f"paths 第 {line_no} 行字段非法：{exc}") from exc
            if not vid:
                raise ValueError(f"paths 第 {line_no} 行 AGV编号为空")
            if t0 < 0 or t1 < t0 or (horizon is not None and t1 > horizon):
                raise ValueError(f"{vid} 非法时段 {t0}..{t1}")
            segments[vid].append((t0, t1, x, y, row["动作"].strip()))
    vehicles = {}
    errors = []
    for vid, segs in segments.items():
        segs.sort(key=lambda s: s[0])
        timeline = {}
        expected = 0
        for t0, t1, x, y, act in segs:
            if t0 != expected:
                errors.append(f"[trajectory_gap] {vid} 轨迹断档/重叠："
                              f"期望 t={expected}，实际 t0={t0}")
            for t in range(t0, t1 + 1):
                timeline[t] = (x, y, act)
            expected = t1 + 1
        if not timeline:
            errors.append(f"[trajectory_empty] {vid} 没有有效轨迹")
        vehicles[vid] = timeline
    return vehicles, errors


def _load_vehicle_kinds(path: str) -> dict[str, str]:
    kinds = {}
    with open(path, encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            vid = (row.get("AGV编号") or "").strip()
            kind = (row.get("车型") or "").strip()
            if vid and kind:
                if vid in kinds and kinds[vid] != kind:
                    kinds[vid] = "CONFLICT"
                else:
                    kinds.setdefault(vid, kind)
    return kinds


def _load_reported_soc(path: str) -> tuple[dict[tuple[str, int], float], str | None]:
    """读取可选的分段期末 SOC（kWh），用于核对外部能量账。

    官方 paths 没有该列时不构造任何“上报值”；列名必须明确单位，避免把
    百分比误当 kWh。若提供，则在该分段结束秒与独立重建 SOC 对账。
    """
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        fields = set(reader.fieldnames or ())
        field = next((name for name in ("期末电量(kWh)", "结束电量(kWh)",
                                        "SOC_kWh_at_end") if name in fields), None)
        if field is None:
            return {}, None
        out = {}
        for line_no, row in enumerate(reader, 2):
            raw = (row.get(field) or "").strip()
            if not raw:
                continue
            try:
                vid = row["AGV编号"].strip()
                t1 = int(row["结束时刻"])
                value = float(raw)
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError(f"paths 第 {line_no} 行 {field} 非法：{exc}") from exc
            if not math.isfinite(value):
                raise ValueError(f"paths 第 {line_no} 行 SOC 非有限数")
            out[(vid, t1)] = value
        return out, field


def _load_plan(plan_csv: str | None, paths_csv: str):
    """读取派单见证；None 时只自动发现同目录标准 plan_ 配对文件。"""
    discovered = False
    if plan_csv is None:
        path = Path(paths_csv)
        if path.name.startswith("paths_"):
            candidate = path.with_name("plan_" + path.name[len("paths_"):])
            if candidate.is_file():
                plan_csv = str(candidate)
                discovered = True
    rows, fields = _read_csv(plan_csv, "plan CSV")
    missing = REQUIRED_PLAN_FIELDS - fields
    if missing:
        raise ValueError("plan 缺列：" + ",".join(sorted(missing)))
    return rows, plan_csv, discovered


def _nearest_charger_match(cell, bays):
    x, y = cell
    if not bays:
        return None
    distance, _station, bay = min(
        ((abs(x - bay.charger[0]) + abs(y - bay.charger[1]),
          bay.station, bay) for bay in bays.values()),
        key=lambda item: (item[0], item[1]))
    return distance, bay


def _nearest_charger(cell, bays):
    match = _nearest_charger_match(cell, bays)
    return match[0] if match is not None else None


def _declared_exit_error(vid: str, leave_t: int, episode: dict,
                         timeline: dict, bay: ChargingBay) -> str | None:
    """核对充满后的首个离站出口；只在 CSV/地图明确给出 exits 时调用。

    允许先在本站充电位/等候格内等待或移位，因此不能把“充电后第一秒是
    wait”一概误报。首次离开这些格时必须进入该站声明的退出格。这里证明的
    是导出轨迹的出口几何与连续性，不证明当时预约无冲突或恢复是自动的。
    """
    station = bay.station
    own_cells = {bay.charger, *bay.waits}
    allowed = set(bay.exits)
    last_t = max(timeline) if timeline else leave_t - 1
    for t in range(leave_t, last_t + 1):
        state = timeline.get(t)
        if state is None:
            return (f"[charge_exit_unverified] {station} {vid} "
                    f"charge_end={leave_t - 1} t={t} 轨迹缺段，"
                    "不能证明到达声明退出格")
        cell = (state[0], state[1])
        act = state[2]
        if cell in own_cells:
            if act == "charge":
                return (f"[charge_exit_missing] {station} {vid} "
                        f"charge_end={leave_t - 1} t={t} 未离开本站区域"
                        "即再次 charge")
            continue
        if cell in allowed and act == "move":
            return None
        category = ("charge_exit_wrong_cell" if cell not in allowed
                    else "charge_exit_invalid_move")
        return (f"[{category}] {station} {vid} charge_end={leave_t - 1} "
                f"t={t} 首个离站格={cell} act={act}，"
                f"声明退出格={sorted(allowed)}")
    return (f"[charge_exit_missing] {station} {vid} "
            f"charge_end={leave_t - 1} 至轨迹末 t={last_t} 仍在 "
            f"{sorted(own_cells)}，未到声明退出格 {sorted(allowed)}")


def audit_paths(paths_csv: str, map_json: str, station_csv: str | None = None,
                fleet_csv: str | None = None, plan_csv: str | None = None,
                horizon: int = 3600, capacity_kwh: float | None = None,
                charge_kw: float | None = None, work_kw: float | None = None,
                low_soc_fraction: float | None = None,
                require_plan: bool = True,
                target_fleet_csv: str | None = None) -> dict:
    errors = []
    unchecked = []
    audit_notes = []
    raw_map = json.loads(Path(map_json).read_text(encoding="utf-8-sig"))
    params = raw_map.get("运行参数") or {}
    if capacity_kwh is None:
        capacity_kwh = float(params.get("满电容量(千瓦时)", 4.0))
    if charge_kw is None:
        charge_kw = float(params.get("充电功率(千瓦)", 8.0))
    if work_kw is None:
        work_kw = float(params.get("工作功率(千瓦)", 1.0))
    if low_soc_fraction is None:
        low_soc_fraction = float(params.get("低电量触发(%)", 20.0)) / 100.0
    capacity_ws = capacity_kwh * 3600.0
    charge_ws = charge_kw
    work_ws = work_kw
    if min(capacity_ws, charge_ws, work_ws) <= 0:
        raise ValueError("电池容量、充电功率和工作功率必须为正")

    bays = load_charging_bays(map_json, station_csv)
    errors.extend(validate_charging_layout(raw_map, bays))
    charger_to_bay = {bay.charger: bay for bay in bays.values()}
    wait_to_bay = {cell: bay for bay in bays.values() for cell in bay.waits}
    drop_points = {(int(o["横坐标"]), int(o["纵坐标"]))
                   for o in raw_map.get("下料点", [])
                   if "横坐标" in o and "纵坐标" in o}
    pick_points = {(int(o["横坐标"]), int(o["纵坐标"]))
                   for o in raw_map.get("上料点", [])
                   if "横坐标" in o and "纵坐标" in o}
    pick_seconds = params.get("取笼耗时(秒)", {"全向": 16, "差速": 14})
    drop_seconds = int(params.get("放笼耗时(秒)", 10))
    vehicle_kinds = {}

    initial = {}
    if not fleet_csv:
        msg = "[initial_soc_missing] 未提供 fleet CSV，不能假设满电"
        errors.append(msg)
        unchecked.append("initial_soc_missing:fleet_csv_not_provided")
    else:
        try:
            initial = _fleet_soc(fleet_csv)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            errors.append(f"[initial_soc_invalid] {type(exc).__name__}: {exc}")
            unchecked.append("initial_soc_missing:fleet_csv_invalid")

    vehicles, load_errors = _load_paths(paths_csv, horizon)
    errors.extend(load_errors)
    if not vehicles:
        errors.append("[paths_empty] paths 没有任何车辆轨迹")
    reported_soc, reported_soc_field = _load_reported_soc(paths_csv)
    if reported_soc_field:
        audit_notes.append(f"reported_segment_soc_compared:{reported_soc_field}")
    vehicle_kinds = _load_vehicle_kinds(paths_csv)

    plan_rows = []
    plan_path_used = plan_csv
    auto_plan_candidate = (Path(paths_csv).name.startswith("paths_"))
    if not plan_csv and not require_plan:
        unchecked.append("dispatch_reserve_plan_missing")
    elif not plan_csv and not auto_plan_candidate:
        errors.append("[dispatch_reserve_unverified] 未提供 plan CSV")
        unchecked.append("dispatch_reserve_plan_missing")
    else:
        try:
            raw_plan, plan_path_used, discovered = _load_plan(plan_csv, paths_csv)
            if discovered:
                audit_notes.append(f"plan_auto_discovered:{plan_path_used}")
            plan_rows = raw_plan
        except (OSError, ValueError, KeyError, TypeError) as exc:
            errors.append(f"[dispatch_reserve_unverified] plan 输入无效：{exc}")
            unchecked.append("dispatch_reserve_plan_missing_or_invalid")

    target_stations: dict[str, str] = {}
    if target_fleet_csv:
        target_rows, target_fields = _read_csv(
            target_fleet_csv, "目标站车队 CSV")
        if "低电示例目标站" not in target_fields:
            unchecked.append("assigned_station_target_column_missing")
        else:
            for row in target_rows:
                vid = (row.get("AGV编号") or row.get("车辆") or "").strip()
                sid = (row.get("低电示例目标站") or "").strip()
                if vid and sid:
                    target_stations[vid] = sid
            unknown = sorted(set(target_stations.values()) - set(bays))
            if unknown:
                errors.append("[target_station_unknown] 目标站不存在："
                              + ",".join(unknown))
    else:
        unchecked.append("assigned_station_not_checked:target_fleet_csv_missing")

    charged = defaultdict(float)
    work_by_vehicle = {}
    charge_seconds = 0
    station_seconds = defaultdict(dict)
    charge_episodes = []
    fifo_events = []
    energy_rows = []
    missing_soc_reported = set()

    # paths 只导出实际产生段的车辆。fleet 中低电却完全没有轨迹的车辆不能
    # 被静默跳过：它既没有充电见证，也不能由本审计假定为满电/静止合法。
    # 对高 SOC 且未出现的车辆只标未核验，因为调用方可能传入比本次前 N
    # 台更大的官方 fleet 文件；车辆集合/初始位置由通用 verifier 严格核对。
    for vid, soc0_fraction in initial.items():
        if vid in vehicles:
            continue
        unchecked.append(f"vehicle_absent_from_paths:{vid}")
        if soc0_fraction < low_soc_fraction:
            errors.append(
                f"[low_soc_without_charge] {vid} 初始 "
                f"SOC={soc0_fraction:.4f} 低于 {low_soc_fraction:.2f}，"
                "但 paths 完全没有该车轨迹/充电见证")

    # 先独立重建每秒工作标记。坐标变化即使被误标为 wait 也不能漏计能量。
    for vid, timeline in vehicles.items():
        last_t = max(timeline) if timeline else -1
        work_flags = bytearray(max(0, last_t + 1))
        previous_cell = None
        for t in range(last_t + 1):
            state = timeline.get(t)
            if state is None:
                continue
            x, y, act = state
            cell = (x, y)
            if act not in WORK_ACTIONS | {"charge", "wait", "start"}:
                errors.append(f"[unknown_action] {vid} t={t} 动作 {act!r}")
            moved = t > 0 and previous_cell is not None and cell != previous_cell
            if moved and act != "move":
                errors.append(f"[energy_work_underreported] {vid} t={t} "
                              f"坐标 {previous_cell}->{cell} 变化却标为 {act}")
            if act == "move" and not moved and t > 0:
                errors.append(f"[trajectory_action_mismatch] {vid} t={t} "
                              "move 但坐标未变化")
            if t > 0 and (act in WORK_ACTIONS or moved):
                work_flags[t] = 1
            previous_cell = cell
        work_by_vehicle[vid] = work_flags

    # 校验 plan 见证时刻并预计算每单实际工作；D 直接取放笼完成秒的真实坐标，
    # 因而不依赖 Planner 内部任务对象，也不需要另传任务 CSV。
    starts = defaultdict(list)
    tasks_by_vehicle = defaultdict(list)
    dispatch_evidence = []
    seen_plan_tasks = set()
    valid_plan_tasks = 0
    dispatch_checked_tasks = 0
    for row_no, row in enumerate(plan_rows, 2):
        raw_tid = (row.get("任务编号") or "").strip()
        vid = (row.get("AGV编号") or "").strip()
        if not raw_tid:
            errors.append(f"[dispatch_plan_witness_invalid] plan 第 {row_no} 行 "
                          "任务编号为空")
            continue
        tid = raw_tid
        if tid in seen_plan_tasks:
            errors.append(f"[dispatch_plan_duplicate_task] {tid} {vid} "
                          f"plan 第 {row_no} 行重复")
            continue
        seen_plan_tasks.add(tid)
        if not vid:
            errors.append(f"[dispatch_plan_witness_invalid] {tid} "
                          f"plan 第 {row_no} 行 AGV编号为空")
            continue
        try:
            s = int(row["开始空驶时刻(秒)"])
            pk = int(row["开始取笼时刻(秒)"])
            fn = int(row["放笼完成时刻(秒)"])
            if min(s, pk, fn) < 0 or not (s <= pk <= fn):
                raise ValueError("时刻为负或 s>pk>fn")
        except (KeyError, TypeError, ValueError) as exc:
            errors.append(f"[dispatch_plan_witness_invalid] {tid} {vid} "
                          f"plan 时刻非法：{exc}")
            continue
        timeline = vehicles.get(vid)
        if timeline is None:
            errors.append(f"[dispatch_plan_witness_invalid] {tid} {vid} "
                          f"paths 中无车辆，s={s} fn={fn}")
            continue
        if any(t not in timeline for t in range(s, fn + 1)):
            errors.append(f"[dispatch_task_trajectory_gap] {tid} {vid} "
                          f"t={s}..{fn} 存在缺段，无法核验派单能量")
            continue
        ux, uy, pk_act = timeline[pk]
        u_cell = (ux, uy)
        if pick_points and u_cell not in pick_points:
            errors.append(f"[dispatch_plan_witness_invalid] {tid} {vid} "
                          f"pk={pk} 的 U={u_cell} 不在地图上料点中")
        elif not pick_points:
            errors.append(f"[map_pick_points_missing] 地图无上料点，"
                          f"无法核验 {tid} 的取笼见证")
        kind = vehicle_kinds.get(vid, "")
        if kind == "CONFLICT" or kind not in ("全向", "差速"):
            errors.append(f"[dispatch_plan_witness_invalid] {tid} {vid} "
                          f"车型缺失/不一致：{kind!r}")
            ps = 16
        else:
            try:
                ps = int(pick_seconds[kind])
            except (KeyError, TypeError, ValueError):
                errors.append(f"[dispatch_plan_witness_invalid] {tid} {vid} "
                              f"取笼时长参数缺 {kind!r}")
                ps = 16
        if pk_act == "pick" or (pk > 0 and timeline[pk - 1][2] == "pick"):
            errors.append(f"[dispatch_plan_witness_invalid] {tid} {vid} "
                          f"pk={pk} 不是取笼到达秒")
        if fn < pk + ps + drop_seconds:
            errors.append(f"[dispatch_plan_witness_invalid] {tid} {vid} "
                          f"pk={pk}->fn={fn} 短于取笼 {ps}s+放笼 "
                          f"{drop_seconds}s")
        last_t = max(timeline)
        if pk + ps > last_t:
            errors.append(f"[dispatch_task_trajectory_gap] {tid} {vid} "
                          f"pk={pk} 后的 {ps} 秒取笼动作超出轨迹末尾 "
                          f"t={last_t}")
        else:
            for t in range(pk + 1, pk + ps + 1):
                if timeline.get(t) is None or timeline[t][2] != "pick" \
                        or timeline[t][:2] != u_cell:
                    errors.append(f"[dispatch_plan_witness_invalid] {tid} {vid} "
                                  f"t={t} 缺少连续 {ps} 秒 pick@{u_cell}")
                    break
        if any(timeline[t][2] != "drop" or timeline[t][:2] != timeline[fn][:2]
               for t in range(max(pk, fn - drop_seconds + 1), fn + 1)):
            errors.append(f"[dispatch_plan_witness_invalid] {tid} {vid} "
                          f"fn={fn} 前缺少连续 {drop_seconds} 秒 drop")

        x, y, act = timeline[fn]
        d_cell = (x, y)
        if act != "drop":
            errors.append(f"[dispatch_plan_witness_invalid] {tid} {vid} "
                          f"fn={fn} 动作不是 drop 而是 {act}")
        if drop_points and d_cell not in drop_points:
            errors.append(f"[dispatch_plan_witness_invalid] {tid} {vid} "
                          f"fn={fn} 的 D={d_cell} 不在地图下料点中")
        elif not drop_points:
            errors.append(f"[map_drop_points_missing] 地图无下料点，"
                          f"无法核验 {tid} 的 D 后到站余量")
            continue
        if any(timeline[t][2] == "charge" for t in range(s, fn + 1)):
            errors.append(f"[dispatch_charge_during_task] {tid} {vid} "
                          f"t={s}..{fn} 任务区间内出现 charge")
        flags = work_by_vehicle[vid]
        task_work = sum(flags[s:fn + 1]) * work_ws if fn < len(flags) else None
        reserve_match = _nearest_charger_match(d_cell, bays)
        if reserve_match is None:
            errors.append(f"[dispatch_reserve_unverified] {tid} {vid} "
                          "地图无可用充电位，无法计算 D 后余量")
            continue
        reserve_dist, nearest_bay = reserve_match
        item = {"tid": tid, "vid": vid, "s": s, "fn": fn,
                "d_cell": d_cell, "nearest_bay": nearest_bay.station,
                "nearest_charger": nearest_bay.charger,
                "task_work": task_work, "reserve_dist": reserve_dist}
        starts[(vid, s)].append(item)
        tasks_by_vehicle[vid].append(item)
        valid_plan_tasks += 1

    # 同一车辆相邻两单之间的空驶/转向也由车队 SOC 支付。若 plan 把这些
    # 工作留在上一单 fn 之后、下一单 s 之前，只查 [s,fn] 会低估派单余量。
    for vid, items in tasks_by_vehicle.items():
        items.sort(key=lambda x: (x["s"], x["fn"], x["tid"]))
        previous = None
        for item in items:
            if previous is not None and item["s"] < previous["fn"]:
                errors.append(f"[dispatch_plan_overlap] {item['tid']} {vid} "
                              f"s={item['s']} 早于上一单 {previous['tid']} "
                              f"fn={previous['fn']}")
            # 两单之间的空驶/转向已由逐秒 SOC 重建扣除，不能在这里重复
            # 加入后单 required；这里只拒绝重叠的计划见证。
            previous = item

    for vid, timeline in vehicles.items():
        last_t = max(timeline) if timeline else -1
        if vid not in initial:
            if vid not in missing_soc_reported:
                errors.append(f"[initial_soc_missing] {vid} 缺初始 SOC，"
                              "该车辆能量项未核验")
                missing_soc_reported.add(vid)
            continue
        soc = initial[vid] * capacity_ws
        if not math.isfinite(soc):
            errors.append(f"[initial_soc_invalid] {vid} SOC 非有限数")
            continue
        soc0 = soc
        work_total = 0.0
        charge_total = 0.0
        unmet_total = 0.0
        needs_charge = soc < low_soc_fraction * capacity_ws - 1e-6
        first_low_t = 0 if needs_charge else None
        was_charging = False
        current_episode = None
        full_reported = False
        depleted_reported = False

        for t in range(0, last_t + 1):
            state = timeline.get(t)
            if state is None:
                if was_charging and soc < capacity_ws - 1e-6:
                    errors.append(f"[charge_trajectory_gap] {vid} t={t} "
                                  "充电后轨迹缺段，不能证明满电离开")
                elif was_charging and current_episode is not None:
                    bay = current_episode.get("bay")
                    if bay is not None and bay.exits:
                        exit_error = _declared_exit_error(
                            vid, t, current_episode, timeline, bay)
                        if exit_error:
                            errors.append(exit_error)
                was_charging = False
                current_episode = None
                continue

            x, y, act = state
            cell = (x, y)

            # 派单检查发生在执行 t 秒动作之前，s=0 也不能漏。
            for item in starts.get((vid, t), ()):
                if soc < low_soc_fraction * capacity_ws - 1e-6:
                    errors.append(
                        f"[low_soc_dispatch] {item['tid']} {vid} t={t} "
                        f"SOC={soc / capacity_ws:.4f} 低于触发阈值 "
                        f"{low_soc_fraction:.2f} 仍接单")
                required = item["task_work"] + item["reserve_dist"] * work_ws
                dispatch_checked_tasks += 1
                dispatch_evidence.append({
                    "tid": item["tid"], "vehicle": vid, "t": t,
                    "soc_kwh": soc / 3600.0,
                    "required_kwh": required / 3600.0,
                    "margin_kwh": (soc - required) / 3600.0,
                    "task_work_seconds": item["task_work"] / work_ws
                                         if work_ws else None,
                    "d_cell": item["d_cell"],
                    "nearest_station": item["nearest_bay"],
                    "nearest_charger": item["nearest_charger"],
                    "d_to_nearest_charger_manhattan": item["reserve_dist"]})
                if soc + 1e-6 < required:
                    errors.append(
                        f"[dispatch_reserve_insufficient] {item['tid']} {vid} "
                        f"t={t} SOC={soc:.3f}kWs < 本单作业 "
                        f"{item['task_work']:.3f}+D{item['d_cell']}后到 "
                        f"{item['nearest_bay']}@{item['nearest_charger']} "
                        f"曼哈顿{item['reserve_dist']}m×{work_ws:.3f}="
                        f"{required:.3f}kWs")

            if cell in charger_to_bay and act != "charge" and t > 0:
                # 在充电位停留却不充电可能是合法穿过；只有持续 wait/start
                # 才视为占用充电位，移动/转向穿过不误报。
                if act in ("wait", "start"):
                    errors.append(f"[charger_occupied_without_charge] {vid} "
                                  f"{charger_to_bay[cell].station} t={t} "
                                  f"在充电位 {cell} 执行 {act} 而非 charge")

            if act == "charge":
                bay = charger_to_bay.get(cell)
                station = bay.station if bay else "?"
                if bay is None:
                    errors.append(f"[charge_wrong_location] {vid} t={t} "
                                  f"在非充电位 {cell} 执行 charge")
                elif t in station_seconds[station]:
                    other = station_seconds[station][t]
                    errors.append(f"[same_station_double_charge] {station} "
                                  f"t={t} 同时充电：{other} 与 {vid}")
                else:
                    station_seconds[station][t] = vid

                if not was_charging or current_episode is None:
                    current_episode = {"vehicle": vid, "station": station,
                                       "start": t, "end": t, "cell": cell,
                                       "bay": bay}
                    charge_episodes.append(current_episode)
                    full_reported = False
                else:
                    current_episode["end"] = t
                charge_seconds += 1

                if soc >= capacity_ws - 1e-6 and not full_reported:
                    errors.append(f"[full_but_charging] {vid} {station} t={t} "
                                  f"满电后仍充电 at {cell}")
                    full_reported = True
                added = min(charge_ws, max(0.0, capacity_ws - soc))
                soc += added
                charge_total += added
                charged[vid] += added / 3600.0
                needs_charge = False
                first_low_t = None
                was_charging = True
                depleted_reported = False
            else:
                if was_charging and soc < capacity_ws - 1e-6:
                    where = (current_episode["station"]
                             if current_episode and current_episode["station"] != "?"
                             else str(current_episode["cell"]
                                      if current_episode else cell))
                    errors.append(f"[unfull_charge_leave] {vid} {where} "
                                  f"t={t} 未满电离开充电位，"
                                  f"SOC={soc / capacity_ws:.4f}")
                if current_episode is not None:
                    bay = current_episode.get("bay")
                    if bay is not None and bay.exits:
                        exit_error = _declared_exit_error(
                            vid, t, current_episode, timeline, bay)
                        if exit_error:
                            errors.append(exit_error)
                if t > 0 and work_by_vehicle[vid][t]:
                    soc -= work_ws
                    work_total += work_ws
                was_charging = False
                current_episode = None
                if soc < low_soc_fraction * capacity_ws - 1e-6:
                    if not needs_charge:
                        first_low_t = t
                    needs_charge = True
                elif soc >= low_soc_fraction * capacity_ws:
                    # 非充电秒 SOC 只会下降；保留此分支以兼容未来制动回收，
                    # 但只有真正 charge 才清除“低电待充”。
                    pass

            if soc < -1e-6:
                unmet_total += -soc
                if not depleted_reported:
                    errors.append(f"[energy_depleted] {vid} t={t} "
                                  f"电量耗尽后仍执行 {act}，缺口 {-soc:.3f}kWs")
                    depleted_reported = True
                soc = 0.0
            elif soc > capacity_ws + 1e-6:
                errors.append(f"[energy_over_capacity] {vid} t={t} "
                              f"SOC={soc:.3f} 超过容量")
                soc = capacity_ws
            reported = reported_soc.get((vid, t))
            if reported is not None:
                expected_kwh = soc / 3600.0
                if abs(reported - expected_kwh) > 1e-5:
                    errors.append(f"[energy_not_conserved] {vid} t={t} "
                                  f"上报期末电量 {reported:.6f}kWh 与独立重建 "
                                  f"{expected_kwh:.6f}kWh 不一致")

        if was_charging and soc < capacity_ws - 1e-6:
            errors.append(f"[charge_incomplete_at_end] {vid} t={last_t} "
                          f"充电段结束于轨迹末尾且未满电，"
                          f"SOC={soc / capacity_ws:.4f}，不能证明满电离开")
        elif was_charging:
            station = (current_episode or {}).get("station", "?")
            errors.append(f"[charge_leave_missing] {vid} {station} t={last_t} "
                          "轨迹在充满/充电秒结束，缺少随后离开充电位的见证")
        if needs_charge and first_low_t is not None:
            errors.append(f"[low_soc_without_charge] {vid} t={first_low_t} "
                          f"低于 {low_soc_fraction:.0%} 后未见后续充电，"
                          f"末态 SOC={soc / capacity_ws:.4f}")

        # 守恒式：期初 + 实际充入 = 工作消耗 + 期末 + 已发生的缺电缺口。
        residual = soc0 + charge_total + unmet_total - work_total - soc
        if abs(residual) > 1e-5:
            errors.append(f"[energy_not_conserved] {vid} "
                          f"能量平衡残差 {residual:.6f}kWs")
        energy_rows.append({"vehicle": vid, "initial_kwh": soc0 / 3600.0,
                            "work_kwh": work_total / 3600.0,
                            "charge_kwh": charge_total / 3600.0,
                            "final_kwh": soc / 3600.0,
                            "unmet_kwh": unmet_total / 3600.0})

    # FIFO：连续停留在“充电位+等候格”算同一次到站访问，一旦离开这些格
    # 就关闭访问。因此充满后经等待格出站不是新排队；未充电但仍在队中的
    # 车辆也保留 charge_start=None，后车不能越过它开始充电。
    arrivals_by_station = defaultdict(list)
    for vid, timeline in vehicles.items():
        current = None

        def close_visit():
            nonlocal current
            if current is not None and (current["queued"]
                                        or current["charge_start_t"] is not None):
                arrivals_by_station[current["station"]].append(current)
                fifo_events.append(current)
            current = None

        for t in range(max(timeline) + 1 if timeline else 0):
            state = timeline.get(t)
            bay = None
            if state is not None:
                cell = (state[0], state[1])
                bay = charger_to_bay.get(cell) or wait_to_bay.get(cell)
            if bay is None:
                close_visit()
                continue
            if current is None or current["station"] != bay.station:
                close_visit()
                arrival_cell = cell
                slot_rank = (bay.waits.index(arrival_cell) + 1
                             if arrival_cell in bay.waits else 0)
                current = {"station": bay.station, "vehicle": vid,
                           "first_wait_t": t, "arrival_t": t,
                           "charge_start_t": None, "charge_end_t": None,
                           "end_t": t, "arrival_cell": arrival_cell,
                           "slot_rank": slot_rank, "queued": False}
            current["end_t"] = t
            if cell in bay.waits and (state[2] in ("wait", "start") or t == 0):
                # t=0 的官方初始车辆已实际占住队首/队尾，即使首秒就移出，
                # 其同秒/先到顺序仍须保留；单纯 t>0 的 move/turn 只是穿过。
                current["queued"] = True
            if state[2] == "charge":
                if current["charge_start_t"] is None:
                    current["charge_start_t"] = t
                current["charge_end_t"] = t
        close_visit()

    if target_stations:
        actual_charge_station = {}
        for item in fifo_events:
            if item.get("charge_start_t") is not None:
                actual_charge_station.setdefault(
                    item["vehicle"], item["station"])
        for vid, expected in sorted(target_stations.items()):
            actual = actual_charge_station.get(vid)
            if actual is None:
                errors.append(f"[assigned_station_not_charged] {vid} "
                              f"target={expected} 未观察到充电段")
            elif actual != expected:
                errors.append(f"[wrong_assigned_station] {vid} "
                              f"target={expected} actual={actual}")

    for station, items in arrivals_by_station.items():
        def order_key(item):
            # 官方专项：同秒且已在队首/队尾的初始车辆先按物理队列位置；
            # 其余同秒到队按 AGV 自然编号，避免字符串编号与数值不一致。
            position = item["slot_rank"] if item["arrival_t"] == 0 else 0
            return (item["arrival_t"], position,
                    vehicle_sort_key(item["vehicle"]), item["vehicle"],
                    item["charge_start_t"] if item["charge_start_t"] is not None
                    else 10**18)

        ordered = sorted(items, key=order_key)
        for i, earlier in enumerate(ordered):
            for later in ordered[i + 1:]:
                later_start = later["charge_start_t"]
                if later_start is None:
                    continue
                earlier_start = earlier["charge_start_t"]
                overtakes = (
                    earlier_start is not None and later_start < earlier_start
                ) or (
                    earlier_start is None and earlier["end_t"] >= later_start
                )
                if not overtakes:
                    continue
                same_second = earlier["arrival_t"] == later["arrival_t"]
                category = "同秒编号插队" if same_second else "FIFO 插队"
                earlier_state = (f"start={earlier_start}"
                                 if earlier_start is not None else "尚未充电")
                errors.append(
                    f"[{category}] {station} t={later_start} "
                    f"{later['vehicle']} start={later_start} "
                    f"先于早到/同秒顺序在前的 {earlier['vehicle']} "
                    f"arrive={earlier['arrival_t']} {earlier_state}")

    if not initial:
        unchecked.append("initial_soc_missing")
    elif len(initial) < len(vehicles):
        unchecked.append("initial_soc_partial")
    if valid_plan_tasks == 0:
        if require_plan:
            errors.append("[dispatch_reserve_unverified] plan 没有可核验任务，"
                          "不能把零行/全部非法 plan 当作余量检查通过")
        unchecked.append("dispatch_reserve_no_valid_tasks")
    if not plan_rows and plan_path_used:
        audit_notes.append("plan_has_zero_rows; reserve checked for zero tasks")
    unchecked.append(
        "post_task_charger_route_is_manhattan_lower_bound_not_static_grid_path")
    if any(bay.exits for bay in bays.values()):
        audit_notes.append(
            "declared_exit_geometry_checked; dynamic_exit_availability_not_proven")
    unchecked.append(
        "dynamic_charger_availability_and_queue_capacity_not_proven_from_paths")
    unchecked.append(
        "exit_route_geometry_checked_only_where_exits_declared;"
        "dynamic_exit_availability_and_recovery_not_proven")
    unchecked.append(
        "official_queue_csv_is_geometry_only; FIFO rebuilt independently from paths")
    unchecked.append(
        "task_completeness_deadlines_and_official_input_identity_require_task_csv_and_verifier")

    return {
        "passed": not errors,
        "errors": errors,
        "unchecked": unchecked,
        "notes": audit_notes,
        "plan_csv": plan_path_used,
        "stations": sorted(charger_to_bay),
        "station_ids": sorted(bays),
        "vehicles_charged": sorted(charged),
        "charge_seconds": charge_seconds,
        "energy_charged_kwh": round(sum(charged.values()), 6),
        "energy_work_kwh": round(sum(r["work_kwh"] for r in energy_rows), 6),
        "energy_balance": energy_rows,
        "dispatch_tasks_checked": valid_plan_tasks,
        "dispatch_soc_checks": dispatch_checked_tasks,
        "dispatch_min_margin": (min(dispatch_evidence,
                                    key=lambda x: x["margin_kwh"])
                                if dispatch_evidence else None),
        "reserve_rule": ("actual_task_work_from_paths + "
                         "min_manhattan_D_to_charger * work_kw; lower_bound_only"),
        "fifo_events": sorted(fifo_events,
                              key=lambda e: (e["station"],
                                              e["charge_start_t"]
                                              if e["charge_start_t"] is not None
                                              else 10**18,
                                              vehicle_sort_key(e["vehicle"]),
                                              e["vehicle"])),
        "vehicles": len(vehicles),
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--paths", required=True)
    ap.add_argument("--map", required=True)
    ap.add_argument("--stations")
    ap.add_argument("--fleet")
    ap.add_argument("--plan")
    ap.add_argument("--horizon", type=int, default=3600)
    ap.add_argument("--charge-only", action="store_true",
                    help="仅诊断充电轨迹：不要求 plan；发布验收仍须完整 plan 余量证据")
    args = ap.parse_args(argv)
    try:
        result = audit_paths(args.paths, args.map, args.stations,
                             args.fleet, args.plan, args.horizon,
                             require_plan=not args.charge_only)
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        result = {"passed": False, "errors": [f"{type(exc).__name__}: {exc}"],
                  "unchecked": ["audit_input_error"]}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
