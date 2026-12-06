# -*- coding: utf-8 -*-
"""
loader_real.py —— 读取赛题 1.3 官方正式实验数据

数据结构（已核对官方文件）：
  地图 Mxx.json : 列数/行数/障碍物坐标[[x,y]]/上料点U/下料点D/发运卡位C/充电位E/等候格W/运行参数
  任务 Mxx_强度.csv : 任务编号,到达批次,发车批次,到达时刻(秒),发车时刻(秒),上料点,下料点,发运卡位,流向编号,优先级,最晚完成时刻(秒)
  车队 Mxx_期初.csv : AGV编号,车型(差速/全向),横坐标,纵坐标,初始朝向,初始电量百分比

单笼截止时刻 = min(发车时刻, 到达时刻+1200, 最晚完成时刻)（空值不参与）
"""
from __future__ import annotations

import csv
import json
import os
from dataclasses import dataclass, field

Coord = tuple[int, int]
HEAD_MAP = {"E": 0, "N": 1, "W": 2, "S": 3}     # 东/北/西/南
KIND_MAP = {"全向": "omni", "差速": "diff"}


@dataclass
class RealScene:
    name: str
    nx: int
    ny: int
    blocked: list[Coord]
    upoints: dict[str, Coord]
    dpoints: dict[str, Coord]
    cards: dict[str, Coord]
    chargers: list[Coord]
    waits: list[Coord]
    params: dict
    # 车队
    agv_id: list[str] = field(default_factory=list)
    starts: list[Coord] = field(default_factory=list)
    kinds: list[str] = field(default_factory=list)
    headings: list[int] = field(default_factory=list)
    soc0: list[float] = field(default_factory=list)


@dataclass
class RealTask:
    tid: str
    arrive: float
    depart: float
    pick: Coord
    drop: Coord
    card: str
    flow: str
    priority: str
    latest: float | None

    @property
    def deadline(self) -> float:
        cands = [self.depart, self.arrive + 1200]
        if self.latest:
            cands.append(self.latest)
        return min(cands)


def load_map(path: str) -> RealScene:
    with open(path, encoding="utf-8") as f:
        m = json.load(f)
    names = {
        "nx": "列数", "ny": "行数",
        "blocked": "障碍物坐标", "U": "上料点", "D": "下料点",
        "C": "发运卡位", "E": "充电位", "W": "等候格", "P": "运行参数",
    }
    def cell(o):
        return (int(o["横坐标"]), int(o["纵坐标"]))

    return RealScene(
        name=str(m.get("地图编号", os.path.basename(path))),
        nx=int(m[names["nx"]]), ny=int(m[names["ny"]]),
        blocked=[(int(p[0]), int(p[1])) for p in m[names["blocked"]]],
        upoints={o["编号"]: cell(o) for o in m[names["U"]]},
        dpoints={o["编号"]: cell(o) for o in m[names["D"]]},
        cards={o["编号"]: cell(o) for o in m[names["C"]]},
        chargers=[cell(o) for o in m[names["E"]]],
        waits=[cell(o) for o in m[names["W"]]],
        params=m[names["P"]],
    )


def load_fleet(scene: RealScene, path: str, max_n: int | None = None) -> RealScene:
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    if max_n:
        rows = rows[:max_n]
    scene.agv_id = [r["AGV编号"] for r in rows]
    scene.starts = [(int(r["横坐标"]), int(r["纵坐标"])) for r in rows]
    scene.kinds = [KIND_MAP.get(r["车型"].strip(), "omni") for r in rows]
    scene.headings = [HEAD_MAP.get(r["初始朝向"].strip().upper(), 0) for r in rows]
    scene.soc0 = [float(r["初始电量百分比"]) / 100.0 for r in rows]
    return scene


def load_tasks(scene: RealScene, path: str, limit: int | None = None) -> list[RealTask]:
    out: list[RealTask] = []
    with open(path, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            try:
                pick = scene.upoints[r["上料点"]]
                drop = scene.dpoints[r["下料点"]]
            except KeyError:
                continue
            latest = r.get("最晚完成时刻(秒)", "").strip()
            out.append(RealTask(
                tid=r["任务编号"],
                arrive=float(r["到达时刻(秒)"]),
                depart=float(r["发车时刻(秒)"]),
                pick=pick, drop=drop,
                card=r.get("发运卡位", ""),
                flow=r.get("流向编号", ""),
                priority=r.get("优先级", "中"),
                latest=float(latest) if latest else None,
            ))
            if limit and len(out) >= limit:
                break
    return out


if __name__ == "__main__":
    base = os.path.join(os.path.dirname(__file__), "..", "..",
                        "赛道一-赛题1.3-转笼中心多AGV搬运路径冲突消解与效率优化", "赛题1.3配套材料")
    base = os.path.abspath(os.path.join(base))
    import sys
    if len(sys.argv) > 1:
        base = sys.argv[1]
    mp = os.path.join(base, "正式实验", "地图", "M10.json")
    tp = os.path.join(base, "正式实验", "任务", "M10_3000.csv")
    fp = os.path.join(base, "正式实验", "车队", "M10_期初.csv")
    sc = load_map(mp)
    sc = load_fleet(sc, fp, max_n=500)
    ts = load_tasks(sc, tp)
    print(f"地图 {sc.name}: {sc.nx}x{sc.ny}，障碍 {len(sc.blocked)}")
    print(f"U {len(sc.upoints)}，D {len(sc.dpoints)}，C {len(sc.cards)}，"
          f"充电位 {len(sc.chargers)}，等候格 {len(sc.waits)}")
    print(f"车队 {len(sc.starts)} 台：全向 {sc.kinds.count('omni')}，差速 {sc.kinds.count('diff')}")
    print(f"任务 {len(ts)} 单，前 3 单：")
    for t in ts[:3]:
        print(f"  {t.tid} {t.pick}->{t.drop} 到达{t.arrive:.0f}s 发车{t.depart:.0f}s 截止{t.deadline:.0f}s 优先{t.priority}")
    print("运行参数:", sc.params)
