# -*- coding: utf-8 -*-
"""
run_real.py —— 官方正式实验入口（v6 调度器）

用法：
    python run_real.py                          # M10_3000，300 台车
    python run_real.py --case 4500 --agv 400
    python run_real.py --map M05 --case 4500 --agv 300
    python run_real.py --limit 500              # 只跑前 500 单（快速验证）

报告口径完全按赛题：
    计量窗(600<t<=4200)完成量、吞吐 R=N/Δt、期初/期末/结束积压、
    全程按时率、最晚放笼时刻、总行驶距离、车辆利用率、
    电费、折旧、总成本、单步决策耗时
"""
from __future__ import annotations

import argparse
import csv
import glob
import os
import sys
import time as _time

from fast_planner import Grid
from loader_real import load_map, load_fleet, load_tasks
from planner_v5 import Cfg, Task5
from planner_v6 import solve_v6

SIM_END, WARM, WIN_END = 4800, 600, 4200
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "output")


def find_base():
    """按优先级查找数据目录，保证换电脑也能跑。"""
    here = os.path.dirname(os.path.abspath(__file__))
    cands = [
        os.path.join(here, "..", "data"),                 # 包内自带 data
        os.path.join(here, "data"),
        os.path.join(here, "..", "赛题1.3配套材料"),      # 与官方材料放同级
        os.path.join(here, "..", "..", "赛题1.3配套材料"),
    ]
    for c in cands:
        c = os.path.abspath(c)
        if os.path.isdir(os.path.join(c, "正式实验")):
            return c
        # 包内 data 目录：直接放 M10.json 等文件
        if os.path.exists(os.path.join(c, "M10.json")):
            return c + "|flat"
    hits = glob.glob(os.path.join(here, "..", "**", "赛题1.3配套材料"), recursive=True)
    return os.path.abspath(hits[0]) if hits else "."


def backlog(tasks, done_at, t):
    return sum(1 for x in tasks
               if x.arrive <= t and (x.tid not in done_at or done_at[x.tid] > t))


class _State:
    def __init__(self, car):
        self.id = car.i
        self.t = car.t
        self.trail = car.trail


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=None)
    ap.add_argument("--map", default="M10")
    ap.add_argument("--case", default="3000")
    ap.add_argument("--agv", type=int, default=300)
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--viz", type=int, default=0, help="出图显示多少台车，0=不出")
    ap.add_argument("--csv", default=None)
    ap.add_argument("--algo", default="v6", choices=["v6", "v7"],
                    help="v6=基础调度；v7=带优先级/卡位批次/封路/车辆增减")
    ap.add_argument("--events", default=None, help="动态事件 CSV（封路/增车/减车）")
    ap.add_argument("--log", default=None, help="真实设备日志 CSV，用于比对")
    args = ap.parse_args()

    base = args.base or find_base()
    if base.endswith("|flat"):
        flat = base[:-5]
        mp = os.path.join(flat, f"{args.map}.json")
        tp = os.path.join(flat, f"{args.map}_{args.case}.csv")
        fp = os.path.join(flat, f"{args.map}_期初.csv")
    else:
        mp = os.path.join(base, "正式实验", "地图", f"{args.map}.json")
        tp = os.path.join(base, "正式实验", "任务", f"{args.map}_{args.case}.csv")
        fp = os.path.join(base, "正式实验", "车队", f"{args.map}_期初.csv")
    for p in (mp, tp, fp):
        if not os.path.exists(p):
            print("找不到文件:", p)
            return 1

    t_all = _time.perf_counter()
    sc = load_map(mp)
    sc = load_fleet(sc, fp, max_n=args.agv)
    tasks = load_tasks(sc, tp, limit=args.limit)
    print(f"地图 {sc.name} {sc.nx}x{sc.ny}，障碍 {len(sc.blocked)}；"
          f"车队 {len(sc.starts)} 台（全向 {sc.kinds.count('omni')}/差速 {sc.kinds.count('diff')}）；"
          f"任务 {len(tasks)} 单")

    grid = Grid(sc.nx, sc.ny, sc.blocked)
    cfg = Cfg(kinds=sc.kinds, headings=sc.headings, soc0=sc.soc0,
              chargers=list(sc.chargers), window_start=WARM)
    ts = [Task5(t.tid, t.pick, t.drop, t.arrive, t.deadline) for t in tasks]

    if args.algo == "v7":
        from events import load_events, load_device_log, compare_log
        from planner_v7 import solve_v7
        ev = load_events(args.events) if args.events else None
        for t5, tsrc in zip(ts, tasks):
            t5.priority = getattr(tsrc, "priority", "中")
            t5.card = getattr(tsrc, "card", "")
        if ev:
            print(f"  动态事件：封路 {len(ev.closures)} 条，车辆增减 {len(ev.fleet)} 次")
        r = solve_v7(grid, ts, sc.starts, cfg, ev)
    else:
        r = solve_v6(grid, ts, sc.starts, cfg)
    solve_s = _time.perf_counter() - t_all

    cars, served, unserved = r["cars"], r["served"], r["unserved"]
    done_at = {tk.tid: t for (_, tk, t) in served}
    last = max(done_at.values(), default=0)
    on_time = sum(1 for (_, tk, t) in served if t <= tk.deadline)
    win_done = sum(1 for (_, tk, t) in served if WARM < t <= WIN_END)
    pre_done = sum(1 for (_, tk, t) in served if t <= WARM)
    tail_done = sum(1 for (_, tk, t) in served if t > WIN_END)
    hours = (WIN_END - WARM) / 3600.0
    thr = win_done / hours

    dist = sum(c.dist for c in cars)
    busy = sum(sum(1 for (t, c, k) in car.trail
                   if k in ("move", "pick", "drop", "tocharge")) for car in cars)
    util = busy / (last * max(len(cars), 1)) if last else 0
    kwh = busy * 1.0 / 3600.0
    cost_e = kwh * 0.8
    n_omni = sc.kinds.count("omni")
    n_diff = sc.kinds.count("diff")
    dep = (120000 * n_omni + 100000 * n_diff) * (SIM_END / 3600.0) / 12000.0
    steps = r["step_ms"]

    print("=" * 78)
    print(f"求解耗时            : {solve_s:.1f} s（含预计算 {r['precompute_s']:.1f}s）")
    print(f"计量窗完成 600-4200 : {win_done} 笼（预热 {pre_done}，收尾 {tail_done}）")
    print(f"吞吐 R = N/Δt       : {thr:.0f} 笼/小时   [3000{'✓' if thr>=3000 else '✗'}"
          f" 4500{'✓' if thr>=4500 else '✗'} 6000{'✓' if thr>=6000 else '✗'}]")
    print(f"积压 期初(600s)     : {backlog(ts, done_at, WARM)}")
    print(f"积压 期末(4200s)    : {backlog(ts, done_at, WIN_END)}")
    print(f"积压 结束(4800s)    : {backlog(ts, done_at, SIM_END)}")
    print(f"全部完成            : {len(served)}/{len(ts)}，未完成 {len(unserved)}")
    print(f"全程按时率          : {on_time}/{len(served)} = {on_time/max(len(served),1):.2%}")
    print(f"最后放笼时刻        : {last:.0f} s")
    print(f"总行驶距离          : {dist:,} 米")
    print(f"车辆利用率          : {util:.1%}")
    print(f"作业耗电 / 电费     : {kwh:,.0f} kWh / {cost_e:,.0f} 元")
    print(f"折旧({len(cars)}台,4800s)  : {dep:,.0f} 元")
    print(f"总成本              : {cost_e + dep:,.0f} 元")
    print(f"单步决策耗时        : 均值 {sum(steps)/max(len(steps),1):.0f} ms，"
          f"最大 {max(steps or [0]):.0f} ms   [要求 ≤100ms]")
    print("=" * 78)

    os.makedirs(OUT, exist_ok=True)
    out_csv = args.csv or os.path.join(
        OUT, f"plan_{sc.name}_{args.case}_{len(cars)}agv.csv")
    with open(out_csv, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["agv", "task_id", "pick_x", "pick_y", "drop_x", "drop_y", "finish_s"])
        for (i, tk, t) in sorted(served, key=lambda x: x[2]):
            w.writerow([f"V{i+1:03d}", tk.tid, tk.pick[0], tk.pick[1],
                        tk.drop[0], tk.drop[1], f"{t:.0f}"])
    print(f"路径与调度计划：{out_csv}")

    if args.viz > 0:
        try:
            from plot_v4 import plot_gantt, plot_time_space
            sub = {c.i: _State(c) for c in cars[:args.viz]}
            plot_gantt(sub, served, os.path.join(OUT, "fig_gantt.png"),
                       f"多 AGV 甘特图（前 {args.viz} 台，{sc.name}_{args.case}）")
            plot_time_space(sub, os.path.join(OUT, "fig_time_space.png"),
                            f"AGV 时空路径图（前 {args.viz} 台）")
            print("已生成：output/fig_gantt.png、output/fig_time_space.png")
        except Exception as e:
            print("[出图跳过]", e)

    if args.log:
        try:
            from events import load_device_log, compare_log
            dev = load_device_log(args.log)
            trace = {f"AGV{c.i+1:03d}": c.trail for c in cars}
            rep = compare_log(trace, dev)
            print("设备日志比对：")
            for row in rep[:10]:
                print("   ", row)
        except Exception as e:
            print("[日志比对跳过]", e)

    print(f"总耗时 {_time.perf_counter()-t_all:.1f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())

