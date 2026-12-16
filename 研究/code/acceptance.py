# -*- coding: utf-8 -*-
"""全官方要求的统一验收判定；只消费证据，不运行求解。

状态约定：
- pass：硬约束、参照、校验、能量/充电和加严性能证据全部齐全。
- fail：已有证据明确证明某项不满足。
- timeout/error：运行状态本身，不得被当成 pass。
- unverified：缺少必要证据，不能据此宣称通过；历史结果常见。

官方“单步决策”定义尚未确认。本模块的 strict_performance=True 使用
step_max_ms 与 attempt_max_ms 均 <=100ms 的内部加严目标，绝不表示赛务
已经确认该计时口径。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import platform
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
RES = HERE.parent
ROOT = RES.parent
OUT = HERE / "output"
BASELINE_DIR = RES / "全量优化" / "baseline"
CANDIDATE_DIR = RES / "全量优化" / "candidate"

CASES = ("M10_3000", "M10_4500", "M10_6000", "M05_4500", "M20_4500")
OFFICIAL_NS = (100, 200, 300, 400, 500)
EXPECTED_V130_ZIP_SHA256 = (
    "872ebc0ec43e6d4add9247c4d3af493ca269998aa014bfdd80d471448d6c5649")
REFERENCE = {
    "M05_4500": dict(window=4500, b0=45, b1=45, single=338, last=4762, dist=1461399),
    "M10_3000": dict(window=3000, b0=45, b1=45, single=338, last=4767, dist=1450112),
    "M10_4500": dict(window=4500, b0=45, b1=45, single=371, last=4762, dist=1450112),
    "M10_6000": dict(window=6000, b0=45, b1=45, single=338, last=4767, dist=1450112),
    "M20_4500": dict(window=4500, b0=45, b1=45, single=601, last=4764, dist=1439895),
}
HARD_NUMERIC = {
    "window": lambda d, r: d.get("window", -1) >= r["window"],
    "b0": lambda d, r: d.get("backlog_begin", 10**18) <= r["b0"],
    "b1": lambda d, r: d.get("backlog_end", 10**18) <= r["b1"],
    "bf": lambda d, r: d.get("backlog_final", -1) == 0,
    "served": lambda d, r: d.get("served") == d.get("tasks") and d.get("tasks") is not None,
    "late": lambda d, r: d.get("late", -1) == 0,
    "single": lambda d, r: d.get("max_single_cage", 10**18) <= r["single"],
    "last": lambda d, r: d.get("last_finish", 10**18) <= r["last"],
    "dist": lambda d, r: d.get("distance", 10**18) <= r["dist"],
    "conflicts": lambda d, r: d.get("cell_conflicts", -1) == 0
    and d.get("edge_conflicts", -1) == 0,
    "errors": lambda d, r: not d.get("errors"),
    "beyond_horizon": lambda d, r: d.get("beyond_horizon", 0) == 0,
}


def sha256_file(path: str | os.PathLike) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(4 << 20), b""):
            h.update(block)
    return h.hexdigest()


def git_text(*args: str) -> str | None:
    try:
        p = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=20)
        return p.stdout.strip() if p.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def code_identity() -> dict:
    return {
        "head": git_text("rev-parse", "HEAD"),
        "describe": git_text("describe", "--tags", "--always", "--dirty"),
        "tracked_diff_sha256": hashlib.sha256(
            (git_text("diff", "--binary", "--", "研究/code", "研究/分析脚本") or ""
             ).encode("utf-8")).hexdigest(),
        "python": sys.executable,
        "python_version": platform.python_version(),
        "platform": platform.platform(),
    }


def evaluate_metrics(case: str, metrics: dict | None, *,
                     run_status: str | None = None,
                     strict_performance: bool = True,
                     require_charge: bool = True) -> dict:
    """返回统一判定；不把缺失字段当成 0 或通过。

    run_status 为 timeout/error/stopped 时优先保留该运行状态。failures 是
    已证实不满足；missing 是证据缺口。只有两者皆空才是 pass。
    """
    ref = REFERENCE[case]
    failures: list[str] = []
    missing: list[str] = []
    if run_status in ("timeout", "error", "stopped"):
        return {"status": run_status, "failures": ["run_" + run_status],
                "missing": [], "recommended": False}
    if not metrics:
        return {"status": "unverified", "failures": failures,
                "missing": ["metrics"], "recommended": False}
    field_for = {
        "window": ("window",), "b0": ("backlog_begin",),
        "b1": ("backlog_end",), "bf": ("backlog_final",),
        "served": ("served", "tasks"), "late": ("late",),
        "single": ("max_single_cage",), "last": ("last_finish",),
        "dist": ("distance",), "conflicts": ("cell_conflicts", "edge_conflicts"),
        "errors": ("errors",), "beyond_horizon": ("beyond_horizon",),
    }
    for key, check in HARD_NUMERIC.items():
        fields = field_for[key]
        absent = [f for f in fields if f not in metrics or metrics[f] is None]
        if absent:
            missing.append(key)
            continue
        try:
            ok = bool(check(metrics, ref))
        except (TypeError, ValueError):
            ok = False
        if not ok:
            failures.append(key)

    if metrics.get("verification_state") != "passed":
        if "verification_state" in metrics:
            failures.append("verification")
        else:
            missing.append("verification_state")
    if metrics.get("energy_checked") is not True:
        (failures if "energy_checked" in metrics else missing).append("energy_checked")
    if require_charge and metrics.get("charge_compliance") != "passed":
        if "charge_compliance" in metrics:
            failures.append("charge_compliance")
        else:
            missing.append("charge_compliance")

    solve_s = metrics.get("solve_s")
    if solve_s is None:
        missing.append("solve_s")
    elif float(solve_s) > 120:
        failures.append("solve_s")
    if strict_performance:
        for field in ("step_max_ms", "attempt_max_ms"):
            value = metrics.get(field)
            if value is None:
                missing.append(field)
            elif float(value) > 100:
                failures.append(field)
        overrides = metrics.get("planner_overrides") or {}
        # 同轮立即续片会把一个任务的候选搜索拆成多个 step。必须核对
        # 跨片累计值；旧结果缺少该字段时不能仅凭较小的单片峰值通过。
        if (overrides.get("batch_slice_continue")
                and (float(overrides.get("task_attempt_slice") or 0) > 0
                     or float(overrides.get("task_attempt_budget_ms") or 0) > 0)):
            field = "task_round_step_max_ms"
            value = metrics.get(field)
            if value is None:
                missing.append(field)
            elif float(value) > 100:
                failures.append(field)
    if not metrics.get("plan_sha256") and not (
            (metrics.get("trajectory") or {}).get("plan") or {}).get("sha256"):
        missing.append("plan_sha256")
    if not metrics.get("paths_sha256") and not (
            (metrics.get("trajectory") or {}).get("paths") or {}).get("sha256"):
        missing.append("paths_sha256")

    if failures:
        status = "fail"
    elif missing:
        status = "unverified"
    else:
        status = "pass"
    return {"status": status, "failures": sorted(set(failures)),
            "missing": sorted(set(missing)), "recommended": status == "pass",
            "strict_performance": strict_performance,
            "official_step_definition": "pending_confirmation"}


def load_json(path: Path) -> dict | None:
    try:
        with path.open(encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return None


def resolve_metrics_path(row: dict, metrics_dir: Path | None = None) -> Path | None:
    value = (row.get("json") or row.get("metrics") or "").strip()
    if value:
        p = Path(value)
        candidates = [p] if p.is_absolute() else [ROOT / p, RES / p, OUT / p]
        for candidate in candidates:
            if candidate.is_file():
                return candidate.resolve()
    tag = row.get("tag") or ""
    if tag and metrics_dir:
        p = metrics_dir / f"metrics_{tag}.json"
        if p.is_file():
            return p.resolve()
    return None


def build_baseline(output_dir: Path = BASELINE_DIR) -> dict:
    scan_path = OUT / "官方档位扫描_official.csv"
    with scan_path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    by_key = {}
    for row in rows:
        key = (row["算例"], int(row["N"]))
        by_key[key] = row
    records = []
    for case in CASES:
        mp, strength = case.split("_")
        for n in OFFICIAL_NS:
            row = dict(by_key.get((case, n), {}))
            tag = f"{case}_{n}agv_official"
            metrics_path = resolve_metrics_path(row)
            if metrics_path is None:
                candidate = OUT / f"metrics_{tag}.json"
                metrics_path = candidate if candidate.is_file() else None
            metrics = load_json(metrics_path) if metrics_path else None
            legacy_status = row.get("状态") or ("missing" if metrics is None else "unknown")
            verdict = evaluate_metrics(case, metrics, run_status=(
                legacy_status if legacy_status in ("timeout", "error") else None))
            plan_path = OUT / f"plan_{tag}.csv"
            paths_path = OUT / f"paths_{tag}.csv"
            missing_files = []
            if not plan_path.is_file():
                missing_files.append("plan_csv")
            if not paths_path.is_file():
                missing_files.append("paths_csv")
            if missing_files and verdict["status"] == "pass":
                verdict["status"] = "unverified"
                verdict["recommended"] = False
            verdict["missing"].extend(missing_files)
            records.append({
                "case": case, "N": n, "tag": tag,
                "legacy_status": legacy_status,
                "unified_status": verdict["status"],
                "failures": verdict["failures"], "missing": verdict["missing"],
                "metrics": str(metrics_path.relative_to(ROOT)).replace("\\", "/")
                if metrics_path else None,
                "metrics_sha256": sha256_file(metrics_path) if metrics_path else None,
                "plan_exists": plan_path.is_file(),
                "paths_exists": paths_path.is_file(),
                "solve_s": (metrics or {}).get("solve_s"),
                "step_max_ms": (metrics or {}).get("step_max_ms"),
                "attempt_max_ms": (metrics or {}).get("attempt_max_ms"),
                "energy_checked": (metrics or {}).get("energy_checked"),
                "charge_compliance": (metrics or {}).get("charge_compliance"),
                "verification_state": (metrics or {}).get("verification_state"),
                "note": "历史结果；缺证据不等于失败，也不等于通过。",
            })
    freeze_dir = RES / "最终冻结"
    frozen_files = []
    for path in sorted(freeze_dir.rglob("*")):
        if path.is_file():
            frozen_files.append({
                "path": path.relative_to(ROOT).as_posix(),
                "bytes": path.stat().st_size,
                "sha256": sha256_file(path),
            })
    zip_path = ROOT / "顺丰杯_赛题1.3_交付包.zip"
    zip_sha = sha256_file(zip_path) if zip_path.is_file() else None
    rollback = {
        "official_commit": "2b9037eeda426e79df88562026cce74abb9c826b",
        "official_tag": "v1.3.0-official",
        "zip": str(zip_path.relative_to(ROOT)) if zip_path.is_file() else None,
        "zip_sha256": zip_sha,
        "zip_unchanged": zip_sha == EXPECTED_V130_ZIP_SHA256,
        "frozen_files": frozen_files,
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    payload = {"schema": "sf-full-official-baseline-v1",
               "created_by": "acceptance.py", "code": code_identity(),
               "performance_policy": "internal_strict_both_100ms",
               "official_step_definition": "pending_confirmation",
               "rollback": rollback, "records": records}
    path = output_dir / "baseline_25.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    fields = ["case", "N", "legacy_status", "unified_status", "failures", "missing",
              "solve_s", "step_max_ms", "attempt_max_ms", "verification_state",
              "energy_checked", "charge_compliance", "plan_exists", "paths_exists",
              "metrics", "metrics_sha256"]
    csv_path = output_dir / "baseline_25.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore", lineterminator="\n")
        w.writeheader()
        for record in records:
            row = dict(record)
            row["failures"] = ";".join(row["failures"])
            row["missing"] = ";".join(row["missing"])
            w.writerow(row)
    return {"json": str(path), "csv": str(csv_path), "records": records}


def evaluate_frozen_record(record: dict, metrics: dict, *,
                           historical: bool = False) -> dict:
    """冻结记录的统一入口；历史模式只豁免新增字段，不豁免轨迹哈希。"""
    case = record.get("case", "")
    if case not in REFERENCE:
        return {"status": "error", "failures": ["unknown_case"],
                "missing": [], "recommended": False}
    verdict = evaluate_metrics(
        case, metrics,
        strict_performance=not historical,
        require_charge=not historical)
    if historical:
        # 旧版没有 verification_state/energy_checked/charge_compliance/
        # attempt_max/trajectory 等新增字段，check_release 会用完整 verifier
        # 和冻结记录哈希补证；这里不把它们误报成新发布达标。
        verdict["missing"] = [x for x in verdict["missing"]
                               if x not in {
                                   "verification_state", "energy_checked",
                                   "charge_compliance", "attempt_max_ms",
                                   "plan_sha256", "paths_sha256",
                                   "beyond_horizon"}]
        if verdict["status"] == "unverified" and not verdict["missing"]:
            verdict["status"] = "historical_verified"
        verdict["recommended"] = False
        verdict["historical_only"] = True
    return verdict


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="统一验收证据判定与基线生成")
    ap.add_argument("--baseline", action="store_true", help="生成 25 档只读基线")
    ap.add_argument("--check-metrics", help="检查单个 metrics JSON")
    ap.add_argument("--case", choices=CASES)
    ap.add_argument("--allow-missing-charge", action="store_true",
                    help="仅用于历史诊断，不作为推荐发布判定")
    args = ap.parse_args(argv)
    if args.baseline:
        result = build_baseline()
        counts = {}
        for r in result["records"]:
            counts[r["unified_status"]] = counts.get(r["unified_status"], 0) + 1
        print(f"基线已生成：{result['json']}")
        print(f"25 档统一状态：{counts}")
        return 0
    if args.check_metrics:
        if not args.case:
            ap.error("--check-metrics 需要 --case")
        metrics = load_json(Path(args.check_metrics))
        verdict = evaluate_metrics(args.case, metrics,
                                   require_charge=not args.allow_missing_charge)
        print(json.dumps(verdict, ensure_ascii=False, indent=2))
        return 0 if verdict["recommended"] else 1
    ap.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
