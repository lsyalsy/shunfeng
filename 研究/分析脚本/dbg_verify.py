# -*- coding: utf-8 -*-
"""调试：定位校验器报出的转向/取放时长违规。"""
import csv, json, sys, os
sys.path.insert(0, r"d:\ExperimentTRAE\顺丰杯\交付_赛题1.3\code")
from core import DIR_OF, rot_seconds
from verifier import load_paths, read_csv, ACT

MAP = r"d:\ExperimentTRAE\顺丰杯\交付_赛题1.3\data\M10.json"
PLAN = r"d:\ExperimentTRAE\顺丰杯\交付_赛题1.3\code\output\plan_M10_3000_300agv_limit200.csv"
PATH = r"d:\ExperimentTRAE\顺丰杯\交付_赛题1.3\code\output\paths_M10_3000_300agv_limit200.csv"

mp = json.load(open(MAP, encoding="utf-8"))
nx, ny = int(mp["列数"]), int(mp["行数"])
rt = mp["运行参数"]
cars = load_paths(PATH, ny, 4800)
T = 4800

print("=== 转向违规前 8 例 ===")
n = 0
for v in cars:
    cells, acts, heads, kind = cars[v]
    for t in range(1, T + 1):
        p, q = cells[t - 1], cells[t]
        if p == q:
            continue
        px, py = divmod(p, ny); qx, qy = divmod(q, ny)
        if abs(px - qx) + abs(py - qy) != 1:
            continue
        nd = DIR_OF[(qx - px, qy - py)]
        if kind == "diff":
            if heads[t] != nd:
                print(f"{v} t={t} 朝向不符 head={heads[t]} nd={nd} kind={kind}")
                n += 1
                if n >= 8: break
                continue
            need = rot_seconds(heads[t - 1], nd, "diff", rt)
        else:
            need = rot_seconds(heads[t - 1], heads[t], "omni", rt) if heads[t] != heads[t - 1] else 0
        if need:
            s = t - 1
            while s - 1 >= 0 and cells[s - 1] == p:
                s -= 1
            if t - s < need:
                print(f"{v} t={t} 静止不足 kind={kind} need={need} stay={t-s} "
                      f"head[{t-1}]={heads[t-1]} nd={nd}")
                n += 1
            else:
                for k in range(t - need, t):
                    if acts[k] not in (1, 3):
                        print(f"{v} t={t} 转向前动作异常 acts={acts[k]} need={need} "
                              f"kind={kind}")
                        n += 1
                        break
        if n >= 8: break
    if n >= 8: break

print("=== 取放时长违规前 5 例 ===")
U = {o["编号"]: (int(o["横坐标"]), int(o["纵坐标"])) for o in mp["上料点"]}
D = {o["编号"]: (int(o["横坐标"]), int(o["纵坐标"])) for o in mp["下料点"]}
tasks = {}
for r in read_csv(r"d:\ExperimentTRAE\顺丰杯\交付_赛题1.3\data\M10_3000.csv"):
    tasks[r["任务编号"]] = r
n = 0
for r in read_csv(PLAN):
    v = r["AGV编号"]; tid = r["任务编号"]
    if v not in cars: continue
    cells, acts, heads, kind = cars[v]
    tk = tasks.get(tid)
    if tk is None: continue
    ps = int(rt["取笼耗时(秒)"]["差速" if kind == "diff" else "全向"])
    ds = int(rt["放笼耗时(秒)"])
    pk = int(r["开始取笼时刻(秒)"]); fn = int(r["放笼完成时刻(秒)"])
    ui = U[tk["上料点"]][0] * ny + U[tk["上料点"]][1]
    di = D[tk["下料点"]][0] * ny + D[tk["下料点"]][1]
    bad = []
    for k in range(pk, pk + ps + 1):
        if cells[k] != ui: bad.append(f"取笼点位 k={k} 期望{ui} 实际{cells[k]}")
    for k in range(pk + 1, pk + ps + 1):
        if acts[k] != ACT["pick"]: bad.append(f"取笼动作 k={k} act={acts[k]}")
    for k in range(fn - ds, fn + 1):
        if cells[k] != di: bad.append(f"放笼点位 k={k} 期望{di} 实际{cells[k]}")
    for k in range(fn - ds + 1, fn + 1):
        if acts[k] != ACT["drop"]: bad.append(f"放笼动作 k={k} act={acts[k]}")
    if bad:
        print(f"{v} {tid} pk={pk} fn={fn} kind={kind} ps={ps} ds={ds}")
        for b in bad[:4]:
            print("   ", b)
        n += 1
        if n >= 5: break
