"""赛题第 2 页基础算例与十分钟分窗边界。"""
import csv
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from core import Car
from run_real import simulate_windows, write_paths, write_plan
from verifier import verify


class ScenarioTests(unittest.TestCase):
    def test_selftest_dispatches_with_energy_guard_enabled(self):
        from selftest import main
        self.assertEqual(main(), 0)

    def test_official_hand_example(self):
        """用手算路线独立测试导出与逐秒校验。仅这个算例取放各 2 秒。"""
        starts = [(0, 0), (2, 2), (4, 2)]
        # 每个字符代表一个完整的作业秒。P、D 分别表示取笼和放笼。
        routes = ["EEEEPPSSSSDD", "SWWSPPNNNNDDS", "WWWWPPEEEEDDNNPPWWWWDD"]
        jobs = [("A", 0, (4, 0), (4, 4), 0, 4, 12),
                ("B", 1, (0, 4), (0, 0), 0, 4, 12),
                ("C", 2, (0, 2), (4, 2), 0, 4, 12),
                ("D", 2, (4, 0), (0, 0), 12, 14, 22)]
        moves = {"E": (1, 0), "W": (-1, 0), "N": (0, -1), "S": (0, 1)}
        cars = []
        for i, route in enumerate(routes):
            x, y = starts[i]
            car = Car(i, f"V{i}", "omni", 0, (x, y), 14400)
            car.occupy(0, 0, (x, y), "start", 0)
            for t, letter in enumerate(route, 1):
                dx, dy = moves.get(letter, (0, 0))
                x, y = x + dx, y + dy
                action = {"P": "pick", "D": "drop"}.get(letter, "move")
                car.occupy(t, t, (x, y), action, 0)
            cars.append(car)
        # C、D 必须由第 3 台车依次完成，四段曼哈顿距离下界加四次取放。
        lower_bound = 4 + 4 + 2 + 4 + 4 * 2
        scene = {"列数": 5, "行数": 5, "障碍物坐标": [],
                 "运行参数": {"取笼耗时(秒)": {"全向": 2}, "放笼耗时(秒)": 2,
                              "单笼时限(秒)": 1200},
                 "上料点": [], "下料点": [], "发运卡位": []}
        plan = []
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with (root / "tasks.csv").open("w", encoding="utf-8", newline="") as f:
                writer = csv.writer(f)
                writer.writerow(["任务编号", "到达批次", "发车批次", "到达时刻(秒)",
                                 "发车时刻(秒)", "上料点", "下料点", "发运卡位",
                                 "流向编号", "优先级", "最晚完成时刻(秒)"])
                for tid, i, u, d, start, pick, finish in jobs:
                    card = "C" + tid
                    scene["上料点"].append(dict(编号="U"+tid, 横坐标=u[0], 纵坐标=u[1]))
                    scene["下料点"].append(dict(编号="D"+tid, 横坐标=d[0], 纵坐标=d[1],
                                                所属发运卡位=card))
                    cx, cy = {"A": (1, 1), "B": (2, 1), "C": (3, 1), "D": (3, 3)}[tid]
                    scene["发运卡位"].append(dict(编号=card, 横坐标=cx, 纵坐标=cy))
                    writer.writerow([tid, tid, tid, 0, 22, "U"+tid, "D"+tid, card,
                                     card, 1, ""])
                    plan.append(dict(tid=tid, agv=cars[i].agv, start=start,
                                     pick=pick, finish=finish))
            (root / "map.json").write_text(json.dumps(scene), encoding="utf-8")
            write_paths(root / "paths.csv", cars)
            write_plan(root / "plan.csv", "HAND", "5", plan)
            result = verify(root / "map.json", root / "tasks.csv", root / "plan.csv",
                            root / "paths.csv", horizon=22, warm=0, win_end=22)
            self.assertEqual(result["errors"], [])
            self.assertEqual(result["last_finish"], lower_bound)
            self.assertEqual(result["served"], 4)

    def test_windows_include_right_not_left_boundary(self):
        c = Car(0, "V0", "omni", 0, (0, 0), 14400)
        c.occupy(0, 0, c.pos, "start", 0)
        c.occupy(1, 590, c.pos, "wait", 0)
        c.occupy(591, 600, c.pos, "drop", 0)
        c.occupy(601, 601, (1, 0), "move", 0)
        with patch("run_real.time.perf_counter", side_effect=[19, 20]):
            first, second = simulate_windows([c], 1200, started=10)
        self.assertEqual(first, dict(end=600, elapsed_s=9, distance=0,
                                     work_seconds=10, served=1))
        self.assertEqual(second, dict(end=1200, elapsed_s=1, distance=1,
                                      work_seconds=1, served=0))
