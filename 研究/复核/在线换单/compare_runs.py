"""比较扫描、改派逐次检查和独立复跑的任务与轨迹，不改写扫描计时。"""
import argparse
from pathlib import Path
import json

from audit import read_json, check, sha256_file


def compact(m):
    result = {k: m[k] for k in (
        "agv", "tasks", "served", "window", "late", "distance", "work_seconds",
        "return_diversions", "local_reassignments", "cell_conflicts", "edge_conflicts",
        "initial_max_ms", "task_step_total_max_ms", "batch_match_max_ms", "solve_s", "checks")}
    result["data_sha256"] = m["dataset"]["sha256"]
    for field in ("plan", "paths"):
        result[field + "_sha256"] = m["trajectory"][field]["sha256"]
    return result


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--scan", type=Path, required=True)
    ap.add_argument("--checked", type=Path, required=True)
    ap.add_argument("--solo", type=Path, required=True)
    args = ap.parse_args()
    records = {}
    for label, path in vars(args).items():
        doc = read_json(path)
        for info in doc["trajectory"].values():
            name = Path(info["path"]).name
            check(sha256_file(path.parent / name) == info["sha256"], name)
        records[label] = compact(doc)
        for key, value in records[label].items():
            if not key.endswith("_ms") and key not in ("solve_s", "checks"):
                check(value == records["scan"][key], (label, key))
    print(json.dumps(records, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
