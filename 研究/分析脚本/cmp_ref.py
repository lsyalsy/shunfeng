# -*- coding: utf-8 -*-
"""逐项对标官方参照方案；任何一项比参照差、缺结果或标签非法均返回 1。

    python cmp_ref.py --final
    python cmp_ref.py --tags M20_4500_500agv_official
    python cmp_ref.py --all

默认检查 最终选型.json 中的五套正式结果；--all 扫描 output 下全部标准标签。
里程直接从 paths CSV 的相邻段坐标变化累计，不依赖求解器内部计数。
"""
from __future__ import annotations

import argparse
import csv
import glob
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
RES = os.path.abspath(os.path.join(HERE, ".."))
CODE = os.path.join(RES, "code")
sys.path.insert(0, CODE)

from data_io import (find_base, load_map, load_tasks, parse_case_tag,  # noqa: E402
                     resolve_paths, validate_case_tag)

OUT = os.path.join(CODE, "output")
FINAL_DIR = os.path.join(RES, "最终冻结")
WARM, WIN_END, SIM_END = 600, 4200, 4800

# 官方参照方案指标（来自《赛题要求全景.md》第四节）。
REF = {
    "M05_4500": dict(window=4500, b0=45, b1=45, single=338, last=4762, dist=1461399),
    "M10_3000": dict(window=3000, b0=45, b1=45, single=338, last=4767, dist=1450112),
    "M10_4500": dict(window=4500, b0=45, b1=45, single=371, last=4762, dist=1450112),
    "M10_6000": dict(window=6000, b0=45, b1=45, single=338, last=4767, dist=1450112),
    "M20_4500": dict(window=4500, b0=45, b1=45, single=601, last=4764, dist=1439895),
}


def path_distance(path_csv: str) -> int:
    """每个相邻路径段的坐标变化计一次移动；等待/取放/转向不计里程。"""
    previous = {}
    distance = 0
    with open(path_csv, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            v = r["AGV编号"]
            cell = (int(r["横坐标"]), int(r["纵坐标"]))
            if v in previous and previous[v] != cell:
                distance += 1
            previous[v] = cell
    return distance


def metrics(tag: str):
    parsed = parse_case_tag(tag)
    if parsed is None:
        raise ValueError(f"非标准结果标签：{tag}")
    legal, scope = validate_case_tag(parsed)
    if not legal:
        raise ValueError(scope)
    mp_name, case, _, _ = parsed
    key = f"{mp_name}_{case}"
    base = find_base(CODE, mp_name, case)
    mp, tp, _ = resolve_paths(base, mp_name, case)
    sc = load_map(mp)
    tasks = {t.tid: t for t in load_tasks(sc, tp)}

    plan_csv = os.path.join(OUT, f"plan_{tag}.csv")
    path_csv = os.path.join(OUT, f"paths_{tag}.csv")
    if not os.path.isfile(plan_csv) or not os.path.isfile(path_csv):
        raise FileNotFoundError(f"缺少 plan/paths：{tag}")

    fin = {}
    with open(plan_csv, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            fin[r["任务编号"]] = int(r["放笼完成时刻(秒)"])

    served = len(fin)
    window = sum(1 for f in fin.values() if WARM < f <= WIN_END)
    b0 = sum(1 for t in tasks.values() if t.arrive <= WARM < fin.get(t.tid, 10 ** 9))
    b1 = sum(1 for t in tasks.values() if t.arrive <= WIN_END < fin.get(t.tid, 10 ** 9))
    b2 = sum(1 for t in tasks.values() if t.arrive <= SIM_END < fin.get(t.tid, 10 ** 9))
    single = max((fin[t] - tasks[t].arrive for t in fin if t in tasks), default=0)
    last = max(fin.values(), default=0)
    late = sum(1 for t, f in fin.items() if t in tasks and f > tasks[t].deadline)
    unknown = sum(1 for t in fin if t not in tasks)
    duplicate = 0
    # 重新读取以单独计数重复任务（fin 字典会覆盖重复行）。
    seen = set()
    with open(plan_csv, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            tid = r["任务编号"]
            if tid in seen:
                duplicate += 1
            seen.add(tid)
    dist = path_distance(path_csv)
    return tag, key, dict(window=window, b0=b0, b1=b1, b2=b2, single=single,
                         last=last, dist=dist, served=served,
                         total=len(tasks), late=late, unknown=unknown,
                         duplicate=duplicate, scope=scope)


def verify_trajectory_binding(metrics, plan_csv, path_csv):
    """拒绝同 tag 旧 metrics 与新导出的轨迹拼接验证。"""
    import hashlib
    recorded = metrics.get("trajectory")
    fleet_kind = metrics.get("fleet_kind", "original")
    if not recorded:
        if fleet_kind != "original":
            raise ValueError("非 original 旧 metrics 缺 trajectory 身份，"
                             "请用当前代码重跑后再对照")
        return fleet_kind

    def digest(path):
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(8 << 20), b""):
                h.update(block)
        return h.hexdigest()

    for role, path in (("plan", plan_csv), ("paths", path_csv)):
        want = (recorded.get(role) or {}).get("sha256")
        if not want or digest(path) != want:
            raise ValueError(f"metrics 与当前 {role} 轨迹不是同次导出，"
                             "请重跑或更新 metrics")
    return fleet_kind


def verify_frozen_record_binding(tag: str, plan_csv: str, path_csv: str,
                                 freeze_dir: str | None = None):
    """最终选型必须匹配冻结记录，不能因旧 metrics 无 trajectory 而豁免。"""
    import hashlib
    freeze_dir = freeze_dir or FINAL_DIR
    record_path = os.path.join(freeze_dir, "冻结记录.csv")
    if not os.path.isfile(record_path):
        raise ValueError("最终对照缺少冻结记录.csv")
    parsed = parse_case_tag(tag)
    if parsed is None:
        raise ValueError(f"非标准结果标签：{tag}")
    mp_name, case, n, _ = parsed
    case_id = f"{mp_name}_{case}"
    with open(record_path, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    candidates = [r for r in rows
                  if r.get("case") == case_id and str(r.get("N")) == str(n)
                  and r.get("status") == "pass"]
    if len(candidates) != 1:
        raise ValueError(f"{case_id} N={n} 的冻结 pass 记录应为 1 条，实际 {len(candidates)}")
    record = candidates[0]

    def digest(path):
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(8 << 20), b""):
                h.update(block)
        return h.hexdigest()

    for role, path in (("plan", plan_csv), ("paths", path_csv)):
        expected = (record.get(f"{role}_sha256") or "").strip().lower()
        if not expected:
            raise ValueError(f"冻结记录缺少 {role}_sha256：{tag}")
        actual = digest(path)
        if actual != expected:
            raise ValueError(
                f"{tag} 当前 {role} 与冻结记录 SHA256 不一致；"
                "禁止用错位轨迹通过 --final")


def verify_tag(tag: str, require_frozen: bool = False):
    """对导出 plan/paths 执行完整独立校验，返回 (report, errors)。"""
    parsed = parse_case_tag(tag)
    if parsed is None:
        raise ValueError(f"非标准结果标签：{tag}")
    mp_name, case, n, _ = parsed
    base = find_base(CODE, mp_name, case)
    mp, tp, fp = resolve_paths(base, mp_name, case)
    plan_csv = os.path.join(OUT, f"plan_{tag}.csv")
    path_csv = os.path.join(OUT, f"paths_{tag}.csv")
    from verifier import verify
    # 改配比/车内排序实验的车辆身份可能已重排，必须读取该次运行显式记录
    # 的 fleet_kind；旧结果没有该字段时保持 original，不改变历史口径。
    import json
    metrics_name = f"metrics_{tag}.json"
    frozen_json = os.path.join(RES, "最终冻结", metrics_name)
    metrics_json = (frozen_json if os.path.isfile(frozen_json)
                    else os.path.join(OUT, metrics_name))
    if os.path.isfile(metrics_json):
        with open(metrics_json, encoding="utf-8") as f:
            metrics_data = json.load(f)
        fleet_kind = verify_trajectory_binding(
            metrics_data, plan_csv, path_csv)
    else:
        # 历史 original 结果可能只保留 plan/paths；维持 --all 兼容。
        # 改配比实验必须有同次 metrics，不能默认按 original 验车。
        fleet_kind = "original"
    if require_frozen:
        verify_frozen_record_binding(tag, plan_csv, path_csv)
    rep = verify(mp, tp, plan_csv, path_csv, horizon=SIM_END,
                 warm=WARM, win_end=WIN_END, fleet_path=fp,
                 fleet_kind=fleet_kind, fleet_n=n,
                 expected_case=f"{mp_name}_{case}")
    return rep, list(rep["errors"])


def compare(key: str, m: dict):
    r = REF[key]
    checks = {
        "window": m["window"] >= r["window"],
        "b0": m["b0"] <= r["b0"],
        "b1": m["b1"] <= r["b1"],
        "b2": m["b2"] == 0,
        "served": m["served"] == m["total"],
        "late": m["late"] == 0,
        "unknown": m["unknown"] == 0,
        "duplicate": m["duplicate"] == 0,
        "single": m["single"] <= r["single"],
        "last": m["last"] <= r["last"],
        "dist": m["dist"] <= r["dist"],
    }
    return [k for k, ok in checks.items() if not ok]


def final_tags():
    selection = os.path.join(OUT, "最终选型.json")
    if os.path.isfile(selection):
        with open(selection, encoding="utf-8") as f:
            return [x["tag"] for x in json.load(f).get("selection", [])]
    rows = []
    p = os.path.join(FINAL_DIR, "冻结记录.csv")
    if os.path.isfile(p):
        with open(p, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                if r.get("status") == "pass":
                    rows.append(f"{r['case']}_{r['N']}agv_final")
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--tags", default=None, help="逗号分隔的完整标签")
    ap.add_argument("--all", action="store_true", help="扫描全部标准标签")
    ap.add_argument("--final", action="store_true",
                    help="检查最终选型（默认行为）")
    ap.add_argument("--json", default=None, help="可选：写出逐项判定 JSON")
    args = ap.parse_args(argv)

    if args.tags:
        tags = [x.strip() for x in args.tags.split(",") if x.strip()]
    elif args.all:
        tags = sorted(os.path.basename(p)[len("plan_"):-len(".csv")]
                      for p in glob.glob(os.path.join(OUT, "plan_*.csv"))
                      if parse_case_tag(os.path.basename(p)[5:-4]) is not None)
    else:
        tags = final_tags()
    strict_final = bool(args.final or not args.tags and not args.all)

    print(f"{'方案':<30}{'窗内':>10}{'期初':>8}{'期末':>8}{'结束':>8}"
          f"{'最长单笼':>12}{'最后放笼':>12}{'里程':>12}{'超时':>7}{'缺失':>7}")
    failures = []
    report = []
    for tag in tags:
        try:
            tag, key, m = metrics(tag)
            failed = compare(key, m)
            try:
                verification, verify_errors = verify_tag(
                    tag, require_frozen=strict_final)
                m["cell_conflicts"] = verification["cell_conflicts"]
                m["edge_conflicts"] = verification["edge_conflicts"]
                m["energy_checked"] = verification["energy_checked"]
                m["min_soc_pct"] = verification["min_soc_pct"]
                if not verification["energy_checked"]:
                    verify_errors.append("车队电量未核验")
                if verification["cell_conflicts"] or verification["edge_conflicts"]:
                    verify_errors.append("存在轨迹冲突")
                failed.extend(f"verify:{e}" for e in verify_errors)
            except (ValueError, TypeError, FileNotFoundError, OSError,
                    KeyError, csv.Error) as exc:
                failed.append(f"verify:{type(exc).__name__}: {exc}")
        except (ValueError, TypeError, FileNotFoundError, OSError,
                KeyError, csv.Error) as exc:
            failures.append((tag, [str(exc)]))
            print(f"{tag:<30}✗ {exc}")
            report.append({"tag": tag, "ok": False, "error": str(exc)})
            continue
        if failed:
            failures.append((tag, failed))
        report.append({"tag": tag, "case": key, "metrics": m,
                       "failed": failed, "ok": not failed})

        def mark(value, ok, width):
            return f"{value:>{width - 1}}{'✓' if ok else '✗'}"

        print(f"{tag:<30}"
              f"{mark(m['window'], m['window'] >= REF[key]['window'], 10):>10}"
              f"{mark(m['b0'], m['b0'] <= REF[key]['b0'], 8):>8}"
              f"{mark(m['b1'], m['b1'] <= REF[key]['b1'], 8):>8}"
              f"{mark(m['b2'], m['b2'] == 0, 8):>8}"
              f"{mark(round(m['single']), m['single'] <= REF[key]['single'], 12):>12}"
              f"{mark(m['last'], m['last'] <= REF[key]['last'], 12):>12}"
              f"{mark(m['dist'], m['dist'] <= REF[key]['dist'], 12):>12}"
              f"{mark(m['late'], m['late'] == 0, 7):>7}"
              f"{mark(m['total'] - m['served'], m['served'] == m['total'], 7):>7}")
        if failed:
            print(f"  ✗ 未通过项：{','.join(failed)}")

    print()
    print(f"实际对照 {len(tags)} 套；失败 {len(failures)} 套。")
    if not tags:
        print("✗ 没有可检查结果，不能视为通过。")
        rc = 1
    else:
        rc = 1 if failures else 0
        print("参照对照：" + ("全部不劣于参照" if rc == 0 else "存在退化或缺失"))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({"refs": REF, "rows": report, "failures": failures,
                       "returncode": rc}, f, ensure_ascii=False, indent=1)
    return rc


if __name__ == "__main__":
    sys.exit(main())
