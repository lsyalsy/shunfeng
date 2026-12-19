# -*- coding: utf-8 -*-
"""独立逐秒校验器。

只读「调度计划 CSV + 路径方案 CSV + 官方地图/任务」，不依赖求解器内部状态，
按官方《回放练习.py》的口径逐秒复核：
  * 每格同一时刻最多一台车；相邻两时刻禁止同一条边对向交换；
  * 不越界、不穿障碍；移动 1 格/秒且四邻接；
  * 差速车转向耗时（每 90° 2 秒）与全向车保持朝向平移；
  * 取笼/放笼时长与点位；到达时刻之前不得取笼；
  * 任务不重不漏；放笼完成时刻与截止、4800 秒仿真时长的关系。
"""
from __future__ import annotations

import csv
import json
import math

from core import DIR_OF, rot_seconds

ACT = {"start": 0, "wait": 1, "move": 2, "turn": 3, "pick": 4,
       "drop": 5, "charge": 6}
WORK = {2, 3, 4, 5}          # 消耗 1 千瓦秒/秒 的动作


def read_csv(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def load_paths(path, nx, ny, horizon, overrun=None):
    """返回 (cars, issues)，逐秒展开到 horizon。

    每台车的分段必须从 t=0 开始、首尾连续且不重叠；文件结束后的时刻才补
    原地等待。中间缺口不再用后一段的值静默覆盖。
    """
    with open(path, encoding="utf-8-sig", newline="") as f:
        return _expand_paths(csv.DictReader(f), nx, ny, horizon, overrun)


def _expand_paths(records, nx, ny, horizon, overrun):
    raw = {}
    issues = []
    for ln, r in enumerate(records, 2):
        try:
            v = (r["AGV编号"] or "").strip()
            if not v:
                raise ValueError("AGV编号为空")
            t0, t1 = int(r["起始时刻"]), int(r["结束时刻"])
            x, y = int(r["横坐标"]), int(r["纵坐标"])
            h = int(r["朝向"])
            if h not in range(4):
                raise ValueError(f"朝向非法 {h}")
            action_name = r["动作"].strip()
            if action_name not in ACT:
                raise ValueError(f"未知动作 {action_name!r}")
            a = ACT[action_name]
            if a == ACT["start"] and (t0, t1) != (0, 0):
                raise ValueError("start 仅限 t=0")
            if t0 == 0 and a not in (ACT["start"], ACT["wait"]):
                raise ValueError("t=0 必须是初态快照")
            kind_text = r["车型"].strip()
            if kind_text not in ("全向", "差速"):
                raise ValueError(f"未知车型 {kind_text!r}")
        except (KeyError, ValueError, TypeError, AttributeError) as exc:
            issues.append(f"路径第 {ln} 行字段非法：{exc}")
            continue
        if t0 < 0 or t1 < t0:
            issues.append(f"{v} 路径时段非法 [{t0},{t1}]")
            continue
        if not (0 <= x < nx and 0 <= y < ny):
            issues.append(f"{v} 路径第 {ln} 行坐标越界 ({x},{y})")
            continue
        ci = x * ny + y
        if t1 > horizon:
            if overrun is not None:
                overrun[v] = max(overrun.get(v, 0), t1)
            else:
                issues.append(f"{v} 轨迹超出仿真时长")
            if t0 > horizon:
                continue
            t1 = horizon
        kind = "diff" if kind_text == "差速" else "omni"
        raw.setdefault(v, []).append((t0, t1, ci, a, h, kind))

    cars = {}
    for v, rows in raw.items():
        rows.sort(key=lambda z: (z[0], z[1]))
        kind = rows[0][5]
        if any(r[5] != kind for r in rows):
            issues.append(f"{v} 路径中的车型不一致")
        cells, acts, heads = [], [], []
        expected = 0
        for t0, t1, ci, a, h, _ in rows:
            if t0 != expected:
                issues.append(f"{v} 轨迹在 {expected}–{t0} 之间存在缺口或重叠")
            if t1 < expected:
                issues.append(f"{v} 轨迹时段重叠：[{t0},{t1}]，"
                              f"上一段结束于 {expected - 1}")
                continue
            if t1 >= len(cells):
                pad = t1 + 1 - len(cells)
                cells.extend([ci] * pad)
                acts.extend([a] * pad)
                heads.extend([h] * pad)
            expected = t1 + 1
        if not cells:
            issues.append(f"{v} 没有有效轨迹段")
            continue
        if len(cells) <= horizon:
            cells.extend([cells[-1]] * (horizon + 1 - len(cells)))
            acts.extend([ACT["wait"]] * (horizon + 1 - len(acts)))
            heads.extend([heads[-1]] * (horizon + 1 - len(heads)))
        cars[v] = (cells, acts, heads, kind)
    return cars, issues


def verify(map_path, task_path, plan_path, path_path, horizon=4800,
           warm=600, win_end=4200, limit=None, fleet_path=None,
           fleet_kind="original", fleet_n=None, expected_case=None,
           strict_tasks=True, require_release=True):
    with open(map_path, encoding="utf-8-sig") as f:
        mp = json.load(f)
    nx, ny = int(mp["列数"]), int(mp["行数"])
    rt = mp["运行参数"]
    U = {o["编号"]: (int(o["横坐标"]), int(o["纵坐标"])) for o in mp["上料点"]}
    # D 同时保留所属卡位；缺少归属的旧测试地图在 strict_tasks=False 时兼容。
    D = {o["编号"]: ((int(o["横坐标"]), int(o["纵坐标"])),
                     (o.get("所属发运卡位") or "").strip())
         for o in mp["下料点"]}
    cards = {o["编号"] for o in mp.get("发运卡位", [])}
    chargers = {(int(o["横坐标"]), int(o["纵坐标"]))
                for o in mp.get("充电位", [])}
    blocked = {(int(p[0]), int(p[1])) for p in mp["障碍物坐标"]}
    nblock = len(blocked)
    blocked.update((int(p["横坐标"]), int(p["纵坐标"]))
                   for p in mp.get("发运卡位", []))
    errs = []

    def read_with_fields(path):
        with open(path, encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            return list(reader), reader.fieldnames or []

    task_rows, task_fields = read_with_fields(task_path)
    required_task_fields = [
        "任务编号", "到达时刻(秒)", "发车时刻(秒)", "上料点", "下料点",
        "发运卡位", "流向编号", "优先级", "最晚完成时刻(秒)"]
    if strict_tasks:
        missing_fields = [k for k in required_task_fields if k not in task_fields]
        if missing_fields:
            errs.append(f"任务表缺少必需列：{','.join(missing_fields)}")
    if limit:
        task_rows = task_rows[:limit]

    tasks = {}
    arrival_batches = {}
    depart_batches = {}
    duplicate_tasks = 0
    bad_task_values = 0
    for line_no, r in enumerate(task_rows, 2):
        tid = (r.get("任务编号") or "").strip()
        if not tid:
            errs.append(f"任务第 {line_no} 行编号为空")
            bad_task_values += 1
            continue
        if tid in tasks:
            duplicate_tasks += 1
            continue
        try:
            arr = float(r["到达时刻(秒)"])
            depart = float(r["发车时刻(秒)"])
            if not (math.isfinite(arr) and math.isfinite(depart)):
                raise ValueError("时刻必须有限")
            if arr < 0 or depart < arr:
                raise ValueError("到达/发车时刻非法")
            u_id = r["上料点"].strip()
            d_id = r["下料点"].strip()
            card = (r.get("发运卡位") or "").strip()
            if u_id not in U or d_id not in D:
                raise ValueError(f"未知点位 U={u_id}, D={d_id}")
            dcell, owner = D[d_id]
            if strict_tasks:
                if card not in cards:
                    raise ValueError(f"未知发运卡位 {card}")
                if not owner or owner != card:
                    raise ValueError(f"D {d_id} 所属卡位 {owner!r} 与任务 {card!r} 不一致")
                flow = (r.get("流向编号") or "").strip()
                expected_flows = {card, card[1:], "F" + card[1:]}
                if flow not in expected_flows:
                    raise ValueError(f"流向 {flow!r} 与卡位 {card!r} 不一致")
                ab = (r.get("到达批次") or "").strip()
                fb = (r.get("发车批次") or "").strip()
                if not ab or not fb:
                    raise ValueError("到达/发车批次为空")
                sig = (arr, u_id)
                if ab in arrival_batches and arrival_batches[ab] != sig:
                    raise ValueError(f"到达批次 {ab} 内时刻或上料点不一致")
                arrival_batches[ab] = sig
                sig2 = (depart, card)
                if fb in depart_batches and depart_batches[fb] != sig2:
                    raise ValueError(f"发车批次 {fb} 内时刻或卡位不一致")
                depart_batches[fb] = sig2
            latest_text = (r.get("最晚完成时刻(秒)") or "").strip()
            latest = float(latest_text) if latest_text else None
            if latest is not None and (not math.isfinite(latest) or latest < 0):
                raise ValueError("最晚完成时刻非法")
            dl = min(arr + float(rt["单笼时限(秒)"]), depart)
            if latest is not None:
                dl = min(dl, latest)
        except (KeyError, TypeError, ValueError) as exc:
            bad_task_values += 1
            if bad_task_values <= 20:
                errs.append(f"任务 {tid or line_no} 字段非法：{exc}")
            continue
        tasks[tid] = dict(
            arrive=arr, deadline=dl, u=U[u_id], d=dcell,
            card=card, priority=r.get("优先级", ""))
    if duplicate_tasks:
        errs.append(f"任务编号重复 {duplicate_tasks} 个")
    if bad_task_values > 20:
        errs.append(f"另有 {bad_task_values - 20} 个非法任务")

    plans, plan_fields = read_with_fields(plan_path)
    required_plan_fields = ["算例编号", "任务编号", "AGV编号", "开始空驶时刻(秒)",
                            "开始取笼时刻(秒)", "放笼完成时刻(秒)"]
    missing_plan_fields = [k for k in required_plan_fields if k not in plan_fields]
    if missing_plan_fields:
        errs.append(f"计划表缺少必需列：{','.join(missing_plan_fields)}")
    seen = set()
    by_car = {}
    plan_case_bad = 0
    for r in plans:
        tid = (r.get("任务编号") or "").strip()
        if tid in seen:
            errs.append(f"任务重复出现：{tid}")
        seen.add(tid)
        if expected_case is not None and (r.get("算例编号") or "").strip() != expected_case:
            plan_case_bad += 1
        by_car.setdefault(r.get("AGV编号", ""), []).append(r)
    if plan_case_bad:
        errs.append(f"计划算例编号与 {expected_case!r} 不一致 {plan_case_bad} 行")
    miss = set(tasks) - seen
    if miss:
        errs.append(f"任务缺失 {len(miss)} 单，例如 {sorted(miss)[:3]}")
    if seen - set(tasks):
        errs.append(f"计划出现未知任务 {len(seen - set(tasks))} 个")

    over = {}
    cars, path_issues = load_paths(path_path, nx, ny, horizon, over)
    errs.extend(path_issues[:20])
    if len(path_issues) > 20:
        errs.append(f"另有轨迹连续性问题 {len(path_issues) - 20} 项")
    if over:
        errs.append(f"轨迹超出仿真时长：{len(over)} 台车，"
                    f"最晚到 {max(over.values())} 秒（上限 {horizon}）")

    T = horizon
    path_vehicle_ids = set(cars)
    fleet_rows = []
    soc0 = {}
    # 官方车队核对：正式运行必须传入 fleet_path。selftest 的临时小图没有
    # 官方车队文件，因此允许省略；这不是对正式结果放宽检查。
    if fleet_path:
        from data_io import HEAD_MAP, KIND_MAP, select_fleet_rows
        fleet_rows_all = select_fleet_rows(fleet_path, None, "original")
        known = {r["AGV编号"] for r in fleet_rows_all}
        unknown = sorted(path_vehicle_ids - known)
        if unknown:
            errs.append(f"轨迹含官方车队之外的车辆 {len(unknown)} 台：{unknown[:3]}")
        if fleet_n is not None:
            if not (1 <= fleet_n <= len(fleet_rows_all)):
                errs.append(f"声明的车队规模 N={fleet_n} 超出官方文件")
            else:
                fleet_rows = select_fleet_rows(fleet_path, fleet_n, fleet_kind)
        else:
            # 未声明 N 时，至少要求所有出现的车辆都能落入某个合法前 N 台
            # 集合；不能仅凭运行车辆数反推并宣称投入规模。
            for n in range(1, len(fleet_rows_all) + 1):
                candidate = select_fleet_rows(fleet_path, n, fleet_kind)
                if path_vehicle_ids <= {r["AGV编号"] for r in candidate}:
                    fleet_rows = candidate
                    break
            if not fleet_rows:
                errs.append("轨迹车辆集合与官方前 N 台/敏感性规则不一致")
        fleet_ids = {r["AGV编号"] for r in fleet_rows}
        outside_n = sorted(path_vehicle_ids - fleet_ids)
        if outside_n:
            errs.append(f"轨迹含声明车队规模/配比之外的车辆 {len(outside_n)} 台："
                        f"{outside_n[:3]}")
        seen_fleet = set()
        for r in fleet_rows:
            v = r["AGV编号"]
            if v in seen_fleet:
                errs.append(f"车队编号重复：{v}")
            seen_fleet.add(v)
            x0, y0 = int(r["横坐标"]), int(r["纵坐标"])
            if not (0 <= x0 < nx and 0 <= y0 < ny):
                errs.append(f"{v} 初始坐标越界 ({x0},{y0})")
                continue
            expected_cell = x0 * ny + y0
            expected_head = HEAD_MAP[r["初始朝向"].strip().upper()]
            expected_kind = KIND_MAP[r["车型"].strip()]
            try:
                soc_pct = float(r["初始电量百分比"])
                if not math.isfinite(soc_pct) or not 0 <= soc_pct <= 100:
                    raise ValueError("必须在 0–100 之间")
                soc0[v] = soc_pct / 100.0
            except (KeyError, TypeError, ValueError) as exc:
                errs.append(f"{v} 初始电量百分比非法：{exc}")
                soc0[v] = 1.0
            if v not in cars:
                # 未出动且没有任何路径段的车辆，按官方初态全程静止占位。
                # 它仍计入车队折旧，也必须阻止其他车辆穿过其初始格。
                cars[v] = ([expected_cell] * (T + 1),
                           [ACT["wait"]] * (T + 1),
                           [expected_head] * (T + 1), expected_kind)
                continue
            cells, acts, heads, kind = cars[v]
            if cells[0] != expected_cell:
                errs.append(f"{v} t=0 位置 {divmod(cells[0], ny)} "
                            f"!= 官方 {(int(r['横坐标']), int(r['纵坐标']))}")
            if heads[0] != expected_head:
                errs.append(f"{v} 初始朝向 {heads[0]} != {expected_head}")
            if kind != expected_kind:
                errs.append(f"{v} 车型 {kind} != {expected_kind}")
    names = list(cars)

    # 1) 逐秒格点占用 + 对向边
    cell_conf = edge_conf = 0
    first_cell = first_edge = None
    for t in range(T + 1):
        occ = {}
        edges = set()
        for v in names:
            cells = cars[v][0]
            if t >= len(cells):
                continue
            ci = cells[t]
            if ci in occ:
                cell_conf += 1
                if first_cell is None:
                    first_cell = (t, v, occ[ci])
            else:
                occ[ci] = v
            if t > 0:
                p = cells[t - 1]
                if p != ci:
                    if (ci, p) in edges:
                        edge_conf += 1
                        if first_edge is None:
                            first_edge = (t, v, p, ci)
                    edges.add((p, ci))
    if cell_conf:
        errs.append(f"同格冲突 {cell_conf} 次，首例 t={first_cell[0]} "
                    f"{first_cell[1]} 与 {first_cell[2]}")
    if edge_conf:
        errs.append(f"对向交换 {edge_conf} 次，首例 t={first_edge[0]} "
                    f"{first_edge[1]} {first_edge[2]}->{first_edge[3]}")

    # 2) 越界/障碍/移动合法性/转向
    bad_cell = bad_move = bad_turn = bad_action = 0
    first_turn = None
    handling = {}
    for v in names:
        cells, acts, heads, kind = cars[v]
        segments = handling[v] = []
        turn_seconds = 0
        for t in range(T + 1):
            x, y = divmod(cells[t], ny)
            if not (0 <= x < nx and 0 <= y < ny) or (x, y) in blocked:
                bad_cell += 1
        for t in range(1, T + 1):
            p, q = cells[t - 1], cells[t]
            act = acts[t]
            # 导出轨迹在转向结束后的第一秒更新朝向，也接受末个 turn 秒更新。
            # 一段连续 turn 只能使用一次，wait/取放秒均不能充当转向。
            if act == ACT["turn"]:
                turn_seconds += 1
            if heads[t] != heads[t - 1] or (turn_seconds and act != ACT["turn"]):
                need = rot_seconds(heads[t - 1], heads[t], kind, rt)
                if turn_seconds != need:
                    bad_turn += 1
                    first_turn = first_turn or (v, t)
                turn_seconds = 0
            if act in (ACT["pick"], ACT["drop"]):
                if acts[t - 1] != act:
                    start = t
                if t == T or acts[t + 1] != act:
                    segments.append((act, start, t))
            if p == q:
                if acts[t] == ACT["move"]:
                    bad_action += 1
                continue
            # 位移秒必须标为 move，否则把行驶改成 wait 就能漏计能耗。
            if acts[t] != ACT["move"]:
                bad_action += 1
            px, py = divmod(p, ny)
            qx, qy = divmod(q, ny)
            if abs(px - qx) + abs(py - qy) != 1:
                bad_move += 1
                continue
            nd = DIR_OF[(qx - px, qy - py)]
            if kind == "diff" and heads[t] != nd:
                bad_turn += 1
                first_turn = first_turn or (v, t)
        if turn_seconds:
            bad_turn += 1
            first_turn = first_turn or (v, T)
    if bad_cell:
        errs.append(f"越界或穿障碍 {bad_cell} 次")
    if bad_move:
        errs.append(f"非法移动 {bad_move} 次")
    if bad_action:
        errs.append(f"动作与位移不一致 {bad_action} 次")
    if bad_turn:
        errs.append(f"转向口径不符 {bad_turn} 次，首例 {first_turn[0]} t={first_turn[1]}")

    # 3) 任务执行：点位、时长、到达约束、截止、见证计划与真实轨迹对账
    late = beyond = early = bad_pt = bad_dur = bad_start = bad_witness = 0
    finish = {}
    expected_handling = {}
    for v, rows in by_car.items():
        if v not in cars:
            errs.append(f"计划引用了不存在的车辆 {v}")
            continue
        cells, acts, heads, kind = cars[v]
        prev_end = 0
        expected = expected_handling[v] = []
        ps = int(rt["取笼耗时(秒)"]["差速" if kind == "diff" else "全向"])
        ds = int(rt["放笼耗时(秒)"])

        def plan_start_key(r):
            try:
                return int(r["开始空驶时刻(秒)"])
            except (KeyError, TypeError, ValueError):
                return 10 ** 18

        for r in sorted(rows, key=plan_start_key):
            tid = (r.get("任务编号") or "").strip()
            tk = tasks.get(tid)
            if tk is None:
                continue
            try:
                s = int(r["开始空驶时刻(秒)"])
                pk = int(r["开始取笼时刻(秒)"])
                fn = int(r["放笼完成时刻(秒)"])
                if min(s, pk, fn) < 0:
                    raise ValueError("时刻为负")
            except (KeyError, TypeError, ValueError):
                bad_witness += 1
                continue
            if s < prev_end or s > pk:
                bad_start += 1
            if pk > T or fn > T or pk + ps > fn - ds:
                bad_pt += 1
                if fn > T:
                    beyond += 1
                continue
            ui = tk["u"][0] * ny + tk["u"][1]
            di = tk["d"][0] * ny + tk["d"][1]
            expected.extend(((ACT["pick"], pk + 1, pk + ps),
                             (ACT["drop"], fn - ds + 1, fn)))
            if cells[pk] != ui or cells[fn] != di:
                bad_pt += 1
            if pk < tk["arrive"]:
                early += 1
            if require_release and s < tk["arrive"]:
                errs.append(f"{tid} 任务到达前开始空驶 {s} < {tk['arrive']}")
            if fn > tk["deadline"]:
                late += 1
            if fn > T:
                beyond += 1
            finish[tid] = fn
            prev_end = fn
    # 计划已按车排序且不重叠，逐段相等即保证空载→取一笼→放同一笼→空载。
    # 位移只能是 move，因此已核对起止点的整段取放也必须原地完成。
    for v, actual in handling.items():
        expected = expected_handling.get(v, [])
        if actual != expected:
            bad_dur += 1
            if bad_dur <= 5:
                i = next((i for i, pair in enumerate(zip(actual, expected))
                          if pair[0] != pair[1]), min(len(actual), len(expected)))
                errs.append(f"{v} 取放动作未匹配计划，段 {i+1} "
                            f"实际 {actual[i:i+1]}，计划 {expected[i:i+1]}")
    if bad_start:
        errs.append(f"车辆提前开启下一任务或空驶/取笼时刻倒置 {bad_start} 次")
    if bad_witness:
        errs.append(f"计划空驶/取笼/放笼时刻非法 {bad_witness} 行")
    if bad_pt:
        errs.append(f"取/放点位或时刻不符 {bad_pt} 次")
    if bad_dur:
        errs.append(f"取/放时长或见证时刻与轨迹不符 {bad_dur} 次")
    if early:
        errs.append(f"到达前取笼 {early} 单")
    if late:
        errs.append(f"超过单笼截止时刻 {late} 单")
    if beyond:
        errs.append(f"放笼完成超过仿真时长 {beyond} 单")

    # 3b) 电量与充电见证。正式调用总有 fleet_path；省略车队的临时 selftest
    # 无法知道初始 SOC，因此明确标记未核验，而不是假设满电后声称已检查。
    energy_checked = bool(fleet_path and soc0)
    min_soc_pct = None
    charge_seconds = 0
    low_without_charge = energy_reserve_bad = charge_conflicts = 0
    bad_charge_location = left_before_full = 0
    if energy_checked:
        capacity_ws = float(rt.get("满电容量(千瓦时)", 4.0)) * 3600.0
        charge_rate = float(rt.get("充电功率(千瓦)", 8.0))
        work_rate = float(rt.get("工作功率(千瓦)", 1.0))
        low_fraction = float(rt.get("低电量触发(%)", 20.0)) / 100.0
        all_min_fraction = 1.0
        charge_occupied = {}
        for v in names:
            if v not in soc0:
                continue
            cells, acts, heads, kind = cars[v]
            prefix_work = [0.0] * (T + 2)
            for t in range(1, T + 1):
                prefix_work[t] = prefix_work[t - 1] + (
                    work_rate if acts[t] in WORK else 0.0)
            starts = {}
            for r in by_car.get(v, []):
                tid = (r.get("任务编号") or "").strip()
                tk = tasks.get(tid)
                if tk is None:
                    continue
                try:
                    s, fn = int(r["开始空驶时刻(秒)"]), int(r["放笼完成时刻(秒)"])
                except (KeyError, TypeError, ValueError):
                    continue
                if 0 <= s <= fn <= T:
                    starts.setdefault(s, []).append((tid, fn, tk))
            soc = max(0.0, min(1.0, soc0[v])) * capacity_ws
            min_soc = soc
            needs_charge = False
            was_charging = False
            for t in range(0, T + 1):
                # 必须在执行 t 秒动作之前检查派单余量，s=0 也不能漏掉。
                for tid, fn, tk in starts.get(t, ()):
                    # 派单前至少应覆盖本单实际作业，以及 D 到最近充电站的
                    # 曼哈顿下界。下界不足必违规；通过它不等于证明充电站
                    # 实时可用，因此这里不宣称完整的充电调度验证。
                    before_work = prefix_work[t - 1] if t > 0 else 0.0
                    task_work = max(0.0, prefix_work[fn] - before_work)
                    if chargers:
                        dx, dy = tk["d"]
                        reserve_dist = min(
                            abs(dx - cx) + abs(dy - cy) for cx, cy in chargers)
                    else:
                        reserve_dist = 0
                    required = task_work + reserve_dist * work_rate
                    if soc + 1e-6 < required:
                        energy_reserve_bad += 1
                act = acts[t]
                cell = cells[t]
                cell_xy = divmod(cell, ny)
                if act == ACT["charge"]:
                    charge_seconds += 1
                    if cell_xy not in chargers:
                        bad_charge_location += 1
                    key = (cell, t)
                    if key in charge_occupied and charge_occupied[key] != v:
                        charge_conflicts += 1
                    charge_occupied[key] = v
                    if soc >= capacity_ws - 1e-6:
                        # 满电后不应继续占用充电位；末尾为截断导出时另行由
                        # horizon 超界检查处理，不把缺段当成已充满。
                        left_before_full += 1
                    soc = min(capacity_ws, soc + charge_rate)
                    needs_charge = False
                    was_charging = True
                else:
                    # 先检查上一充电秒是否已满，再扣离开动作的工作能耗；
                    # t=0 是初始快照，不计一个工作秒。
                    if was_charging and soc < capacity_ws - 1e-6:
                        left_before_full += 1
                    if t >= 1 and act in WORK:
                        soc -= work_rate
                    was_charging = False
                    if soc < low_fraction * capacity_ws:
                        needs_charge = True
                    elif soc >= low_fraction * capacity_ws:
                        needs_charge = False
                if soc < -1e-6:
                    low_without_charge += 1
                    soc = 0.0
                min_soc = min(min_soc, soc)
            if needs_charge:
                low_without_charge += 1
            all_min_fraction = min(all_min_fraction, min_soc / capacity_ws)
        min_soc_pct = round(100.0 * all_min_fraction, 3)
        if low_without_charge:
            errs.append(f"电量耗尽或低电后未充电 {low_without_charge} 车次")
        if energy_reserve_bad:
            errs.append(f"派单电量不足以覆盖本单及前往充电站的最短余量 "
                        f"{energy_reserve_bad} 单")
        if bad_charge_location:
            errs.append(f"充电动作不在充电格 {bad_charge_location} 秒")
        if charge_conflicts:
            errs.append(f"同一充电格同时两车充电 {charge_conflicts} 秒")
        if left_before_full:
            errs.append(f"未满电即离开充电站或满电仍充电 {left_before_full} 次")

    # 4) 指标
    INF_T = 10 ** 9
    win = sum(1 for f in finish.values() if warm < f <= win_end)
    pre = sum(1 for f in finish.values() if f <= warm)
    tail = sum(1 for f in finish.values() if f > win_end)
    b0 = sum(1 for tid, tk in tasks.items()
             if tk["arrive"] <= warm and finish.get(tid, INF_T) > warm)
    b1 = sum(1 for tid, tk in tasks.items()
             if tk["arrive"] <= win_end and finish.get(tid, INF_T) > win_end)
    b2 = sum(1 for tid, tk in tasks.items()
             if tk["arrive"] <= horizon and finish.get(tid, INF_T) > horizon)
    dist = work = 0
    for v in names:
        cells, acts, heads, kind = cars[v]
        for t in range(1, T + 1):
            if cells[t] != cells[t - 1]:
                dist += 1
            if acts[t] in WORK:
                work += 1

    return dict(
        tasks=len(tasks), planned=len(plans), served=len(finish),
        window=win, warm=pre, tail=tail,
        throughput=win / ((win_end - warm) / 3600.0),
        backlog_begin=b0, backlog_end=b1, backlog_final=b2,
        on_time=len(finish) - late,
        on_time_rate=(len(finish) - late) / max(len(finish), 1),
        late=late, beyond_horizon=beyond,
        last_finish=max(finish.values()) if finish else 0,
        max_single_cage=max((fn - tasks[tid]["arrive"] for tid, fn in finish.items()),
                            default=0),
        distance=dist, work_seconds=work, energy_kwh=work / 3600.0,
        energy_checked=energy_checked, min_soc_pct=min_soc_pct,
        charge_seconds=charge_seconds,
        blocked_cells=nblock, cell_conflicts=cell_conf, edge_conflicts=edge_conf,
        errors=errs,
    )
