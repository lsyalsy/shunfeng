"""独立加车对照。只在一次完整仿真结束后决定是否试下一档，不改原始成绩。"""
import argparse
import csv
import json
from pathlib import Path
import sys


def table(path, records, audit):
    if audit:
        with path.open(encoding="utf-8-sig", newline="") as f:
            if list(csv.DictReader(f)) != [{k: str(v) for k, v in row.items()} for row in records]:
                raise ValueError(f"对照表与原始记录不一致 {path.name}")
    else:
        with path.open("x", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(records[0]), lineterminator="\n")
            writer.writeheader()
            writer.writerows(records)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--research", type=Path, required=True, help="稳定复核包解压后的研究目录")
    parser.add_argument("--output", type=Path, required=True, help="加车实验新目录")
    parser.add_argument("--audit", action="store_true", help="只重建和核对已有结果，不重新求解")
    args = parser.parse_args()
    res, out = args.research.resolve(), args.output.resolve()
    base = res / "全档结果"
    sys.path[:0] = [str(res / "code"), str(res / "复核/在线换单")]
    from acceptance import OFFICIAL_NS, RES, sha256_file
    from arrival import DEFAULTS
    from audit import audit_clock
    from benchmark_strict import summarize
    from bundle_matrix import audit_runs, check, check_run, read_json, validate_profiles
    from data_io import resolve_paths
    from scan_arrival import solve

    check(RES.resolve() == res, "求解器目录错误")
    source = read_json(base / "sources.json")
    profiles = read_json(base / "profiles.json")
    validate_profiles(profiles)
    check(all(p["overrides"] == DEFAULTS for p in profiles), "配置不统一")
    check(all(sha256_file(res / "code" / name) == h for name, h in source.items()), "源码已变动")
    frozen = {name: sha256_file(base / name) for name in ("summary.csv", "profiles.json", "sources.json")}
    original, _ = audit_runs(base, profiles, {})
    by_size = {(p["case"], p["n"]): p for p in profiles}
    hashes = {(r["case"], int(r["agv"])): (r["plan_sha256"], r["paths_sha256"]) for r in original}
    if not args.audit:
        out.mkdir(parents=True, exist_ok=False)
    steps, pairs = [], []
    for old in original:
        if old["status"] == "pass":
            continue
        case, start = old["case"], int(old["agv"])
        chain = [start]
        current = old
        for n in OFFICIAL_NS:
            if n <= start:
                continue
            profile = by_size[case, n]
            check(profile["data_sha256"] == by_size[case, start]["data_sha256"], "配对输入不同")
            idx = len(steps) + 1
            tag = f"{case}_{n}agv_research-strict{idx}"
            if not args.audit:
                solve((idx, profile, out))
            m = read_json(out / (tag + ".json"))
            check_run(m, profile)
            check(m["mode"] == "arrival" and m["tag"] == tag, tag)
            for kind in ("plan", "paths"):
                m["trajectory"][kind]["path"] = str(out / f"{kind}_{tag}.csv")
            _, tasks, _ = resolve_paths(str(res / "data"), *case.split("_"))
            audit_clock(tasks, out / f"plan_{tag}.csv", m)
            # 只在运行结束后比对同台数的归档摘要，原计划从不传入调度器。
            current = summarize(m, hashes)
            chain.append(n)
            steps.append(dict(index=idx, initial=start, **current, on_time=m["on_time"],
                              all_orders_rate=f'{m["on_time"]/m["tasks"]:.4%}',
                              cell_conflicts=m["cell_conflicts"], edge_conflicts=m["edge_conflicts"],
                              charge=m["charge_compliance"], verification=m["verification_state"],
                              data_sha256=m["dataset"]["sha256"]))
            if current["status"] == "pass" or current["timing"] != "pass":
                break
        new = current
        pairs.append(dict(场景=case, 原台数=start, 原判定=old["status"], 试验顺序=" → ".join(map(str, chain)),
                          新台数=new["agv"], 增加台数=int(new["agv"])-start, 加车判定=new["status"],
                          总任务=old["tasks"], 原完成=old["served"], 新完成=new["served"],
                          原窗内=old["window"], 新窗内=new["window"], 窗内增加=int(new["window"])-int(old["window"]),
                          原期末积压=old["backlog_end"], 新期末积压=new["backlog_end"],
                          新最终积压=new["backlog_final"], 新超时单=new["late"],
                          新最长单笼秒=new["max_single_cage"], 新最后放笼秒=new["last_finish"],
                          原里程米=old["distance"], 新里程米=new["distance"],
                          原成本元=round(float(old["total_cost"]), 2), 新成本元=round(float(new["total_cost"]), 2),
                          增加成本元=round(float(new["total_cost"])-float(old["total_cost"]), 2),
                          新单任务累计峰值毫秒=round(float(new["task_step_total_max_ms"]), 3),
                          新计时判定=new["timing"]))
    check(all(sha256_file(base / name) == h for name, h in frozen.items()), "原始汇总已变动")
    check(all(sha256_file(res / "code" / name) == h for name, h in source.items()), "求解期间源码变动")
    check(len(list(out.glob("*agv_research-*.json"))) == len(steps), "额外或遗漏的加车记录")
    if steps:
        table(out / "逐次验收.csv", steps, args.audit)
    if pairs:
        table(out / "加车对照.csv", pairs, args.audit)
    passed = sum(r["加车判定"] == "pass" for r in pairs)
    print(f"原始 {len(original)-len(pairs)}/{len(original)}，加车后 {passed}/{len(pairs)}，共 {len(steps)} 次独立仿真")
    return 0 if passed == len(pairs) else 1


if __name__ == "__main__":
    sys.exit(main())
