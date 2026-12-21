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
import gc
import csv
import hashlib
import math
import os
import sys
import time

from core import Car, Grid
from data_io import (dataset_identity, find_base, load_fleet, load_map,
                     load_tasks, parse_case_tag, resolve_paths,
                     validate_case_tag)
from planner import Planner

try:
    from verifier import verify
except ImportError:            # 工程未附带校验器时只输出求解结果
    verify = None

SIM_END, WARM, WIN_END = 4800, 600, 4200
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "output")


def trajectory_identity(plan_csv, path_csv):
    """记录导出文件内容哈希，防止对照脚本混用同 tag 的旧 metrics。"""
    result = {}
    for role, path in (("plan", plan_csv), ("paths", path_csv)):
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(8 << 20), b""):
                h.update(block)
        result[role] = {"path": os.path.abspath(path), "sha256": h.hexdigest()}
    return result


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


def percentile(samples, p):
    """最近秩分位数，对空样本不伪造计时。"""
    if not samples:
        return None
    return sorted(samples)[math.ceil(len(samples) * p / 100) - 1]


def simulate_windows(cars, horizon, started, advance=None):
    """逐秒推进车辆。在线模式在对应秒才派发批次。

    t=0 是初态；每 600 秒记录行驶、作业和放笼完成数。独立 CSV 校验另计。
    不将离线回放解释为逐秒在线调度耗时。
    """
    if horizon <= 0 or horizon % 600:
        raise ValueError("仿真时长必须为 600 秒的正整数倍")
    if not cars or any(not getattr(c, "segs", None) for c in cars):
        return None
    indices = [0] * len(cars)
    windows = []
    prev = started
    if advance is not None:
        advance(0)
    for begin in range(0, horizon, 600):
        distance = work = completed = 0
        for t in range(begin + 1, begin + 601):
            if advance is not None:
                advance(t)
            for i, car in enumerate(cars):
                segments = car.segs
                k = indices[i]
                if k == len(segments):
                    continue  # 路径已结束，车辆停放在末格
                while k < len(segments) and t > segments[k][1]:
                    k += 1
                indices[i] = k
                if k == len(segments):
                    continue
                start, end, _, action, _ = segments[k]
                if not start <= t <= end:
                    raise ValueError(f"{car.agv} 仿真轨迹不连续 t={t}")
                if action == "move":
                    distance += 1
                if action in ("move", "turn", "pick", "drop"):
                    work += 1
                if action == "drop" and t == end:
                    completed += 1
        now = time.perf_counter()
        windows.append(dict(end=begin+600, elapsed_s=now-prev, distance=distance,
                            work_seconds=work, served=completed))
        prev = now
    return windows


def main():
    started = time.perf_counter()
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=None)
    ap.add_argument("--offline-research", action="store_true",
                    help="仅历史对照，可能使用未来任务，不能作为正式结果")
    ap.add_argument("--map", default="M10")
    ap.add_argument("--case", default="3000")
    ap.add_argument("--agv", type=int, default=300)
    ap.add_argument("--fleet-kind", default="original",
                    choices=["original", "omni_first", "all_omni", "all_diff"])
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--arrive-window", default=None,
                    help="仅研究诊断：保留 arrive 在 [起,止] 的任务；"
                         "必须与 research 标签同用，不产生完整算例结论")
    ap.add_argument("--viz", type=int, default=0)
    ap.add_argument("--tag", default="",
                    help="标准标签须与地图/强度/N一致；任意 N 用 research-* 后缀")
    ap.add_argument("--json", default=None, help="把指标写成 JSON")
    ap.add_argument("--target-window", type=int, help="可选，给新数据显式指定计量窗最低完成量")
    ap.add_argument("--output-dir", default=OUT,
                    help="计划/路径输出目录；默认 code/output，算法服务可指定隔离目录")
    ap.add_argument("--no-verify", action="store_true",
                    help="只求解和导出；退出码 3 表示未执行独立校验")
    ap.add_argument("--set", action="append", default=[],
                    metavar="KEY=VALUE", help="覆盖 Planner 参数，可重复")
    args = ap.parse_args()
    if args.target_window is not None and args.target_window < 0:
        ap.error("计量窗目标必须非负")
    verify_failed = False
    verification_state = "passed"

    tag = args.tag or f"{args.map}_{args.case}_{args.agv}agv"
    if args.offline_research and "research-" not in tag:
        ap.error("离线对照必须显式指定 research- 标签")
    if not args.tag and not args.limit:
        tag += "_research-arrival"
    if args.limit and not args.tag:
        tag += f"_research-limit{args.limit}"
    parsed_tag = parse_case_tag(tag)
    if parsed_tag is not None:
        legal, scope = validate_case_tag(parsed_tag, args.fleet_kind)
        if not legal:
            ap.error(f"结果标签 {tag!r} 不合规：{scope}；"
                     "任意 N/改车型必须使用 research-* 等非官方后缀")
        tag_map, tag_case, tag_n, _ = parsed_tag
        if (tag_map, tag_case, tag_n) != (args.map, args.case, args.agv):
            ap.error(f"标签 {tag!r} 与实际参数 "
                     f"{args.map}_{args.case}_{args.agv}agv 不一致")
    else:
        print(f"[口径] 非标准标签 {tag!r} 只能用于临时调试，"
              "不会进入正式官方汇总")
    if args.limit and args.tag and not tag.endswith(f"_limit{args.limit}"):
        raise SystemExit("--limit 与自定义标签同用时，标签必须以 "
                         f"_limit{args.limit} 结尾，并使用 research-* 后缀")
    arrive_window = None
    if args.arrive_window:
        if not args.tag or "research" not in tag:
            raise SystemExit("--arrive-window 只允许用于显式 research 诊断标签")
        try:
            raw0, raw1 = args.arrive_window.split(",", 1)
            arrive_window = (float(raw0), float(raw1))
            if arrive_window[0] < 0 or arrive_window[1] < arrive_window[0]:
                raise ValueError
        except (ValueError, TypeError):
            raise SystemExit("--arrive-window 格式必须为 起始秒,结束秒")

    base = args.base or find_base(HERE, args.map, args.case)
    mp, tp, fp = resolve_paths(base, args.map, args.case)
    for p in (mp, tp, fp):
        if not os.path.exists(p):
            print("找不到文件:", p)
            return 1
    data_identity = dataset_identity(mp, tp, fp)

    t_all = time.perf_counter()
    sc = load_map(mp)
    sc = load_fleet(sc, fp, max_n=args.agv, fleet_kind=args.fleet_kind)
    tasks = load_tasks(sc, tp, limit=args.limit)
    if arrive_window is not None:
        t0_arrive, t1_arrive = arrive_window
        tasks = [t for t in tasks if t0_arrive <= t.arrive <= t1_arrive]
        if not tasks:
            raise SystemExit("--arrive-window 内没有任务")
        print(f"[研究诊断] 仅保留到达 [{t0_arrive},{t1_arrive}] 的 "
              f"{len(tasks)} 单；不得作为完整算例/参照结论")
    n_omni = sc.kinds.count("omni")
    n_diff = sc.kinds.count("diff")
    print(f"地图 {sc.name} {sc.nx}x{sc.ny}，障碍 {len(sc.blocked)}；"
          f"车队 {len(sc.starts)} 台（全向 {n_omni}/差速 {n_diff}）；"
          f"任务 {len(tasks)} 单")

    grid = Grid(sc.nx, sc.ny, sc.blocked)
    capacity = float(sc.params.get("满电容量(千瓦时)", 4.0)) * 3600
    cars = [Car(i, sc.agv_id[i], sc.kinds[i], sc.headings[i],
                sc.starts[i], int(round(capacity * sc.soc0[i])))
            for i in range(len(sc.starts))]
    overrides = planner_overrides(args.set)
    from acceptance import REFERENCE
    ref = REFERENCE.get(f"{sc.name}_{args.case}")
    if args.offline_research and overrides.get("single_deadline_order") and ref:
        overrides.setdefault("single_order_limit", ref["single"])
    if args.offline_research and overrides.get("restart_accept_best"):
        # 只提供质量目标，不改变 deadline、候选排除或提交前硬检查。
        if ref:
            overrides.setdefault("quality_last", ref["last"])
            overrides.setdefault("quality_single", ref["single"])
            overrides.setdefault("quality_window", ref["window"])
    if args.offline_research:
        pl = Planner(sc, grid, cars, tasks, horizon=SIM_END, **overrides)
        pl.prepare()
        done = pl.dispatch()
        solve_s = time.perf_counter() - t_all
        windows = simulate_windows(cars, SIM_END, started)
    else:
        from arrival import ArrivalPlanner, DEFAULTS, event_source
        overrides = DEFAULTS | overrides
        pl = ArrivalPlanner(sc, grid, cars, horizon=SIM_END, **overrides)
        pl.prepare()
        advance = event_source(tasks, pl)
        gc.collect()
        enabled = gc.isenabled()
        gc.disable()
        try:
            windows = simulate_windows(cars, SIM_END, time.perf_counter(), advance)
        finally:
            if enabled:
                gc.enable()
        done = len(pl.plan_rows)
        solve_s = time.perf_counter() - t_all
    if windows:
        print(f"仿真 600 秒分窗最大耗时"
              f" {max(w['elapsed_s'] for w in windows):.3f} s")
    t_export = time.perf_counter()

    output_dir = os.path.abspath(args.output_dir)
    os.makedirs(output_dir, exist_ok=True)
    if not args.json:
        args.json = os.path.join(output_dir, f"metrics_{tag}.json")
    plan_csv = os.path.join(output_dir, f"plan_{tag}.csv")
    path_csv = os.path.join(output_dir, f"paths_{tag}.csv")
    write_plan(plan_csv, sc.name, args.case, pl.plan_rows)
    write_paths(path_csv, cars)
    export_s = time.perf_counter() - t_export
    trajectory = trajectory_identity(plan_csv, path_csv)
    t_verify = time.perf_counter()
    charge_audit_result = None
    if verify is not None and not args.no_verify:
        try:
            from charge_audit import audit_paths
            charge_audit_result = audit_paths(
                path_csv, mp, fleet_csv=fp, plan_csv=plan_csv,
                horizon=SIM_END,
                capacity_kwh=float(sc.params.get("满电容量(千瓦时)", 4.0)),
                charge_kw=float(sc.params.get("充电功率(千瓦)", 8.0)),
                work_kw=float(sc.params.get("工作功率(千瓦)", 1.0)))
        except Exception as exc:  # 审计失败必须显式进入 metrics，不能静默跳过
            charge_audit_result = {
                "passed": False,
                "errors": [f"charge_audit_error: {type(exc).__name__}: {exc}"],
                "unchecked": ["charge_audit_unavailable"],
            }

    steps = pl.step_ms + getattr(pl, "match_times", [])
    print("=" * 78)
    print(f"求解耗时            : {solve_s:.1f} s"
          f"（含距离场 {grid.bfs_time:.1f}s / {grid.bfs_count} 次 BFS）")
    print(f"导出耗时            : {export_s:.1f} s；"
          f"独立校验从 {time.perf_counter() - t_verify:.1f} s 前开始")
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

    if verify is None or args.no_verify or arrive_window is not None:
        verify_s = None
        verification_state = ("unavailable" if verify is None else
                              "skipped_partial_research"
                              if arrive_window is not None else "skipped")
        # 未执行独立校验：只按求解结果统计客观指标，不做合规判定。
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
        print(f"全任务按时完成率    : {on_time}/{len(tasks)} = "
              f"{on_time / max(len(tasks), 1):.2%}")
        print(f"最长单笼耗时        : {single:.0f} s")
        print(f"最后放笼时刻        : {last} s")
        print(f"总行驶距离          : {dist:,} 米")
        print(f"车辆利用率          : {util:.1%}")
        print(f"作业耗电 / 电费     : {work / 3600.0:,.1f} kWh / {e_cost:,.0f} 元")
        print(f"折旧({len(cars)}台,4800s)  : {dep:,.0f} 元")
        print(f"总成本              : {e_cost + dep:,.0f} 元")
        print(f"[未校验] verification_state={verification_state}；"
              "本次退出码 3，不得记为“独立校验通过”。")
        if args.json:
            # 未校验分支也必须留下状态，避免矩阵把“没有 errors 字段”误判为通过。
            import json
            out = dict(served=len(fin), tasks=len(tasks), window=window,
                       backlog_begin=b0, backlog_end=b1, backlog_final=b2,
                       late=len(fin) - on_time, last_finish=last,
                       distance=dist, work_seconds=work,
                       energy_kwh=work / 3600.0,
                       cell_conflicts=None, edge_conflicts=None, errors=None,
                       map=sc.name, case=args.case, agv=len(cars),
                       omni=n_omni, diff=n_diff, solve_s=solve_s,
                       export_s=export_s, verify_s=None,
                       max_single_cage=single,
                       step_mean_ms=sum(steps) / max(len(steps), 1),
                       step_max_ms=max(steps or [0]),
                       attempt_max_ms=max(pl.attempt_ms or [0]),
                       depreciation=dep, electricity=e_cost,
                       total_cost=e_cost + dep, utilization=util,
                       tag=tag, fleet_kind=args.fleet_kind, limit=args.limit,
                       arrive_window=arrive_window,
                       research_partial_dataset=arrive_window is not None,
                       planner_overrides=overrides, dataset=data_identity,
                       verification_state=verification_state,
                       fail_reasons=pl.fail_reasons,
                       slow_steps=sorted(pl.slow_steps,
                                         key=lambda z: -z["ms"])[:100],
                       slow_attempts=sorted(getattr(pl, "slow_attempts", []),
                                            key=lambda z: -z["ms"])[:100],
                       empty_failure_cache_hits=getattr(
                           pl, "empty_failure_cache_hits", 0),
                       safe_interval_cache_hits=getattr(
                           pl, "safe_interval_cache_hits", 0),
                       sipp_state_budget_exhausted=getattr(
                           pl, "_sipp_state_budget_exhausted", 0),
                       stage_stats=pl.stage_stats,
                       stage_time={k: round(v, 3)
                                   for k, v in pl.stage_time.items()},
                       sipp_stats={k: {**v, "seconds": round(v["seconds"], 3)}
                                   for k, v in getattr(pl, "sipp_stats", {}).items()},
                       plan_csv=plan_csv, path_csv=path_csv,
                       trajectory=trajectory)
            with open(args.json, "w", encoding="utf-8") as f:
                json.dump(out, f, ensure_ascii=False, indent=1)
        print("=" * 78)
    else:
        rep = verify(mp, tp, plan_csv, path_csv, horizon=SIM_END,
                     warm=WARM, win_end=WIN_END, limit=args.limit,
                     fleet_path=fp, fleet_kind=args.fleet_kind,
                     fleet_n=args.agv,
                     expected_case=f"{sc.name}_{args.case}",
                     require_release=not args.offline_research)
        if windows:
            for field in ("distance", "work_seconds", "served"):
                if sum(w[field] for w in windows) != rep[field]:
                    rep["errors"].append(f"仿真与独立校验指标不一致 {field}")
        if rep["errors"]:
            # 必须在写 JSON 之前更新；不能只在控制台打印后把状态留在 passed。
            verify_failed = True
            verification_state = "failed"
        verify_s = time.perf_counter() - t_verify
        dep = (120000 * n_omni + 100000 * n_diff) * (SIM_END / 3600.0) / 12000.0
        e_cost = rep["energy_kwh"] * 0.8
        util = rep["work_seconds"] / (SIM_END * max(len(cars), 1))
        if args.json:
            import json
            amap = {t.tid: t.arrive for t in tasks}
            single = max((r["finish"] - amap[r["tid"]] for r in pl.plan_rows),
                         default=0)
            out = dict(rep)
            out.update(mode="offline-research" if args.offline_research else "arrival",
                       initial_max_ms=getattr(pl, "initial_max_ms", 0),
                       batch_match_max_ms=max(getattr(pl, "match_times", []), default=0),
                       return_diversions=getattr(pl, "diversions", 0),
                       local_reassignments=getattr(pl, "reassignments", 0),
                       pending_exchanges=getattr(pl, "exchanges", []),
                       protected_orders=getattr(pl, "protected", 0),
                       pickup_yields=getattr(pl, "yields", 0),
                       early_flushes=getattr(pl, "early_flushes", 0),
                       observed_events=getattr(pl, "observed", []),
                       max_hold_s=getattr(pl, "max_hold", 0),
                       release_events=getattr(pl, "events", []))
            out.update(dict(
                map=sc.name, case=args.case, agv=len(cars),
                omni=n_omni, diff=n_diff, solve_s=solve_s,
                export_s=export_s, verify_s=verify_s,
                total_before_plot_s=time.perf_counter() - t_all,
                bfs=grid.bfs_count, bfs_s=grid.bfs_time,
                astar=grid.astar_count, astar_s=grid.astar_time,
                local_cache_hits=grid.local_cache_hits,
                local_cache_miss=grid.local_cache_miss,
                local_cache_evictions=grid.local_cache_evictions,
                local_cache_mb=round(grid.local_cache_bytes / 1048576, 1),
                path_cache_evictions=pl.path_cache_evictions,
                path_cache_hits=pl.path_cache_hits,
                empty_failure_cache_hits=getattr(pl, "empty_failure_cache_hits", 0),
                safe_interval_cache_hits=getattr(
                    pl, "safe_interval_cache_hits", 0),
                sipp_state_budget_exhausted=getattr(
                    pl, "_sipp_state_budget_exhausted", 0),
                field_cache_hits=pl.field_cache_hits,
                attempt_mean_ms=(sum(pl.attempt_ms) / len(pl.attempt_ms)
                                 if pl.attempt_ms else 0),
                attempt_max_ms=max(pl.attempt_ms or [0]),
                attempt_p95_ms=percentile(pl.attempt_ms, 95),
                attempt_p99_ms=percentile(pl.attempt_ms, 99),
                simulation_windows=windows,
                step_p95_ms=percentile(steps, 95),
                step_p99_ms=percentile(steps, 99),
                max_single_cage=single,
                step_mean_ms=sum(steps) / max(len(steps), 1),
                step_max_ms=max(steps or [0]),
                depreciation=dep, electricity=e_cost, total_cost=e_cost + dep,
                utilization=util, plan_csv=plan_csv, path_csv=path_csv,
                tag=tag, fleet_kind=args.fleet_kind, limit=args.limit,
                arrive_window=arrive_window,
                research_partial_dataset=arrive_window is not None,
                planner_overrides=overrides, dataset=data_identity,
                verification_state=verification_state,
                energy_checked=bool(rep.get("energy_checked")),
                charge_compliance=("passed" if (
                    charge_audit_result and charge_audit_result.get("passed")
                    and not charge_audit_result.get("errors")
                    and not getattr(pl, "charge_blocked", [])) else "failed"),
                charge_audit=charge_audit_result,
                charge_receipts=getattr(pl, "charge_receipts", []),
                charge_blocked=getattr(pl, "charge_blocked", []),
                fail_reasons=pl.fail_reasons, trajectory=trajectory,
                task_budget_pauses=sorted(
                    getattr(pl, "task_budget_pauses", []),
                    key=lambda z: -float(z.get("attempts_ms") or 0))[:100],
                task_budget_pause_count=len(
                    getattr(pl, "task_budget_pauses", [])),
                task_candidates_unexhausted=getattr(
                    pl, "_task_attempt_cursor", {}),
                task_timing=[
                    dict(task=tid, total_step_ms=round(ms, 3),
                         total_attempt_ms=round(
                             getattr(pl, "task_attempt_ms", {}).get(tid, 0.0), 3),
                         total_candidate_ms=round(
                             getattr(pl, "task_candidate_ms", {}).get(tid, 0.0), 3),
                         steps=getattr(pl, "task_step_counts", {}).get(tid, 0))
                    for tid, ms in sorted(
                        getattr(pl, "task_step_ms", {}).items(),
                        key=lambda item: -item[1])[:100]],
                task_step_total_max_ms=max(
                    getattr(pl, "task_step_ms", {}).values(), default=0.0),
                task_round_step_max_ms=max(
                    getattr(pl, "task_round_step_ms", {}).values(), default=0.0),
                sipp_stats={k: {**v, "seconds": round(v["seconds"], 3)}
                            for k, v in getattr(pl, "sipp_stats", {}).items()},
                stage_stats=pl.stage_stats,
                stage_time={k: round(v, 3) for k, v in pl.stage_time.items()},
                slow_steps=sorted(pl.slow_steps, key=lambda z: -z["ms"])[:100],
                slow_attempts=sorted(getattr(pl, "slow_attempts", []),
                                     key=lambda z: -z["ms"])[:100],
                failure_trace=pl.failure_trace,
                task_trace=pl.task_trace,
                best_restart_seed=getattr(pl, "best_restart_seed", 0),
                restart_history=getattr(pl, "restart_history", [])))
            from acceptance import releases_ok, windows_ok, valid_elapsed
            checks = dict(trajectory=not rep["errors"], energy=out["energy_checked"],
                          charging=out["charge_compliance"] == "passed",
                          release=not args.offline_research and releases_ok(out),
                          timing=windows_ok(out) and all(valid_elapsed(out[k], 100)
                                 for k in ("initial_max_ms", "step_max_ms", "attempt_max_ms",
                                           "task_step_total_max_ms")))
            if args.target_window is not None:
                checks["window"] = rep["window"] >= args.target_window
            out.update(target_window=args.target_window, checks=checks)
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
        print(f"全任务按时完成率    : {rep['on_time']}/{rep['tasks']} = "
              f"{rep['on_time'] / max(rep['tasks'], 1):.2%}（超时 {rep['late']}）")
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
    if verify_failed:
        return 2
    if verification_state != "passed":
        return 3
    if not all(checks.values()):
        print("未通过检查", [k for k, v in checks.items() if not v])
        return 4
    return 0


if __name__ == "__main__":
    sys.exit(main())
