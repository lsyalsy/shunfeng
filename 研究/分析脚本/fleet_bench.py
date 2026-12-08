# -*- coding: utf-8 -*-
"""车队压缩实验：对指定算例用不同 N 完整求解、独立校验并追加台账。

用法：
    python fleet_bench.py --label f01 --cases M10_3000 --agv 150
    python fleet_bench.py --label f02 --agv 250 --set tail_reserve=false

不传 --agv 时使用 perf_bench.CASES 中的当前最小配置。每个 N 的 plan/paths
仍写入 code/output 的默认标签文件；JSON 与控制台日志按实验标签单独保存。
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
RES = os.path.abspath(os.path.join(HERE, ".."))
CODE = os.path.join(RES, "code")
RECORDS = os.path.join(RES, "车辆优化记录")
RUNS = os.path.join(RECORDS, "runs")
CSV_PATH = os.path.join(RECORDS, "results.csv")
sys.path.insert(0, HERE)
from perf_bench import CASES, git_rev, judge  # noqa: E402

COLS = [
    "label", "case", "agv", "git", "planner_params", "solve_s", "bfs",
    "bfs_s", "step_mean_ms", "step_max_ms", "window", "backlog_begin",
    "backlog_end", "backlog_final", "served", "tasks", "late",
    "max_single_cage", "last_finish", "distance", "utilization",
    "work_seconds", "energy_kwh", "depreciation", "electricity",
    "total_cost", "cell_conflicts", "edge_conflicts", "errors", "pass_ref",
    "failed_checks", "fail_reasons", "log",
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True)
    ap.add_argument("--cases", default="all")
    ap.add_argument("--agv", type=int, default=None,
                    help="对所有选中算例使用同一车数；默认取 CASES 配置")
    ap.add_argument("--set", action="append", default=[],
                    metavar="KEY=VALUE")
    ap.add_argument("--fleet-kind", default="original",
                    choices=["original", "omni_first", "all_omni", "all_diff"])
    args = ap.parse_args()
    os.makedirs(RUNS, exist_ok=True)
    selected = CASES if args.cases == "all" else [
        c for c in CASES if c[0] in args.cases.split(",")]
    rev = git_rev()
    params = ";".join(args.set) or "final-defaults"
    if args.fleet_kind != "original":
        params += f";fleet_kind={args.fleet_kind}"
    print(f"车队实验 {args.label} git={rev} {params}")

    for name, mp, case, default_agv in selected:
        agv = args.agv or default_agv
        js = os.path.join(RUNS, f"{args.label}_{name}_N{agv}.json")
        log = os.path.join(RUNS, f"{args.label}_{name}_N{agv}.log")
        cmd = [sys.executable, "-u", "run_real.py", "--map", mp,
               "--case", case, "--agv", str(agv),
               "--fleet-kind", args.fleet_kind,
               "--tag", f"{args.label}_{name}_N{agv}", "--json", js]
        for item in args.set:
            cmd += ["--set", item]
        with open(log, "w", encoding="utf-8") as lf:
            p = subprocess.run(cmd, cwd=CODE, stdout=lf,
                               stderr=subprocess.STDOUT)
        if not os.path.exists(js) or p.returncode not in (0, 2):
            row = dict(label=args.label, case=name, agv=agv, git=rev,
                       planner_params=params, solve_s=-1,
                       errors=f"进程失败 exit={p.returncode}", log=log)
        else:
            # rc=2 表示求解完成但独立校验未通过，仍应读取真实指标并判失败。
            with open(js, encoding="utf-8") as f:
                d = json.load(f)
            ok, failed = judge(name, d)
            row = dict(
                label=args.label, case=name, agv=agv, git=rev,
                planner_params=params, solve_s=round(d["solve_s"], 3),
                bfs=d.get("bfs", 0), bfs_s=round(d.get("bfs_s", 0), 3),
                step_mean_ms=round(d.get("step_mean_ms", 0), 2),
                step_max_ms=round(d.get("step_max_ms", 0), 1),
                window=d["window"], backlog_begin=d["backlog_begin"],
                backlog_end=d["backlog_end"],
                backlog_final=d["backlog_final"], served=d["served"],
                tasks=d["tasks"], late=d["late"],
                max_single_cage=d.get("max_single_cage", -1),
                last_finish=d["last_finish"], distance=d["distance"],
                utilization=round(d.get("utilization", 0), 4),
                work_seconds=d.get("work_seconds", 0),
                energy_kwh=round(d.get("energy_kwh", 0), 3),
                depreciation=round(d.get("depreciation", 0), 2),
                electricity=round(d.get("electricity", 0), 2),
                total_cost=round(d.get("total_cost", 0), 2),
                cell_conflicts=d["cell_conflicts"],
                edge_conflicts=d["edge_conflicts"],
                errors=";".join(d.get("errors", [])),
                pass_ref="是" if ok else "否", failed_checks=failed,
                fail_reasons=json.dumps(d.get("fail_reasons", {}),
                                         ensure_ascii=False),
                log=os.path.relpath(log, RES),
            )
            print(f"{name:<10} N={agv:<3} solve {d['solve_s']:6.2f}s "
                  f"窗内 {d['window']} 积压 {d['backlog_begin']}/"
                  f"{d['backlog_end']} 单笼 {d.get('max_single_cage')} "
                  f"末放 {d['last_finish']} 里程 {d['distance']} "
                  f"按时 {d['on_time_rate']:.2%} 完成 {d['served']}/"
                  f"{d['tasks']} 成本 {d.get('total_cost', 0):.0f} "
                  f"{'达标' if ok else '未达标:' + failed}", flush=True)
        # 多个实验并行时共享台账；用 OS 文件锁串行化“检查表头+追加一行”。
        lock_path = CSV_PATH + ".lock"
        with open(lock_path, "a+b") as lock:
            if os.name == "nt":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                exists = os.path.exists(CSV_PATH) and os.path.getsize(CSV_PATH) > 0
                with open(CSV_PATH, "a", encoding="utf-8-sig", newline="") as f:
                    w = csv.DictWriter(f, fieldnames=COLS, extrasaction="ignore",
                                       lineterminator="\n")
                    if not exists:
                        w.writeheader()
                    w.writerow({k: row.get(k, "") for k in COLS})
                    f.flush()
                    os.fsync(f.fileno())
            finally:
                if os.name == "nt":
                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


if __name__ == "__main__":
    main()
