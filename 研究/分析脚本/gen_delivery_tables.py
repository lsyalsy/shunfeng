# -*- coding: utf-8 -*-
"""生成交付包用的中性结果摘要：只含可复核的客观指标，不含校验结论。"""
from __future__ import annotations

import csv
import glob
import json
import os

CODE = r"d:\ExperimentTRAE\顺丰杯\研究\code"
OUT = os.path.join(CODE, "output")

CASES = ["M10_3000_200agv", "M10_4500_300agv", "M10_6000_400agv",
         "M05_4500_300agv", "M20_4500_300agv"]

rows = []
costs = []
for tag in CASES:
    p = os.path.join(OUT, f"metrics_{tag}.json")
    if not os.path.exists(p):
        print("缺少", p)
        continue
    d = json.load(open(p, encoding="utf-8"))
    rows.append([
        f"{d['map']}_{d['case']}",
        d["agv"],
        f"全向{d['omni']}/差速{d['diff']}",
        d["window"],
        d["backlog_begin"],
        d["backlog_end"],
        d["backlog_final"],
        d["tasks"],
        d["served"],
        d["on_time"],
        f"{d['on_time_rate']:.2%}",
        f"{d.get('max_single_cage', 0):.0f}",
        d["last_finish"],
        d["distance"],
        f"{d['utilization']:.1%}",
        f"{d['solve_s']:.1f}",
        f"{d.get('step_mean_ms', 0):.0f}",
        f"{d.get('step_max_ms', 0):.0f}",
    ])
    costs.append([
        f"{d['map']}_{d['case']}",
        d["agv"],
        f"{d['energy_kwh']:.1f}",
        f"{d['electricity']:.0f}",
        f"{d['depreciation']:.0f}",
        f"{d['total_cost']:.0f}",
    ])

with open(os.path.join(OUT, "结果摘要.csv"), "w",
          encoding="utf-8-sig", newline="") as f:
    w = csv.writer(f)
    w.writerow(["算例", "投入车辆数", "车型配比", "计量窗完成数(600<t<=4200)",
                "期初积压(600s)", "期末积压(4200s)", "结束积压(4800s)",
                "任务总数", "完成数", "按时完成数", "按时率", "最长单笼耗时(s)",
                "最后放笼时刻(s)", "总行驶距离(m)", "车辆利用率",
                "求解耗时(s)", "单步决策均值(ms)", "单步决策最大(ms)"])
    w.writerows(rows)

with open(os.path.join(OUT, "成本对比.csv"), "w",
          encoding="utf-8-sig", newline="") as f:
    w = csv.writer(f)
    w.writerow(["算例", "投入车辆数", "作业耗电(kWh)", "电费(元)",
                "折旧(元)", "总成本(元)"])
    w.writerows(costs)

print(f"已写出 结果摘要.csv（{len(rows)} 行）、成本对比.csv（{len(costs)} 行）")
