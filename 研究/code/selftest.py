# -*- coding: utf-8 -*-
"""自检：在一张 12x8 的小图上跑完整流程（调度 → 导出 → 独立校验）。

用来看代码骨架是否正确，不依赖官方数据。
    python selftest.py
"""
from __future__ import annotations

import os
import sys
import tempfile

from core import Car, Grid
from charging import ChargingBay
from data_io import Scene, Task
from arrival import ArrivalPlanner, event_source
from run_real import write_paths, write_plan

try:
    from verifier import verify
except ImportError:            # 工程未附带校验器时只跑调度与导出
    verify = None

HERE = os.path.dirname(os.path.abspath(__file__))


def build():
    rt = {"行驶速度(米/秒)": 1, "取笼耗时(秒)": {"全向": 16, "差速": 14},
          "放笼耗时(秒)": 10, "旋转耗时(秒)": {"全向": 5, "差速": 2},
          "单笼时限(秒)": 1200, "工作功率(千瓦)": 1, "满电容量(千瓦时)": 4,
          "充电功率(千瓦)": 8, "低电量触发(%)": 20}
    sc = Scene(
        name="TINY", nx=12, ny=8,
        blocked=[(4, 2), (4, 5), (7, 3), (11, 1), (11, 6)],
        upoints={"U001": (1, 1), "U002": (1, 6)},
        dpoints={"D001": (10, 1), "D002": (10, 6)},
        cards={"C001": (11, 1), "C002": (11, 6)},
        chargers=[(11, 3)], waits=[(11, 4), (11, 5)], params=rt,
        charge_bays={"E1": ChargingBay("E1", (11, 3), ((11, 4), (11, 5)),
                                       ((11, 2), (10, 3)))},
    )
    sc.agv_id = ["V001", "V002", "V003"]
    sc.starts = [(0, 1), (0, 6), (0, 4)]
    sc.kinds = ["diff", "omni", "diff"]
    sc.headings = [1, 0, 3]          # 东 / 北 / 西
    sc.soc0 = [1.0, 1.0, 1.0]
    tasks = [
        Task("T1", 10, 200, (1, 1), (10, 1), "C001", "F001", "高", 150.0,
             "U001", "D001"),
        Task("T2", 20, 260, (1, 6), (10, 6), "C002", "F002", "中", None,
             "U002", "D002"),
        Task("T3", 40, 300, (1, 1), (10, 1), "C001", "F001", "低", None,
             "U001", "D001"),
        Task("T4", 60, 320, (1, 6), (10, 6), "C002", "F002", "低", None,
             "U002", "D002"),
    ]
    return sc, tasks


def main():
    sc, tasks = build()
    grid = Grid(sc.nx, sc.ny, sc.blocked)
    cars = [Car(i, sc.agv_id[i], sc.kinds[i], sc.headings[i], sc.starts[i],
                int(round(4.0 * 3600 * sc.soc0[i]))) for i in range(3)]
    pl = ArrivalPlanner(sc, grid, cars, horizon=600, log=lambda *a: None)
    pl.prepare()
    advance = event_source(tasks, pl)
    for t in range(601):
        advance(t)
    done = len(pl.plan_rows)
    print(f"调度完成 {done}/{len(tasks)}，失败原因 {pl.fail_reasons or '无'}")
    if done != len(tasks):
        return 1

    tmp = tempfile.mkdtemp(prefix="sf_selftest_")
    plan_csv = os.path.join(tmp, "plan.csv")
    path_csv = os.path.join(tmp, "paths.csv")
    write_plan(plan_csv, sc.name, "T", pl.plan_rows)
    write_paths(path_csv, cars)

    # 校验器要读官方地图格式，这里用同一张图写出最小 JSON
    import json
    d_card = {t.d_id: t.card for t in tasks}
    mp = {"列数": sc.nx, "行数": sc.ny,
          "充电位": [{"编号": "E1", "横坐标": 11, "纵坐标": 3}],
          "障碍物坐标": [[x, y] for (x, y) in sc.blocked],
          "上料点": [{"编号": k, "横坐标": v[0], "纵坐标": v[1]}
                     for k, v in sc.upoints.items()],
          "下料点": [{"编号": k, "横坐标": v[0], "纵坐标": v[1],
                      "所属发运卡位": d_card.get(k, "C%03d" % int(k[1:]))}
                     for k, v in sc.dpoints.items()],
          "发运卡位": [{"编号": k, "横坐标": v[0], "纵坐标": v[1]}
                       for k, v in sc.cards.items()],
          "运行参数": sc.params}
    map_json = os.path.join(tmp, "map.json")
    with open(map_json, "w", encoding="utf-8") as f:
        json.dump(mp, f, ensure_ascii=False)
    task_csv = os.path.join(tmp, "task.csv")
    import csv
    with open(task_csv, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["任务编号", "到达批次", "发车批次", "到达时刻(秒)",
                    "发车时刻(秒)", "上料点", "下料点", "发运卡位", "流向编号",
                    "优先级", "最晚完成时刻(秒)"])
        for t in tasks:
            w.writerow([t.tid, "B_" + t.tid, "F_" + t.tid,
                        t.arrive, t.depart, t.u_id, t.d_id, t.card, t.flow,
                        t.priority, "" if t.latest is None else t.latest])

    print(f"调度计划 {plan_csv}")
    print(f"路径方案 {path_csv}")

    if verify is None:
        print("提示：本工程未附带 verifier.py，跳过逐秒校验。")
        return 0

    fleet_csv = os.path.join(tmp, "fleet.csv")
    with open(fleet_csv, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["AGV编号", "车型", "横坐标", "纵坐标", "初始朝向", "初始电量百分比"])
        for i, v in enumerate(sc.agv_id):
            w.writerow([v, "差速" if sc.kinds[i] == "diff" else "全向", *sc.starts[i],
                        "NESW"[sc.headings[i]], sc.soc0[i] * 100])
    rep = verify(map_json, task_csv, plan_csv, path_csv, horizon=600,
                 warm=100, win_end=500, fleet_path=fleet_csv, fleet_n=len(cars))
    print(f"逐秒校验：同格冲突 {rep['cell_conflicts']}，对向交换 "
          f"{rep['edge_conflicts']}，完成 {rep['served']}/{rep['tasks']}，"
          f"按时率 {rep['on_time_rate']:.0%}")
    if rep["errors"]:
        print("校验未通过：")
        for e in rep["errors"]:
            print("   ✗", e)
        return 1
    print("自检通过。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
