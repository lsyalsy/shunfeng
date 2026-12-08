# -*- coding: utf-8 -*-
"""从最终扫描记录生成结果摘要、成本、性能与电量表。

    python gen_delivery_tables.py --fleet official
    python gen_delivery_tables.py --fleet research-safe --no-default-names

official 模式只从状态为 pass 的官方五档中选择每算例最小 N；research 模式
必须加 --no-default-names，避免覆盖正式交付使用的结果摘要.csv/成本对比.csv。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
RES = os.path.abspath(os.path.join(HERE, ".."))
CODE = os.path.join(RES, "code")
OUT = os.path.join(CODE, "output")
DATA = os.path.join(RES, "data", "正式实验")
CASES = ["M10_3000", "M10_4500", "M10_6000", "M05_4500", "M20_4500"]
BAT_WS = 4.0 * 3600.0


def read_csv(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path, header, rows):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(header)
        w.writerows(rows)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(8 * 1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def battery_audit(tag):
    """忽略等待，按非 wait 段的持续秒数估算 1 kW 作业耗电。"""
    path_csv = os.path.join(OUT, f"paths_{tag}.csv")
    work = {}
    with open(path_csv, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            if r["动作"] == "wait":
                continue
            v = r["AGV编号"]
            work[v] = work.get(v, 0) + int(r["结束时刻"]) - int(r["起始时刻"]) + 1
    if not work:
        return dict(worst_agv="", worst_work_s=0, worst_kwh=0.0,
                    min_soc=1.0, above_20=True)
    v = max(work, key=work.get)
    ws = work[v]
    return dict(worst_agv=v, worst_work_s=ws, worst_kwh=ws / 3600.0,
                min_soc=(BAT_WS - ws) / BAT_WS,
                above_20=(BAT_WS - ws) / BAT_WS > 0.20)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fleet", default="official")
    ap.add_argument("--scan", default=None,
                    help="显式指定扫描 CSV；默认 官方档位扫描_<fleet>.csv")
    ap.add_argument("--tag-suffix", default="",
                    help="metrics/plan 标签后缀，如 _home_bonus10")
    ap.add_argument("--no-default-names", action="store_true",
                    help="输出结果摘要_<fleet>.csv，不覆盖正式通用文件名")
    ap.add_argument("--hash", action="store_true",
                    help="同时计算所选 plan/paths 的 SHA256")
    ap.add_argument("--final", action="store_true",
                    help="从 研究/最终冻结/冻结记录.csv 选择最终结果")
    args = ap.parse_args()
    if args.fleet != "official" and not args.no_default_names:
        ap.error("research 模式必须指定 --no-default-names")

    scan_path = (args.scan if args.scan else
                 os.path.join(OUT, f"官方档位扫描_{args.fleet}.csv"))
    if args.final:
        freeze_path = os.path.join(RES, "最终冻结", "冻结记录.csv")
        freeze_rows = read_csv(freeze_path)
        selected = {r["case"]: r for r in freeze_rows if r["status"] == "pass"}
        scan = []
    else:
        if not os.path.exists(scan_path):
            raise SystemExit(f"缺少扫描表：{scan_path}")
        scan = read_csv(scan_path)
        selected = {}
        for case in CASES:
            rows = [r for r in scan if r["算例"] == case and r["状态"] == "pass"]
            if not rows:
                print(f"警告：{case} 没有 pass 配置")
                continue
            selected[case] = min(rows, key=lambda r: int(r["N"]))

    summary, costs, perf, batteries, hashes, selection = [], [], [], [], [], []
    for case in CASES:
        row = selected.get(case)
        if row is None:
            continue
        n = int(row["N"])
        tag = (f"{case}_{n}agv_final" if args.final else
               f"{case}_{n}agv_{args.fleet}{args.tag_suffix}")
        met_path = (os.path.join(RES, "最终冻结", f"metrics_{tag}.json")
                    if args.final else os.path.join(OUT, f"metrics_{tag}.json"))
        with open(met_path, encoding="utf-8") as f:
            d = json.load(f)
        scope = ("官方测试档位/原始配比" if args.fleet == "official"
                 else "非官方整数 N 研究实验，不得作为官方最小档位")
        summary.append([
            case, n, f"全向{d['omni']}/差速{d['diff']}", d["window"],
            d["backlog_begin"], d["backlog_end"], d["backlog_final"],
            d["tasks"], d["served"], d["on_time"],
            f"{d['on_time_rate']:.2%}", f"{d.get('max_single_cage', 0):.0f}",
            d["last_finish"], d["distance"], f"{d['utilization']:.1%}",
            f"{d['solve_s']:.1f}", f"{d.get('step_mean_ms', 0):.1f}",
            f"{d.get('step_max_ms', 0):.1f}", scope,
        ])
        costs.append([case, n, f"{d['energy_kwh']:.1f}",
                      f"{d['electricity']:.0f}", f"{d['depreciation']:.0f}",
                      f"{d['total_cost']:.0f}", scope])
        perf.append([case, n, f"{d['solve_s']:.2f}",
                     f"{d.get('step_mean_ms', 0):.2f}",
                     f"{d.get('step_max_ms', 0):.2f}",
                     row.get("peak_mb", "") if args.final else row.get("peak_mem_mb", ""),
                     d.get("bfs", ""), f"{d.get('bfs_s', 0):.2f}",
                     d.get("local_cache_hits", 0), d.get("local_cache_miss", 0),
                     d.get("path_cache_hits", 0),
                     f"单车次峰值 {d.get('attempt_max_ms', 0):.1f} ms；"
                     f"整单峰值 {d.get('step_max_ms', 0):.1f} ms；"
                     "均值/峰值均不截断候选车"])
        bat = battery_audit(tag)
        batteries.append([case, n, bat["worst_agv"], bat["worst_work_s"],
                          f"{bat['worst_kwh']:.2f}", f"{bat['min_soc']:.1%}",
                          "是" if bat["above_20"] else "否"])
        selection.append({"case": case, "N": n, "tag": tag,
                          "status": row["status"], "scope": scope,
                          "metrics": (f"最终冻结/metrics_{tag}.json" if args.final
                                      else os.path.relpath(met_path, RES)),
                          "plan": f"code/output/plan_{tag}.csv",
                          "paths": f"code/output/paths_{tag}.csv"})
        if args.hash and args.final:
            for kind in ("plan", "paths"):
                hashes.append([case, kind, f"{kind}_{tag}.csv",
                               row.get(f"{kind}_sha256", "")])
        elif args.hash:
            for kind in ("plan", "paths"):
                p = os.path.join(OUT, f"{kind}_{tag}.csv")
                hashes.append([case, kind, os.path.basename(p), sha256(p)])

    suffix = ("" if not args.no_default_names
              else f"_{args.fleet}{args.tag_suffix}")
    write_csv(os.path.join(OUT, f"结果摘要{suffix}.csv"),
              ["算例", "投入车辆数", "车型配比", "计量窗完成数(600<t<=4200)",
               "期初积压(600s)", "期末积压(4200s)", "结束积压(4800s)",
               "任务总数", "完成数", "按时完成数", "按时率",
               "最长单笼耗时(s)", "最后放笼时刻(s)", "总行驶距离(m)",
               "车辆利用率", "求解耗时(s)", "单步决策均值(ms)",
               "单步决策最大(ms)", "口径"], summary)
    write_csv(os.path.join(OUT, f"成本对比{suffix}.csv"),
              ["算例", "投入车辆数", "作业耗电(kWh)", "电费(元)",
               "折旧(元)", "总成本(元)", "口径"], costs)
    write_csv(os.path.join(OUT, f"性能与内存{suffix}.csv"),
              ["算例", "N", "求解耗时s", "派单均值ms", "派单最大ms",
               "峰值内存MB", "BFS次数", "BFS耗时s", "局部缓存命中",
               "局部缓存未命中", "路径缓存命中", "计时口径"], perf)
    write_csv(os.path.join(OUT, f"电量核验{suffix}.csv"),
              ["算例", "N", "最耗电车辆", "非等待作业秒", "估算耗电kWh",
               "最低剩余电量", "高于20%阈值"], batteries)
    with open(os.path.join(OUT, f"最终选型{suffix}.json"), "w",
              encoding="utf-8") as f:
        json.dump({"fleet": args.fleet, "selection": selection}, f,
                  ensure_ascii=False, indent=2)
    if args.hash:
        write_csv(os.path.join(OUT, f"SHA256SUMS{suffix}.csv"),
                  ["算例", "类型", "文件", "SHA256"], hashes)

    print(f"已生成 {len(selection)} 套选型（{args.fleet}）")
    for item in selection:
        print(f"  {item['case']}: N={item['N']} {item['tag']}")
    missing = [c for c in CASES if c not in selected]
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
