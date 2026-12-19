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
import hashlib
import json
import os
import signal
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
RES = os.path.abspath(os.path.join(HERE, ".."))
OUT = os.path.join(HERE, "output")
RUNS = os.path.join(RES, "官方档位扫描", "runs")
from data_io import (OFFICIAL_FLEET_SIZES, dataset_identity, find_base,
                     parse_case_tag, resolve_paths, validate_case_tag)  # noqa: E402
from run_real import planner_overrides  # noqa: E402
from acceptance import REFERENCE, evaluate_metrics  # noqa: E402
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

BASE = {tuple(case.split("_")): ref for case, ref in REFERENCE.items()}

COLS = ["算例", "车数", "车型配比", "窗内完成", "吞吐", "积压期初",
        "积压期末", "积压结束", "全部完成", "按时率", "超时单数",
        "最长单笼", "最后放笼", "总里程", "利用率", "电费", "折旧",
        "总成本", "同格冲突", "对向交换", "校验", "求解耗时s",
        "单步均值ms", "单步最大ms", "峰值内存MB", "状态", "未通过项",
        "参照窗内", "参照最长单笼", "参照最后放笼", "参照里程", "里程降幅",
        "是否全面不输参照", "运输约束", "计时", "整单累计最大ms"]

SCAN_COLS = ["算例", "N", "口径", "参数指纹", "状态", "失败项", "served", "tasks",
             "window", "ref_window", "b0", "b1", "bf", "late", "single",
             "ref_single", "last", "ref_last", "distance", "ref_dist",
             "cell_conf", "edge_conf", "errors", "solve_s", "step_max_ms",
             "attempt_max_ms", "verification_state", "energy_checked",
             "charge_compliance", "peak_mem_mb", "json", "log",
             "运输约束", "参照对比", "计时", "task_step_total_max_ms"]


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
    v = evaluate_metrics(f"{mp}_{case}", d)
    return v["recommended"], v["failures"] + v["missing"]


def fingerprint(overrides, dataset_sha256=None):
    """规范化参数；显式自定义数据集时，把内容身份纳入续跑指纹。

    默认官方数据且未提供哈希时保持旧指纹，兼容历史扫描表。路径字符串本身
    不参与哈希：同一数据换目录不应失效，不同目录的不同数据也不能复用。
    """
    clean = {k: v for k, v in overrides.items() if not k.startswith("__")}
    try:
        normalized = planner_overrides([f"{k}={v}" for k, v in clean.items()])
    except (SystemExit, ValueError, TypeError):
        normalized = clean
    if dataset_sha256:
        normalized = dict(normalized, __dataset_sha256=dataset_sha256)
    return hashlib.sha256(
        json.dumps(normalized, sort_keys=True, ensure_ascii=False,
                   separators=(",", ":")).encode("utf-8")).hexdigest()[:16]


def matrix_dataset_hash(mp, case, base=None):
    """读取当前算例三件套内容身份；默认路径也可用于校验新 metrics。"""
    base = base or find_base(HERE, mp, case)
    paths = resolve_paths(base, mp, case)
    return dataset_identity(*paths)["sha256"]


def identity_ok(mp, case, n, overrides, d, legacy_allowed=False,
                dataset_sha256=None, require_dataset=False):
    """恢复前核对算例、N、车型、参数和数据集内容身份。"""
    if d.get("map") not in (None, mp) or str(d.get("case", case)) != case:
        return False
    try:
        if int(d.get("agv", n)) != n:
            return False
    except (TypeError, ValueError):
        return False
    if d.get("fleet_kind", "original") != "original":
        return False
    if d.get("verification_state") not in (None, "passed"):
        return False
    got_dataset = (d.get("dataset") or {}).get("sha256")
    if require_dataset and not got_dataset:
        return False
    if dataset_sha256 and got_dataset and got_dataset != dataset_sha256:
        return False
    if "planner_overrides" not in d:
        return legacy_allowed and not overrides
    planner_args = {k: v for k, v in overrides.items()
                    if not k.startswith("__")}
    try:
        want = planner_overrides([f"{k}={v}" for k, v in planner_args.items()])
    except (SystemExit, ValueError, TypeError):
        return False
    return d.get("planner_overrides") == want


def stop_process_tree(p):
    """超时后同时结束 Python 子进程及其可能派生的 Numba/工具进程。"""
    if p.poll() is not None:
        return
    if os.name == "nt":
        try:
            result = subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    check=False, timeout=5)
            if result.returncode and p.poll() is None:
                p.kill()
        except (OSError, subprocess.TimeoutExpired):
            p.kill()
    else:
        try:
            if os.getpgid(p.pid) == p.pid:
                os.killpg(p.pid, signal.SIGKILL)
            else:
                p.kill()
        except (ProcessLookupError, PermissionError):
            p.kill()
    try:
        p.wait(timeout=10)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()


def run_one(mp, case, n, variant, overrides, timeout, run_tag="", runs_dir=None):
    runs_dir = runs_dir or RUNS
    os.makedirs(runs_dir, exist_ok=True)
    name = f"{mp}_{case}_{n}agv_{variant}"
    if overrides:
        suffix = "-".join(f"{k}{v}" for k, v in sorted(overrides.items())
                          if not k.startswith("__"))
        if suffix:
            name += f"_{suffix}"
    if run_tag:
        name += f"_{run_tag}"
    js = os.path.join(OUT, f"metrics_{name}.json")
    log = os.path.join(runs_dir, f"{name}.log")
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
        popen_kwargs = {}
        if os.name != "nt":
            popen_kwargs["start_new_session"] = True
        p = subprocess.Popen(cmd, cwd=HERE, stdout=lf,
                             stderr=subprocess.STDOUT, **popen_kwargs)
        while p.poll() is None:
            elapsed = time.perf_counter() - t0
            if timeout and elapsed > timeout:
                stop_process_tree(p)
                status = "timeout"
                rc = p.returncode if p.returncode is not None else -9
                break
            peak = max(peak, peak_working_set_mb(p.pid))
            time.sleep(min(0.25, max(0.01, timeout - elapsed))
                       if timeout else 0.25)
        else:
            rc = p.wait()
        if status == "ok" and p.returncode is None:
            rc = p.wait()
    wall = time.perf_counter() - t0
    if status == "timeout":
        return dict(status="timeout", failed=f"超过 {timeout:g}s 限时",
                    solve_s=wall, peak_mem_mb=peak, json=js, log=log, rc=rc)
    if not os.path.exists(js):
        return dict(status="error", failed=f"无指标文件 rc={rc}", solve_s=wall,
                    peak_mem_mb=peak, json=js, log=log, rc=rc)
    try:
        with open(js, encoding="utf-8") as f:
            d = json.load(f)
    except (json.JSONDecodeError, OSError) as exc:
        return dict(status="error", failed=f"指标 JSON 无法读取：{exc}",
                    solve_s=wall, peak_mem_mb=peak, json=js, log=log, rc=rc)
    if d.get("verification_state") != "passed" or rc != 0:
        reason = (f"未执行独立校验(state={d.get('verification_state')},rc={rc})"
                  if rc == 3 or d.get("verification_state") != "passed"
                  else f"exit={rc}")
        return dict(status="error" if rc == 3 else "fail", failed=reason,
                    d=d, solve_s=d.get("solve_s", wall), peak_mem_mb=peak,
                    json=js, log=log, rc=rc)
    verdict = evaluate_metrics(f"{mp}_{case}", d)
    if not validate_case_tag(parse_case_tag(d.get("tag", name)),
                             d.get("fleet_kind", "original"))[0]:
        verdict["status"] = "fail"
        verdict["failures"].append("结果标签口径非法")
    return dict(status=verdict["status"],
                failed=",".join(verdict["failures"] + verdict["missing"]),
                d=d, solve_s=d.get("solve_s", wall),
                peak_mem_mb=peak or d.get("peak_mem_mb", 0),
                json=js, log=log, rc=rc)


def relpath_res(path):
    """同盘保存相对路径；跨盘（常见于临时测试目录）保留绝对路径。"""
    try:
        return os.path.relpath(path, RES)
    except ValueError:
        return os.path.abspath(path)


def scan_row(mp, case, n, variant, r, fp=""):
    d = r.get("d", {})
    ref = BASE[(mp, case)]
    v = evaluate_metrics(f"{mp}_{case}", d, run_status=r["status"])
    return {
        "运输约束": v.get("transport", "unverified"),
        "参照对比": v.get("reference", "unverified"),
        "计时": v.get("timing", "unverified"),
        "task_step_total_max_ms": d.get("task_step_total_max_ms", ""),
        "算例": f"{mp}_{case}", "N": n, "口径": variant,
        "参数指纹": fp, "状态": r["status"], "失败项": r["failed"],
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
        "step_max_ms": (round(d["step_max_ms"], 3)
                        if d.get("step_max_ms") is not None else ""),
        "attempt_max_ms": (round(d["attempt_max_ms"], 3)
                           if d.get("attempt_max_ms") is not None else ""),
        "verification_state": d.get("verification_state", ""),
        "energy_checked": d.get("energy_checked", ""),
        "charge_compliance": d.get("charge_compliance", ""),
        "peak_mem_mb": round(r["peak_mem_mb"], 1),
        "json": relpath_res(r["json"]),
        "log": relpath_res(r["log"]),
    }


def matrix_row(mp, case, n, variant, r):
    d = r["d"]
    ref = BASE[(mp, case)]
    v = evaluate_metrics(f"{mp}_{case}", d)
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
        "是" if v["reference"] == "pass" else "否",
        v["transport"], v["timing"], d.get("task_step_total_max_ms", ""),
    ]


def write_csv(path, cols, rows):
    """同目录临时文件 + 原子替换，避免中断留下半张汇总表。"""
    path = os.path.abspath(path)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore",
                           lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)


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
                    help="跳过同参数指纹且 JSON 仍存在的 pass/fail 配置")
    ap.add_argument("--run-tag", default=None,
                    help="子集/超时测试的隔离标签；默认自动生成，不覆盖主表")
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
    # 提前验证参数名和类型，避免跑到一半才发现 --set 拼错。
    planner_overrides(args.set)
    if variant == "official":
        invalid = [n for n in ([args.agv] if args.agv else OFFICIAL_NS)
                   if n not in OFFICIAL_FLEET_SIZES]
        if invalid:
            ap.error(f"official 只允许 {sorted(OFFICIAL_FLEET_SIZES)}，"
                     f"收到 {invalid}；任意 N 请使用 research 模式")
        jobs = [(m, c, n, dict(common_overrides)) for m, c in selected
                for n in ([args.agv] if args.agv else OFFICIAL_NS)]
    else:
        source = (FLEET_RESEARCH_SMALL if variant == "research-small"
                  else FLEET_RESEARCH_SAFE)
        jobs = [(m, c, n, {**params, **common_overrides})
                for m, c, n, params in source if (m, c) in selected]

    full_job_set = (len(jobs) == (25 if variant == "official" else 5)
                    and all(any(m == mm and c == cc for mm, cc in CASES)
                            for m, c, _, _ in jobs)
                    and (variant != "official" or {n for _, _, n, _ in jobs}
                         == set(OFFICIAL_NS)))
    selection_sig = hashlib.sha256(json.dumps(
        sorted((m, c, n, fingerprint(p)) for m, c, n, p in jobs),
        ensure_ascii=False).encode("utf-8")).hexdigest()[:8]
    stamp_parts = []
    if common_overrides:
        stamp_parts.append("params-" + "-".join(
            f"{k}{v}" for k, v in common_overrides.items()))
    run_tag = args.run_tag
    if not full_job_set and not run_tag:
        run_tag = f"subset-{selection_sig}"
    if run_tag:
        clean_tag = "".join(ch for ch in run_tag if ch.isalnum() or ch in "_-")
        if not clean_tag:
            ap.error("--run-tag 必须包含字母、数字、下划线或连字符")
        run_tag = clean_tag
        stamp_parts.append(run_tag)
    stamp = ("_" + "_".join(stamp_parts)) if stamp_parts else ""
    scan_path = os.path.join(OUT, f"官方档位扫描_{variant}{stamp}.csv")
    matrix_path = os.path.join(OUT, f"实验矩阵_{variant}{stamp}.csv")

    def save_progress():
        write_csv(scan_path, SCAN_COLS, scan_rows)
        done_rows = [matrix_row(mp, case, n, variant, r)
                     for mp, case, n, r in matrix_results if r.get("d")]
        tmp = matrix_path + ".tmp"
        with open(tmp, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f, lineterminator="\n")
            w.writerow(COLS)
            w.writerows(done_rows)
        os.replace(tmp, matrix_path)

    def result_from_json(mp, case, n, js, log, overrides, legacy_allowed=False,
                         dataset_sha256=None, require_dataset=False):
        with open(js, encoding="utf-8") as f:
            d = json.load(f)
        if not identity_ok(mp, case, n, overrides, d, legacy_allowed,
                           dataset_sha256, require_dataset):
            raise ValueError("metrics 身份、参数或数据集指纹不匹配")
        verdict = evaluate_metrics(f"{mp}_{case}", d)
        if verdict["missing"]:
            raise ValueError(f"旧记录缺少验收字段 {verdict['missing']}")
        return dict(status=verdict["status"],
                    failed=",".join(verdict["failures"]), d=d,
                    solve_s=d.get("solve_s", 0), peak_mem_mb=0,
                    json=js, log=log, rc=0)

    # 续跑键包含参数指纹；旧表空指纹只允许恢复默认参数的历史基线。
    prior = {}
    if args.resume and os.path.exists(scan_path):
        with open(scan_path, encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                if row["状态"] in ("pass", "fail") and row.get("json"):
                    js_abs = os.path.normpath(os.path.join(RES, row["json"]))
                    if os.path.exists(js_abs):
                        fp = row.get("参数指纹", "")
                        prior[(row["算例"], int(row["N"]), fp)] = row

    scan_rows, matrix_results = [], []
    for i, (mp, case, n, overrides) in enumerate(jobs, 1):
        dataset_sha256 = matrix_dataset_hash(mp, case, args.base)
        custom_base = bool(args.base)
        fp = fingerprint(overrides, dataset_sha256 if custom_base else None)
        key = (f"{mp}_{case}", n, fp)
        legacy_key = (f"{mp}_{case}", n, "")
        old = prior.get(key) or (prior.get(legacy_key)
                                 if fp == fingerprint({}) and not custom_base
                                 else None)
        if old:
            js_abs = os.path.normpath(os.path.join(RES, old["json"]))
            legacy_row = old.get("参数指纹", "") == ""
            try:
                r = result_from_json(mp, case, n, js_abs,
                                     os.path.join(RES, old["log"]), overrides,
                                     legacy_allowed=legacy_row,
                                     dataset_sha256=dataset_sha256,
                                     require_dataset=(custom_base or not legacy_row))
            except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
                print(f"[{i}/{len(jobs)}] {mp}_{case} N={n} 旧记录不可复用：{exc}",
                      flush=True)
            else:
                row = scan_row(mp, case, n, variant, r, fp)
                row["peak_mem_mb"] = old.get("peak_mem_mb", row["peak_mem_mb"])
                row["solve_s"] = old.get("solve_s", row["solve_s"])
                scan_rows.append(row)
                matrix_results.append((mp, case, n, r))
                print(f"[{i}/{len(jobs)}] {mp}_{case} N={n} 已完成，跳过", flush=True)
                continue

        print(f"[{i}/{len(jobs)}] {mp}_{case} N={n} {variant} fp={fp} ...",
              flush=True)
        if args.base:
            # 子进程固定以 code/ 为 cwd；相对路径必须在父进程先转绝对路径。
            base = os.path.abspath(args.base)
            overrides = dict(overrides, __base=base)
        r = run_one(mp, case, n, variant, overrides, args.timeout,
                    run_tag=run_tag or "")
        scan_rows.append(scan_row(mp, case, n, variant, r, fp))
        if r.get("d") and r["status"] in ("pass", "fail"):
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
        print("\n各算例已测试的最小档位（不推断未通过档位在数学上不可行）：")
        for mp, case in selected:
            group = [row for row in scan_rows if row["算例"] == f"{mp}_{case}"]
            feasible = [int(r["N"]) for r in group if r["运输约束"] == "pass"]
            timed = [int(r["N"]) for r in group if r["运输约束"] == r["计时"] == "pass"]
            strict = [int(r["N"]) for r in group if r["状态"] == "pass"]
            print(f"  {mp}_{case}: 运输 {min(feasible, default='无')}，"
                  f"运输及计时 {min(timed, default='无')}，"
                  f"内部全项 {min(strict, default='无')}")

    # 扫描本身完成即 0；有配置失败不意味着扫描脚本崩溃，便于批量记录。
    return 0


if __name__ == "__main__":
    sys.exit(main())
