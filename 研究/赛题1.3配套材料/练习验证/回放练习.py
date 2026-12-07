"""在原MAP01上复核五个独立练习回合的可行见证。仅依赖Python 3标准库。"""

import argparse
import csv
import json
from collections import Counter, defaultdict
from pathlib import Path

BASE = Path(__file__).resolve().parent
FACING = {"北": 0, "东": 1, "南": 2, "西": 3}
FACES = {(0, -1): 0, (1, 0): 1, (0, 1): 2, (-1, 0): 3}


def require(test, msg):
    if not test:
        raise ValueError(msg)


def read(p):
    with p.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def unique(rows, key):
    dic = {r[key]: r for r in rows}
    require(len(dic) == len(rows), key + "有重复")
    return dic


def coord(r):
    return r["横坐标"], r["纵坐标"]


def drive(trace, target, axes, heading, kind, runtime):
    stepcount = 0
    pos = trace[-1]
    for axis in axes:
        while pos[axis] != target[axis]:
            delta = 1 if target[axis] > pos[axis] else -1
            dx, dy = (delta, 0) if axis == 0 else (0, delta)
            direction = FACES[dx, dy]
            if kind == "差速":
                diff = abs(direction - heading)
                turns = min(diff, 4 - diff)
                trace.extend([pos] * (turns * runtime["旋转耗时(秒)"][kind]))
                heading = direction
            pos = (pos[0] + dx, pos[1] + dy)
            trace.append(pos)
            stepcount += 1
    return heading, stepcount


def simulate(tag, task, plans, init, mp):
    U = {r["编号"]: coord(r) for r in mp["上料点"]}
    D = {r["编号"]: (coord(r), r["所属发运卡位"]) for r in mp["下料点"]}
    cards = {r["编号"] for r in mp["发运卡位"]}
    allstations = (
        set(U.values())
        | {p for p, c in D.values()}
        | {coord(r) for r in mp["发运卡位"] + mp["充电位"]}
    )
    blocked = set(map(tuple, mp["障碍物坐标"]))
    width = mp["列数"]
    height = mp["行数"]
    rt = mp["运行参数"]
    duration = rt["仿真时长(秒)"]
    limit = rt["单笼时限(秒)"]
    require(
        duration == 3600 and rt["行驶速度(米/秒)"] == 1 and mp["单元边长(米)"] == 1,
        "需要MAP01原始时空单位",
    )
    tasks = unique(task, "任务编号")
    ws = unique(plans, "任务编号")
    require(set(tasks) == set(ws) and len(tasks) == 1000, tag + "任务缺失或重复")
    assign = defaultdict(list)
    batches = {}
    cardb = {}
    start_positions = set()
    priority = Counter()
    finish = []
    dist = 0
    for tid, r in tasks.items():
        w = ws[tid]
        v = w["AGV编号"]
        require(v in init, "车号未初始化")
        u = r["上料点"]
        d = r["下料点"]
        card = r["发运卡位"]
        at = int(r["到达时刻(秒)"])
        depart = int(r["发车时刻(秒)"])
        priority[int(r["优先级"])] += 1
        require(
            0 <= at < depart <= duration
            and u in U
            and d in D
            and D[d][1] == card
            and card in cards
            and r["流向编号"] == "F" + card[1:],
            "任务点位/时刻/流向错误 " + tid,
        )
        b = r["到达批次"]
        f = r["发车批次"]
        require(
            batches.setdefault(b, (at, u)) == (at, u)
            and cardb.setdefault(f, (depart, card)) == (depart, card),
            "批次内时刻或站点不一致",
        )
        assign[v].append((int(w["开始空驶时刻(秒)"]), tid))
    require(priority == {1: 100, 2: 300, 3: 600}, "优先级比例错误")
    positions = []
    for v, vr in init.items():
        pos = (int(vr["初始横坐标"]), int(vr["初始纵坐标"]))
        require(
            pos not in start_positions | allstations | blocked
            and 0 <= pos[0] < width
            and 0 <= pos[1] < height,
            "非法初始格",
        )
        start_positions.add(pos)
        require(int(vr["初始电量百分比"]) == 100, "练习需满电起步")
        head = FACING[vr["初始朝向"]]
        kind = vr["车型"]
        trace = [pos]
        for start, tid in sorted(assign[v]):
            r = tasks[tid]
            w = ws[tid]
            elapsed = len(trace) - 1
            require(start >= elapsed, "车辆提前开启下一任务 " + tid)
            trace.extend([trace[-1]] * (start - elapsed))
            head, k = drive(trace, U[r["上料点"]], (1, 0), head, kind, rt)
            dist += k
            pickup = len(trace) - 1
            require(
                int(w["开始取笼时刻(秒)"]) == pickup
                and pickup >= int(r["到达时刻(秒)"]),
                "取笼时刻或到货前取笼 " + tid,
            )
            trace.extend([trace[-1]] * rt["取笼耗时(秒)"][kind])
            head, k = drive(trace, D[r["下料点"]][0], (0, 1), head, kind, rt)
            dist += k
            trace.extend([trace[-1]] * rt["放笼耗时(秒)"])
            end = len(trace) - 1
            deadline = min(
                int(r["到达时刻(秒)"]) + limit,
                int(r["发车时刻(秒)"]),
                int(r["最晚完成时刻(秒)"] or duration),
            )
            require(
                end == int(w["放笼完成时刻(秒)"]) and end <= deadline,
                "超时或见证不一致 " + tid,
            )
            finish.append((end, end - int(r["到达时刻(秒)"])))
        require(len(trace) - 1 <= duration, "单车超出本回合时长")
        trace.extend([trace[-1]] * (duration + 1 - len(trace)))
        require(
            all(
                0 <= x < width and 0 <= y < height and (x, y) not in blocked
                for x, y in set(trace)
            ),
            "出现障碍格或越界",
        )
        positions.append(trace)
    # 检查每个整数时刻的格占用，同时禁止同一秒沿一条边双车对穿。
    prev = None
    for moment, points in enumerate(zip(*positions)):
        require(len(set(points)) == len(points), f"{tag} 第{moment}秒发生格点碰撞")
        if prev is not None:
            edges = {(p, q) for p, q in zip(prev, points) if p != q}
            require(
                all((q, p) not in edges for p, q in edges),
                f"{tag} 第{moment}秒发生换位冲突",
            )
        prev = points
    require(rt["续航(小时)"] * 3600 >= duration, "需另建充电见证")
    return (
        len(tasks),
        max(t for t, age in finish),
        max(age for t, age in finish),
        dist,
        len([v for v in init if assign[v]]),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--地图", type=Path, default=BASE.parent / "赛题二_地图.json")
    parser.add_argument(
        "--任务", type=Path, default=BASE.parent / "赛题二_搬运任务.csv"
    )
    args = parser.parse_args()
    mp = json.loads(args.地图.read_text(encoding="utf-8-sig"))
    ts = read(args.任务)
    w = read(BASE / "练习_见证计划.csv")
    init = unique(read(BASE / "练习_车辆初态.csv"), "AGV编号")
    require(
        len(init) == 100
        and len(unique(ts, "任务编号")) == 5000
        and len(unique(w, "任务编号")) == 5000,
        "任务数或车辆数错误",
    )
    rounds = sorted({r["算例编号"] for r in ts})
    require(
        rounds
        == [f"P{i:02d}" for i in range(1, 6)]
        == sorted({r["算例编号"] for r in w}),
        "回合编号错误",
    )
    print(
        "回合 | 完成笼数 | 最末放笼时刻(秒) | 最长单笼时效(秒) | 总行驶距离(米) | 执行任务的AGV数"
    )
    for tag in rounds:
        result = simulate(
            tag,
            [r for r in ts if r["算例编号"] == tag],
            [r for r in w if r["算例编号"] == tag],
            init,
            mp,
        )
        print(tag, *result, sep=" | ")
    print("五轮5000笼均满足时限，逐秒格点占用和边换位核验通过。")


if __name__ == "__main__":
    main()
