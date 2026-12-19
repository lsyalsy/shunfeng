"""必要车时下界。只读输入，用同一时间窗检验各档车数的必要条件。"""
import argparse
import json
import math
from pathlib import Path

from acceptance import CASES, EXPECTED_TASKS, OFFICIAL_NS, RES
from data_io import dataset_identity, load_map, load_tasks, resolve_paths


def distance(u, v):
    return abs(u[0] - v[0]) + abs(u[1] - v[1])


def durations(u, d, stations, rt):
    """返回从取笼到放完的下界 p，及到同车下次取笼的下界 q。"""
    pickup = rt["取笼耗时(秒)"]
    diff, omni = int(pickup["差速"]), int(pickup["全向"])
    turn = int(rt["旋转耗时(秒)"]["差速"])
    loaded = distance(u, d)
    base = loaded + int(rt["放笼耗时(秒)"])
    p = base + min(diff, omni)

    def cycle(v):
        empty = distance(d, v)
        # 经 d 严格长于直接从 u 到 v，则必有方向变化。差速车至少
        # 需要一次 90 度转向。其他情况即使实际也要转，仍按零次放宽。
        change = loaded + empty > distance(u, v)
        return base + empty + min(omni, diff + (turn if change else 0))

    return p, min(cycle(v) for v in stations)


def overlap(earliest, latest, length, begin, end):
    """起点在 [earliest, latest] 的连续时段与 [begin, end) 最少重叠秒数。"""
    return max(0, min(length, end - begin, earliest + length - begin, end - latest))


def workload(tasks, rt, fleets, begin=720, end=4200):
    if end <= begin:
        raise ValueError("时间窗必须非空")
    stations = {t.pick for t in tasks}
    legs = {(u, d): durations(u, d, stations, rt)
            for u, d in {(t.pick, t.drop) for t in tasks}}
    total = 0
    discounts = []
    for t in tasks:
        p, q = legs[t.pick, t.drop]
        first = math.ceil(t.arrive)
        last = math.floor(t.deadline) - p
        if last < first:
            raise ValueError(f"{t.tid} 单独执行也无法按时完成")
        full = overlap(first, last, q, begin, end)
        total += full
        discounts.append(full - overlap(first, last, p, begin, end))
    # 同车相邻取笼间隔不重叠。每辆车最多一单没有后继，
    # 允许任意选择减免最大的 N 单，得到对所有分派都成立的下界。
    discounts.sort(reverse=True)
    results = []
    for n in fleets:
        if n <= 0:
            raise ValueError("车数必须为正")
        discount = sum(discounts[:n])
        required = total - discount
        capacity = (end - begin) * n
        results.append(dict(n=n, terminal_discount=discount, required=required,
                            capacity=capacity, excluded=required > capacity))
    return dict(begin=begin, end=end, tasks=len(tasks), before_discount=total,
                fleets=results)


def compute():
    results = []
    for case in CASES:
        mp, tp, fp = resolve_paths(str(RES / "data"), *case.split("_"))
        scene = load_map(mp)
        tasks = load_tasks(scene, tp)
        if len(tasks) != EXPECTED_TASKS[case]:
            raise ValueError(f"{case} 任务不完整")
        results.append(dict(case=case, data_sha256=dataset_identity(mp, tp, fp)["sha256"],
                            **workload(tasks, scene.params, OFFICIAL_NS)))
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", type=Path, help="与已保存的车时下界逐项比较")
    args = parser.parse_args()
    results = compute()
    if args.check:
        if results != json.loads(args.check.read_text(encoding="utf-8-sig")):
            raise ValueError("车时下界或数据哈希与存档不一致")
        print("车时下界复核通过")
    else:
        print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
