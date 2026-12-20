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
    args = ap.parse_args()
    sys.path.insert(0, str(args.code.resolve()))
    from stress_arrival import trial
    dest = args.output.resolve()
    dest.mkdir(parents=True, exist_ok=False)
    profiles = json.loads(Path(__file__).with_name("profiles.json").read_text(encoding="utf8"))
    results = []
    for variant, seed in [("combined", 314159), ("combined", 271828),
                          ("combined", 161803), ("mirror", 314159)]:
        for p in profiles:
            if p["n"] != args.agv or not p["case"].endswith("_4500"):
                continue
            label = f"{p['case']}-{variant}-{seed}"
            result = trial(dest / label, p, variant, seed)
            print(label, result["served"], result["window"], result["passed"], flush=True)
            results.append(result)
            (dest / "stress.json").write_text(json.dumps(results, ensure_ascii=False, indent=2),
                                              encoding="utf8")
    return int(len(results) != 12 or not all(r["passed"] for r in results))


if __name__ == "__main__":
    sys.exit(main())
