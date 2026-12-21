"""对实际改派逐次检查已执行轨迹、回滚、电量与边预约，计时不用于验收。"""
import json
from pathlib import Path
import sys
from collections import Counter

root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root / "code"))
from arrival import ArrivalPlanner
import run_real


def require(cond, msg):
    if not cond:
        raise AssertionError(msg)


def expand(segments, low, high):
    values = []
    for a, b, loc, act, head in reversed(segments):
        if b < low:
            break
        for t in range(min(b, high), max(a, low)-1, -1):
            values.append((t, loc, act, head))
    return list(reversed(values))


def vehicle(car):
    return (car.pos, car.t, car.head, car.dist, car.work, car.soc, car.jobs, car.charges)


def audit(original, counts):
    def checked(pl, car, task, cut):
        when, pos, _ = cut
        prev = pl._return_rows[car.i]
        require(when >= max(pl.decision_time, prev["finish"], task.arrive), "切点越界")
        before = vehicle(car)
        original_segments = list(car.segs)
        prefix = expand(original_segments, prev["finish"], when)
        require(prefix[-1][1] == pos, "切点位置")
        old = expand(original_segments, when, car.t)
        require(all(v[2] in ("move", "turn", "wait") for v in old[1:]), "改写非回程动作")
        park = pl.res.park.get(car.pos)
        previous_plan = dict(prev)
        success = original(pl, car, task, cut)
        counts["attempts"] += 1
        counts["redirected" if success else "rolled_back"] += 1
        if success:
            counts["mid_return" if when > prev["finish"] else "after_drop"] += 1
            require(pl.plan_rows[-1]["start"] >= when, "新空驶起点早于切点")
            require(prev["home_t"] == when, "旧回程记录")
            require(expand(car.segs, prev["finish"], when) == prefix, "执行前缀不一致")
        else:
            require(original_segments == car.segs and vehicle(car) == before,
                    "失败回滚改变车辆")
            require(prev == previous_plan and pl.res.park.get(car.pos) == park, "回滚记录")
        new = expand(car.segs, when, car.t)
        def edges(seq):
            return {(a[1], b[1], a[0]) for a, b in zip(seq, seq[1:]) if a[1] != b[1]}
        def work(seq):
            return sum(s[2] != "wait" for s in seq[1:])
        delta = work(new) - work(old)
        require(car.work == before[4] + delta and abs(car.soc - before[5] + delta) < 1e-6,
                "作业电量不守恒")
        new_edges = edges(new)
        require(car.dist == before[3] + len(new_edges) - len(edges(old)), "里程不守恒")
        require(new_edges <= pl.res.edges and (edges(old)-new_edges).isdisjoint(pl.res.edges),
                "边预约不一致")
        expected = {(t, c) for t, c, _, _ in new[1:]}
        for t, cell in expected:
            require(pl.res.occ[cell][t], "新占用缺失")
        for t, cell, _, _ in old[1:]:
            if (t, cell) not in expected:
                require(not pl.res.occ[cell][t], "旧占用未清除")
        return success
    return checked


def check_revision(original, counts, name):
    """仅在改派或让行时展开本车受影响的轨迹，检查旧前缀和计量。"""
    def checked(pl, task, now):
        # 所有修改都从 _detach 进入。仅记录本次事务第一次触及的车辆。
        saved = {}
        detach = pl._detach
        def watch(car, cut):
            when = cut[0]
            require(when >= now, "更改过去的行程")
            if car.i not in saved:
                saved[car.i] = (vehicle(car), list(car.segs))
            return detach(car, cut)
        pl._detach = watch
        before = len(pl.plan_rows)
        try:
            result = original(pl, task, now)
        finally:
            del pl._detach
        if not saved:
            return result
        counts[name + "_transactions"] += 1
        for i, (old, segments) in saved.items():
            car = pl.cars[i]
            require(expand(segments, 0, now) == expand(car.segs, 0, now),
                    "改写已经执行的轨迹")
            if name == "exchange" and not result:
                require(vehicle(car) == old and segments == car.segs, "换单回滚失败")
            past = expand(segments, now+1, old[1])
            future = expand(car.segs, now+1, car.t)
            distance = lambda seq: sum(a == "move" for _, _, a, _ in seq)
            work = lambda seq: sum(a in ("move", "turn", "pick", "drop") for _, _, a, _ in seq)
            require(car.dist-old[3] == distance(future)-distance(past), "换单里程不一致")
            require(car.work-old[4] == work(future)-work(past), "换单作业量不一致")
            require(abs(car.soc-old[5]+car.work-old[4]) < 1e-6, "换单耗电不一致")
        require(len(pl.plan_rows) == before + int(bool(result)), "任务数量不一致")
        counts[name + "_vehicles"] += len(saved)
        return result
    return checked


if __name__ == "__main__":
    original = ArrivalPlanner._divert
    counts = Counter()
    ArrivalPlanner._divert = audit(original, counts)
    swap, clear = ArrivalPlanner._swap_pending, ArrivalPlanner._clear_pickup
    ArrivalPlanner._swap_pending = check_revision(swap, counts, "exchange")
    ArrivalPlanner._clear_pickup = check_revision(clear, counts, "yield")
    try:
        run_real.main()
    finally:
        ArrivalPlanner._divert = original
        ArrivalPlanner._swap_pending, ArrivalPlanner._clear_pickup = swap, clear
        print(json.dumps(counts, sort_keys=True))
