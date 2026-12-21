"""复跑三张 4500 地图的同输入对照，允许切换旧版程序目录。"""
import argparse
from pathlib import Path
import json
import sys


def main():
    root = Path(__file__).resolve().parents[2]
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--code", type=Path, default=root / "code")
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--agv", type=int, choices=[200, 300], default=200)
    ap.add_argument("--compare", action="store_true", help="逐组核对存档输入、计划和路径哈希")
    args = ap.parse_args()
    sys.path.insert(0, str(args.code.resolve()))
    from stress_arrival import trial
    dest = args.output.resolve()
    dest.mkdir(parents=True, exist_ok=False)
    profiles = json.loads(Path(__file__).with_name("profiles.json").read_text(encoding="utf8"))
    expected = {}
    if args.compare:
        archive = Path(__file__).with_name("扰动复测.json")
        expected = {(d["case"], d["variant"], d["seed"]): d
                    for d in json.loads(archive.read_text(encoding="utf8"))["current"]
                    if d["agv"] == args.agv}
        if len(expected) != 30:
            raise ValueError("存档组数不符")
    results = []
    for variant, seed in [("combined", 314159), ("combined", 271828),
                          ("combined", 161803), ("combined", 123457), ("combined", 987653), ("mirror", 314159),
                          ("combined", 472931), ("combined", 837211),
                          ("combined", 104729), ("combined", 655373)]:
        for p in profiles:
            if p["n"] != args.agv or not p["case"].endswith("_4500"):
                continue
            label = f"{p['case']}-{variant}-{seed}"
            result = trial(dest / label, p, variant, seed)
            if args.compare:
                original = expected.pop((p["case"], variant, seed))
                for field in ("dataset_sha256", "plan_sha256", "paths_sha256",
                              "served", "tasks", "window", "late", "backlog_final"):
                    if result[field] != original[field]:
                        raise ValueError(f"{label} 的 {field} 与存档不一致")
            print(label, result["served"], result["window"], result["passed"], flush=True)
            results.append(result)
            (dest / "stress.json").write_text(json.dumps(results, ensure_ascii=False, indent=2),
                                              encoding="utf8")
    print("完成组数", len(results), "全项通过", sum(r["passed"] for r in results),
          "累计漏单", sum(r["tasks"] - r["served"] for r in results))
    return int(bool(expected) or len(results) != 30 or not all(r["passed"] for r in results))


if __name__ == "__main__":
    sys.exit(main())
