# -*- coding: utf-8 -*-
"""
run_real.py —— 用官方正式实验数据跑赛题 1.3

用法：
    python run_real.py                        # M10_3000，500 台
    python run_real.py --case 4500 --agv 300
    python run_real.py --case 4500 --map M05  # 5% 障碍地图
    python run_real.py --limit 300            # 只跑前 300 单（快速试）

输出：按赛题口径的报告
    计量窗(600<t<=4200)完成量、吞吐、期初/期末/结束积压、
    全程按时率、最后放笼时刻、总里程、电费、折旧、总成本
"""
from __future__ import annotations

import argparse
import glob
import os
import sys
import time as _time

from fast_planner import Grid, Job
from loader_real import load_map, load_fleet, load_tasks
from planner_v4 import Config, build_v4, metrics_v4

SIM_END = 4800            # 仿真结束
WARM = 600                # 预热
WIN_END = 4200            # 计量窗结束
def _find_base():
    cand = glob.glob(r"D:\sfcup13\**\赛题1.3配套材料", recursive=True)
    if cand:
        return cand[0]
    return os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..",
           "赛道一-赛题1.3-转笼中心多AGV搬运路径冲突消解与效率优化", "赛题1.3配套材料"))


BASE = _find_base()


def pick_files(base, case, map_name=None):
    m = map_name or "M10"
    mp = os.path.join(base, "正式实验", "地图", f"{m}.json")
    tp = os.path.join(base, "正式实验", "任务", f"{m}_{case}.csv")
    fp = os.path.join(base, "正式实验", "车队", f"{m}_期初.csv")
    return mp, tp, fp


def backlog(tasks, done_at, t):
    """t 时刻积压：已到达且尚未放毕的笼数。"""
    return sum(1 for x in tasks
               if x.arrive <= t and (id(x) not in done_at or done_at[id(x)] > t))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=BASE)
    ap.add_argument("--map", default="M10")
    ap.add_argument("--case", default="3000")
    ap.add_argument("--agv", type=int, default=500)
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--viz", type=int, default=12,
                    help="出图与回放里显示多少台车（0=不出图）")
    ap.add_argument("--viz-tasks", type=int, default=2000,
                    help="回放里最多包含多少单，控制文件大小")
    args = ap.parse_args()

    mp, tp, fp = pick_files(args.base, args.case, args.map)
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

    # 停车位：用等候格 + 充电位附近空地（这里先用等候格与地图边缘通道）
    # 500 台车不可能都停进 16 个等候格：默认不做强制停车，空闲车就地待命
    parking = []

    grid = Grid(sc.nx, sc.ny, sc.blocked)
    cfg = Config(parking=parking, stations=list(sc.chargers),
                 kinds=sc.kinds, headings=sc.headings, soc0=sc.soc0,
                 init_soc=1.0, window=(WARM, WIN_END))

    jobs = [Job(-1, x.pick, x.drop, deadline=x.deadline, task_id=x.tid) for x in tasks]
    job_of = {j.task_id: x for j, x in zip(jobs, tasks)}

    t0 = _time.perf_counter()
    st, served, unserved, packed = build_v4(grid, jobs, sc.starts, cfg)
    dt = _time.perf_counter() - t0

    m = metrics_v4(st, served, unserved, packed, cfg, len(jobs))
    done_at = {j.task_id: t for (_, j, t) in served}

    # 赛题口径指标
    first_late = max((t for (_, _, t) in served), default=0)
    on_time = sum(1 for (_, j, t) in served if t <= j.deadline)
    total_dist = sum(len([1 for (_, _, k) in s.trail if k in ("move", "topark", "tocharge")])
                     for s in st.values())
    dep_hours = SIM_END / 3600.0
    price_omni, price_diff = 120000, 100000
    n_omni = sc.kinds.count("omni")
    n_diff = sc.kinds.count("diff")
    depreciation = (price_omni * n_omni + price_diff * n_diff) * dep_hours / 12000.0

    print("=" * 78)
    print(f"求解耗时          : {dt:.1f} s")
    print(f"计量窗完成        : {m['win']} 笼（600<t≤4200）")
    print(f"吞吐              : {m['throughput']:.0f} 笼/小时")
    print(f"积压 期初(600s)   : {backlog(tasks, done_at, WARM)}")
    print(f"积压 期末(4200s)  : {backlog(tasks, done_at, WIN_END)}")
    print(f"积压 结束(4800s)  : {backlog(tasks, done_at, SIM_END)}")
    print(f"全部完成          : {len(served)}/{len(jobs)}，未完成 {len(unserved)}")
    print(f"全程按时率        : {on_time}/{len(served)} = {on_time/max(len(served),1):.1%}")
    print(f"最后放笼时刻      : {first_late:.0f} s")
    print(f"总里程            : {total_dist:,} 米")
    print(f"耗电 / 电费       : {m['consumed']:.0f} kWh / {m['cost']:.0f} 元")
    print(f"折旧(500台,4800s) : {depreciation:,.0f} 元")
    print(f"总成本            : {m['cost'] + depreciation:,.0f} 元")
    print(f"充电次数          : {m['charges']} 次，最低电量 {m['min_soc']:.0%}")
    print(f"实时校验          : 冲突 {m['conflicts']} 处")
    print(f"总耗时            : {_time.perf_counter()-t_all:.1f} s")
    # ---------- 可视化 ----------
    if args.viz > 0:
        OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "output")
        os.makedirs(OUT, exist_ok=True)
        try:
            from plot_v4 import plot_gantt, plot_time_space
            sub = {i: s for i, s in st.items() if i < args.viz}
            plot_gantt(sub, served, os.path.join(OUT, "fig_gantt.png"),
                       f"多 AGV 甘特图（前 {args.viz} 台，{args.case} 档）")
            plot_time_space(sub, os.path.join(OUT, "fig_time_space.png"),
                            f"AGV 时空路径图（前 {args.viz} 台，{args.case} 档）")
            print("已生成：output/fig_gantt.png、output/fig_time_space.png")
        except Exception as e:
            print("[出图跳过]", e)

        try:
            from export_view import render_viewer
            sub = {i: s for i, s in st.items() if i < args.viz}
            sub_served = served[:args.viz_tasks]
            render_viewer(sub, sub_served, sc.nx, sc.ny, sc.blocked,
                          os.path.join(OUT, "viewer.html"), speed=40)
            print("已生成：output/viewer.html（双击用浏览器打开，可逐秒回放）")
        except Exception as e:
            print("[回放跳过]", e)

    print("=" * 78)
    return 0


if __name__ == "__main__":
    sys.exit(main())
