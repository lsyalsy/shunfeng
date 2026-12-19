"""汇总严格复跑结果。对每个档位保留最差耗时和所有失败项。"""
import argparse
import csv
from collections import Counter, defaultdict
from pathlib import Path

from acceptance import RES, REFERENCE, EXPECTED_TASKS


def reference_floor(case):
    """按正式文件中的 500 台投入、参照里程和最少取放作业计算成本下界。"""
    mp = case.split("_")[0]
    fleet = RES / "data/正式实验/车队" / f"{mp}_期初.csv"
    with fleet.open(encoding="utf-8-sig", newline="") as f:
        counts = Counter(row["车型"] for row in csv.DictReader(f))
    if counts["全向"] + counts["差速"] != 500 or sum(counts.values()) != 500:
        raise ValueError(f"{case} 参照车队不完整")
    depreciation = (120000 * counts["全向"] + 100000 * counts["差速"]) * 4800 / 3600 / 12000
    work_seconds = REFERENCE[case]["dist"] + EXPECTED_TASKS[case] * (14 + 10)
    return depreciation + 0.8 * work_seconds / 3600


def compare(records):
    groups = defaultdict(list)
    for row in records:
        groups[row["case"], int(row["agv"])].append(row)
    for (case, n), runs in sorted(groups.items()):
        if len({(r["plan_sha256"], r["paths_sha256"]) for r in runs}) != 1:
            raise ValueError(f"{case} {n} 复跑轨迹不一致，不能合并")
        baseline = reference_floor(case)
        first = runs[0]
        cost = float(first["total_cost"])
        distance = int(first["distance"])
        yield {
            "算例": case, "车辆": n, "次数": len(runs),
            "全程完成": first["served"], "窗内完成": first["window"],
            "迟到": first["late"], "最长单笼秒": first["max_single_cage"],
            "总里程米": distance, "里程降幅": f"{1-distance/REFERENCE[case]['dist']:.2%}",
            "同期间总成本元": f"{cost:.2f}", "参照成本下界元": f"{baseline:.2f}",
            "节省比例下界": f"{1-cost/baseline:.2%}",
            "整单累计峰值ms": max(float(r["task_step_total_max_ms"]) for r in runs),
            "最慢600秒分窗耗时s": max(float(r["max_600s"]) for r in runs),
            "运输均通过": all(r["transport"] == "pass" for r in runs),
            "计时均通过": all(r["timing"] == "pass" for r in runs),
            "参照均通过": all(r["reference"] == "pass" for r in runs),
            "未通过项": ";".join(sorted({r["failures"] for r in runs if r["failures"]})),
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("summary", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    with args.summary.open(encoding="utf-8-sig", newline="") as f:
        rows = list(compare(csv.DictReader(f)))
    if not rows:
        parser.error("缺少复跑记录")
    with args.output.open("x", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
