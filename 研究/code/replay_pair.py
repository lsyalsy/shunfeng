"""H1 局部比较及独立仿真实验。默认在首个可复核的正收益对处停止。"""
import argparse
import json
from pathlib import Path
import sys
from unittest.mock import patch

import arrival
from pair_probe import PairProbe
import run_real


class Found(Exception):
    pass


class _Experiment(PairProbe):
    """仅用于显式指定的独立实验，不替换生产策略，不读历史计划或候选名单。"""
    def compare(self, p, pair):
        super().compare(p, pair)
        r = self.result
        if r["reason"] != "candidate" or p.match_times[-1] + r["trial_ms"] >= 100:
            return
        # 只换本批的两辆首选车，实际派单仍走正常的候选、能耗及碰撞检查。
        # 若后续实际结果未复现两条试算，report 会立即终止整个实验。
        p.preferred.update(zip(self.tasks, reversed(self.ids)))
        p._owners.update(zip(reversed(self.ids), self.tasks))
        r["experiment"] = True


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--mode", choices=("prefix", "read", "experiment"), default="prefix",
                        help="只读到首个收益、全程只读、独立换单仿真。其余参数同 run_real")
    parser.add_argument("--report", type=Path, help="写入一个新的逐批 JSONL 文件")
    args, rest = parser.parse_known_args()
    if args.mode != "prefix" and not (args.report and "--output-dir" in rest):
        parser.error("全程实验必须指定 --report 和独立的 --output-dir")
    if any(opt.split("=")[0] in {"--offline-research", "--arrive-window", "--limit",
                                "--no-verify", "--set"} for opt in rest):
        parser.error("H1 复核须从初始状态使用在线默认参数并保留验证")
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
    out = args.report.open("x", encoding="utf8") if args.report else sys.stdout

    def report(result):
        print(json.dumps(result, ensure_ascii=False, allow_nan=False), file=out, flush=True)
        if args.mode == "prefix" and result["reason"] == "candidate":
            raise Found

    class DiagnosticPlanner(arrival.ArrivalPlanner):
        def __init__(self, *a, **kw):
            super().__init__(*a, pair_probe=report, **kw)
            if args.mode == "experiment":
                self._pair_probe = _Experiment(report)

    try:
        with patch.object(arrival, "ArrivalPlanner", DiagnosticPlanner), \
                patch.object(sys, "argv", [sys.argv[0], *rest]):
            return run_real.main()
    except Found:
        return 0
    finally:
        if args.report:
            out.close()


if __name__ == "__main__":
    sys.exit(main())
