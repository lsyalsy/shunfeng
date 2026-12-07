import glob, os, time
from fast_planner import Grid
from loader_real import load_map, load_fleet, load_tasks
from planner_v5 import Cfg, Task5
from planner_v7 import solve_v7, prio_key
from events import load_events, load_device_log, compare_log

base = glob.glob(r"D:\sfcup13\**\赛题1.3配套材料", recursive=True)[0]
sc = load_map(os.path.join(base,"正式实验","地图","M10.json"))
sc = load_fleet(sc, os.path.join(base,"正式实验","车队","M10_期初.csv"), max_n=120)
tasks = load_tasks(sc, os.path.join(base,"正式实验","任务","M10_3000.csv"), limit=600)
print("优先级分布:", {p: sum(1 for t in tasks if prio_key(t.priority)==p) for p in (0,1,2)})

# 造事件：900-1200 秒封一段路；1000 秒减车 V120；1200 秒增车
import csv
with open("events_demo.csv","w",encoding="utf-8-sig",newline="") as f:
    w=csv.writer(f); w.writerow(["类型","起点时刻","终点时刻","目标","参数1","参数2"])
    for x in range(140,146): w.writerow(["封路",900,1200,f"{x},100","",""])
    w.writerow(["减车",1000,"","AGV120","",""])
    w.writerow(["增车",1200,"","V900","全向","20,20"])
ev = load_events("events_demo.csv")
print("事件:", len(ev.closures),"条封路,", len(ev.fleet),"条车辆变更")

grid = Grid(sc.nx, sc.ny, sc.blocked)
cfg = Cfg(kinds=sc.kinds, headings=sc.headings, soc0=sc.soc0, chargers=list(sc.chargers))
ts = [Task5(t.tid, t.pick, t.drop, t.arrive, t.deadline) for t in tasks]
for t, src in zip(ts, tasks):
    t.priority = src.priority; t.card = src.card
t0=time.perf_counter(); r = solve_v7(grid, ts, sc.starts, cfg, ev); dt=time.perf_counter()-t0
s,u = r["served"], r["unserved"]
on_time = sum(1 for (_,tk,t) in s if t<=tk.deadline)
print(f"完成 {len(s)}/{len(ts)}  未完成 {len(u)}  按时 {on_time}  耗时 {dt:.1f}s  车辆 {len(r['cars'])}")
print(f"最后完成 {max((t for _,_,t in s), default=0):.0f}s  里程 {sum(c.dist for c in r['cars']):,} m")
# 设备日志对比（用计划轨迹当"真实日志"验证比对功能）
trace = {f"AGV{c.i+1:03d}": c.trail for c in r["cars"]}
print("轨迹车辆数:", len(trace))
