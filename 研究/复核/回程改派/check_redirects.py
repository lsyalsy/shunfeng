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


if __name__ == "__main__":
    original = ArrivalPlanner._divert
    counts = Counter()
    ArrivalPlanner._divert = audit(original, counts)
    try:
        run_real.main()
    finally:
        ArrivalPlanner._divert = original
        print(json.dumps(counts, sort_keys=True))
