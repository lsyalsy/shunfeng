# -*- coding: utf-8 -*-
"""交付前基础核验：不漏单、不超时、不缺电。

只读导出的 plan/paths 与官方任务、车队；支持 official、research-small、
research-safe 等标准标签。任何被选中的标签如果不存在、缺文件或检查失败，
都会计入失败并以非零退出码结束，绝不把“没有检查到”当成通过。
"""
from __future__ import annotations

import csv
import glob
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CODE = os.path.abspath(os.path.join(HERE, "..", "code"))
sys.path.insert(0, CODE)

from data_io import (find_base, load_fleet, load_map,  # noqa: E402
                     load_tasks, parse_case_tag, resolve_paths,
                     validate_case_tag)

OUT = os.path.join(CODE, "output")
BAT_WS = 4.0 * 3600.0
LOW = 0.20


def check(tag: str, fleet_kind: str = "original") -> bool:
    parsed = parse_case_tag(tag)
    if parsed is None:
        print(f"{tag}\n  ✗ 非标准标签，无法解析地图/强度/车数")
        return False
    mp_name, case, agv, variant = parsed
    legal, scope = validate_case_tag(parsed, fleet_kind)
    if not legal:
        print(f"{tag}\n  ✗ {scope}")
        return False
    plan_csv = os.path.join(OUT, f"plan_{tag}.csv")
    path_csv = os.path.join(OUT, f"paths_{tag}.csv")
    if not os.path.isfile(plan_csv) or not os.path.isfile(path_csv):
        print(f"{tag}\n  ✗ 缺少 plan/paths：plan={os.path.isfile(plan_csv)} "
              f"paths={os.path.isfile(path_csv)}")
        return False

    base = find_base(CODE, mp_name, case)
    mp, tp, fp = resolve_paths(base, mp_name, case)
    sc = load_map(mp)
    sc = load_fleet(sc, fp, max_n=agv, fleet_kind=fleet_kind)
    tasks = {t.tid: t for t in load_tasks(sc, tp)}

    done, late, duplicate = {}, [], 0
    with open(plan_csv, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            tid = r["任务编号"]
            fin = int(r["放笼完成时刻(秒)"])
            if tid in done:
                duplicate += 1
            done[tid] = fin
            if tid in tasks and fin > tasks[tid].deadline:
                late.append((tid, fin, tasks[tid].deadline))
    missing = [t for t in tasks if t not in done]
    unknown = [t for t in done if t not in tasks]

    # 电量不再用“非等待段行数”粗略替代逐秒能量，也不把未检查当成通过。
    # 调用完整 verifier 还会复核计划见证、冲突、任务归属和车辆初态。
    from verifier import verify
    rep = verify(mp, tp, plan_csv, path_csv, horizon=4800,
                 warm=600, win_end=4200, fleet_path=fp,
                 fleet_kind=fleet_kind, fleet_n=agv,
                 expected_case=f"{mp_name}_{case}")
    electric_ok = bool(rep["energy_checked"]) and (
        rep["charge_seconds"] > 0
        or (rep["min_soc_pct"] is not None
            and rep["min_soc_pct"] > LOW * 100))
    left_pct = (rep["min_soc_pct"] / 100.0
                if rep["min_soc_pct"] is not None else 0.0)

    ok = (not missing and not late and electric_ok and not duplicate
          and not unknown and not rep["errors"])
    print(f"{tag}  [{scope}]")
    print(f"  送达      {len(done)}/{len(tasks)}"
          f"{'  ✓ 不漏单' if not missing else '  ✗ 缺 ' + str(missing[:3])}"
          f"{'' if not duplicate else f'  ✗ 重复 {duplicate} 行'}"
          f"{'' if not unknown else f'  ✗ 未知任务 {len(unknown)} 个'}")
    print(f"  超时      {len(late)} 单"
          f"{'  ✓ 全部按时' if not late else '  ✗ ' + str(late[:3])}")
    print(f"  电量      全车队最低剩余 {left_pct:.1%}"
          f"（阈值 {LOW:.0%}）"
          f"{'  ✓ 高于回充阈值' if electric_ok else '  ✗ 未核验或会缺电'}")
    if rep["errors"]:
        print(f"  轨迹/见证  ✗ {len(rep['errors'])} 项，例如 {rep['errors'][:2]}")
    else:
        print("  轨迹/见证  ✓ 冲突、计划时刻、任务字段与初态复核通过")
    print(f"  结论      {'通过' if ok else '未通过'}")
    return ok


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--tags", default=None,
                    help="逗号分隔的完整标签，如 M10_3000_153agv_research-small")
    ap.add_argument("--fleet-kind", default="original",
                    choices=["original", "omni_first", "all_omni", "all_diff"])
    args = ap.parse_args(argv)

    if args.tags:
        tags = [x.strip() for x in args.tags.split(",") if x.strip()]
    else:
        tags = []
        for p in sorted(glob.glob(os.path.join(OUT, "plan_*.csv"))):
            tag = os.path.basename(p)[len("plan_"):-len(".csv")]
            if parse_case_tag(tag) is not None:
                tags.append(tag)

    ok_count = 0
    for tag in tags:
        ok_count += int(check(tag, args.fleet_kind))
    fail_count = len(tags) - ok_count
    print()
    print("=" * 66)
    print(f"实际检查 {len(tags)} 套：通过 {ok_count}，失败 {fail_count}")
    if not tags:
        print("基础要求：未检查任何结果（失败）")
        return 1
    print("基础要求（不漏单 / 不超时 / 不缺电）："
          + ("全部通过" if fail_count == 0 else "存在未通过项"))
    return 0 if fail_count == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
