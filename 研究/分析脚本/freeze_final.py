# -*- coding: utf-8 -*-
"""串行冻结五套官方最小档，记录峰值内存、日志和退出码。

用法：python freeze_final.py [--repeat M10_3000]
结果写入 研究/最终冻结/，plan/paths 使用 final_ 前缀，避免覆盖实验文件。
"""
from __future__ import annotations

import argparse
import ctypes
import csv
import hashlib
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
RES = os.path.abspath(os.path.join(HERE, ".."))
CODE = os.path.join(RES, "code")
sys.path.insert(0, CODE)
from acceptance import evaluate_metrics  # noqa: E402
OUT = os.path.join(CODE, "output")
DEST = os.path.join(RES, "最终冻结")
PY = sys.executable
CASES = [("M10", "3000", 200), ("M10", "4500", 300),
         ("M10", "6000", 400), ("M05", "4500", 300),
         ("M20", "4500", 300)]


def peak_mem(pid):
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
    h = ctypes.windll.kernel32.OpenProcess(0x0410, False, pid)
    if not h:
        return 0.0
    try:
        c = PMC()
        c.cb = ctypes.sizeof(c)
        if ctypes.windll.psapi.GetProcessMemoryInfo(h, c, c.cb):
            # 返回结构同时含峰值与当前工作集；取较大者。
            return max(c.PeakWorkingSetSize, c.WorkingSetSize) / 1048576
        return 0.0
    finally:
        ctypes.windll.kernel32.CloseHandle(h)


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(8 << 20), b""):
            h.update(b)
    return h.hexdigest()


def write_freeze_record(out_dir, record_name, rows):
    """完整写出所有行；成功/失败行字段不同也不能丢列或崩溃。"""
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, record_name)
    fields = list(dict.fromkeys(k for row in rows for k in row))
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, restval="",
                           lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)


def final_release_identity_error(head, tag_commit, status, tag_type="tag"):
    """纯函数：final 覆盖必须发生在指定正式 tag 的干净提交上。"""
    if not head:
        return "无法读取 Git HEAD，禁止 final 冻结"
    if not tag_commit or tag_commit != head:
        return (f"HEAD={head or '?'} 不是指定正式 tag 指向的提交 "
                f"{tag_commit or '?'}；研究结果请使用 --variant research-*")
    if tag_type != "tag":
        return "正式 tag 必须是 annotated tag"
    if status:
        return "工作区存在未提交改动，禁止覆盖正式冻结：\n" + status[:2000]
    return None


def require_final_release_gate(tag="v1.3.0-official"):
    import subprocess
    root = os.path.dirname(RES)

    def git(*args):
        p = subprocess.run(["git", "-C", root, *args], capture_output=True,
                           text=True, encoding="utf-8", errors="replace")
        return p.returncode, p.stdout.strip(), p.stderr.strip()

    rc, head, err = git("rev-parse", "HEAD")
    if rc != 0:
        raise SystemExit("无法读取 Git HEAD，禁止 final 冻结：" + err)
    rc, tag_commit, err = git("rev-list", "-n", "1", tag)
    if rc != 0:
        raise SystemExit(f"正式 tag {tag} 不存在，禁止 final 冻结：" + err)
    rc, tag_type, _ = git("cat-file", "-t", tag)
    rc2, status, _ = git("status", "--porcelain")
    if rc2 != 0:
        raise SystemExit("无法读取 Git 工作区状态，禁止 final 冻结")
    error = final_release_identity_error(head, tag_commit, status, tag_type)
    if error:
        raise SystemExit(error)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repeat", default=None, help="额外复跑一个算例，如 M10_3000")
    ap.add_argument("--variant", default="final",
                    help="输出标签后缀；泛化实验应使用 research-*，不得覆盖 final")
    ap.add_argument("--release-tag", default="v1.3.0-official",
                    help="final 模式必须精确指向 HEAD 的 annotated release tag")
    ap.add_argument("--set", action="append", default=[],
                    help="透传 Planner 参数，可重复；默认不覆盖任何参数")
    args = ap.parse_args()
    if args.variant != "final" and not args.variant.startswith("research-"):
        raise SystemExit("非 final 输出必须使用 research-* 后缀")
    if args.variant == "final":
        # 必须在创建日志、metrics 和轨迹之前失败，避免部分覆盖正式冻结。
        require_final_release_gate(args.release_tag)
    from run_real import planner_overrides
    planner_overrides(args.set)  # 提前校验参数名和类型
    os.makedirs(DEST, exist_ok=True)
    rows = []
    jobs = list(CASES)
    if args.repeat:
        for job in CASES:
            if f"{job[0]}_{job[1]}" == args.repeat:
                jobs.append(job)
    for idx, (mp, case, n) in enumerate(jobs, 1):
        name = f"{mp}_{case}_{n}agv_{args.variant}"
        out_dir = DEST if args.variant == "final" else os.path.join(
            RES, "泛化实验", "formal")
        os.makedirs(out_dir, exist_ok=True)
        js = os.path.join(out_dir, f"metrics_{name}.json")
        log = os.path.join(out_dir, f"{name}.log")
        cmd = [PY, "-u", "run_real.py", "--map", mp, "--case", case,
               "--agv", str(n), "--tag", name, "--json", js]
        for item in args.set:
            cmd.extend(["--set", item])
        env = dict(os.environ, PYTHONHASHSEED="0")
        print(f"[{idx}/{len(jobs)}] {name}", flush=True)
        t0 = time.perf_counter()
        with open(log, "w", encoding="utf-8") as lf:
            p = subprocess.Popen(cmd, cwd=CODE, stdout=lf,
                                 stderr=subprocess.STDOUT, env=env)
            peak = 0.0
            while p.poll() is None:
                # GetProcessMemoryInfo 的 PeakWorkingSetSize 在进程退出后
                # 不能再读取；运行期间同时记录当前工作集最大值。
                peak = max(peak, peak_mem(p.pid))
                try:
                    import psutil  # 可选；没有时用 ctypes 当前工作集
                    rss = psutil.Process(p.pid).memory_info().rss / 1048576
                    peak = max(peak, rss)
                except Exception:
                    pass
                time.sleep(0.25)
            rc = p.wait()
        wall = time.perf_counter() - t0
        if not os.path.exists(js):
            print(f"  进程失败 rc={rc}，见 {log}", flush=True)
            rows.append(dict(case=f"{mp}_{case}", N=n, status="error", rc=rc,
                             wall_s=wall, peak_mb=peak))
            record_name = ("冻结记录.csv" if args.variant == "final"
                           else f"冻结记录_{args.variant}.csv")
            write_freeze_record(out_dir, record_name, rows)
            continue
        d = json.load(open(js, encoding="utf-8"))
        verdict = evaluate_metrics(f"{mp}_{case}", d)
        status = verdict["status"] if rc == 0 else "fail"
        row = dict(case=f"{mp}_{case}", N=n, status=status, rc=rc,
                   transport=verdict["transport"], reference=verdict["reference"],
                   timing=verdict["timing"], failures=",".join(verdict["failures"]),
                   missing=",".join(verdict["missing"]),
                   wall_s=round(wall, 2), solve_s=round(d["solve_s"], 2),
                   peak_mb=round(peak, 1), window=d["window"],
                   backlog_begin=d["backlog_begin"], backlog_end=d["backlog_end"],
                   backlog_final=d["backlog_final"], served=d["served"],
                   tasks=d["tasks"], late=d["late"],
                   single=d.get("max_single_cage"), last=d["last_finish"],
                   distance=d["distance"], cost=round(d["total_cost"], 2),
                   step_mean=round(d["step_mean_ms"], 2),
                   step_max=round(d["step_max_ms"], 2),
                   attempt_mean=round(d.get("attempt_mean_ms", 0), 2),
                   attempt_max=round(d.get("attempt_max_ms", 0), 2),
                   attempt_p95=round(d.get("attempt_p95_ms", 0), 2),
                   local_cache_mb=d.get("local_cache_mb", 0),
                   log=os.path.relpath(log, RES))
        for kind in ("plan", "paths"):
            pth = os.path.join(OUT, f"{kind}_{name}.csv")
            row[f"{kind}_sha256"] = sha(pth) if os.path.exists(pth) else ""
            row[f"{kind}_bytes"] = os.path.getsize(pth) if os.path.exists(pth) else 0
        rows.append(row)
        print(f"  {status} solve={row['solve_s']}s peak={row['peak_mb']}MB "
              f"window={row['window']} late={row['late']} "
              f"stepmax={row['step_max']} attemptmax={row['attempt_max']}", flush=True)
        record_name = ("冻结记录.csv" if args.variant == "final"
                       else f"冻结记录_{args.variant}.csv")
        write_freeze_record(out_dir, record_name, rows)
    return 0 if all(r["status"] == "pass" for r in rows) else 2


if __name__ == "__main__":
    sys.exit(main())
