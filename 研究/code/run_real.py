# -*- coding: utf-8 -*-
"""正式实验主入口：读官方数据 → 调度求解 → 导出计划与路径 → 独立逐秒校验 → 出指标。

用法：
    python run_real.py                          # M10_3000，300 台车
    python run_real.py --case 4500 --agv 400
    python run_real.py --map M05 --case 4500 --agv 300
    python run_real.py --limit 500              # 只跑前 500 单（调试）
"""
from __future__ import annotations

import argparse
import csv
import os
import sys
import time

from core import Car, Grid
from data_io import (find_base, load_fleet, load_map, load_tasks, resolve_paths)
from planner import Planner

try:
    from verifier import verify
except ImportError:            # 工程未附带校验器时只输出求解结果
    verify = None

SIM_END, WARM, WIN_END = 4800, 600, 4200
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "output")


def planner_overrides(items):
    """把 --set key=value 按 Planner 构造参数类型转换。"""
    if not items:
        return {}
    import inspect
    from planner import Planner
    sig = inspect.signature(Planner.__init__).parameters
    out = {}
    for item in items:
        key, _, raw = item.partition("=")
        if key not in sig:
            raise SystemExit(f"未知 Planner 参数: {key}")
        default = sig[key].default
        if isinstance(default, bool):
            out[key] = raw.lower() in ("1", "true", "yes", "on")
        elif isinstance(default, int):
            out[key] = int(raw)
        elif isinstance(default, float):
            out[key] = float(raw)
        else:
            out[key] = raw
    return out


def write_plan(path, scene_name, case, rows):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["算例编号", "任务编号", "AGV编号",
                    "开始空驶时刻(秒)", "开始取笼时刻(秒)", "放笼完成时刻(秒)"])
        for r in sorted(rows, key=lambda z: z["finish"]):
            w.writerow([f"{scene_name}_{case}", r["tid"], r["agv"],
                        r["start"], r["pick"], r["finish"]])


def write_paths(path, cars):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["AGV编号", "车型", "起始时刻", "结束时刻",
                    "横坐标", "纵坐标", "动作", "朝向"])
        for c in cars:
            kind = "全向" if c.kind == "omni" else "差速"
            for (t0, t1, cell, act, head) in c.segs:
                w.writerow([c.agv, kind, t0, t1, cell[0], cell[1], act, head])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=None)
    ap.add_argument("--map", default="M10")
    ap.add_argument("--case", default="3000")
    ap.add_argument("--agv", type=int, default=300)
    ap.add_argument("--fleet-kind", default="original",
                    choices=["original", "omni_first", "all_omni", "all_diff"])
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--viz", type=int, default=0)
    ap.add_argument("--tag", default="")
    ap.add_argument("--json", default=None, help="把指标写成 JSON")
    ap.add_argument("--no-verify", action="store_true")
    ap.add_argument("--set", action="append", default=[],
                    metavar="KEY=VALUE", help="覆盖 Planner 参数，可重复")
    args = ap.parse_args()
    verify_failed = False

    base = args.base or find_base(HERE, args.map, args.case)
    mp, tp, fp = resolve_paths(base, args.map, args.case)
    for p in (mp, tp, fp):
        if not os.path.exists(p):
            print("找不到文件:", p)
            return 1

    t_all = time.perf_counter()
    sc = load_map(mp)
    sc = load_fleet(sc, fp, max_n=args.agv, fleet_kind=args.fleet_kind)
    tasks = load_tasks(sc, tp, limit=args.limit)
    n_omni = sc.kinds.count("omni")
    n_diff = sc.kinds.count("diff")
    print(f"地图 {sc.name} {sc.nx}x{sc.ny}，障碍 {len(sc.blocked)}；"
          f"车队 {len(sc.starts)} 台（全向 {n_omni}/差速 {n_diff}）；"
          f"任务 {len(tasks)} 单")

    grid = Grid(sc.nx, sc.ny, sc.blocked)
    cars = [Car(i, sc.agv_id[i], sc.kinds[i], sc.headings[i],
                sc.starts[i], int(round(4.0 * 3600 * sc.soc0[i])))
            for i in range(len(sc.starts))]
    pl = Planner(sc, grid, cars, tasks, horizon=SIM_END, **planner_overrides(args.set))
    pl.prepare()
    done = pl.dispatch()
    solve_s = time.perf_counter() - t_all

    os.makedirs(OUT, exist_ok=True)
    tag = args.tag or f"{sc.name}_{args.case}_{len(cars)}agv"
    if args.limit:
        tag += f"_limit{args.limit}"
    plan_csv = os.path.join(OUT, f"plan_{tag}.csv")
    path_csv = os.path.join(OUT, f"paths_{tag}.csv")
    write_plan(plan_csv, sc.name, args.case, pl.plan_rows)
    write_paths(path_csv, cars)

    steps = pl.step_ms
    print("=" * 78)
    print(f"求解耗时            : {solve_s:.1f} s"
          f"（含距离场 {grid.bfs_time:.1f}s / {grid.bfs_count} 次 BFS）")
    print(f"调度完成            : {done}/{len(tasks)}，未完成 {len(pl.unserved)}")
    if pl.fail_reasons:
        print(f"失败原因            : {pl.fail_reasons}")
    if pl._legfail:
        print(f"轨迹段失败细节      : {pl._legfail}")
    print(f"单步决策耗时        : 均值 {sum(steps) / max(len(steps), 1):.0f} ms，"
          f"最大 {max(steps or [0]):.0f} ms   [要求 ≤100ms]")
    print(f"调度计划            : {plan_csv}")
    print(f"路径方案            : {path_csv}")
    print("=" * 78)

    if verify is None:
        # 未附带校验器时，只按求解结果统计客观指标，不做合规判定
        amap = {t.tid: t for t in tasks}
        fin = {r["tid"]: r["finish"] for r in pl.plan_rows}
        big = 10 ** 9
        window = sum(1 for f in fin.values() if WARM < f <= WIN_END)
        warm = sum(1 for f in fin.values() if f <= WARM)
        tail = sum(1 for f in fin.values() if f > WIN_END)
        b0 = sum(1 for t in tasks if t.arrive <= WARM < fin.get(t.tid, big))
        b1 = sum(1 for t in tasks if t.arrive <= WIN_END < fin.get(t.tid, big))
        b2 = sum(1 for t in tasks if t.arrive <= SIM_END < fin.get(t.tid, big))
        on_time = sum(1 for tid, f in fin.items() if f <= amap[tid].deadline)
        single = max((f - amap[tid].arrive for tid, f in fin.items()),
                     default=0)
        last = max(fin.values()) if fin else 0
        dist = sum(c.dist for c in cars)
        work = sum(c.work for c in cars)
        dep = (120000 * n_omni + 100000 * n_diff) * (SIM_END / 3600.0) / 12000.0
        e_cost = work / 3600.0 * 0.8
        util = work / (SIM_END * max(len(cars), 1))
        print("—— 调度结果统计（不解算合规性）——")
        print(f"计量窗完成 600-4200 : {window} 笼（预热 {warm}，收尾 {tail}）")
        print(f"吞吐 R = N/Δt       : {window} 笼/小时")
        print(f"积压 期初(600s)     : {b0}")
        print(f"积压 期末(4200s)    : {b1}")
        print(f"积压 结束(4800s)    : {b2}")
        print(f"全部完成            : {len(fin)}/{len(tasks)}")
        print(f"全程按时率          : {on_time}/{len(fin)} = "
              f"{on_time / max(len(fin), 1):.2%}")
        print(f"最长单笼耗时        : {single:.0f} s")
        print(f"最后放笼时刻        : {last} s")
        print(f"总行驶距离          : {dist:,} 米")
        print(f"车辆利用率          : {util:.1%}")
        print(f"作业耗电 / 电费     : {work / 3600.0:,.1f} kWh / {e_cost:,.0f} 元")
        print(f"折旧({len(cars)}台,4800s)  : {dep:,.0f} 元")
        print(f"总成本              : {e_cost + dep:,.0f} 元")
        print("=" * 78)
    elif not args.no_verify:
        rep = verify(mp, tp, plan_csv, path_csv, horizon=SIM_END,
                     warm=WARM, win_end=WIN_END, limit=args.limit,
                     fleet_path=fp, fleet_kind=args.fleet_kind,
                     fleet_n=args.agv)
        dep = (120000 * n_omni + 100000 * n_diff) * (SIM_END / 3600.0) / 12000.0
        e_cost = rep["energy_kwh"] * 0.8
        util = rep["work_seconds"] / (SIM_END * max(len(cars), 1))
        if args.json:
            import json
            amap = {t.tid: t.arrive for t in tasks}
            single = max((r["finish"] - amap[r["tid"]] for r in pl.plan_rows),
                         default=0)
            out = dict(rep)
            out.update(dict(
                map=sc.name, case=args.case, agv=len(cars),
                omni=n_omni, diff=n_diff, solve_s=solve_s,
                bfs=grid.bfs_count, bfs_s=grid.bfs_time,
                astar=grid.astar_count, astar_s=grid.astar_time,
                local_cache_hits=grid.local_cache_hits,
                local_cache_miss=grid.local_cache_miss,
                local_cache_evictions=grid.local_cache_evictions,
                local_cache_mb=round(grid.local_cache_bytes / 1048576, 1),
                path_cache_evictions=pl.path_cache_evictions,
                path_cache_hits=pl.path_cache_hits,
                field_cache_hits=pl.field_cache_hits,
                attempt_mean_ms=(sum(pl.attempt_ms) / len(pl.attempt_ms)
                                 if pl.attempt_ms else 0),
                attempt_max_ms=max(pl.attempt_ms or [0]),
                attempt_p95_ms=(sorted(pl.attempt_ms)[int(len(pl.attempt_ms) * 0.95)]
                                if pl.attempt_ms else 0),
                max_single_cage=single,
                step_mean_ms=sum(steps) / max(len(steps), 1),
                step_max_ms=max(steps or [0]),
                depreciation=dep, electricity=e_cost, total_cost=e_cost + dep,
                utilization=util, plan_csv=plan_csv, path_csv=path_csv,
                fail_reasons=pl.fail_reasons,
                stage_stats=pl.stage_stats,
                stage_time={k: round(v, 3) for k, v in pl.stage_time.items()},
                slow_steps=sorted(pl.slow_steps, key=lambda z: -z["ms"])[:100],
                failure_trace=pl.failure_trace,
                task_trace=pl.task_trace))
            with open(args.json, "w", encoding="utf-8") as f:
                json.dump(out, f, ensure_ascii=False, indent=1)
        print("—— 独立逐秒校验结果（只读导出文件）——")
        print(f"计量窗完成 600-4200 : {rep['window']} 笼"
              f"（预热 {rep['warm']}，收尾 {rep['tail']}）")
        print(f"吞吐 R = N/Δt       : {rep['throughput']:.0f} 笼/小时")
        print(f"积压 期初(600s)     : {rep['backlog_begin']}")
        print(f"积压 期末(4200s)    : {rep['backlog_end']}")
        print(f"积压 结束(4800s)    : {rep['backlog_final']}")
        print(f"全部完成            : {rep['served']}/{rep['tasks']}")
        print(f"全程按时率          : {rep['on_time']}/{rep['served']} = "
              f"{rep['on_time_rate']:.2%}（超时 {rep['late']}）")
        print(f"最后放笼时刻        : {rep['last_finish']} s"
              f"（超出 4800s 的任务 {rep['beyond_horizon']} 单）")
        print(f"总行驶距离          : {rep['distance']:,} 米")
        print(f"车辆利用率          : {util:.1%}")
        print(f"作业耗电 / 电费     : {rep['energy_kwh']:,.1f} kWh / {e_cost:,.0f} 元")
        print(f"折旧({len(cars)}台,4800s)  : {dep:,.0f} 元")
        print(f"总成本              : {e_cost + dep:,.0f} 元")
        print(f"同格冲突 / 对向交换 : {rep['cell_conflicts']} / {rep['edge_conflicts']}")
        if rep["errors"]:
            verify_failed = True
            print("校验未通过：")
            for e in rep["errors"]:
                print("   ✗", e)
        else:
            print("校验通过：逐秒格点占用、对向边、转向、取放时长、到达约束全部合规。")
        print("=" * 78)

    if args.viz > 0:
        try:
            from plotting import plot_gantt, plot_time_space
            from export_view import export_html
            plot_gantt(cars[:args.viz], pl.plan_rows,
                       os.path.join(OUT, f"fig_gantt_{tag}.png"),
                       f"甘特图（前 {args.viz} 台，{tag}）")
            plot_time_space(cars[:args.viz],
                            os.path.join(OUT, f"fig_time_space_{tag}.png"),
                            f"时空路径图（前 {args.viz} 台）")
            export_html(os.path.join(OUT, f"viewer_{tag}.html"), sc, cars,
                        pl.plan_rows, SIM_END, title=f"{tag} 动态回放")
            print(f"已生成：output/fig_gantt_{tag}.png、"
                  f"output/fig_time_space_{tag}.png、output/viewer_{tag}.html")
        except Exception as e:
            print("[出图跳过]", e)

    print(f"总耗时 {time.perf_counter() - t_all:.1f} s")
    return 2 if verify_failed else 0


if __name__ == "__main__":
    sys.exit(main())
