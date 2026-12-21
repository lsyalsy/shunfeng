"""按实际订单与计划逐行重算窗口积压，支持 stress.py 的输出目录。"""
import argparse
import csv
import json
from pathlib import Path


def read(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def analyze(folder, begin=600, end=4200):
    data = json.loads((folder / "metrics.json").read_text(encoding="utf-8-sig"))
    tasks = read(folder / "NEW_4500.csv")
    plan, = folder.glob("plan_*.csv")
    rows = read(plan)
    arrivals = {r["任务编号"]: float(r["到达时刻(秒)"]) for r in tasks}
    finishes = {r["任务编号"]: int(r["放笼完成时刻(秒)"]) for r in rows}
    if len(arrivals) != len(tasks) or len(finishes) != len(rows) or not finishes.keys() <= arrivals.keys():
        raise ValueError(folder)
    def backlog(t):
        return sum(a <= t < finishes.get(k, float("inf")) for k, a in arrivals.items())
    a, b = backlog(begin), backlog(end)
    inflow = sum(begin < v <= end for v in arrivals.values())
    count = sum(begin < f <= end for f in finishes.values())
    missing = len(tasks) - len(rows)
    if (inflow + a - b != count or count != data["window"] or
            (a, b) != (data["backlog_begin"], data["backlog_end"]) or
            missing != data["backlog_final"]):
        raise ValueError(f"窗口重算不一致 {folder}")
    # 乐观下界仅计取放和曼哈顿载货距离。忽略空驶、转向和冲突。
    scene = json.loads((folder / "NEW.json").read_text(encoding="utf-8-sig"))
    coords = {p["编号"]: (p["横坐标"], p["纵坐标"])
              for name in ("上料点", "下料点") for p in scene[name]}
    rt = scene["运行参数"]
    service = min(rt["取笼耗时(秒)"].values()) + rt["放笼耗时(秒)"]
    unavoidable = 0
    for row in tasks:
        x, y = coords[row["上料点"]]
        u, v = coords[row["下料点"]]
        t = arrivals[row["任务编号"]]
        unavoidable += t <= end < t + service + abs(x-u) + abs(y-v)
    if unavoidable > b:
        raise ValueError("下界与计划矛盾")
    return [data["agv"], a, inflow, b, count, max(0, data["target_window"]-count),
            missing, unavoidable, data["dataset"]["sha256"]]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("roots", nargs="+", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    lines = []
    for root in args.roots:
        for folder in sorted(root.iterdir()):
            if folder.is_dir() and (folder / "metrics.json").exists():
                lines.append([folder.name] + analyze(folder))
    if not lines:
        raise ValueError("没有可分析的压力测试结果")
    with args.output.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["试验目录","台数","期初积压","窗内到达","期末积压","窗内完成",
                    "窗内缺口","全程漏单","期末积压下界","输入SHA256"])
        w.writerows(lines)
    for n in sorted({r[1] for r in lines}):
        rows = [r for r in lines if r[1] == n]
        print(n, "组数", len(rows), "累计缺口", sum(r[6] for r in rows),
              "累计漏单", sum(r[7] for r in rows))


if __name__ == "__main__":
    main()
