"""按同一套在线默认策略重算完整官方矩阵，各档独立进程。"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
import json
import os
from pathlib import Path
import subprocess
import sys

from acceptance import CASES, HERE, RES, OFFICIAL_NS, sha256_file
from arrival import DEFAULTS
from benchmark_strict import summarize
from data_io import resolve_paths, dataset_identity


def solve(job):
    index, profile, root = job
    case, n = profile["case"], profile["n"]
    label = f"{case}_{n}agv_research-strict{index}"
    dest = root / (label + ".json")
    mp, level = case.split("_")
    cmd = [sys.executable, "-u", "run_real.py", "--base", str(RES / "data"),
           "--map", mp, "--case", level, "--agv", str(n), "--tag", label,
           "--output-dir", str(root), "--json", str(dest), "--target-window", level]
    with dest.with_suffix(".log").open("w", encoding="utf8") as log:
        env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
        rc = subprocess.run(cmd, cwd=HERE, stdout=log, stderr=subprocess.STDOUT,
                            env=env).returncode
    if rc not in (0, 2, 4) or not dest.exists():
        raise RuntimeError(label)
    m = json.loads(dest.read_text(encoding="utf8"))
    if (m["planner_overrides"] != profile["overrides"] or m["mode"] != "arrival"
            or m["dataset"]["sha256"] != profile["data_sha256"]):
        raise ValueError(label)
    row = dict(run=index, **summarize(m, {}))
    print(label, row["status"], m["served"], m["window"], row["failures"], flush=True)
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--workers", default=1, type=int)
    args = parser.parse_args()
    root = args.output.resolve()
    root.mkdir(parents=True, exist_ok=False)
    profiles = []
    for case in CASES:
        files = resolve_paths(str(RES / "data"), *case.split("_"))
        digest = dataset_identity(*files)["sha256"]
        for n in OFFICIAL_NS:
            profiles.append(dict(case=case, n=n, overrides=DEFAULTS, data_sha256=digest))
    (root/"profiles.json").write_text(json.dumps(profiles, indent=2), encoding="utf8")
    sources = {p.name: sha256_file(p) for p in sorted(HERE.glob("*.py"))}
    jobs = [(i,p,root) for i,p in enumerate(profiles,1)]
    jobs.sort(key=lambda j: (j[1]["n"] != 200, -j[1]["n"]))
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        rows = list(pool.map(solve, jobs))
    if sources != {p.name: sha256_file(p) for p in sorted(HERE.glob("*.py"))}:
        raise RuntimeError("执行期间源文件改变，请重新核查")
    (root/"sources.json").write_text(json.dumps(sources, indent=2), encoding="utf8")
    with (root/"summary.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(sorted(rows, key=lambda r:r["run"]))


if __name__ == "__main__":
    main()
