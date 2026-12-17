# -*- coding: utf-8 -*-
"""性能实验基准：串行跑指定算例，保存 JSON/日志并汇总到 results.csv。

用法（在研究/分析脚本目录）：
    python perf_bench.py --label baseline
    python perf_bench.py --label local_field --cases M10_3000,M10_4500

每次运行都会调用 run_real.py，因此结果来自同一份导出文件的独立校验。
注意：必须串行运行，避免多个 NumPy BFS 进程互相抢 CPU 导致计时失真。
"""
from __future__ import annotations

import argparse
import csv
import inspect
import json
import os
import platform
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
RES = os.path.abspath(os.path.join(HERE, ".."))
CODE = os.path.join(RES, "code")
RECORDS = os.path.join(RES, "性能优化记录")
RUNS = os.path.join(RECORDS, "runs")
CSV_PATH = os.path.join(RECORDS, "results.csv")
GIT = (r"D:\tools\idf-git\2.39.2\cmd\git.exe"
       if os.path.exists(r"D:\tools\idf-git\2.39.2\cmd\git.exe")
       else (shutil.which("git") or "git"))

# 当前 master 提交中记录的最小可行车数配置
CASES = [
    ("M10_3000", "M10", "3000", 200),
    ("M10_4500", "M10", "4500", 300),
    ("M10_6000", "M10", "6000", 400),
    ("M05_4500", "M05", "4500", 300),
    ("M20_4500", "M20", "4500", 300),
]

REF = {
    "M05_4500": dict(window=4500, b0=45, b1=45, single=338, last=4762,
                     dist=1461399),
    "M10_3000": dict(window=3000, b0=45, b1=45, single=338, last=4767,
                     dist=1450112),
    "M10_4500": dict(window=4500, b0=45, b1=45, single=371, last=4762,
                     dist=1450112),
    "M10_6000": dict(window=6000, b0=45, b1=45, single=338, last=4767,
                     dist=1450112),
    "M20_4500": dict(window=4500, b0=45, b1=45, single=601, last=4764,
                     dist=1439895),
}

COLS = [
    "label", "case", "agv", "git", "planner_params", "solve_s", "bfs",
    "bfs_s", "astar", "astar_s", "local_hit", "local_miss", "path_hit",
    "step_mean_ms", "step_max_ms", "window", "backlog_begin",
    "backlog_end", "backlog_final", "served", "tasks", "late",
    "max_single_cage", "last_finish", "distance", "cell_conflicts",
    "edge_conflicts", "errors", "pass_ref", "fail_reasons", "log",
]


def git_rev():
    try:
        rev = subprocess.check_output(
            [GIT, "rev-parse", "--short", "HEAD"], cwd=RES,
            stderr=subprocess.DEVNULL, text=True).strip()
        dirty = subprocess.check_output(
            [GIT, "status", "--porcelain", "--", "code"], cwd=RES,
            stderr=subprocess.DEVNULL, text=True).strip()
        return rev + ("+dirty" if dirty else "")
    except Exception:
        return "unknown"


def planner_params():
    sys.path.insert(0, CODE)
    try:
        from planner import Planner
        sig = inspect.signature(Planner.__init__)
        keys = ("max_wait", "max_wait_target", "max_reroute", "cand", "horizon")
        return ";".join(f"{k}={sig.parameters[k].default}" for k in keys)
    except Exception as e:
        return f"读取失败:{e}"


def judge(name, d):
    r = REF[name]
    checks = {
        "window": d["window"] >= r["window"],
        "b0": d["backlog_begin"] <= r["b0"],
        "b1": d["backlog_end"] <= r["b1"],
        "bf": d["backlog_final"] == 0,
        "served": d["served"] == d["tasks"],
        "late": d["late"] == 0,
        "single": d.get("max_single_cage", 10 ** 9) <= r["single"],
        "last": d["last_finish"] <= r["last"],
        "dist": d["distance"] <= r["dist"],
        "conflict": d["cell_conflicts"] == 0 and d["edge_conflicts"] == 0,
        "errors": not d.get("errors"),
    }
    failed = [k for k, v in checks.items() if not v]
    return (not failed), ",".join(failed)


def append_row(row):
    """按 COLS 写行；历史 CSV 缺新列时先补列，避免表头与数据错位。"""
    rows = []
    if os.path.exists(CSV_PATH):
        with open(CSV_PATH, encoding="utf-8-sig", newline="") as f:
            old = csv.DictReader(f)
            rows = list(old)
    with open(CSV_PATH, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLS, extrasaction="ignore",
                           lineterminator="\n")
        w.writeheader()
        for old_row in rows:
            w.writerow({k: old_row.get(k, "") for k in COLS})
        w.writerow({k: row.get(k, "") for k in COLS})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True)
    ap.add_argument("--cases", default="all",
                    help="all 或逗号分隔，如 M10_3000,M10_4500")
    ap.add_argument("--set", action="append", default=[],
                    metavar="KEY=VALUE", help="传给 run_real 的规划参数")
    args = ap.parse_args()
    os.makedirs(RUNS, exist_ok=True)

    selected = CASES if args.cases == "all" else [
        c for c in CASES if c[0] in args.cases.split(",")]
    params = planner_params()
    if args.set:
        params += ";" + ";".join(args.set)
    rev = git_rev()
    print(f"实验 {args.label}  git={rev}  {params}")
    print(f"Python {platform.python_version()} / {platform.processor()}")

    for name, mp, case, agv in selected:
        js = os.path.join(RUNS, f"{args.label}_{name}.json")
        log = os.path.join(RUNS, f"{args.label}_{name}.log")
        cmd = [sys.executable, "-u", "run_real.py", "--map", mp,
               "--case", case, "--agv", str(agv), "--json", js]
        for item in args.set:
            cmd += ["--set", item]
        t0 = time.perf_counter()
        with open(log, "w", encoding="utf-8") as lf:
            p = subprocess.run(cmd, cwd=CODE, stdout=lf,
                               stderr=subprocess.STDOUT)
        wall = time.perf_counter() - t0
        if p.returncode != 0 or not os.path.exists(js):
            row = dict(label=args.label, case=name, agv=agv, git=rev,
                       planner_params=params, solve_s=-1,
                       errors=f"进程失败 exit={p.returncode}", log=log)
            append_row(row)
            print(f"{name}: 运行失败，见 {log}")
            continue

        with open(js, encoding="utf-8") as f:
            d = json.load(f)
        ok, failed = judge(name, d)
        row = dict(
            label=args.label, case=name, agv=agv, git=rev,
            planner_params=params,
            solve_s=round(d["solve_s"], 3), bfs=d.get("bfs", 0),
            bfs_s=round(d.get("bfs_s", 0), 3),
            astar=d.get("astar", 0), astar_s=round(d.get("astar_s", 0), 3),
            local_hit=d.get("local_cache_hits", 0),
            local_miss=d.get("local_cache_miss", 0),
            path_hit=d.get("path_cache_hits", 0),
            step_mean_ms=round(d.get("step_mean_ms", 0), 2),
            step_max_ms=round(d.get("step_max_ms", 0), 1),
            window=d["window"], backlog_begin=d["backlog_begin"],
            backlog_end=d["backlog_end"],
            backlog_final=d["backlog_final"], served=d["served"],
            tasks=d["tasks"], late=d["late"],
            max_single_cage=d.get("max_single_cage", -1),
            last_finish=d["last_finish"], distance=d["distance"],
            cell_conflicts=d["cell_conflicts"],
            edge_conflicts=d["edge_conflicts"],
            errors=";".join(d.get("errors", [])),
            pass_ref="是" if ok else "否",
            fail_reasons=json.dumps(d.get("fail_reasons", {}),
                                     ensure_ascii=False),
            log=os.path.relpath(log, RES),
        )
        append_row(row)
        print(f"{name:<10} solve {d['solve_s']:7.2f}s  "
              f"BFS {d.get('bfs', 0):>7} / {d.get('bfs_s', 0):5.1f}s  "
              f"窗内 {d['window']} 按时 {d['on_time_rate']:.2%} "
              f"末放 {d['last_finish']} 里程 {d['distance']} "
              f"{'达标' if ok else '未达标:' + failed}  wall {wall:.1f}s")


if __name__ == "__main__":
    main()
