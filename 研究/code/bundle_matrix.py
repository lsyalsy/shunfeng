"""从全档扫描或五例推荐档复跑构建本地研究包，不覆盖历史正式包。"""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import sys
import zipfile

from acceptance import (CASES, EXPECTED_TASKS, HERE, OFFICIAL_NS, RES,
                        evaluate_metrics, sha256_file)
from benchmark_strict import summarize
from data_io import dataset_identity, resolve_paths


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def check(condition, message):
    if not condition:
        raise ValueError(message)


def validate_profiles(profiles, selection=False):
    expected = {(case, n) for case in CASES for n in OFFICIAL_NS}
    keys = {(p["case"], p["n"]) for p in profiles}
    if selection:
        check(len(profiles) == len(CASES) and keys <= expected
              and {case for case, _ in keys} == set(CASES),
              "推荐档必须为每个算例各选一个官方档位")
        return
    check(keys == expected and len(profiles) == len(expected), "档位不全或重复")


def check_run(m, profile):
    case, n = profile["case"], profile["n"]
    label = f"{case} / {n}"
    check((m["map"] + "_" + m["case"], m["agv"]) == (case, n), label)
    check(m["fleet_kind"] == "original" and m["tasks"] == EXPECTED_TASKS[case]
          and not m.get("limit") and not m.get("research_partial_dataset"),
          label + " 数据不完整")
    check(profile["overrides"] == m["planner_overrides"], label + " 参数不匹配")
    if profile["overrides"].get("parking") == "map":
        check(m.get("mode") == "arrival", label + " 缺少到达调度证据")
    check(profile["data_sha256"] == m["dataset"]["sha256"], label + " 输入不匹配")
    check(m["energy_checked"] and m["charge_compliance"] == "passed"
          and not any(m[k] for k in ("cell_conflicts", "edge_conflicts", "late",
                                     "beyond_horizon")), label + " 存在约束错误")
    missing = m["tasks"] - m["served"]
    check(missing >= 0 and m["backlog_final"] == missing, label + " 任务数量不一致")
    if missing:
        check(m["verification_state"] == "failed" and len(m["errors"]) == 1
              and m["errors"][0].startswith(f"任务缺失 {missing} 单"),
              f"{label} 非预期错误 {m['errors']}")
    else:
        check(m["verification_state"] == "passed" and not m["errors"],
              f"{label} 轨迹校验失败 {m['errors']}")
    check(not evaluate_metrics(case, m)["missing"], label + " 缺少验收证据")


def audit_runs(run, profiles, hashes):
    """从原始指标和轨迹重建汇总，共享 hashes 可跨目录核对重复运行。"""
    with (run / "summary.csv").open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    check(len(rows) == len(profiles), "扫描尚未完成")
    evidence = []
    for i, (p, row) in enumerate(zip(profiles, rows), 1):
        case, n = p["case"], p["n"]
        tag = f"{case}_{n}agv_research-strict{i}"
        m = read_json(run / (tag + ".json"))
        check_run(m, p)
        inputs = resolve_paths(str(RES / "data"), *case.split("_"))
        check(dataset_identity(*inputs)["sha256"] == p["data_sha256"], tag)
        for kind in ("plan", "paths"):
            m["trajectory"][kind]["path"] = str(run / f"{kind}_{tag}.csv")
        expected = dict(run=i, **summarize(m, hashes))
        check(row == {k: str(v) for k, v in expected.items()}, tag + " 汇总不一致")
        evidence.append(dict(tag=tag, **{k: m[k] for k in (
            "simulation_windows", "verification_state", "energy_checked",
            "charge_compliance", "cell_conflicts", "edge_conflicts", "errors",
            "attempt_p95_ms", "attempt_p99_ms", "task_round_step_max_ms",
            "min_soc_pct", "charge_seconds", "fail_reasons")},
            **{k: m[k] for k in ("mode", "initial_max_ms", "release_events",
                                 "observed_events", "max_hold_s", "batch_match_max_ms") if k in m}))
    return rows, evidence


def collect(run, profiles, selection=False, hashes=None):
    validate_profiles(profiles, selection)
    rows, evidence = audit_runs(run, profiles, {} if hashes is None else hashes)
    choices, files = {}, {}
    for p, row, item in zip(profiles, rows, evidence):
        case, n, tag = p["case"], p["n"], item["tag"]
        if row["status"] == "pass" and (case not in choices or n < choices[case][0]):
            choices[case] = (n, p, tag)
    check(set(choices) == set(CASES), f"缺少全项通过的算例 {set(CASES)-choices.keys()}")
    for _, _, tag in choices.values():
        for kind in ("plan", "paths"):
            name = f"{kind}_{tag}.csv"
            files["研究/结果/" + name] = run / name
    return [choices[c][1] for c in CASES], files, evidence


def report_dir(selection):
    if not selection:
        return RES / "复核"
    return RES / "复核" / ("调度优化" if selection is True else selection)


def check_peak_profiles(profiles, repeats):
    """五例共享策略，三个 4500 算例分别再跑两次。"""
    validate_profiles(profiles, selection=True)
    check(all(p["overrides"] == profiles[0]["overrides"] for p in profiles),
          "五例调度参数不一致")
    expected = [p for p in profiles if p["case"].endswith("_4500")]
    check(repeats == expected * 2, "三图复跑参数或次数不一致")


def check_minimum(profiles, bounds):
    """每个更小的官方档位都要有严格的车时缺口。"""
    validate_profiles(profiles, selection=True)
    by_case = {entry["case"]: entry for entry in bounds}
    for p in profiles:
        case = p["case"]
        proof = by_case[case]
        check(proof["data_sha256"] == p["data_sha256"], case + " 下界输入不一致")
        excluded = {r["n"] for r in proof["fleets"] if r["required"] > r["capacity"]}
        check(excluded == {n for n in OFFICIAL_NS if n < p["n"]},
              case + " 车时下界不能支持该最小档位")


def replay(selection=False):
    from verifier import verify
    from charge_audit import audit_paths
    res = report_dir(selection)
    table = res / ("推荐实测.csv" if selection else "全档实测.csv")
    with table.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    selected = read_json(res / "推荐参数.json")
    validate_profiles(selected, selection=True)
    for p in selected:
        case, n = p["case"], p["n"]
        row, = [r for r in rows if r["case"] == case and int(r["agv"]) == n]
        check(row["status"] == "pass", case)
        tag = f"{case}_{n}agv_research-strict{row['run']}"
        mp, tp, fp = resolve_paths(str(RES / "data"), *case.split("_"))
        check(dataset_identity(mp, tp, fp)["sha256"] == p["data_sha256"], case)
        paths = [RES / "结果" / f"{kind}_{tag}.csv" for kind in ("plan", "paths")]
        for path, kind in zip(paths, ("plan", "paths")):
            check(sha256_file(path) == row[kind+"_sha256"], path)
        rep = verify(mp, tp, *paths, fleet_path=fp, fleet_n=n, expected_case=case)
        check(not rep["errors"] and rep["energy_checked"], rep["errors"])
        if selection == "到达调度":
            charge = audit_paths(str(paths[1]), mp, fleet_csv=fp,
                                 plan_csv=str(paths[0]), horizon=4800)
            check(charge["passed"], charge["errors"])
        for field in ("tasks", "served", "window", "distance", "work_seconds",
                      "last_finish", "late", "max_single_cage", "backlog_final"):
            check(rep[field] == float(row[field]), f"{case} {field}")
        print(tag, "OK", rep["served"], rep["window"], flush=True)
    if selection == "到达调度":
        check_mixed(RES / "结果/充电专项")


def check_mixed(folder):
    from verifier import verify
    from charge_audit import audit_paths
    source = RES / "赛题1.3配套材料"
    mp, src = source / "赛题二_地图.json", source / "充电专项"
    fp, tp = folder / "fleet.csv", folder / "tasks.csv"
    plan, paths = folder / "plan.csv", folder / "paths.csv"
    metrics = read_json(folder / "metrics.json")
    check(metrics["passed"], "混合电量专项未通过")
    for f in (mp, src / "站点与等候区.csv", src / "车辆初态.csv", src / "专项搬运任务.csv",
              plan, paths, fp, tp):
        check(sha256_file(f) == metrics["sha256"][f.name], f)
    rep = verify(mp, tp, plan, paths, horizon=3600, warm=0, win_end=3600,
                 fleet_path=fp, fleet_n=metrics["agv"])
    check(not rep["errors"] and rep["energy_checked"] and rep["served"] == metrics["tasks"]
          and not rep["late"], rep["errors"])
    audit = audit_paths(str(paths), str(mp), str(src / "站点与等候区.csv"), str(fp),
                        str(plan), horizon=3600, target_fleet_csv=str(src / "车辆初态.csv"))
    check(audit["passed"], audit["errors"])
    print("混合电量 OK", rep["served"], rep["charge_seconds"])


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--run", type=Path)
    ap.add_argument("--zip", type=Path)
    ap.add_argument("--replay", action="store_true")
    ap.add_argument("--selection", nargs="?", const="调度优化",
                    choices=("调度优化", "峰时配车", "到达调度"), help="选择五例推荐档版本")
    ap.add_argument("--repeat-run", type=Path, help="独立复跑结果目录")
    ap.add_argument("--mixed-run", type=Path, help="混合电量专项结果目录")
    args = ap.parse_args()
    if args.replay:
        return replay(args.selection)
    if not args.run:
        ap.error("请传入 --run 或 --replay")
    res = report_dir(args.selection)
    prefix = "推荐" if args.selection else "全档"
    profiles = read_json(res / f"{prefix}参数.json")
    if args.selection == "到达调度":
        from arrival import DEFAULTS
        check(all(p["overrides"] == DEFAULTS for p in profiles), "到达调度必须统一默认策略")
    hashes = {}
    chosen, files, evidence = collect(args.run, profiles, bool(args.selection), hashes)
    generated = {f"{prefix}实测.csv": (args.run / "summary.csv").read_bytes()}
    if args.selection == "到达调度":
        if args.zip and (not args.mixed_run or not args.repeat_run):
            ap.error("打包到达调度需提供 --mixed-run 和 --repeat-run")
        if args.repeat_run:
            rows, _ = audit_runs(args.repeat_run, profiles, hashes)
            check(all(r["status"] == "pass" for r in rows), "复跑未全部通过")
            generated["复跑实测.csv"] = (args.repeat_run / "summary.csv").read_bytes()
        if args.mixed_run:
            check_mixed(args.mixed_run)
            generated["混合电量.json"] = (args.mixed_run / "metrics.json").read_bytes()
            for name in ("tasks.csv", "fleet.csv", "plan.csv", "paths.csv", "metrics.json"):
                files["研究/结果/充电专项/" + name] = args.mixed_run / name
    if args.selection == "峰时配车":
        from fleet_bound import compute
        if not args.repeat_run:
            ap.error("峰时配车构建需给出 --repeat-run")
        bounds = compute()
        check(bounds == read_json(res / "车时下界.json"), "车时下界存档不一致")
        check_minimum(profiles, bounds)
        repeats = read_json(res / "三图复跑参数.json")
        check_peak_profiles(profiles, repeats)
        rows, repeated = audit_runs(args.repeat_run, repeats, hashes)
        check(all(r["status"] == "pass" for r in rows), "三图复跑未全部通过")
        generated["三图复跑实测.csv"] = (args.repeat_run / "summary.csv").read_bytes()
        generated["三图复跑校验.json"] = json.dumps(
            repeated, ensure_ascii=False, indent=2).encode()
    if not args.selection:
        generated["推荐参数.json"] = json.dumps(chosen, ensure_ascii=False, indent=2).encode()
    generated[f"{prefix}校验.json"] = json.dumps(
        evidence, ensure_ascii=False, indent=2).encode()
    for name, data in generated.items():
        path = res / name
        if path.exists():
            check(path.read_bytes() == data, f"已有不同记录 {path}")
        else:
            path.write_bytes(data)
    print("推荐档位", [(p["case"], p["n"]) for p in chosen])
    if not args.zip:
        return
    for path in [*HERE.glob("*.py"), HERE / "requirements.txt",
                 RES / "赛题1.3配套材料/赛题二_地图.json",
                 *(RES / "赛题1.3配套材料/充电专项").glob("*.csv"),
                 RES / "赛题1.3配套材料/充电专项/说明.md",
                 *(RES / "data/正式实验").rglob("*"), *res.glob("*.json"),
                 *res.glob("*.csv"), res / "说明.md", RES / "文档/赛题要求全景.md",
                 *(RES / "分析脚本" / name for name in (
                     "cmp_ref.py", "check_basic.py", "check_release.py", "freeze_final.py")),
                 RES / "构建交付包.ps1"]:
        if path.is_file():
            files["研究/" + path.relative_to(RES).as_posix()] = path
    files["README.md"] = res / ("说明.md" if args.selection else "全档报告.md")
    with zipfile.ZipFile(args.zip, "x", zipfile.ZIP_DEFLATED) as z:
        for name, path in sorted(files.items()):
            z.write(path, name)
        z.writestr("SHA256SUMS.txt", "".join(
            f"{sha256_file(path)}  {name}\n" for name, path in sorted(files.items())))
    with zipfile.ZipFile(args.zip) as z:
        for name, path in files.items():
            check(hashlib.sha256(z.read(name)).hexdigest() == sha256_file(path), name)
    print(args.zip, sha256_file(args.zip))


if __name__ == "__main__":
    sys.exit(main())
