# -*- coding: utf-8 -*-
"""实验矩阵与官方档位扫描。

    python run_matrix.py                         # 官方 100/200/300/400/500 全扫
    python run_matrix.py --fleet official --agv 200
    python run_matrix.py --cases M10_3000,M05_4500
    python run_matrix.py --fleet research-small  # 非官方整数 N，仅作研究

official 是唯一正式主表；research-small/research-safe 的 N 不在官方五档内，
输出文件名和汇总表均带 research 标识，不得作为官方最小档位结论。
"""
from __future__ import annotations

import argparse
import csv
import ctypes
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
RES = os.path.abspath(os.path.join(HERE, ".."))
OUT = os.path.join(HERE, "output")
RUNS = os.path.join(RES, "官方档位扫描", "runs")
PY = sys.executable

CASES = [("M10", "3000"), ("M10", "4500"), ("M10", "6000"),
         ("M05", "4500"), ("M20", "4500")]
OFFICIAL_NS = [100, 200, 300, 400, 500]

# 任意整数车辆研究结果，不属于官方测试档位。
FLEET_RESEARCH_SMALL = [
    ("M10", "3000", 153, {"tail_guard": 50, "window_boost": 60}),
    ("M10", "4500", 225, {"tail_guard": 50, "window_boost": 60, "home_bonus": 20}),
    ("M10", "6000", 335, {"tail_guard": 50, "window_boost": 60}),
    ("M05", "4500", 220, {"tail_guard": 50, "window_boost": 60, "home_bonus": 20}),
    ("M20", "4500", 261, {"tail_guard": 50, "window_boost": 60}),
]
FLEET_RESEARCH_SAFE = [
    ("M10", "3000", 160, {}),
    ("M10", "4500", 227, {"tail_guard": 50, "window_boost": 60}),
    ("M10", "6000", 340, {"tail_extra": 2}),
    ("M05", "4500", 221, {"tail_guard": 50, "window_boost": 60}),
    ("M20", "4500", 263, {"tail_guard": 50, "window_boost": 60}),
]

BASE = {
    ("M05", "4500"): dict(window=4500, b0=45, b1=45, single=338, last=4762,
                          dist=1461399),
    ("M10", "3000"): dict(window=3000, b0=45, b1=45, single=338, last=4767,
                          dist=1450112),
    ("M10", "4500"): dict(window=4500, b0=45, b1=45, single=371, last=4762,
                          dist=1450112),
    ("M10", "6000"): dict(window=6000, b0=45, b1=45, single=338, last=4767,
                          dist=1450112),
    ("M20", "4500"): dict(window=4500, b0=45, b1=45, single=601, last=4764,
                          dist=1439895),
}

COLS = ["算例", "车数", "车型配比", "窗内完成", "吞吐", "积压期初",
        "积压期末", "积压结束", "全部完成", "按时率", "超时单数",
        "最长单笼", "最后放笼", "总里程", "利用率", "电费", "折旧",
        "总成本", "同格冲突", "对向交换", "校验", "求解耗时s",
        "单步均值ms", "单步最大ms", "峰值内存MB", "状态", "未通过项",
        "参照窗内", "参照最长单笼", "参照最后放笼", "参照里程", "里程降幅",
        "是否全面不输参照"]

SCAN_COLS = ["算例", "N", "口径", "状态", "失败项", "served", "tasks",
             "window", "ref_window", "b0", "b1", "bf", "late", "single",
             "ref_single", "last", "ref_last", "distance", "ref_dist",
             "cell_conf", "edge_conf", "errors", "solve_s", "step_max_ms",
             "peak_mem_mb", "json", "log"]


def peak_working_set_mb(pid: int) -> float:
    """读取进程峰值工作集；Windows 失败时返回 0，不影响主流程。"""
    if os.name != "nt":
        return 0.0
    class PMC(ctypes.Structure):
        _fields_ = [("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t)]
    PROCESS_QUERY_INFORMATION = 0x0400
    PROCESS_VM_READ = 0x0010
    h = ctypes.windll.kernel32.OpenProcess(
        PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, pid)
    if not h:
        return 0.0
    try:
        counters = PMC()
        counters.cb = ctypes.sizeof(PMC)
        if ctypes.windll.psapi.GetProcessMemoryInfo(
                h, ctypes.byref(counters), counters.cb):
            return counters.PeakWorkingSetSize / 1048576.0
        return 0.0
    finally:
        ctypes.windll.kernel32.CloseHandle(h)


def judge(mp, case, d):
    r = BASE[(mp, case)]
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
    return not failed, failed


def run_one(mp, case, n, variant, overrides, timeout):
    os.makedirs(RUNS, exist_ok=True)
    name = f"{mp}_{case}_{n}agv_{variant}"
    if overrides:
        suffix = "-".join(f"{k}{v}" for k, v in sorted(overrides.items())
                          if not k.startswith("__"))
        if suffix:
            name += f"_{suffix}"
    js = os.path.join(OUT, f"metrics_{name}.json")
    log = os.path.join(RUNS, f"{name}.log")
    if os.path.exists(js):
        os.remove(js)
    cmd = [PY, "-u", os.path.join(HERE, "run_real.py"),
           "--map", mp, "--case", case, "--agv", str(n),
           "--tag", name, "--json", js]
    # --base 由 main 写入 overrides 的特殊键，不作为 Planner 参数。
    base = overrides.pop("__base", None)
    if base:
        cmd += ["--base", base]
    for k, v in overrides.items():
        cmd += ["--set", f"{k}={v}"]
    t0 = time.perf_counter()
    status = "ok"
    peak = 0.0
    with open(log, "w", encoding="utf-8") as lf:
        p = subprocess.Popen(cmd, cwd=HERE, stdout=lf,
                             stderr=subprocess.STDOUT)
        try:
            while p.poll() is None:
                peak = max(peak, peak_working_set_mb(p.pid))
                time.sleep(0.25)
            rc = p.wait()
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
            status = "timeout"
            rc = -9
    wall = time.perf_counter() - t0
    peak = max(peak, peak_working_set_mb(p.pid))
    if status == "timeout":
        return dict(status="timeout", failed="超过限时", solve_s=wall,
                    peak_mem_mb=peak, json=js, log=log, rc=rc)
    if not os.path.exists(js):
        return dict(status="error", failed=f"无指标文件 rc={rc}", solve_s=wall,
                    peak_mem_mb=peak, json=js, log=log, rc=rc)
    with open(js, encoding="utf-8") as f:
        d = json.load(f)
    passed, failed = judge(mp, case, d)
    # rc=2 表示校验失败；即使 JSON 可解析，也不能标成通过。
    if rc != 0 and passed:
        passed, failed = False, failed + [f"exit={rc}"]
    return dict(status="pass" if passed else "fail", failed=",".join(failed),
                d=d, solve_s=d.get("solve_s", wall),
                peak_mem_mb=peak or d.get("peak_mem_mb", 0),
                json=js, log=log, rc=rc)


def scan_row(mp, case, n, variant, r):
    d = r.get("d", {})
    ref = BASE[(mp, case)]
    return {
        "算例": f"{mp}_{case}", "N": n, "口径": variant,
        "状态": r["status"], "失败项": r["failed"],
        "served": d.get("served", ""), "tasks": d.get("tasks", ""),
        "window": d.get("window", ""), "ref_window": ref["window"],
        "b0": d.get("backlog_begin", ""), "b1": d.get("backlog_end", ""),
        "bf": d.get("backlog_final", ""), "late": d.get("late", ""),
        "single": d.get("max_single_cage", ""),
        "ref_single": ref["single"], "last": d.get("last_finish", ""),
        "ref_last": ref["last"], "distance": d.get("distance", ""),
        "ref_dist": ref["dist"],
        "cell_conf": d.get("cell_conflicts", ""),
        "edge_conf": d.get("edge_conflicts", ""),
        "errors": ";".join(d.get("errors", [])),
        "solve_s": round(r["solve_s"], 2),
        "step_max_ms": round(d.get("step_max_ms", 0), 1),
        "peak_mem_mb": round(r["peak_mem_mb"], 1),
        "json": os.path.relpath(r["json"], RES),
        "log": os.path.relpath(r["log"], RES),
    }


def matrix_row(mp, case, n, variant, r):
    d = r["d"]
    ref = BASE[(mp, case)]
    passed = r["status"] == "pass"
    return [
        f"{mp}_{case}", n, f"全向{d['omni']}/差速{d['diff']}",
        d["window"], f"{d['throughput']:.0f}", d["backlog_begin"],
        d["backlog_end"], d["backlog_final"],
        f"{d['served']}/{d['tasks']}", f"{d['on_time_rate']:.2%}",
        d["late"], d.get("max_single_cage", 0), d["last_finish"],
        d["distance"], f"{d['utilization']:.1%}",
        f"{d['electricity']:.0f}", f"{d['depreciation']:.0f}",
        f"{d['total_cost']:.0f}", d["cell_conflicts"], d["edge_conflicts"],
        "通过" if not d["errors"] else "未通过",
        f"{d['solve_s']:.1f}", f"{d['step_mean_ms']:.0f}",
        f"{d['step_max_ms']:.0f}", round(r["peak_mem_mb"], 0),
        r["status"], r["failed"],
        ref["window"], ref["single"], ref["last"], ref["dist"],
        f"{(1 - d['distance'] / ref['dist']):.1%}",
        "是" if passed else "否",
    ]


def write_csv(path, cols, rows):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore",
                           lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default=None, help="兼容旧用法：按强度档筛选")
    ap.add_argument("--cases", default=None, help="逗号分隔，如 M10_3000,M05_4500")
    ap.add_argument("--agv", type=int, default=None,
                    help="official 模式只运行指定 N；research 模式忽略")
    ap.add_argument("--base", default=None, help="传给 run_real 的数据目录")
    ap.add_argument("--timeout", type=float, default=900,
                    help="单配置超时秒数，默认 900")
    ap.add_argument("--set", action="append", default=[],
                    help="覆盖所有配置的 Planner 参数，可重复，如 home_bonus=10")
    ap.add_argument("--resume", action="store_true",
                    help="跳过扫描表中已有 pass/fail 且 JSON 仍存在的配置")
    ap.add_argument("--fleet", default="official",
                    choices=["official", "research-small", "research-safe",
                             "small", "safe"])
    args = ap.parse_args()
    os.makedirs(OUT, exist_ok=True)

    selected = CASES
    if args.cases:
        wanted = set(args.cases.split(","))
        selected = [(m, c) for m, c in CASES if f"{m}_{c}" in wanted]
    if args.only:
        selected = [(m, c) for m, c in selected if c == args.only]
    if not selected:
        print("没有选中的算例")
        return 1

    variant = {"small": "research-small", "safe": "research-safe"}.get(
        args.fleet, args.fleet)
    common_overrides = {}
    for item in args.set or []:
        key, _, raw = item.partition("=")
        common_overrides[key] = raw
    if variant == "official":
        jobs = [(m, c, n, dict(common_overrides)) for m, c in selected
                for n in ([args.agv] if args.agv else OFFICIAL_NS)]
    else:
        source = (FLEET_RESEARCH_SMALL if variant == "research-small"
                  else FLEET_RESEARCH_SAFE)
        jobs = [job for job in source if (job[0], job[1]) in selected]

    scan_path = os.path.join(OUT, f"官方档位扫描_{variant}.csv")
    matrix_path = os.path.join(OUT, f"实验矩阵_{variant}.csv")
    if common_overrides:
        stamp = "params-" + "-".join(f"{k}{v}" for k, v in common_overrides.items())
        scan_path = os.path.join(OUT, f"官方档位扫描_{variant}_{stamp}.csv")
        matrix_path = os.path.join(OUT, f"实验矩阵_{variant}_{stamp}.csv")

    def save_progress():
        write_csv(scan_path, SCAN_COLS, scan_rows)
        done_rows = [matrix_row(mp, case, n, variant, r)
                     for mp, case, n, r in matrix_results]
        if done_rows:
            with open(matrix_path, "w", encoding="utf-8-sig", newline="") as f:
                w = csv.writer(f, lineterminator="\n")
                w.writerow(COLS)
                w.writerows(done_rows)

    # 断点续跑只接受同一口径、同一 N 且 metrics JSON 仍在的完成记录。
    prior = {}
    if args.resume and os.path.exists(scan_path):
        with open(scan_path, encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                if row["状态"] in ("pass", "fail") and row.get("json"):
                    js_abs = os.path.join(RES, row["json"])
                    if os.path.exists(js_abs):
                        prior[(row["算例"], int(row["N"]), row["口径"])] = row

    scan_rows, matrix_results = [], []
    # 先装载历史完成项，保证最终汇总包含本轮未重跑的配置。
    for (case_name, n, var), row in prior.items():
        if var != variant:
            continue
        if not any(f"{m}_{c}" == case_name and nn == n for m, c, nn, _ in jobs):
            continue
        with open(os.path.join(RES, row["json"]), encoding="utf-8") as f:
            d = json.load(f)
        r = dict(status=row["状态"], failed=row["失败项"], d=d,
                 solve_s=d.get("solve_s", float(row.get("solve_s") or 0)),
                 peak_mem_mb=float(row.get("peak_mem_mb") or 0),
                 json=os.path.join(RES, row["json"]),
                 log=os.path.join(RES, row["log"]), rc=0)
        scan_rows.append(row)
        matrix_results.append((case_name.split("_")[0],
                               case_name.split("_")[1], n, r))

    for i, (mp, case, n, overrides) in enumerate(jobs, 1):
        key = (f"{mp}_{case}", n, variant)
        if key in prior:
            print(f"[{i}/{len(jobs)}] {key} 已完成，跳过", flush=True)
            continue
        existing_js = os.path.join(OUT, f"metrics_{mp}_{case}_{n}agv_{variant}.json")
        if args.resume and os.path.exists(existing_js):
            # 上一轮在写汇总前中断时，从已落盘 metrics 恢复，不重跑。
            with open(existing_js, encoding="utf-8") as f:
                d = json.load(f)
            passed, failed = judge(mp, case, d)
            r = dict(status="pass" if passed else "fail",
                     failed=",".join(failed), d=d, solve_s=d.get("solve_s", 0),
                     peak_mem_mb=0, json=existing_js,
                     log=os.path.join(RUNS, os.path.basename(existing_js)
                                      .replace("metrics_", "").replace(".json", ".log")),
                     rc=0)
            scan_rows.append(scan_row(mp, case, n, variant, r))
            matrix_results.append((mp, case, n, r))
            save_progress()
            print(f"[{i}/{len(jobs)}] {key} 从已有 JSON 恢复：{r['status']}", flush=True)
            continue
        if args.base:
            overrides = dict(overrides, __base=args.base)
        print(f"[{i}/{len(jobs)}] {mp}_{case} N={n} {variant} ...", flush=True)
        r = run_one(mp, case, n, variant, overrides, args.timeout)
        scan_rows.append(scan_row(mp, case, n, variant, r))
        if r.get("d"):
            matrix_results.append((mp, case, n, r))
        save_progress()
        print(f"    {r['status']} {r['failed']} solve={r['solve_s']:.1f}s "
              f"mem={r['peak_mem_mb']:.0f}MB", flush=True)

    # 按算例和 N 排序，避免续跑后历史项排在前面。
    order = {f"{m}_{c}": i for i, (m, c) in enumerate(CASES)}
    scan_rows.sort(key=lambda x: (order.get(x["算例"], 99), int(x["N"])))
    matrix_results.sort(key=lambda z: (order.get(f"{z[0]}_{z[1]}", 99), z[2]))
    save_progress()
    if matrix_results:
        print("矩阵：", matrix_path)
    print("扫描：", scan_path)

    if variant == "official":
        print("\n各算例已测试通过的最小官方 N（非单调，仅表示五档中的最小通过值）：")
        for mp, case in selected:
            ok_n = [int(row["N"]) for row in scan_rows
                    if row["算例"] == f"{mp}_{case}" and row["状态"] == "pass"]
            print(f"  {mp}_{case}: {min(ok_n) if ok_n else '无'}")

    # 扫描本身完成即 0；有配置失败不意味着扫描脚本崩溃，便于批量记录。
    return 0


if __name__ == "__main__":
    sys.exit(main())
