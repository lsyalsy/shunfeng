"""独立于调度与 fleet_bound 的必要车时复核。只做事后分析。"""
from collections import deque
import csv
from pathlib import Path
from math import ceil, floor
import json
import sys

root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root / "code"))
from acceptance import CASES, OFFICIAL_NS
from data_io import load_map, load_tasks, resolve_paths


def distances(scene, start):
    blocked = set(scene.blocked)
    dist = {start: 0}
    queue = deque([start])
    while queue:
        x, y = pos = queue.popleft()
        for i, j in ((x-1, y), (x+1, y), (x, y-1), (x, y+1)):
            if (0 <= i < scene.nx and 0 <= j < scene.ny and
                    (i, j) not in blocked and (i, j) not in dist):
                dist[i, j] = dist[pos] + 1
                queue.append((i, j))
    return {d: dist[d] for d in scene.dpoints.values() if d in dist}


def straight(u, d, v):
    # 不转向时，三点必须共行或共列，且 d 位于两者之间。
    return any(u[i] == d[i] == v[i] and
               (d[1-i] - u[1-i]) * (v[1-i] - d[1-i]) >= 0 for i in (0, 1))


def proof(scene, tasks, fields, a=720, b=4200):
    rt = scene.params
    pick = rt["取笼耗时(秒)"]
    turn = rt["旋转耗时(秒)"]["差速"]
    stations = {t.pick for t in tasks}
    legs = {}
    for u, d in {(t.pick, t.drop) for t in tasks}:
        def duration(v):
            extra = 0 if straight(u, d, v) else turn
            return (fields[u][d] + rt["放笼耗时(秒)"] +
                    min(pick["全向"], pick["差速"] + extra))
        p = duration(d)
        q = min(duration(v) + fields[v][d] for v in stations if d in fields[v])
        legs[u, d] = p, q
    demand, credits = [], []
    window, terminal = [], []
    for t in tasks:
        p, q = legs[t.pick, t.drop]
        left, right = ceil(t.arrive), floor(t.deadline) - p
        if left > right:
            raise ValueError(t.tid)
        def minimum(length):
            return min(max(0, min(s + length, b) - max(s, a)) for s in (left, right))
        demand.append(minimum(q))
        credits.append(demand[-1] - minimum(p))
        # 允许放弃任意任务。只考察可能按时在 (600,b] 放笼的子集。
        # 取笼可能早于 601-p，故仍以到达时刻为左端点。
        right = min(right, b - p)
        if floor(t.deadline) > 600 and left <= right:
            window.append(minimum(q))
            terminal.append(window[-1] - minimum(p))
    credits.sort(reverse=True)
    demand.sort(reverse=True)
    window.sort()
    terminal.sort(reverse=True)
    results = []
    for n in OFFICIAL_NS:
        required = sum(demand) - sum(credits[:n])
        capacity = n * (b - a)
        gap = required - capacity
        missed = 0
        # 即使删除贡献最大的任务、仍给足全部末单减免，也必须消除缺口。
        while gap > 0:
            gap -= demand[missed]
            missed += 1
        budget = capacity + sum(terminal[:n])
        upper = 0
        for value in window:
            if value > budget:
                break
            budget -= value
            upper += 1
        results.append(dict(n=n, required=required, capacity=capacity,
                            min_not_on_time=missed, window_upper=upper,
                            window_credit=sum(terminal[:n])))
    return dict(begin=a, end=b, tasks=len(tasks), eligible=len(window), fleets=results)


def relaxed_window(tasks, rt, target, n, a=720, b=4200):
    """另用原有曼哈顿下界核算达到目标至少要占用多少车秒。"""
    from fleet_bound import durations, overlap
    stations = {t.pick for t in tasks}
    legs = {(u, d): durations(u, d, stations, rt)
            for u, d in {(t.pick, t.drop) for t in tasks}}
    demand, credits = [], []
    for task in tasks:
        p, q = legs[task.pick, task.drop]
        earliest = ceil(task.arrive)
        latest = min(b, floor(task.deadline)) - p
        if earliest <= latest and task.deadline >= 601:
            charge = overlap(earliest, latest, q, a, b)
            demand.append(charge)
            credits.append(charge - overlap(earliest, latest, p, a, b))
    if len(demand) < target:
        return float("inf")
    return sum(sorted(demand)[:target]) - sum(sorted(credits, reverse=True)[:n])


if __name__ == "__main__":
    cache = {}
    here = Path(__file__).resolve().parent
    with (here / "summary.csv").open(encoding="utf-8-sig") as f:
        runs = {(row["case"], int(row["agv"])): row for row in csv.DictReader(f)}
    saved = [json.loads(line) for line in (here / "bound.jsonl").read_text(
        encoding="utf-8-sig").splitlines()]
    actual = []
    for case in CASES:
        mp, tp, _ = resolve_paths(str(root / "data"), *case.split("_"))
        scene = load_map(mp)
        if mp not in cache:
            cache[mp] = {u: distances(scene, u) for u in scene.upoints.values()}
        tasks = load_tasks(scene, tp)
        result = dict(case=case, **proof(scene, tasks, cache[mp]))
        actual.append(result)
        for fleet in result["fleets"]:
            row = runs[case, fleet["n"]]
            if int(row["late"]) or int(row["tasks"]) != result["tasks"]:
                raise ValueError("须以按时完成口径比较")
            if (int(row["window"]) > fleet["window_upper"] or
                    int(row["served"]) > result["tasks"] - fleet["min_not_on_time"]):
                raise ValueError((case, fleet))
        print(case, "窗内按时完成上界", [f["window_upper"] for f in result["fleets"]])
        target = int(case.split("_")[-1])
        for fleet in result["fleets"]:
            if fleet["window_upper"] < target:
                print(case, fleet["n"], "台，曼哈顿放宽后达到目标至少需",
                      relaxed_window(tasks, scene.params, target, fleet["n"]), "车秒")
    if actual != saved:
        raise ValueError("重算与存档不符")
    print("车时下界与全部档位交叉核对通过")
