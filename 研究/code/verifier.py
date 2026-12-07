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

from core import DIR_OF, rot_seconds

ACT = {"start": 0, "wait": 1, "move": 2, "turn": 3, "pick": 4,
       "drop": 5, "charge": 6}
WORK = {2, 3, 4, 5}          # 消耗 1 千瓦秒/秒 的动作


def read_csv(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def load_paths(path, ny, horizon, overrun=None):
    """返回 (cars, issues)，逐秒展开到 horizon。

    每台车的分段必须从 t=0 开始、首尾连续且不重叠；文件结束后的时刻才补
    原地等待。中间缺口不再用后一段的值静默覆盖。
    """
    raw = {}
    issues = []
    for ln, r in enumerate(read_csv(path), 2):
        v = r["AGV编号"]
        try:
            t0, t1 = int(r["起始时刻"]), int(r["结束时刻"])
            x, y = int(r["横坐标"]), int(r["纵坐标"])
            h = int(r["朝向"])
            a = ACT[r["动作"]]
        except (KeyError, ValueError) as exc:
            issues.append(f"路径第 {ln} 行字段非法：{exc}")
            continue
        if t0 < 0 or t1 < t0:
            issues.append(f"{v} 路径时段非法 [{t0},{t1}]")
        ci = x * ny + y
        if t1 > horizon:
            if overrun is not None:
                overrun[v] = max(overrun.get(v, 0), t1)
        kind = "diff" if r["车型"] == "差速" else "omni"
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
            for t in range(max(t0, expected), t1 + 1):
                cells[t] = ci
                acts[t] = a
                heads[t] = h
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
           fleet_kind="original", fleet_n=None):
    with open(map_path, encoding="utf-8") as f:
        mp = json.load(f)
    nx, ny = int(mp["列数"]), int(mp["行数"])
    rt = mp["运行参数"]
    U = {o["编号"]: (int(o["横坐标"]), int(o["纵坐标"])) for o in mp["上料点"]}
    D = {o["编号"]: (int(o["横坐标"]), int(o["纵坐标"])) for o in mp["下料点"]}
    blocked = {(int(p[0]), int(p[1])) for p in mp["障碍物坐标"]}
    nblock = len(blocked)

    tasks = {}
    for r in read_csv(task_path):
        if limit and len(tasks) >= limit:
            break
        latest = (r.get("最晚完成时刻(秒)") or "").strip()
        arr = float(r["到达时刻(秒)"])
        dl = min(arr + float(rt["单笼时限(秒)"]), float(r["发车时刻(秒)"]))
        if latest:
            dl = min(dl, float(latest))
        tasks[r["任务编号"]] = dict(
            arrive=arr, deadline=dl, u=U[r["上料点"]], d=D[r["下料点"]],
            card=r["发运卡位"], priority=r["优先级"])

    plans = read_csv(plan_path)
    errs = []
    seen = set()
    by_car = {}
    for r in plans:
        tid = r["任务编号"]
        if tid in seen:
            errs.append(f"任务重复出现：{tid}")
        seen.add(tid)
        by_car.setdefault(r["AGV编号"], []).append(r)
    miss = set(tasks) - seen
    if miss:
        errs.append(f"任务缺失 {len(miss)} 单，例如 {sorted(miss)[:3]}")
    if seen - set(tasks):
        errs.append(f"计划出现未知任务 {len(seen - set(tasks))} 个")

    over = {}
    cars, path_issues = load_paths(path_path, ny, horizon, over)
    errs.extend(path_issues[:20])
    if len(path_issues) > 20:
        errs.append(f"另有轨迹连续性问题 {len(path_issues) - 20} 项")
    if over:
        errs.append(f"轨迹超出仿真时长：{len(over)} 台车，"
                    f"最晚到 {max(over.values())} 秒（上限 {horizon}）")

    # 官方车队核对：正式运行必须传入 fleet_path。selftest 的临时小图没有
    # 官方车队文件，因此允许省略；这不是对正式结果放宽检查。
    if fleet_path:
        from data_io import HEAD_MAP, KIND_MAP, select_fleet_rows
        if limit is None:
            fleet_rows_all = select_fleet_rows(fleet_path, None, "original")
            known = {r["AGV编号"] for r in fleet_rows_all}
            unknown = sorted(set(cars) - known)
            if unknown:
                errs.append(f"轨迹含官方车队之外的车辆 {len(unknown)} 台：{unknown[:3]}")
            # 优先使用调用方声明的 N；未声明时按车辆集合反推，且要求唯一。
            candidates = ([fleet_n] if fleet_n is not None
                          else range(1, len(fleet_rows_all) + 1))
            matches = []
            for n in candidates:
                if n is None or not (1 <= n <= len(fleet_rows_all)):
                    continue
                rows = select_fleet_rows(fleet_path, n, fleet_kind)
                if {r["AGV编号"] for r in rows} == set(cars):
                    matches.append(rows)
            if not matches:
                errs.append("轨迹车辆集合与声明的前 N 台/敏感性规则不一致")
            else:
                matched = matches[0]
                for r in matched:
                    v = r["AGV编号"]
                    if v not in cars:
                        continue
                    cells, acts, heads, kind = cars[v]
                    expected_cell = int(r["横坐标"]) * ny + int(r["纵坐标"])
                    expected_head = HEAD_MAP.get(r["初始朝向"].strip().upper(), 0)
                    expected_kind = "diff" if KIND_MAP.get(
                        r["车型"].strip(), "omni") == "diff" else "omni"
                    if cells[0] != expected_cell:
                        errs.append(f"{v} t=0 位置 {divmod(cells[0], ny)} "
                                    f"!= 官方 {(int(r['横坐标']), int(r['纵坐标']))}")
                    if heads[0] != expected_head:
                        errs.append(f"{v} 初始朝向 {heads[0]} != {expected_head}")
                    if kind != expected_kind:
                        errs.append(f"{v} 车型 {kind} != {expected_kind}")
        else:
            # --limit 只服务调试：轨迹通常仍含全部 N 台车，按声明 N 核对初态。
            rows = select_fleet_rows(fleet_path, fleet_n, fleet_kind)
            for r in rows:
                v = r["AGV编号"]
                if v not in cars:
                    continue
                cells, acts, heads, kind = cars[v]
                if cells[0] != int(r["横坐标"]) * ny + int(r["纵坐标"]):
                    errs.append(f"{v} t=0 位置与官方不符")
                if heads[0] != HEAD_MAP.get(r["初始朝向"].strip().upper(), 0):
                    errs.append(f"{v} 初始朝向与官方不符")
    T = horizon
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
    bad_cell = bad_move = bad_turn = 0
    for v in names:
        cells, acts, heads, kind = cars[v]
        for t in range(T + 1):
            x, y = divmod(cells[t], ny)
            if not (0 <= x < nx and 0 <= y < ny) or (x, y) in blocked:
                bad_cell += 1
        for t in range(1, T + 1):
            p, q = cells[t - 1], cells[t]
            if p == q:
                continue
            px, py = divmod(p, ny)
            qx, qy = divmod(q, ny)
            if abs(px - qx) + abs(py - qy) != 1:
                bad_move += 1
                continue
            nd = DIR_OF[(qx - px, qy - py)]
            if kind == "diff":
                if heads[t] != nd:
                    bad_turn += 1
                    continue
                need = rot_seconds(heads[t - 1], nd, "diff", rt)
            else:
                need = (rot_seconds(heads[t - 1], heads[t], "omni", rt)
                        if heads[t] != heads[t - 1] else 0)
            if need:
                s = t - 1
                while s - 1 >= 0 and cells[s - 1] == p:
                    s -= 1
                if t - s < need:
                    bad_turn += 1
                else:
                    for k in range(t - need, t):
                        if acts[k] not in (1, 3):
                            bad_turn += 1
                            break
    if bad_cell:
        errs.append(f"越界或穿障碍 {bad_cell} 次")
    if bad_move:
        errs.append(f"非法移动 {bad_move} 次")
    if bad_turn:
        errs.append(f"转向口径不符 {bad_turn} 次")

    # 3) 任务执行：点位、时长、到达约束、截止
    late = beyond = early = bad_pt = bad_dur = bad_start = 0
    finish = {}
    for v, rows in by_car.items():
        if v not in cars:
            errs.append(f"计划引用了不存在的车辆 {v}")
            continue
        cells, acts, heads, kind = cars[v]
        prev_end = 0
        ps = int(rt["取笼耗时(秒)"]["差速" if kind == "diff" else "全向"])
        ds = int(rt["放笼耗时(秒)"])
        for r in sorted(rows, key=lambda z: int(z["开始空驶时刻(秒)"])):
            tid = r["任务编号"]
            tk = tasks.get(tid)
            if tk is None:
                continue
            s = int(r["开始空驶时刻(秒)"])
            pk = int(r["开始取笼时刻(秒)"])
            fn = int(r["放笼完成时刻(秒)"])
            if s < prev_end:
                bad_start += 1
            ui = tk["u"][0] * ny + tk["u"][1]
            di = tk["d"][0] * ny + tk["d"][1]
            if pk > T or fn > T or cells[pk] != ui or cells[fn] != di:
                bad_pt += 1
            else:
                ok = True
                for k in range(pk, pk + ps + 1):
                    if k > T or cells[k] != ui:
                        ok = False
                        break
                if ok:
                    for k in range(pk + 1, pk + ps + 1):
                        if k > T or acts[k] != ACT["pick"]:
                            ok = False
                            break
                if ok:
                    for k in range(fn - ds, fn + 1):
                        if k < 0 or cells[k] != di:
                            ok = False
                            break
                if ok:
                    for k in range(fn - ds + 1, fn + 1):
                        if k < 0 or acts[k] != ACT["drop"]:
                            ok = False
                            break
                if not ok:
                    bad_dur += 1
            if pk < tk["arrive"]:
                early += 1
            if fn > tk["deadline"]:
                late += 1
            if fn > T:
                beyond += 1
            finish[tid] = fn
            prev_end = fn
    if bad_start:
        errs.append(f"车辆提前开启下一任务 {bad_start} 次")
    if bad_pt:
        errs.append(f"取/放点位或时刻不符 {bad_pt} 次")
    if bad_dur:
        errs.append(f"取/放时长不符 {bad_dur} 次")
    if early:
        errs.append(f"到达前取笼 {early} 单")
    if late:
        errs.append(f"超过单笼截止时刻 {late} 单")
    if beyond:
        errs.append(f"放笼完成超过仿真时长 {beyond} 单")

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
        distance=dist, work_seconds=work, energy_kwh=work / 3600.0,
        blocked_cells=nblock, cell_conflicts=cell_conf, edge_conflicts=edge_conf,
        errors=errs,
    )
