"""从独立工作目录核对 H1 的整程轨迹和既有基线，不向调度器提供历史结果。"""
import argparse
from collections import Counter
import csv
from hashlib import sha256
import json
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def digest(path):
    h = sha256()
    with path.open("rb") as f:
        for buf in iter(lambda: f.read(1 << 20), b""):
            h.update(buf)
    return h.hexdigest()


def check(ok, message):
    if not ok:
        raise ValueError(message)


def archived():
    with (HERE / "summary.csv").open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    rows.extend(read_json(HERE / "扰动复测.json")["current"])
    return {(r["plan_sha256"], r["paths_sha256"]): r for r in rows}


def summarize(folder):
    m = read_json(folder / "metrics.json")
    paths = {}
    for key in ("plan", "paths"):
        item = m["trajectory"][key]
        paths[key] = folder / Path(item["path"].replace(chr(92), "/")).name
        check(digest(paths[key]) == item["sha256"], f"{folder} 的 {key} 已改变")
    with paths["plan"].open(encoding="utf-8-sig", newline="") as f:
        times = {row["任务编号"]: int(row["放笼完成时刻(秒)"]) for row in csv.DictReader(f)}
    check(len(times) == m["served"], folder)
    records = [json.loads(line) for line in
               (folder / "pairs.jsonl").read_text(encoding="utf8").splitlines()]
    accepted = [r for r in records if r.get("experiment") or r["reason"] == "candidate"]
    predicted = []
    for record in records:
        if "estimates" in record:
            a, b = record["estimates"]
            if b["count"] > a["count"] or b["seconds"] < a["seconds"]:
                predicted.append(record["reason"])
    check(all(r["matches"] and r["extra_seconds"] < 0 and min(r["saved"]) >= 0
              and r["swapped"]["margin"] >= 0 for r in accepted), folder)
    metrics = {k: m[k] for k in ("tasks", "agv", "served", "window", "backlog_begin", "backlog_end",
               "backlog_final", "max_single_cage", "late", "distance", "work_seconds",
               "cell_conflicts", "edge_conflicts", "energy_checked", "checks", "solve_s",
               "task_step_total_max_ms", "batch_match_max_ms")}
    metrics.update(dataset_sha256=m["dataset"]["sha256"], plan_sha256=m["trajectory"]["plan"]["sha256"],
                   paths_sha256=m["trajectory"]["paths"]["sha256"], batches=len(records),
                   compared=sum("swapped" in r for r in records),
                   both_planned=sum("swapped" in r and "failed" not in r["swapped"] for r in records),
                   predicted_reasons=dict(Counter(predicted)),
                   reasons=dict(Counter(r["reason"] for r in records)),
                   original_failed=dict(Counter(r["original"]["reason"] for r in records
                                        if r["reason"] == "baseline_unconfirmed")),
                   peak_combined_ms=max((r["combined_ms"] for r in records), default=0),
                   probe_total_ms=sum(r["ms"] for r in records),
                   probe_median_ms=median(r["ms"] for r in records) if records else 0,
                   probe_max_ms=max((r["ms"] for r in records), default=0),
                   local_savings=sum(-r["extra_seconds"] for r in accepted),
                   candidates=accepted)
    return metrics, times


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("runs", type=Path, help="包含 名称-read 和 名称-experiment 子目录")
    ap.add_argument("--output", type=Path, required=True)
    args = ap.parse_args()
    base = archived()
    results = []
    for folder in sorted(args.runs.glob("*-read")):
        a, old = summarize(folder)
        prev = base[a["plan_sha256"], a["paths_sha256"]]
        check(a["dataset_sha256"] == prev.get("dataset_sha256", a["dataset_sha256"]), folder)
        check(a["agv"] == int(prev["agv"]) and a["window"] == int(prev["window"]), folder)
        check(not any(r.get("experiment") for r in a["candidates"]), folder)
        name = folder.name.removesuffix("-read")
        item = dict(label=name, case=prev["case"], variant=prev.get("variant", "official"),
                    seed=prev.get("seed"), read=a)
        results.append(item)
        other = args.runs / (name + "-experiment")
        if not other.is_dir():
            check(not a["candidates"], f"{name} 缺少对照实验")
            continue
        b, new = summarize(other)
        check(all(r.get("experiment") for r in b["candidates"]), other)
        check(a["dataset_sha256"] == b["dataset_sha256"] and a["agv"] == b["agv"], name)
        if a["candidates"]:
            check(b["candidates"] and a["candidates"][0]["swapped"] == b["candidates"][0]["swapped"],
                  f"{name} 首次交换未复现")
        delta = [old[k]-new[k] for k in old.keys() & new.keys()]
        item.update(experiment=b, earlier=sum(x > 0 for x in delta),
                    later=sum(x < 0 for x in delta), net_earlier_seconds=sum(delta),
                    lost=len(old.keys()-new.keys()), gained=len(new.keys()-old.keys()))
    check(results, "未发现只读对照")
    code = HERE.parents[1] / "code"
    data = dict(sources={s: digest(code / s) for s in
                ("planner.py", "arrival.py", "pair_probe.py", "replay_pair.py")}, results=results)
    args.output.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf8", newline="\n")


if __name__ == "__main__":
    main()
