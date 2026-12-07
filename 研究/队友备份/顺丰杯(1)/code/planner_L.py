# -*- coding: utf-8 -*-
"""
planner_L.py —— 按官方「回放校验器」口径实现的调度器（完整可运行）

官方口径（见《练习验证/回放练习.py》）：
  计划只填 6 个字段：算例编号, 任务编号, AGV编号, 开始空驶时刻, 开始取笼时刻, 放笼完成时刻
  校验器按固定规则重推轨迹：
    · 空驶段：先沿纵轴、再沿横轴（去 U）
    · 载货段：先沿横轴、再沿纵轴（去 D）
    · 任务之间：原地等待到下一个"开始空驶时刻"
    · 差速车每 90° 转向 2 秒（掉头 4 秒），转向占格；全向车平移，无转向耗时
    · 取笼 全向16/差速14 秒，放笼 10 秒
  ⇒ 可控变量只有「谁做哪一单」和「几点开始空驶」。

本模块 = L 形路线生成 + 出发时刻搜索 + 逐秒格点/边冲突检测 + 见证计划导出。

用法：
    from planner_L import solve_L, export_witness, verify_plan
    rows, stats = solve_L(map_json, tasks, cars, horizon=600)
    export_witness("见证计划.csv", rows)
"""
from __future__ import annotations

from dataclasses import dataclass, field

Coord = tuple[int, int]
FACES = {(1, 0): 0, (0, -1): 1, (-1, 0): 2, (0, 1): 3}   # 东/北/西/南
FACING = {"北": 0, "东": 1, "南": 2, "西": 3}


@dataclass
class CarL:
    i: int
    pos: Coord
    kind: str = "全向"
    head: int = 0
    free_t: int = 0
    trace: list = field(default_factory=list)
    n_jobs: int = 0
    dist: int = 0

    def __post_init__(self):
        # 兼容 'omni'/'diff' 与 '全向'/'差速' 两种写法
        self.kind = {'omni': '全向', 'diff': '差速'}.get(self.kind, self.kind)


def _turn(head: int, nd: int, kind: str, rt: dict) -> int:
    if nd == head:
        return 0
    d = abs(nd - head)
    d = min(d, 4 - d)
    if kind == "差速":
        return d * int(rt["旋转耗时(秒)"].get("差速", 2))
    return 0


def leg(pos: Coord, head: int, target: Coord, axes: tuple[int, int],
        kind: str, rt: dict):
    """按官方规则走一条 L 形腿；返回 (逐格序列, 末端朝向, 转向占格展开后的完整序列)。"""
    cells: list[Coord] = []
    p, hd = pos, head
    for axis in axes:
        while p[axis] != target[axis]:
            delta = 1 if target[axis] > p[axis] else -1
            dx, dy = (delta, 0) if axis == 0 else (0, delta)
            nd = FACES[(dx, dy)]
            for _ in range(_turn(hd, nd, kind, rt)):
                cells.append(p)
            hd = nd
            p = (p[0] + dx, p[1] + dy)
            cells.append(p)
    return cells, hd


def plan_task(car: CarL, u: Coord, d: Coord, arrive: int, deadline: int,
              rt: dict, occ: dict, moves: set, horizon: int = 600):
    """为车找最早可行的"开始空驶时刻"。返回 (start, pick_start, drop_end, trace, head) 或 None。"""
    pick_s = int(rt["取笼耗时(秒)"].get(car.kind, 16))
    drop_s = int(rt["放笼耗时(秒)"]) if not isinstance(rt["放笼耗时(秒)"], dict) \
        else int(rt["放笼耗时(秒)"].get(car.kind, 10))

    road_u, hd1 = leg(car.pos, car.head, u, (1, 0), car.kind, rt)   # 先纵后横
    road_d, hd2 = leg(u, hd1, d, (0, 1), car.kind, rt)              # 先横后纵

    for start in range(car.free_t, car.free_t + horizon):
        # 出发前在原地等待也要占格，必须无冲突才能选这个出发时刻
        if any(tt in occ.get(car.pos, ()) for tt in range(car.free_t + 1, start)):
            continue
        t = start
        trace: list[tuple[int, Coord]] = []
        prev, cur = None, car.pos
        ok = True

        for cell in road_u:
            t += 1
            if t in occ.get(cell, ()) or (cell, cur, t - 1) in moves:
                ok = False
                break
            trace.append((t, cell))
            prev, cur = cur, cell
        if not ok:
            continue

        # 到得早就在 U 点等（占格）
        if t + 1 < arrive:
            if any(tt in occ.get(u, ()) for tt in range(t + 1, arrive)):
                continue
            for tt in range(t + 1, arrive):
                trace.append((tt, u))
            t = arrive - 1

        pick_start = t + 1
        for _ in range(pick_s):
            t += 1
            if t in occ.get(u, ()):
                ok = False
                break
            trace.append((t, u))
        if not ok:
            continue

        cur = u
        for cell in road_d:
            t += 1
            if t in occ.get(cell, ()) or (cell, cur, t - 1) in moves:
                ok = False
                break
            trace.append((t, cell))
            cur = cell
        if not ok:
            continue

        for _ in range(drop_s):
            t += 1
            if t in occ.get(d, ()):
                ok = False
                break
            trace.append((t, d))
        if not ok:
            continue

        if t > deadline:
            return None
        return start, pick_start, t, trace, hd2
    return None


def _commit(car: CarL, trace, occ, moves):
    prev = None
    steps = 0
    for (t, cell) in trace:
        occ.setdefault(cell, set()).add(t)
        if prev is not None and prev[1] != cell:
            moves.add((cell, prev[1], t - 1))
            steps += 1
        prev = (t, cell)
    car.trace.extend(trace)
    car.pos = trace[-1][1]
    car.dist += steps


def solve_L(scene_name: str, tasks, cars: list[CarL], rt: dict,
            horizon: int = 480, log=print):
    """tasks: 需含 tid / pick / drop / arrive / deadline 字段。返回 (见证计划行, 统计)。"""
    occ: dict[Coord, set] = {}
    moves: set = set()
    rows, unserved = [], []

    tasks = sorted(tasks, key=lambda x: (x.deadline, x.arrive))
    for k, task in enumerate(tasks):
        if k % 500 == 0:
            log(f"  排程中 {k}/{len(tasks)} ...")
        # 候选车：按"最早可开工时刻"排序
        order = sorted(cars, key=lambda c: c.free_t
                       + abs(c.pos[0] - task.pick[0]) + abs(c.pos[1] - task.pick[1]))
        done = False
        for car in order[:15]:
            r = plan_task(car, task.pick, task.drop, int(task.arrive),
                          int(task.deadline), rt, occ, moves, horizon)
            if r is None:
                continue
            start, pick_start, drop_end, trace, hd = r
            pos_before = car.pos
            # 登记任务之间的原地等待（官方校验器也按此刻占格复核）
            for tt in range(car.free_t + 1, start):
                occ.setdefault(pos_before, set()).add(tt)
            _commit(car, trace, occ, moves)
            car.head = hd
            car.free_t = drop_end
            car.n_jobs += 1
            rows.append(dict(算例编号=scene_name, 任务编号=task.tid,
                             AGV编号=f"AGV{car.i+1:03d}",
                             开始空驶时刻=start, 开始取笼时刻=pick_start,
                             放笼完成时刻=drop_end))
            done = True
            break
        if not done:
            unserved.append(task.tid)

    stats = dict(served=len(rows), unserved=len(unserved),
                 makespan=max((r["放笼完成时刻"] for r in rows), default=0),
                 dist=sum(c.dist for c in cars),
                 used_cars=len({r["AGV编号"] for r in rows}))
    return rows, stats


def export_witness(path: str, rows: list[dict]):
    import csv
    cols = ["算例编号", "任务编号", "AGV编号", "开始空驶时刻", "开始取笼时刻", "放笼完成时刻"]
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow({c: r[c] for c in cols})


def verify_plan(scene_name: str, tasks, rows: list[dict], cars0: list[CarL],
                rt: dict):
    """按官方规则重推轨迹，逐秒检查同格冲突与相邻边对向交换。"""
    occ: dict[Coord, set] = {}
    moves: set = set()
    bad_cell = bad_edge = 0
    task_by_id = {t.tid: t for t in tasks}
    by_car = {}
    for r in rows:
        by_car.setdefault(r["AGV编号"], []).append(r)

    for vid, rs in by_car.items():
        car = next(c for c in cars0 if f"AGV{c.i+1:03d}" == vid)
        pos, head, t_prev = car.pos, car.head, 0
        for r in sorted(rs, key=lambda x: x["开始空驶时刻"]):
            task = task_by_id[r["任务编号"]]
            start = r["开始空驶时刻"]
            t_prev = max(t_prev, 0)
            # 等待（占格）
            for tt in range(t_prev + 1, start):
                if tt in occ.get(pos, ()):
                    bad_cell += 1
                occ.setdefault(pos, set()).add(tt)
            cells_u, hd1 = leg(pos, head, task.pick, (1, 0), car.kind, rt)
            cells_d, hd2 = leg(task.pick, hd1, task.drop, (0, 1), car.kind, rt)
            t = start
            prev = pos
            for cell in cells_u + [task.pick] * int(rt["取笼耗时(秒)"][car.kind]) \
                    + cells_d + [task.drop] * 10:
                t += 1
                if t in occ.get(cell, ()):
                    bad_cell += 1
                if (cell, prev, t - 1) in moves:
                    bad_edge += 1
                occ.setdefault(cell, set()).add(t)
                if prev != cell:
                    moves.add((prev, cell, t - 1))
                prev = cell
            pos, head, t_prev = task.drop, hd2, t
    return dict(cell_conflicts=bad_cell, edge_conflicts=bad_edge)
