"""校验 25 档的输入、程序、参数、路径和结果。可追加指定档的逐秒回放。"""
import argparse
import csv
import math
from collections import defaultdict
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "code"))
from acceptance import releases_ok, sha256_file
from arrival import DEFAULTS
from bundle_matrix import (audit_runs, check, check_mixed, read_json, validate_profiles,
                           RES, resolve_paths)
from charge_audit import audit_paths
from verifier import verify


def audit_clock(tasks, plan, metrics, *, mixed=False):
    """独立重建发布队列，核对每单出发及每轮派车的统计。"""
    check(releases_ok(metrics), "事件记录不完整")
    source = defaultdict(list)
    with open(tasks, encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            source[math.ceil(float(row["到达时刻(秒)"]))].append(row["任务编号"])
    observed = [dict(time=t, count=len(source[t])) for t in sorted(source)]
    check(observed == metrics["observed_events"], "原始到达时间与记录不一致")
    with open(plan, encoding="utf-8-sig", newline="") as f:
        records = list(csv.DictReader(f))
    starts = {r["任务编号"]: int(r["开始空驶时刻(秒)"]) for r in records}
    check(len(starts) == len(records), "重复计划")
    check(len(starts) == metrics["served"], "任务计划重复或缺失")
    released = {}
    i = 0
    for event in metrics["release_events"]:
        now = event["time"]
        departures = []
        while i < len(observed) and observed[i]["time"] <= now:
            for key in source[observed[i]["time"]]:
                released[key] = now
                if key in starts:
                    departure = starts.pop(key)
                    check(departure >= now, (key, departure, now))
                    departures.append(departure)
            i += 1
        check(len(departures) == event["assigned"]
              and min(departures, default=None) == event["first_start"], event)
    check(i == len(observed) and not starts, "记录未闭合")
    # 从最终计划逆推换单链，检查旧任务尚未出发，两个订单都已公开。
    slots = {r["任务编号"]: (r["AGV编号"], int(r["开始空驶时刻(秒)"]),
              int(r["开始取笼时刻(秒)"]), int(r["放笼完成时刻(秒)"])) for r in records}
    exchanges = metrics.get("pending_exchanges", []) if mixed else metrics["pending_exchanges"]
    for exchange in reversed(exchanges):
        now, urgent = exchange["time"], exchange["urgent"]
        old, new = exchange["original"], exchange["replacement"]
        tid = old["tid"]
        check(tid == new["tid"] and tid != urgent, exchange)
        check(released[tid] <= now == released[urgent], exchange)
        check(min(old["start"], new["start"], slots[urgent][1]) >= now, exchange)
        check(slots[urgent][0] == old["agv"], exchange)
        check(slots[tid] == (new["agv"], new["start"], new["pick"], new["finish"]), exchange)
        slots[tid] = (old["agv"], old["start"], old["pick"], old["finish"])


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--run", type=Path, default=RES / "全档结果")
    ap.add_argument("--mixed", type=Path)
    ap.add_argument("--replay", choices=["selected", "all"])
    args = ap.parse_args()
    root = args.run
    profiles = read_json(root / "profiles.json")
    validate_profiles(profiles)
    for name, digest in read_json(root / "sources.json").items():
        check(sha256_file(RES / "code" / name) == digest, name)
    for p in profiles:
        check(p["overrides"] == DEFAULTS, p)
    rows, evidence = audit_runs(root, profiles, {})
    winners = {}
    for row, e in zip(rows, evidence):
        check(e["mode"] == "arrival", e["tag"])
        _, tp, _ = resolve_paths(str(RES / "data"), *row["case"].split("_"))
        audit_clock(tp, root / ("plan_" + e["tag"] + ".csv"),
                    read_json(root / (e["tag"] + ".json")))
        if row["status"] == "pass":
            case = row["case"]
            if case not in winners or int(row["agv"]) < int(winners[case]["agv"]):
                winners[case] = row
    print("25 档记录一致，全部检查通过的档数", sum(r["status"] == "pass" for r in rows))
    for r in winners.values():
        print(r["case"], r["agv"], r["window"])
    if args.mixed:
        check_mixed(args.mixed)
        audit_clock(args.mixed / "tasks.csv", args.mixed / "plan.csv",
                    read_json(args.mixed / "metrics.json"), mixed=True)
    if not args.replay:
        return
    for row, e in zip(rows, evidence):
        case, n = row["case"], int(row["agv"])
        if args.replay == "selected" and winners.get(case) != row:
            continue
        mp, tp, fp = resolve_paths(str(RES / "data"), *case.split("_"))
        plan, paths = [str(root / f"{kind}_{e['tag']}.csv") for kind in ("plan", "paths")]
        rep = verify(mp, tp, plan, paths, fleet_path=fp, fleet_n=n, expected_case=case)
        for k in ("served", "tasks", "window", "distance", "work_seconds", "backlog_begin",
                  "backlog_end", "backlog_final", "late", "last_finish", "max_single_cage"):
            check(rep[k] == float(row[k]), (case, n, k))
        check(rep["errors"] == e["errors"] and rep["energy_checked"], (case, n))
        audit = audit_paths(paths, mp, fleet_csv=fp, plan_csv=plan, horizon=4800)
        check(audit["passed"], audit["errors"])
        print(e["tag"], "回放一致", row["status"], flush=True)


if __name__ == "__main__":
    main()
