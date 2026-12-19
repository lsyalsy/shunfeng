"""只读复核冻结版与候选矩阵。历史求解耗时不当作本次实测值。"""
from __future__ import annotations

import argparse
import csv
import json
import re
from pathlib import Path

from acceptance import CASES, OFFICIAL_NS, sha256_file
from data_io import dataset_identity, resolve_paths
from verifier import verify


def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def jobs(root, matrix):
    out = root / "研究/code/output"
    frozen = {}
    for row in rows(out / "SHA256SUMS.csv"):
        case = row["算例"]
        name = row["文件"]
        match = re.fullmatch(rf"{row['类型']}_{case}_(\d+)agv_final.csv", name)
        if not match or case not in CASES or int(match[1]) not in OFFICIAL_NS:
            raise ValueError(name)
        key = case, int(match[1])
        frozen.setdefault(key, {})[row["类型"]] = (out / name, row["SHA256"])
    if len(frozen) != len(CASES) or {c for c, n in frozen} != set(CASES):
        raise ValueError("冻结清单不完整")
    for (case, n), files in frozen.items():
        yield "frozen", case, n, files, {}
    candidates = rows(matrix)
    keys = {(r["case"], int(r["N"])) for r in candidates}
    if len(candidates) != 25 or keys != {(c, n) for c in CASES for n in OFFICIAL_NS}:
        raise ValueError("候选矩阵缺档或重复")
    for row in candidates:
        mp = root / row["metrics"]
        m = json.loads(mp.read_text(encoding="utf-8-sig"))
        case, n = row["case"], int(row["N"])
        if (f"{m['map']}_{m['case']}" != case or m["agv"] != n
                or m["fleet_kind"] != "original" or m.get("limit")
                or m.get("research_partial_dataset")):
            raise ValueError(f"候选身份不匹配 {mp}")
        files = {}
        for role in ("plan", "paths"):
            item = m["trajectory"][role]
            files[role] = mp.parent / Path(item["path"]).name, item["sha256"]
        yield "candidate", case, n, files, m


def recheck(root, source, case, n, files, m):
    mp, tp, fp = resolve_paths(str(root / "研究/data"), *case.split("_"))
    data_sha = dataset_identity(mp, tp, fp)["sha256"]
    if m and m["dataset"]["sha256"] != data_sha:
        raise ValueError(f"{case} 数据哈希不匹配")
    for path, digest in files.values():
        if sha256_file(path) != digest:
            raise ValueError(f"轨迹哈希不匹配 {path}")
    rep = verify(mp, tp, files["plan"][0], files["paths"][0], fleet_path=fp,
                 fleet_n=n, expected_case=case)
    fields = ("tasks", "served", "window", "late", "distance", "last_finish",
              "backlog_begin", "backlog_end", "backlog_final", "max_single_cage")
    differences = [k for k in fields if m and m.get(k) != rep[k]]
    history = {k: m[k] for k in ("step_max_ms", "attempt_max_ms", "solve_s",
                                "task_round_step_max_ms", "planner_overrides",
                                "charge_compliance") if k in m}
    return dict(source=source, case=case, n=n, data_sha256=data_sha,
                plan_sha256=files["plan"][1], paths_sha256=files["paths"][1],
                verification_state="failed" if rep["errors"] else "passed",
                historical=history, changed_fields=differences, **rep)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True, help="原实验项目根目录")
    parser.add_argument("--matrix", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="新的 JSON 文件")
    args = parser.parse_args()
    records = []
    for job in jobs(args.root, args.matrix):
        result = recheck(args.root, *job)
        records.append(result)
        print(*job[:3], result["verification_state"], result["errors"][:3],
              result["changed_fields"], flush=True)
    args.output.parent.mkdir(exist_ok=True, parents=True)
    with args.output.open("x", encoding="utf-8") as f:
        json.dump(records, f, ensure_ascii=False, indent=2)
    return int(any(r["changed_fields"] or (r["source"] == "frozen" and r["errors"])
                   for r in records))


if __name__ == "__main__":
    raise SystemExit(main())
