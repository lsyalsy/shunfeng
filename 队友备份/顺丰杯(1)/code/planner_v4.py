# -*- coding: utf-8 -*-
"""
planner_v4.py —— 按赛题 1.3 要求一次到位的完整版

本版修正/补齐四项：
  1) 电量预判：接单前先算"跑完这单 + 还能到充电站"，不够就不派（不再掉到 8%）
  2) 差速转向：差速车每 90° 转向 2 秒（全向车横移不耗时），走时插入原地等待
  3) 死锁规避：某格被堵超过 reroute_after 秒，自动改道绕开该格（看门狗）
  4) 吞吐口径：按 600–4200 秒计量窗统计 R = N/Δt，分别报预热/窗口/收尾

调用：
    from planner_v4 import Config, build_v4, metrics_v4
    cfg = Config(parking=..., stations=..., kinds=[...])
    st, served, unserved, packed = build_v4(grid, jobs, starts, cfg)
    m = metrics_v4(st, served, unserved, packed, cfg, len(jobs))
"""

from __future__ import annotations

from dataclasses import dataclass, field

from fast_planner import Grid, Job, Reservation, AgvState

Coord = tuple[int, int]
DIRS = {(1, 0): 0, (0, 1): 1, (-1, 0): 2, (0, -1): 3}


@dataclass
class Config:
    # 电池（赛题参数）
    capacity_kwh: float = 4.0
    draw_kw: float = 1.0
    charge_kw: float = 8.0
    reserve_ratio: float = 0.20
    init_soc: float = 1.0
    price_kwh: float = 0.8
    price_agv: float = 60000.0
    # 车辆
    kinds: list[str] = field(default_factory=list)   # "omni" / "diff"
    headings: list[int] = field(default_factory=list)  # 每车初始朝向 0东1北2西3南
    soc0: list[float] = field(default_factory=list)    # 每车初始电量比例
    turn_90_s: int = 2          # 差速车 90° 转向耗时
    # 设施
    parking: list[Coord] = field(default_factory=list)
    stations: list[Coord] = field(default_factory=list)
    # 作业
    pick_s: int = 16
    drop_s: int = 10
    pick_s_diff: int = 14
    # 计量窗
    window: tuple[int, int] = (600, 4200)
    # 看门狗
    reroute_after: int = 25
    max_wait: int = 400

    @property
    def reserve_kwh(self) -> float:
        return self.capacity_kwh * self.reserve_ratio

    def pick_time(self, kind: str) -> int:
        return self.pick_s_diff if kind == "diff" else self.pick_s


# --------------------------------------------------------------------------
# 转向感知的行走：返回逐秒占用表 [(t, cell), ...]
# --------------------------------------------------------------------------
def walk_turn(grid: Grid, res: Reservation, start: Coord, goal: Coord,
              t0: int, heading: int, kind: str, cfg: Config,
              watchdog: bool = True):
    path = grid.path(start, goal)
    if path is None:
        return None

    occ: list[tuple[int, Coord]] = [(t0, start)]
    t, cur, hd = t0, start, heading
    stuck = 0
    reroutes = 0

    def try_move(nxt, cur_cell, t_now, head):
        """返回 (新增等待秒数, 新朝向) 或 None 表示被占。"""
        d = (nxt[0] - cur_cell[0], nxt[1] - cur_cell[1])
        nd = DIRS[d]
        turn = 0
        if kind == "diff" and nd != head:
            diff = (nd - head) % 4
            turn = cfg.turn_90_s * (diff if diff <= 2 else 4 - diff)
        return turn, nd

    i = 1
    while i < len(path):
        nxt = path[i]
        turn, nd = try_move(nxt, cur, t, hd)
        # 转向耗时：原地等 turn 秒
        blocked_turn = turn
        # 目标格是否被占（含转向期间）
        busy = False
        for k in range(blocked_turn + 1):
            if res.is_blocked(nxt, t + k + 1):
                busy = True
                break
        if busy or (nxt, cur, t) in res.moves:
            # 原地等待 1 秒
            occ.append((t + 1, cur))
            t += 1
            stuck += 1
            if watchdog and stuck == cfg.reroute_after and reroutes < 3:
                # 看门狗：把堵住的格子加入避让集，重新搜路（最多 3 次）
                alt = grid.path_avoiding(cur, goal, {nxt})
                reroutes += 1
                if alt is not None and len(alt) > 1:
                    path = [cur] + alt[1:]
                    i = 1
                    stuck = 0
                    continue
            if stuck > cfg.max_wait:
                return None
            continue
        # 转向等待
        for _ in range(blocked_turn):
            occ.append((t + 1, cur))
            t += 1
        # 移动
        occ.append((t + 1, nxt))
        t += 1
        cur, hd = nxt, nd
        stuck = 0
        i += 1

    return occ, hd


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------
@dataclass
class Log:
    moves: int = 0
    waits: int = 0
    charges: int = 0
    charge_s: int = 0
    parks: int = 0
    jobs: int = 0
    work_s: int = 0
    min_soc: float = 1.0


def build_v4(grid: Grid, jobs: list[Job], starts: list[Coord], cfg: Config):
    res = Reservation()
    n = len(starts)
    kinds = (cfg.kinds + ["omni"] * n)[:n]
    st = {i: AgvState(i, starts[i], 0, [(0, starts[i], "start")]) for i in range(n)}
    soc = {i: cfg.capacity_kwh * (cfg.soc0[i] if i < len(cfg.soc0) else cfg.init_soc)
           for i in range(n)}
    head = {i: (cfg.headings[i] if i < len(cfg.headings) else 0) for i in range(n)}
    log = {i: Log(min_soc=cfg.init_soc) for i in range(n)}
    served, unserved = [], []
    retry = {}

    parking_free = set(cfg.parking)
    parked_at: dict[int, Coord] = {}
    station_busy = {s: 0 for s in cfg.stations}

    def energy_for(i, a: Coord, b: Coord) -> float:
        """耗电估算：用曼哈顿距离近似，避免每单做多次 BFS。"""
        dist = abs(a[0]-b[0]) + abs(a[1]-b[1])
        return dist * cfg.draw_kw / 3600.0

    def commit(i, occ, kind):
        s = st[i]
        res.reserve(occ)
        for (t, c) in occ:
            s.trail.append((t, c, kind))
        s.t, s.pos = occ[-1][0], occ[-1][1]
        secs = len(occ)
        if kind in ("move", "tocharge", "topark"):
            soc[i] = max(0.0, soc[i] - secs * cfg.draw_kw / 3600.0)
            log[i].moves += secs
        elif kind == "wait":
            log[i].waits += secs
        elif kind in ("pick", "drop"):
            soc[i] = max(0.0, soc[i] - secs * cfg.draw_kw / 3600.0)
            log[i].work_s += secs
        if kind != "charge":
            log[i].min_soc = min(log[i].min_soc, soc[i] / cfg.capacity_kwh)

    def go(i, target, kind="move"):
        grid.unpark(st[i].pos)
        r = walk_turn(grid, res, st[i].pos, target, st[i].t, head[i], kinds[i], cfg)
        if r is None:
            grid.parked.clear()
            r = walk_turn(grid, res, st[i].pos, target, st[i].t, head[i], kinds[i], cfg)
        if r is None:
            return False
        occ, head[i] = r
        # 拆分等待与移动：整段按 move 记账即可（等待秒数在 occ 里体现）
        commit(i, occ, kind)
        return True

    def go_charge(i):
        if not cfg.stations:
            return False
        best, best_start = None, None
        d0 = grid.dist_from(st[i].pos)
        for s_cell in cfg.stations:
            if d0[s_cell] >= (1 << 19):
                continue
            arrive = st[i].t + int(d0[s_cell])
            start = max(arrive, station_busy.get(s_cell, 0))
            if best_start is None or start < best_start:
                best, best_start = s_cell, start
        if best is None or not go(i, best, "tocharge"):
            return False
        if best_start > st[i].t:
            commit(i, [(t, st[i].pos) for t in range(st[i].t + 1, best_start + 1)], "wait")
        need = cfg.capacity_kwh - soc[i]
        secs = int(round(need / cfg.charge_kw * 3600.0))
        if secs > 0:
            commit(i, [(t, st[i].pos) for t in range(st[i].t + 1, st[i].t + secs + 1)], "charge")
            soc[i] = cfg.capacity_kwh
            log[i].charges += 1
            log[i].charge_s += secs
            station_busy[best] = st[i].t
        return True

    def park(i):
        if i in parked_at:
            return
        if not cfg.parking:
            # 就地待命：全程占位（后车靠等待/看门狗绕行）
            res.park_from(st[i].pos, st[i].t)
            return
        d0 = grid.dist_from(st[i].pos)          # 一次 BFS：到所有格的距离
        cand = {spot: int(d0[spot]) for spot in parking_free if d0[spot] < (1 << 19)}
        if not cand:
            res.park_from(st[i].pos, st[i].t)
            return
        spot = min(cand, key=cand.get)
        if not go(i, spot, "topark"):
            grid.park(st[i].pos)
            res.park_from(st[i].pos, st[i].t)
            return
        parking_free.discard(spot)
        parked_at[i] = spot
        grid.park(spot)
        res.park_from(spot, st[i].t)
        log[i].parks += 1

    def leave_park(i):
        spot = parked_at.pop(i, None)
        if spot is not None:
            parking_free.add(spot)
            grid.unpark(spot)
            res.unpark(spot)

    jobs = sorted(jobs, key=lambda j: (j.deadline if j.deadline else 1 << 30))

    import sys as _sys
    _total = len(jobs)
    for _idx, job in enumerate(jobs):
        if _idx % 100 == 0:
            print(f'  处理中 {_idx}/{_total} 单...', flush=True)
        # ---- 电量预判 + 选车 ----
        best_i, best_cost = None, None
        for i, s in st.items():
            need = (energy_for(i, s.pos, job.pick) + energy_for(i, job.pick, job.drop)
                    + cfg.pick_time(kinds[i]) * cfg.draw_kw / 3600.0
                    + cfg.drop_s * cfg.draw_kw / 3600.0)
            # 跑完这单后还能到最近充电站
            afters = [abs(c[0]-job.drop[0]) + abs(c[1]-job.drop[1]) for c in cfg.stations]
            need += (min(afters) if afters else 0) * cfg.draw_kw / 3600.0
            if soc[i] < need + cfg.reserve_kwh:
                continue                      # 电量不够，不派这单
            cost = abs(s.pos[0] - job.pick[0]) + abs(s.pos[1] - job.pick[1]) + s.t * 0.8
            if best_cost is None or cost < best_cost:
                best_i, best_cost = i, cost

        if best_i is None:
            # 没有车电量够：先让电量最低的车去充，再排这单（放到队尾）
            i = min(soc, key=soc.get)
            leave_park(i)
            if retry.get(id(job), 0) < 2 and go_charge(i):
                retry[id(job)] = retry.get(id(job), 0) + 1
                park(i)
                jobs.append(job)
                continue
            unserved.append((job, "无车可派"))
            continue

        i = best_i
        leave_park(i)
        if not go(i, job.pick, "move"):
            park(i)
            unserved.append((job, "取货段无路"))
            continue
        pt = cfg.pick_time(kinds[i])
        commit(i, [(t, job.pick) for t in range(st[i].t + 1, st[i].t + pt + 1)], "pick")

        if not go(i, job.drop, "move"):
            park(i)
            unserved.append((job, "放货段无路"))
            continue
        commit(i, [(t, job.drop) for t in range(st[i].t + 1, st[i].t + cfg.drop_s + 1)], "drop")

        served.append((i, job, st[i].t))
        log[i].jobs += 1
        if soc[i] <= cfg.reserve_kwh:
            go_charge(i)
        park(i)

    return st, served, unserved, (log, kinds)


# --------------------------------------------------------------------------
# 指标（按赛题口径）
# --------------------------------------------------------------------------
def metrics_v4(st, served, unserved, packed, cfg: Config, n_jobs: int) -> dict:
    log, kinds = packed
    makespan = max(s.t for s in st.values()) if st else 0
    lo, hi = cfg.window
    pre = sum(1 for (_, _, t) in served if t <= lo)
    win = sum(1 for (_, _, t) in served if lo < t <= hi)
    tail = sum(1 for (_, _, t) in served if t > hi)
    hours = (hi - lo) / 3600.0
    on_time = sum(1 for (_, j, t) in served if j.deadline is None or t <= j.deadline)
    work = sum(v.work_s + v.moves for v in log.values())
    util = work / (makespan * max(len(st), 1)) if makespan else 0

    # 冲突复核（同格）
    occ = {}
    for i, s in st.items():
        for (t, c, k) in s.trail:
            if k in ("move", "pick", "drop", "toppark", "topark", "tocharge", "charge", "wait"):
                occ.setdefault((t, c), set()).add(i)
    conflicts = sum(1 for v in occ.values() if len(v) > 1)

    consumed = sum((v.moves + v.work_s) for v in log.values()) * cfg.draw_kw / 3600.0
    charged = sum(v.charge_s for v in log.values()) * cfg.charge_kw / 3600.0
    dep = cfg.price_agv * (makespan / 3600.0) / 12000.0 * len(st)

    return dict(
        makespan=makespan, served=len(served), unserved=len(unserved), total=n_jobs,
        on_time=on_time, on_time_rate=on_time / max(len(served), 1),
        pre=pre, win=win, tail=tail,
        throughput=win / hours if hours > 0 else 0,
        target_hit=win / hours >= 6000 if hours > 0 else False,
        conflicts=conflicts,
        moves=sum(v.moves for v in log.values()),
        waits=sum(v.waits for v in log.values()),
        util=util, charges=sum(v.charges for v in log.values()),
        charge_min=sum(v.charge_s for v in log.values()) / 60.0,
        consumed=consumed, charged=charged,
        cost=consumed * cfg.price_kwh, dep=dep,
        min_soc=min((v.min_soc for v in log.values()), default=1.0),
    )
