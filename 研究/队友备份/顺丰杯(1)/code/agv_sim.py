# -*- coding: utf-8 -*-
"""
顺丰杯 赛题 1.3 —— 转笼中心多 AGV 搬运：起步版仿真内核
================================================================
本文件包含四部分：
  1) 动作原语与 AGV 数据结构
  2) 仿真内核：把动作序列展开成时空轨迹，校验冲突（同格 / 边交换）
  3) 时空 A*（考虑时间维度的路径规划）
  4) 优先规划（prioritized planning）+ 贪心派单，用于随机场景

单位：格子 = 1 米；时间 = 秒；（赛题正式场地 300x200）
说明：本版本用于验证算法骨架，不含电量与充电模型（下一步加）。
"""
from __future__ import annotations

import heapq
import itertools
from dataclasses import dataclass, field
from typing import Iterable

Coord = tuple[int, int]


# --------------------------------------------------------------------------
# 1) 动作原语
# --------------------------------------------------------------------------
@dataclass
class Move:
    """向相邻格移动，耗时 1 秒（每格 1 秒）。"""
    target: Coord


@dataclass
class Wait:
    """原地等待 n 秒（用于让行 / 避让）。"""
    seconds: int = 1


@dataclass
class Pick:
    """取笼：全向车 16 秒、差速车 14 秒。"""
    seconds: int = 16


@dataclass
class Drop:
    """放笼：10 秒。"""
    seconds: int = 10


Action = Move | Wait | Pick | Drop


@dataclass
class AGV:
    id: int
    pos: Coord
    kind: str = "omni"          # omni=全向, diff=差速
    actions: list[Action] = field(default_factory=list)
    # 运行期
    t: int = 0
    trail: list[tuple[int, Coord, str]] = field(default_factory=list)


# --------------------------------------------------------------------------
# 2) 仿真内核：展开时空轨迹 + 冲突校验
# --------------------------------------------------------------------------
class Simulation:
    """离散时间步仿真：整数时刻，每台车恰好占一个格子。"""

    def __init__(self, agvs: Iterable[AGV]):
        self.agvs = list(agvs)

    # ---- 展开动作序列 -> {agv_id: {t: cell}} ----
    def expand(self) -> dict[int, dict[int, Coord]]:
        timelines: dict[int, dict[int, Coord]] = {}
        for agv in self.agvs:
            t = 0
            pos = agv.pos
            line: dict[int, Coord] = {0: pos}
            agv.trail = [(0, pos, "start")]
            for act in agv.actions:
                if isinstance(act, Move):
                    dx, dy = act.target[0] - pos[0], act.target[1] - pos[1]
                    if abs(dx) + abs(dy) != 1:
                        raise ValueError(f"AGV{agv.id} 非法移动 {pos}->{act.target}")
                    pos = act.target
                    t += 1
                    line[t] = pos
                    agv.trail.append((t, pos, "move"))
                elif isinstance(act, Wait):
                    t += act.seconds
                    line[t] = pos
                    agv.trail.append((t, pos, "wait"))
                elif isinstance(act, Pick):
                    t += act.seconds
                    line[t] = pos
                    agv.trail.append((t, pos, "pick"))
                elif isinstance(act, Drop):
                    t += act.seconds
                    line[t] = pos
                    agv.trail.append((t, pos, "drop"))
                else:
                    raise TypeError(f"未知动作 {act!r}")
            timelines[agv.id] = line
            agv.t = t
        return timelines

    # ---- 冲突校验 ----
    def validate(self, timelines: dict[int, dict[int, Coord]] | None = None
                 ) -> tuple[list[str], int]:
        tl = timelines or self.expand()
        horizon = max(max(l) for l in tl.values() if l) if tl else 0
        errors: list[str] = []

        # 同格冲突（同一时刻同一格）
        for t in range(horizon + 1):
            occ: dict[Coord, list[int]] = {}
            for aid, line in tl.items():
                if t in line:
                    occ.setdefault(line[t], []).append(aid)
            for cell, ids in occ.items():
                if len(ids) > 1:
                    errors.append(f"t={t} 同格冲突 {cell}: AGV{ids}")

        # 边交换冲突（连续两个时刻沿同一条边对头交换）
        for t in range(horizon):
            for a, b in itertools.combinations(tl, 2):
                la, lb = tl[a], tl[b]
                if t in la and t + 1 in la and t in lb and t + 1 in lb:
                    if la[t] == lb[t + 1] and la[t + 1] == lb[t]:
                        errors.append(
                            f"t={t}->{t+1} 边交换冲突: AGV{a}{la[t]}->{la[t+1]} / "
                            f"AGV{b}{lb[t]}->{lb[t+1]}")
        return errors, horizon

    # ---- 汇总指标 ----
    def report(self) -> str:
        errors, makespan = self.validate()
        lines = []
        for agv in self.agvs:
            moves = sum(1 for _, _, k in agv.trail if k == "move")
            lines.append(f"  AGV{agv.id}: 结束 t={agv.t:>3}s  移动 {moves:>2} 格")
        tail = f"  makespan = {makespan}s, 冲突 = {len(errors)}"
        if errors:
            tail += "\n  " + "\n  ".join(errors[:5])
        return "\n".join(lines) + "\n" + tail


# --------------------------------------------------------------------------
# 3) 时空 A*（state = (cell, t)），带预约表
# --------------------------------------------------------------------------
def bfs_dist(free, goal: Coord) -> dict[Coord, int]:
    """从 goal 做 BFS，得到每个可通行格到 goal 的最短距离（精确启发式）。"""
    from collections import deque
    dist = {goal: 0}
    dq = deque([goal])
    while dq:
        c = dq.popleft()
        for n in ((c[0] + 1, c[1]), (c[0] - 1, c[1]),
                  (c[0], c[1] + 1), (c[0], c[1] - 1)):
            if free(n) and n not in dist:
                dist[n] = dist[c] + 1
                dq.append(n)
    return dist


def spatio_temporal_astar(start: Coord, goal: Coord, t0: int, grid_free,
                          reserved: dict[Coord, set[int]],
                          blocked_moves: set[tuple[Coord, Coord, int]],
                          hmap: dict[Coord, int] | None = None,
                          slack: int = 40) -> list[tuple[int, Coord]] | None:
    """在时空图上搜一条从 (start, t0) 到 (goal, *) 的无冲突路径。
    hmap 为 BFS 精确距离（缺省时退化为曼哈顿距离）；
    slack 为允许的超出行程时间（越小越快，太小可能无解）。
    """
    if hmap is None:
        hmap = {}

    def h(c: Coord) -> int:
        return hmap.get(c, abs(c[0] - goal[0]) + abs(c[1] - goal[1]))

    dmin = h(start)
    if dmin == 0:
        return [(t0, start)]
    t_cap = dmin + slack

    start_state = (start, t0)
    open_heap = [(h(start), 0, start_state)]
    best: dict[tuple[Coord, int], int] = {start_state: 0}
    parent: dict[tuple[Coord, int], tuple[Coord, int] | None] = {start_state: None}

    while open_heap:
        f, g, state = heapq.heappop(open_heap)
        cell, t = state
        if cell == goal:
            path = []
            cur = state
            while cur is not None:
                path.append((cur[1], cur[0]))
                cur = parent[cur]
            return list(reversed(path))
        if t - t0 >= t_cap:
            continue
        if g > best.get(state, 1 << 30):
            continue

        for nxt in ((cell[0] + 1, cell[1]), (cell[0] - 1, cell[1]),
                    (cell[0], cell[1] + 1), (cell[0], cell[1] - 1), cell):
            if not grid_free(nxt):
                continue
            nt = t + 1
            if nt in reserved.get(nxt, set()):
                continue
            if nxt != cell and (cell, nxt, t) in blocked_moves:
                continue
            if nxt != cell and (nxt, cell, t) in blocked_moves:
                continue
            nstate = (nxt, nt)
            ng = g + (0 if nxt == cell else 1)
            if ng < best.get(nstate, 1 << 30):
                best[nstate] = ng
                parent[nstate] = state
                heapq.heappush(open_heap, (ng + h(nxt), ng, nstate))
    return None


# --------------------------------------------------------------------------
# 4) 优先规划：按顺序给每台车规划，先规划者的时空占位写入预约表
# --------------------------------------------------------------------------
def prioritized_plan(agvs: list[AGV], goals: dict[int, Coord],
                     grid_free, t_start: int = 0):
    from collections import defaultdict
    reserved: dict[Coord, set[int]] = defaultdict(set)
    blocked_moves: set[tuple[Coord, Coord, int]] = set()
    result: dict[int, list[tuple[int, Coord]]] = {}

    for agv in sorted(agvs, key=lambda a: -abs(a.pos[0] - goals[a.id][0])
                      - abs(a.pos[1] - goals[a.id][1])):
        path = spatio_temporal_astar(agv.pos, goals[agv.id], t_start,
                                     grid_free, reserved, blocked_moves)
        if path is None:
            return None, f"AGV{agv.id} 无可行路径（拥堵）"
        result[agv.id] = path
        for (t, cell) in path:
            reserved[cell].add(t)
        for (t, cell), (t2, cell2) in zip(path, path[1:]):
            if cell != cell2:
                blocked_moves.add((cell2, cell, t))   # 禁止他人反向交换
    return result, "ok"


# --------------------------------------------------------------------------
# 5) 5x5 手算例（官方基准 22 秒）
# --------------------------------------------------------------------------
def hand_case():
    """按赛题原文给定的一条可核验路径构造动作序列，验证内核输出 22 秒且无冲突。"""
    # AGV1: (0,0) -> (4,0) 取笼 -> (4,4) 放笼
    a1 = [Move((i, 0)) for i in range(1, 5)] + [Pick(2)]
    a1 += [Move((4, i)) for i in range(1, 5)] + [Drop(2)]

    # AGV2: (2,2) -> (2,3) -> (1,3) -> (0,3) -> (0,4) 取笼 -> 左移回 (0,0) 放笼 -> 移到 (0,1) 让位
    a2 = [Move((2, 3)), Move((1, 3)), Move((0, 3)), Move((0, 4)), Pick(2)]
    a2 += [Move((0, 3)), Move((0, 2)), Move((0, 1)), Move((0, 0))]
    a2 += [Drop(2), Move((0, 1))]

    # AGV3: (4,2) -> (0,2) 取笼 -> 回 (4,2) 放笼 -> (4,0) 取笼 -> (0,0) 放笼
    a3 = [Move((i, 2)) for i in range(3, -1, -1)] + [Pick(2)]
    a3 += [Move((i, 2)) for i in range(1, 5)] + [Drop(2)]
    a3 += [Move((4, 1)), Move((4, 0)), Pick(2)]
    a3 += [Move((i, 0)) for i in range(3, -1, -1)] + [Drop(2)]

    agvs = [AGV(1, (0, 0), actions=a1),
            AGV(2, (2, 2), actions=a2),
            AGV(3, (4, 2), actions=a3)]
    sim = Simulation(agvs)
    return sim


if __name__ == "__main__":
    print("=" * 60)
    print("5x5 手算例（官方基准 22 秒）")
    print("=" * 60)
    sim = hand_case()
    print(sim.report())
