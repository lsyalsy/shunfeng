# -*- coding: utf-8 -*-
"""摸底分析：任务松紧、点位分布、车队初态。"""
import csv, json, os, collections, statistics

BASE = r"d:\ExperimentTRAE\顺丰杯\赛题1.3配套材料"
MP = os.path.join(BASE, "正式实验", "地图", "M10.json")
TP = os.path.join(BASE, "正式实验", "任务", "M10_3000.csv")
FP = os.path.join(BASE, "正式实验", "车队", "M10_期初.csv")

m = json.load(open(MP, encoding="utf-8"))
U = {o["编号"]: (o["横坐标"], o["纵坐标"]) for o in m["上料点"]}
D = {o["编号"]: (o["横坐标"], o["纵坐标"]) for o in m["下料点"]}
C = {o["编号"]: (o["横坐标"], o["纵坐标"]) for o in m["发运卡位"]}
E = [(o["横坐标"], o["纵坐标"]) for o in m["充电位"]]
W = [(o["横坐标"], o["纵坐标"]) for o in m["等候格"]]
blocked = {(p[0], p[1]) for p in m["障碍物坐标"]}
nx, ny = m["列数"], m["行数"]
print(f"map {nx}x{ny} blocked={len(blocked)} U={len(U)} D={len(D)} C={len(C)} E={len(E)} W={len(W)}")
print("U cells blocked?", sum(1 for c in U.values() if c in blocked),
      "D blocked?", sum(1 for c in D.values() if c in blocked))
print("U sample", list(U.items())[:3])
print("D sample", list(D.items())[:3])
print("E", E[:3], "W", W[:3])

rows = list(csv.DictReader(open(TP, encoding="utf-8-sig")))
print("tasks", len(rows))

arr = [float(r["到达时刻(秒)"]) for r in rows]
dep = [float(r["发车时刻(秒)"]) for r in rows]
print(f"arrive min={min(arr)} max={max(arr)}")
print("arrive<=600:", sum(1 for a in arr if a <= 600),
      " 600<a<=4200:", sum(1 for a in arr if 600 < a <= 4200),
      " a>4200:", sum(1 for a in arr if a > 4200))

# 截止 = min(发车, 到达+1200, 最晚)
def deadline(r):
    a = float(r["到达时刻(秒)"]); d = float(r["发车时刻(秒)"])
    c = [d, a + 1200]
    s = r["最晚完成时刻(秒)"].strip()
    if s:
        c.append(float(s))
    return min(c)

dl = [deadline(r) for r in rows]
slack = [dl[i] - arr[i] for i in range(len(rows))]
print(f"slack(deadline-arrive) min={min(slack):.0f} p10={statistics.quantiles(slack,n=10)[0]:.0f} "
      f"median={statistics.median(slack):.0f} max={max(slack):.0f}")

# U-D 曼哈顿
dist = []
for r in rows:
    u = U[r["上料点"]]; d = D[r["下料点"]]
    dist.append(abs(u[0]-d[0]) + abs(u[1]-d[1]))
print(f"U-D manhattan min={min(dist)} median={statistics.median(dist)} max={max(dist)} mean={statistics.mean(dist):.1f}")

# 纯作业时间下界（不含空驶）：取笼 + U-D + 放笼
need = [dist[i] + 16 + 10 for i in range(len(rows))]
real = [slack[i] - need[i] for i in range(len(rows))]
print(f"slack - (pick+UD+drop): min={min(real):.0f} p10={statistics.quantiles(real,n=10)[0]:.0f} "
      f"median={statistics.median(real):.0f} max={max(real):.0f}  负值={sum(1 for x in real if x<0)}")

# 到达批次
b = collections.Counter(r["到达批次"] for r in rows)
print(f"arrival batches={len(b)} size max={max(b.values())} mean={statistics.mean(b.values()):.2f}")
bt = collections.defaultdict(list)
for r in rows:
    bt[r["到达批次"]].append(float(r["到达时刻(秒)"]))
sizes = collections.Counter(len(v) for v in bt.values())
print("batch size histogram", dict(sorted(sizes.items())))

# 每个 U 的任务数 / 每个 D 的任务数
cu = collections.Counter(r["上料点"] for r in rows)
cd = collections.Counter(r["下料点"] for r in rows)
print(f"per-U tasks: min={min(cu.values())} max={max(cu.values())} nU={len(cu)}")
print(f"per-D tasks: min={min(cd.values())} max={max(cd.values())} nD={len(cd)}")

# 优先级
print("priority", collections.Counter(r["优先级"] for r in rows))
print("has latest", sum(1 for r in rows if r["最晚完成时刻(秒)"].strip()))

# 车队
f = list(csv.DictReader(open(FP, encoding="utf-8-sig")))
print("fleet", len(f))
starts = [(int(r["横坐标"]), int(r["纵坐标"])) for r in f]
print("unique start cells", len(set(starts)))
print("start on blocked", sum(1 for s in starts if s in blocked))
print("start on U", sum(1 for s in starts if s in set(U.values())),
      "on D", sum(1 for s in starts if s in set(D.values())),
      "on C", sum(1 for s in starts if s in set(C.values())))
xs = collections.Counter(s[0] for s in starts)
ys = collections.Counter(s[1] for s in starts)
print("start x top", xs.most_common(6))
print("start y distinct", len(ys), "y range", min(ys), max(ys))
print("kinds", collections.Counter(r["车型"] for r in f))
print("headings", collections.Counter(r["初始朝向"] for r in f))
print("soc", collections.Counter(r["初始电量百分比"] for r in f))
# 前 300 台
f300 = f[:300]
print("first300 kinds", collections.Counter(r["车型"] for r in f300))
s300 = [(int(r["横坐标"]), int(r["纵坐标"])) for r in f300]
print("first300 unique starts", len(set(s300)))
