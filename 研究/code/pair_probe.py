"""H1 只读对照。每批至多验证一对首轮相邻任务，绝不把试算结果写回派单器。"""
from collections import ChainMap, OrderedDict
from copy import copy
from hashlib import sha256
from heapq import nsmallest
from math import isqrt
from statistics import median
from time import perf_counter

from core import DIR_OF, Reservation


class _Edges:
    """两次试派只允许增量预约。撤销旧回程需单独的事务，本实验跳过。"""
    def __init__(self, base):
        self.base = base
        self.added = set()

    def __contains__(self, edge):
        return edge in self.added or edge in self.base

    def add(self, edge):
        self.added.add(edge)


class _Paths(OrderedDict):
    """复用已缓存的静态路径，但命中时只调整本地 LRU。"""
    def __init__(self, base):
        super().__init__()
        self.base = base

    def get(self, key, default=None):
        if key not in self and key in self.base:
            self[key] = self.base[key]
        return super().get(key, default)


class _Reservations(Reservation):
    def __init__(self, base):
        super().__init__(base.horizon)
        self.revision = base.revision
        self.occ = ChainMap({}, base.occ)
        self.interval_index = ChainMap({}, base.interval_index)
        self.park = base.park.copy()
        self.edges = _Edges(base.edges)

    def add(self, occ, prev=None, me=None):
        # Reservation.add 会原地追加区间并写位图，首次写入前隔离这两个容器。
        for cell in {item[1] for item in occ}:
            if cell not in self.occ.maps[0]:
                row = self.occ.get(cell)
                self.occ[cell] = row.copy() if row is not None else bytearray(self.horizon + 1)
                self.interval_index[cell] = list(self.interval_index.get(cell, ()))
        super().add(occ, prev, me)

    def release_suffix(self, *args):
        raise RuntimeError("H1 不允许撤销回程")


def _grid(source):
    grid = copy(source)
    grid._path_buf = None if source._path_buf is None else source._path_buf.copy()
    grid._fields = ChainMap({}, source._fields)
    grid.local_cache = {}
    grid.local_cache_bytes = 0
    return grid


def _fork(source, ids):
    """共享只读的几何数据和历史，隔离候选、缓存、两辆车及全部试派写入。"""
    q = copy(source)
    q._pair_probe = None
    q.g = _grid(source.g)
    q.res = _Reservations(source.res)
    q._pos = source._pos.copy()
    q.cars = source.cars.copy()
    for i in ids:
        c = q.cars[i] = copy(source.cars[i])
        c.segs = c.segs.copy()
    q._idle_by_home_u = {u: pool.copy() for u, pool in source._idle_by_home_u.items()}
    for name in ("preferred", "_owners", "_pressure", "_protected", "_unused",
                 "_return_rows", "_cut_cache", "standby_cells", "_charger_dist_cache",
                 "_empty_failure_cache", "_failed_attempts", "_route_success_at",
                 "_route_success_streak", "fP", "fU", "fD"):
        setattr(q, name, getattr(source, name).copy())
    q._cuts = {}
    q.plan_rows = []
    q.fail_reasons, q.stage_stats, q.stage_time, q._legfail = {}, {}, {}, {}
    q._reroute_fields = {}
    q._static_paths = _Paths(source._static_paths)
    q.spacetime_fallback = False  # 两个方案均只试首选车的快速路径，不追加 SIPP 搜索
    return q


def _pickup(p, c):
    return int(p.rt["取笼耗时(秒)"]["全向" if c.kind == "omni" else "差速"])


def _estimate(p, task, c, occupied):
    """下界含合法回程切点。排序和试派只比较完整回位的车，忽略转向的下界不作承诺。"""
    ps = _pickup(p, c)
    ds = int(p.rt["放笼耗时(秒)"])
    pos, head, when = c.pos, c.head, max(c.t, p.decision_time)
    u, d = task.pick, task.drop
    earliest = when + int(p.fU[u][pos])
    cut = p._return_cut(c)
    if cut:
        earliest = min(earliest, cut[0] + int(p.fU[u][cut[1]]))
    lower = earliest + ps + int(p.fD[d][u]) + ds
    for goal, field, duration in ((u, p.fU[u], ps), (d, p.fD[d], ds)):
        path = p.g.path(pos, goal, field, head)
        if not path:
            return None
        when += len(path) - 1 + p._path_turn(path, head, c.kind)
        if len(path) > 1:
            head = DIR_OF[tuple(a-b for a, b in zip(path[-1], path[-2]))]
        start = p._free_window(goal, when, duration, c.i)
        for begin, end in sorted(occupied.get(goal, ())):
            if start <= end and begin <= start + duration:
                start = p._free_window(goal, end + 1, duration, c.i)
        when = start + duration
        occupied.setdefault(goal, []).append((start, when))
        pos = goal
    return lower, when


def _score(p, pair, ids, horizon):
    occupied = {}
    values = [_estimate(p, t, p.cars[i], occupied) for t, i in zip(pair, ids)]
    if None in values:
        return None
    lower, finish = zip(*values)
    return dict(lower=lower, finish=finish, slack=min(t.deadline-f for t, f in zip(pair, finish)),
                count=sum(f <= horizon for f in finish),
                seconds=sum(finish)-2*p.decision_time + sum(
                    int(p.fD[t.drop][p.cars[i].home]) for t, i in zip(pair, ids)))


def _eligible(p, pair, ids):
    return (None not in ids and ids[0] != ids[1] and
            all(t.tid in p._released and t.arrive <= p.decision_time and
                i in p._unused and i not in p._protected and
                p.cars[i].soc >= p._reserve_ws and p.cars[i].pos == p.cars[i].home
                and i not in p.standby_cells for t, i in zip(pair, ids)))


def _rank(p, pending, horizon):
    # 快筛复用已算出的竞价成本，只为少量低代价相邻对计算装卸时间窗。
    choices = []
    for k in range(len(pending)-1):
        pair = pending[k:k+2]
        ids = tuple(p.preferred.get(t.tid) for t in pair)
        if not _eligible(p, pair, ids):
            continue
        i, j = ids
        x, y = (p._bids[t.tid] for t in pair)
        penalty = int(x[j]) + int(y[i]) - int(x[i]) - int(y[j])
        shared = pair[0].pick == pair[1].pick or pair[0].drop == pair[1].drop
        choices.append((penalty, not shared, k, ids))
    for _, _, k, ids in nsmallest(isqrt(len(pending)), choices):
        pair = pending[k:k+2]
        a = _score(p, pair, ids, horizon)
        b = _score(p, pair, ids[::-1], horizon)
        if not a or not b or any(f > t.deadline for t, f in zip(pair, b["lower"])):
            continue
        if b["seconds"] > a["seconds"] and not any(
                x < y for x, y in zip(b["finish"], a["finish"])):
            continue
        yield (b["count"]-a["count"], a["seconds"]-b["seconds"], b["slack"]), k, ids, (a, b)


def _path_digest(p, ids, rows):
    """只核对本次决策之后到回位的两段轨迹，包含格子、动作和朝向。"""
    digest = sha256()
    for i, row in zip(ids, rows):
        digest.update(row["agv"].encode("utf8"))
        for start, end, pos, act, head in reversed(p.cars[i].segs):
            if end < p.decision_time:
                break
            if start <= row["home_t"]:
                part = (max(start, p.decision_time), min(end, row["home_t"]), pos, act, head)
                digest.update(repr(part).encode("utf8"))
    return digest.hexdigest()


def _trial(source, pair, ids, horizon):
    p = _fork(source, ids)
    tids = [t.tid for t in pair]
    p.preferred.update(zip(tids, ids))
    p._owners.update(zip(ids, tids))
    rows = p.plan_rows
    for t, i in zip(pair, ids):
        def fail(why):
            return dict(rows=rows, failed=t.tid, reason=why)
        tu = p._u_free(t)
        pool = p._candidates(t, p.quick_cand or len(p.cars), True, tu,
                             single_only=p.single_limit > 0 and p.single_hard)
        # 和实际调度一致，首选车被保护规则、回程改派等覆盖时不强行指定。
        if not pool or pool[0].i != i or i in p._cuts:
            return fail("not_first_choice")
        p._active_candidate_count = len(pool)
        p._active_attempt_index = 0
        c = p.cars[i]
        if not p.serve(c, t, tu):
            return fail("path_failed")
        if c.soc < p._reserve_ws or rows[-1]["start"] < p.decision_time:
            return fail("reserve_or_prefix")
        if c.pos != c.home or c.i in p.standby_cells or c.t >= p.horizon:
            return fail("incomplete_return")
    finish = [r["finish"] for r in rows]
    slack = [t.deadline-f for t, f in zip(pair, finish)]
    return dict(rows=rows, states=0, finish=finish, slack=min(slack),
                path_sha256=_path_digest(p, ids, rows),
                margin=min(s-_pickup(p, p.cars[i]) for s, i in zip(slack, ids)),
                age=max(f-t.arrive for f, t in zip(finish, pair)),
                count=sum(f <= horizon for f in finish),
                work=sum(p.cars[i].work-source.cars[i].work for i in ids),
                seconds=sum(r["home_t"]-p.decision_time for r in rows))


def compare_pair(source, pair, ids, horizon):
    tids = [t.tid for t in pair]
    if not _eligible(source, pair, ids) or tuple(source.preferred.get(k) for k in tids) != ids:
        return dict(reason="prefix_changed")
    a = _trial(source, pair, ids, horizon)
    if "failed" in a or a["slack"] < 0:
        return dict(original=a, reason="baseline_unconfirmed")
    b = _trial(source, pair, ids[::-1], horizon)
    result = dict(original=a, swapped=b)
    if "failed" in b:
        return dict(result, reason=b["reason"])
    delta = b["seconds"]-a["seconds"]
    saved = [x-y for x, y in zip(a["finish"], b["finish"])]
    result.update(extra_seconds=delta, saved=saved)
    if b["margin"] < 0 or b["slack"] < a["slack"]:
        reason = "deadline_margin"
    elif b["age"] > a["age"] or min(saved) < 0:
        reason = "delays_order"
    elif b["count"] < a["count"] or delta > 0 or b["work"] > a["work"]:
        reason = "capacity_loss"
    elif delta == 0 or max(saved) == 0:
        reason = "no_gain"
    else:
        reason = "candidate"
    return dict(result, reason=reason)


class PairProbe:
    """每批独立诊断。筛选成本单列，路径试算包含在触发单的 step_ms。"""
    def __init__(self, callback):
        self.callback = callback
        self.result = None

    def select(self, p, pending):
        self.result = self.index = None
        if len(p.preferred) < 2:
            return
        start = perf_counter()
        now = p.decision_time
        recent = []
        for r in reversed(p.plan_rows):
            if r["finish"] <= now:
                recent.append(r["finish"]-r["pick"])
                if len(recent) >= len(p.cars):
                    break
        horizon = now + median(recent or [p._tmin[t.tid] for t in pending])
        self.result = dict(now=now, horizon=horizon, reason="no_eligible_pair")
        ranker = copy(p)
        ranker.g, ranker._cut_cache = _grid(p.g), p._cut_cache.copy()
        best = max(_rank(ranker, pending, horizon), key=lambda item: item[0], default=None)
        if best:
            _, self.index, self.ids, estimates = best
            self.tasks = [t.tid for t in pending[self.index:self.index+2]]
            self.result.update(tasks=self.tasks, estimates=estimates, reason="prefix_changed")
        self.result["rank_ms"] = (perf_counter()-start)*1000
        p.match_times[-1] += self.result["rank_ms"]

    def compare(self, p, pair):
        start = perf_counter()
        self.index = None
        if [t.tid for t in pair] == self.tasks:
            self.offset = len(p.plan_rows)
            self.result.update(compare_pair(p, pair, self.ids, self.result["horizon"]))
        self.result["trial_ms"] = (perf_counter()-start)*1000

    def report(self, p):
        r = self.result
        if r is None:
            return
        if "original" in r and "failed" not in r["original"]:
            # 先让原派单完整运行。首选车、顺序、等待、实际回程有任一不同都拒绝认领收益。
            reference = "swapped" if r.get("experiment") else "original"
            actual = p.plan_rows[self.offset:self.offset+2]
            ids = self.ids[::-1] if r.get("experiment") else self.ids
            r["matches"] = (actual == r[reference]["rows"] and
                            _path_digest(p, ids, actual) == r[reference]["path_sha256"])
            if not r["matches"]:
                if r.get("experiment"):
                    raise RuntimeError("实验分支与试算路径不符，不得采纳本轮结果")
                r["reason"] = "baseline_mismatch"
        r["ms"] = r["rank_ms"] + r.get("trial_ms", 0.)
        r["task_ms"] = max((p.task_step_ms.get(t, 0.) for t in r.get("tasks", [])), default=0.)
        r["combined_ms"] = p.match_times[-1] + r["task_ms"]
        if r["reason"] == "candidate" and r["combined_ms"] >= 100:
            r["reason"] = "time_limit"
        self.callback(r)
