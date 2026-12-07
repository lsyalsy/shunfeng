# -*- coding: utf-8 -*-
"""点位几何与可停车空间分析。"""
import csv, json, os, collections

BASE = r"d:\ExperimentTRAE\顺丰杯\赛题1.3配套材料"
MP = os.path.join(BASE, "正式实验", "地图", "M10.json")
TP = os.path.join(BASE, "正式实验", "任务", "M10_3000.csv")
FP = os.path.join(BASE, "正式实验", "车队", "M10_期初.csv")

m = json.load(open(MP, encoding="utf-8"))
nx, ny = m["列数"], m["行数"]
U = {o["编号"]: (o["横坐标"], o["纵坐标"]) for o in m["上料点"]}
D = {o["编号"]: (o["横坐标"], o["纵坐标"]) for o in m["下料点"]}
C = {o["编号"]: (o["横坐标"], o["纵坐标"]) for o in m["发运卡位"]}
blocked = {(p[0], p[1]) for p in m["障碍物坐标"]}
special = set(U.values()) | set(D.values()) | set(C.values())

print("U x uniq", sorted({c[0] for c in U.values()}))
print("U y uniq n=", len({c[1] for c in U.values()}), "min", min(c[1] for c in U.values()),
      "max", max(c[1] for c in U.values()))
print("U y head", sorted({c[1] for c in U.values()})[:12])
print("D x uniq n=", len({c[0] for c in D.values()}), "min", min(c[0] for c in D.values()),
      "max", max(c[0] for c in D.values()))
print("D x head", sorted({c[0] for c in D.values()})[:20])
print("D y uniq n=", len({c[1] for c in D.values()}))
print("C x uniq n=", len({c[0] for c in C.values()}), "min", min(c[0] for c in C.values()),
      "max", max(c[0] for c in C.values()))

# 每个 U 周围可停车格（自由、非 U/D/C），按曼哈顿距离
def near(cell, R):
    out = []
    for dx in range(-R, R + 1):
        for dy in range(-(R - abs(dx)), R - abs(dx) + 1):
            x, y = cell[0] + dx, cell[1] + dy
            if 0 <= x < nx and 0 <= y < ny and (x, y) not in blocked and (x, y) not in special:
                out.append((abs(dx) + abs(dy), (x, y)))
    out.sort()
    return out

cnt = collections.Counter()
for u in U.values():
    for d, c in near(u, 6):
        cnt[d] += 1
print("free parking cells within R of each U (sum over U):", dict(sorted(cnt.items())))
per = [len(near(u, 4)) for u in U.values()]
print("parking cells within R=4 per U: min", min(per), "max", max(per))

# ASCII 地图：U001 附近
def show(cx, cy, R=9):
    print(f"--- map around ({cx},{cy}) ---")
    for y in range(cy - R, cy + R + 1):
        line = []
        for x in range(cx - R, cx + R + 1):
            if not (0 <= x < nx and 0 <= y < ny):
                line.append(" ")
            elif (x, y) in blocked:
                line.append("#")
            elif (x, y) in set(U.values()):
                line.append("U")
            elif (x, y) in set(D.values()):
                line.append("D")
            elif (x, y) in set(C.values()):
                line.append("C")
            else:
                line.append(".")
        print(f"{y:3d} " + "".join(line))

u0 = list(U.values())[0]
show(u0[0], u0[1])
u1 = list(U.values())[1]
show(u1[0], u1[1], R=6)

# 车队初态
f = list(csv.DictReader(open(FP, encoding="utf-8-sig")))
byx = collections.defaultdict(list)
for r in f:
    byx[int(r["横坐标"])].append(int(r["纵坐标"]))
for x in sorted(byx):
    ys = sorted(byx[x])
    print(f"start x={x}: n={len(ys)} y={ys[:6]}{'...' if len(ys)>6 else ''} ymin={ys[0]} ymax={ys[-1]}")

# 任务按 U 的数量分布
rows = list(csv.DictReader(open(TP, encoding="utf-8-sig")))
cu = collections.Counter(r["上料点"] for r in rows)
print("tasks per U sorted:", sorted(cu.values()))
