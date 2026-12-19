"""在新目录逐项复跑候选；一进程一算例，首例使用空 Numba 缓存。"""
from __future__ import annotations

import argparse
import csv
import json
import os
from pathlib import Path
import subprocess
import sys

from acceptance import HERE, RES, evaluate_metrics, sha256_file


def summarize(metrics, hashes):
    m = metrics
    case = f"{m['map']}_{m['case']}"
    v = evaluate_metrics(case, m)
    for kind in ("plan", "paths"):
        entry = m["trajectory"][kind]
        if sha256_file(entry["path"]) != entry["sha256"]:
            raise ValueError(f"{kind} 内容与指标文件不一致")
    key = (case, m["agv"])
    pair = tuple(m["trajectory"][k]["sha256"] for k in ("plan", "paths"))
    if hashes.setdefault(key, pair) != pair:
        raise ValueError(f"{key} 相同输入复跑轨迹不一致")
    fields = ("agv", "tasks", "served", "window", "late", "backlog_begin",
              "backlog_end", "backlog_final", "max_single_cage", "last_finish",
              "distance", "work_seconds", "total_cost", "utilization",
              "step_p95_ms", "step_p99_ms", "step_max_ms", "attempt_max_ms",
              "task_step_total_max_ms", "solve_s", "total_before_plot_s")
    return dict(case=case, **{k: m[k] for k in fields},
                max_600s=max(w["elapsed_s"] for w in m["simulation_windows"]),
                transport=v["transport"], reference=v["reference"], timing=v["timing"],
                status=v["status"], failures=",".join(v["failures"] + v["missing"]),
                plan_sha256=pair[0], paths_sha256=pair[1])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="必须是新目录")
    parser.add_argument("--profiles", type=Path, default=RES / "复核/到达调度/推荐参数.json")
    args = parser.parse_args()
    out = args.output.resolve()
    profiles = json.loads(args.profiles.read_text(encoding="utf-8-sig"))
    out.mkdir(parents=True, exist_ok=False)
    env = dict(os.environ, NUMBA_CACHE_DIR=str(out / "numba"), PYTHONUTF8="1")
    hashes = {}
    ok = True
    with (out / "summary.csv").open("w", encoding="utf-8-sig", newline="") as table:
        for i, profile in enumerate(profiles, 1):
            case, n = profile["case"], profile["n"]
            mp, strength = case.split("_")
            tag = f"{case}_{n}agv_research-strict{i}"
            dest = out / f"{tag}.json"
            cmd = [sys.executable, "-u", "run_real.py", "--base", str(RES / "data"),
                   "--map", mp, "--case", strength, "--agv", str(n), "--tag", tag,
                   "--output-dir", str(out), "--json", str(dest)]
            for k, value in profile["overrides"].items():
                cmd.extend(["--set", f"{k}={value}"])
            with dest.with_suffix(".log").open("w", encoding="utf-8") as log:
                proc = subprocess.run(cmd, cwd=HERE, env=env, stdout=log,
                                      stderr=subprocess.STDOUT)
            if proc.returncode not in (0, 2, 4) or not dest.exists():
                raise RuntimeError(f"求解未完成，见 {dest.with_suffix('.log')}")
            metrics = json.loads(dest.read_text(encoding="utf-8"))
            if metrics["dataset"]["sha256"] != profile["data_sha256"]:
                raise ValueError(f"{case} 数据哈希与参数表不一致")
            row = dict(run=i, **summarize(metrics, hashes))
            if i == 1:
                writer = csv.DictWriter(table, fieldnames=list(row))
                writer.writeheader()
            writer.writerow(row)
            table.flush()
            print(tag, row["status"], row["failures"], row["task_step_total_max_ms"],
                  row["max_600s"], flush=True)
            ok &= row["status"] == "pass"
    return int(not ok)


if __name__ == "__main__":
    raise SystemExit(main())
