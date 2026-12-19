"""固定求解策略，对衍生输入做压力测试。只在新目录生成数据。"""
import argparse
import csv
import json
from pathlib import Path
import random
import subprocess
import sys

from acceptance import HERE, RES, sha256_file
from data_io import resolve_paths


def read_csv(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path, rows):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def trial(dst, profile, variant, seed, baseline_path=None):
    dst.mkdir()
    rng = random.Random(seed)
    name, demand = profile["case"].split("_")
    mp, tp, fp = resolve_paths(str(RES / "data"), name, demand)
    scene = json.loads(Path(mp).read_text(encoding="utf-8-sig"))
    label = name if variant == "shuffle" else "NEW"
    scene["地图编号"] = label
    tasks, cars = read_csv(tp), read_csv(fp)
    if variant == "mirror":
        xmax = scene["列数"] - 1
        for group in ("上料点", "下料点", "发运卡位", "充电位", "等候格"):
            for p in scene[group]:
                p["横坐标"] = xmax - p["横坐标"]
        for point in scene["障碍物坐标"]:
            point[0] = xmax - point[0]
        for row in cars:
            row["横坐标"] = str(xmax - int(row["横坐标"]))
            h = row["初始朝向"]
            row["初始朝向"] = {"E": "W", "W": "E", "东": "西", "西": "东"}.get(h, h)
    elif variant == "combined":
        shift = {b: rng.randint(0, 10) for b in sorted({t["到达批次"] for t in tasks})}
        for i, row in enumerate(tasks):
            row["任务编号"] = f"订单{i:06}"
            row["到达时刻(秒)"] = str(max(0, int(row["到达时刻(秒)"]) - shift[row["到达批次"]]))
        for row in cars:
            row["初始电量百分比"] = rng.randint(65, 100)
    elif variant != "shuffle":
        raise ValueError(variant)
    rng.shuffle(tasks)
    base = str(dst) + "|flat"
    mp, tp, fp = resolve_paths(base, label, demand)
    Path(mp).write_text(json.dumps(scene, ensure_ascii=False), encoding="utf-8")
    write_csv(tp, tasks)
    write_csv(fp, cars)
    metrics = dst / "metrics.json"
    cmd = [sys.executable, "run_real.py", "--base", base, "--map", label,
           "--case", demand, "--agv", str(profile["n"]), "--output-dir", str(dst),
           "--target-window", demand, "--json", str(metrics)]
    with (dst / "run.log").open("w", encoding="utf-8") as f:
        p = subprocess.run(cmd, cwd=HERE, stdout=f, stderr=subprocess.STDOUT)
    if p.returncode not in (0, 2, 4) or not metrics.exists():
        raise RuntimeError(f"输入或运行故障，见 {dst / 'run.log'}")
    m = json.loads(metrics.read_text(encoding="utf-8"))
    result = {k: m[k] for k in ("agv", "served", "tasks", "window", "late", "backlog_final",
              "cell_conflicts", "edge_conflicts", "checks", "errors", "initial_max_ms",
              "task_step_total_max_ms", "min_soc_pct")}
    result.update(case=profile["case"], variant=variant, seed=seed, target=int(demand),
                  dataset_sha256=m["dataset"]["sha256"], passed=p.returncode == 0)
    for k in ("plan", "paths"):
        result[k + "_sha256"] = sha256_file(m["trajectory"][k]["path"])
    if variant == "shuffle":
        baseline = read_csv(baseline_path or RES / "复核/到达调度/推荐实测.csv")
        orig = next(r for r in baseline if r["case"] == profile["case"]
                    and int(r["agv"]) == profile["n"])
        result["identical"] = all(result[k] == orig[k] for k in ("plan_sha256", "paths_sha256"))
        result["passed"] &= result["identical"]
    return result


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--seed", type=int, default=20261220)
    ap.add_argument("--matrix", type=Path, help="本轮全档结果目录")
    ap.add_argument("--agv", type=int, default=200)
    args = ap.parse_args()
    root = args.output.resolve()
    root.mkdir(parents=True, exist_ok=False)
    base = args.matrix or RES / "复核/在线全档"
    profiles = json.loads((base / "profiles.json").read_text(encoding="utf-8"))
    rows = []
    for prof in profiles:
        if prof["case"].endswith("_4500") and prof["n"] == args.agv:
            for variant in ("combined", "mirror", "shuffle"):
                row = trial(root / (prof["case"] + "-" + variant), prof, variant, args.seed,
                            base / "summary.csv")
                print(row["case"], variant, row["served"], row["window"], row["passed"], flush=True)
                rows.append(row)
                (root / "stress.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2),
                                                   encoding="utf-8")
    return int(len(rows) != 9 or not all(r["passed"] for r in rows))


if __name__ == "__main__":
    sys.exit(main())
