"""下界验证，含枚举离散起点及用原始输入独立交叉核对五例。"""
import csv
import json
import unittest
from types import SimpleNamespace

from acceptance import RES
from bundle_matrix import check_minimum
from fleet_bound import compute, durations, overlap, workload


RT = {"取笼耗时(秒)": {"差速": 14, "全向": 16},
      "放笼耗时(秒)": 10, "旋转耗时(秒)": {"差速": 2}}


class FleetBoundTests(unittest.TestCase):
    def test_overlap_matches_all_integer_starts(self):
        for lower in range(10):
            for upper in range(lower, 12):
                for length in range(12):
                    brute = min(len(set(range(s, s + length)) & set(range(3, 9)))
                                for s in range(lower, upper + 1))
                    self.assertEqual(overlap(lower, upper, length, 3, 9), brute)

    def test_next_station_can_eliminate_turn_penalty(self):
        u, d = (0, 0), (4, 0)
        self.assertEqual(durations(u, d, [u], RT), (28, 34))
        self.assertEqual(durations(u, d, [u, (9, 0)], RT), (28, 33))
        self.assertEqual(durations(u, d, [u, d], RT), (28, 28))

    def test_terminal_exemption_and_exact_capacity(self):
        job = SimpleNamespace(pick=(0, 0), drop=(4, 0), arrive=0, deadline=56)
        result = workload([job, job], RT, [1, 2], 0, 56)
        one, two = result["fleets"]
        self.assertEqual(one["required"], 56)
        self.assertFalse(one["excluded"])
        self.assertEqual(two["required"], 56)
        self.assertEqual(two["terminal_discount"], 0)
        result = workload([job, job], RT, [1, 2], 0, 64)
        self.assertEqual([r["required"] for r in result["fleets"]], [62, 56])

    def test_insufficient_or_equal_evidence_does_not_establish_minimum(self):
        from acceptance import CASES
        profiles = [dict(case=c, n=200, data_sha256=c) for c in CASES]
        bounds = [dict(case=c, data_sha256=c,
                       fleets=[dict(n=100, required=11, capacity=10)]) for c in CASES]
        check_minimum(profiles, bounds)
        bounds[-1]["fleets"][0]["capacity"] = 11
        with self.assertRaisesRegex(ValueError, "最小档位"):
            check_minimum(profiles, bounds)

    def test_independent_source_and_endpoint_calculation(self):
        # 不调用调度器的任务解析、方向判断及重叠公式。直接从原始表读入，
        # 分车型计算最短周期，取两端交长的较小值。
        base = RES / "data/正式实验"
        for proof in compute():
            case = proof["case"]
            mp = base / "地图" / (case.split("_")[0] + ".json")
            scene = json.loads(mp.read_text(encoding="utf-8-sig"))
            def points(key):
                return {p["编号"]: (p["横坐标"], p["纵坐标"]) for p in scene[key]}
            starts, ends = points("上料点"), points("下料点")
            with (base / "任务" / (case + ".csv")).open(encoding="utf-8-sig") as f:
                tasks = list(csv.DictReader(f))
            a, b = proof["begin"], proof["end"]
            cycles = {}
            parts = []
            for t in tasks:
                u, d = starts[t["上料点"]], ends[t["下料点"]]
                if (u, d) not in cycles:
                    dx, dy = d[0] - u[0], d[1] - u[1]
                    travel = abs(dx) + abs(dy)
                    candidates = []
                    for x, y in starts.values():
                        ex, ey = x - d[0], y - d[1]
                        length = travel + abs(ex) + abs(ey)
                        turn = dx * ex < 0 or dy * ey < 0
                        candidates.extend((length + 26, length + 24 + 2 * turn))
                    cycles[u, d] = travel + 24, min(candidates)
                p, q = cycles[u, d]
                release = int(t["到达时刻(秒)"])
                deadline = min(release + 1200, int(t["发车时刻(秒)"]),
                               int(t["最晚完成时刻(秒)"] or 4800))
                def endpoints(length):
                    return min(max(0, min(s + length, b) - max(a, s))
                               for s in (release, deadline - p))
                parts.append((endpoints(q), endpoints(p)))
            parts.sort(key=lambda w: w[0] - w[1], reverse=True)
            for row in proof["fleets"]:
                required = sum(w[int(i < row["n"])] for i, w in enumerate(parts))
                self.assertEqual(required, row["required"], case)
