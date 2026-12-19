"""校验 25 档的输入、程序、参数、路径和结果。可追加指定档的逐秒回放。"""
import argparse
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "code"))
from acceptance import sha256_file
from arrival import DEFAULTS
from bundle_matrix import (audit_runs, check, check_mixed, read_json, validate_profiles,
                           RES, resolve_paths)
from charge_audit import audit_paths
from verifier import verify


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
        if row["status"] == "pass":
            case = row["case"]
            if case not in winners or int(row["agv"]) < int(winners[case]["agv"]):
                winners[case] = row
    print("25 档记录一致，全部检查通过的档数", sum(r["status"] == "pass" for r in rows))
    for r in winners.values():
        print(r["case"], r["agv"], r["window"])
    if args.mixed:
        check_mixed(args.mixed)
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
