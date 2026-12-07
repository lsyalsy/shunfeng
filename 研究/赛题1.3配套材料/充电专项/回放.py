"""在原3%地图上按秒核算混合电量、站点排队和同时发生的搬运任务。仅需Python 3。"""
import csv
import json
from pathlib import Path

base=Path(__file__).resolve().parent
def read(name):
    with (base/name).open(encoding='utf-8-sig') as f:
        return list(csv.DictReader(f))
def coord(row): return row['横坐标'],row['纵坐标']
def dist(a,b): return abs(a[0]-b[0])+abs(a[1]-b[1])

world=json.loads((base.parent/'赛题二_地图.json').read_text(encoding='utf-8-sig'))
blocked=set(map(tuple,world['障碍物坐标']))
points={p['编号']:coord(p) for key in ['上料点','下料点','充电位'] for p in world[key]}
gates={p['编号']:p['所属发运卡位'] for p in world['下料点']}
fleet=read('车辆初态.csv')
bays=read('站点与等候区.csv')
jobs=read('专项搬运任务.csv')
ids=[a['车辆'] for a in fleet]
models={a['车辆']:a['车型'] for a in fleet}
initial={a['车辆']:(int(a['x']),int(a['y'])) for a in fleet}
# 能量用千瓦秒表示，使每工作一秒扣1、充电一秒补8均为整数。
soc0={a['车辆']:144*int(a['初始电量百分比']) for a in fleet}
full=14400
horizon=3600
plan={v:[] for v in ids}
last=dict(initial)
done={}
def put(v,mode,pos=None):
    if pos is not None: last[v]=pos
    plan[v].append((mode,last[v]))
def wait_until(v,t):
    while len(plan[v])<t: put(v,'等待')
def walk(v,target):
    assert models[v]=='全向'
    x,y=last[v]
    for dx,dy in [(1,0),(0,1)]:
        while (x if dx else y)!=(target[0] if dx else target[1]):
            delta=1 if (target[0]-x if dx else target[1]-y)>0 else -1
            x+=dx*delta;y+=dy*delta
            put(v,'行驶',(x,y))
for bay in bays:
    name=bay['站点'];target=points[name]
    queue=[a['车辆'] for a in fleet if a['低电示例目标站']==name]
    assert len(queue)==2
    free=0
    for slot,v in enumerate(queue):
        assert soc0[v]<0.2*full and dist(last[v],target)==min(dist(last[v],points[b['站点']]) for b in bays)
        if slot:
            wait_until(v,1);walk(v,(int(bay['队首x']),int(bay['队首y'])));wait_until(v,free)
        walk(v,target)
        move=sum(a=='行驶' for a,_ in plan[v])
        ticks=(full-soc0[v]+move+7)//8
        for _ in range(ticks):put(v,'充电')
        tag='先车退出' if slot==0 else '后车退出'
        walk(v,(int(bay[tag+'x']),int(bay[tag+'y'])))
        free=len(plan[v])

for row in jobs:
    v=row['基准承运车'];u=points[row['上料点']];z=points[row['下料点']]
    assert gates[row['下料点']]==row['发运卡位']
    t=int(row['到达时刻']); wait_until(v,t)
    work=sum(mode!='等待' for mode,_ in plan[v])
    reserve=min(dist(z,points[b['站点']]) for b in bays)
    assert soc0[v]-work>=dist(last[v],u)+16+dist(u,z)+10+reserve
    walk(v,u)
    for _ in range(16):put(v,'取笼')
    walk(v,z)
    for _ in range(10):put(v,'放笼')
    end=len(plan[v])
    assert end<=min(t+1200,int(row['发车时刻']),int(row['最晚完成时刻'] or 10**9))
    done[row['任务']]=end
    walk(v,initial[v])
for v in ids:
    assert len(plan[v])<=horizon
    wait_until(v,horizon)
previous=dict(initial); energy=dict(soc0)
assert len(set(previous.values()))==len(ids)==100
station_cells={points[b['站点']] for b in bays}
consumed=charged=concurrent=0
for second in range(horizon):
    occupied=set();edges=set();moving_load=False;plugged=False
    for v in ids:
        mode,pos=plan[v][second];start=previous[v]
        assert pos not in blocked and 0<=pos[0]<world['列数'] and 0<=pos[1]<world['行数']
        assert pos not in occupied and (pos,start) not in edges
        assert dist(pos,start)==(1 if mode=='行驶' else 0)
        occupied.add(pos);edges.add((start,pos))
        if mode=='充电':
            assert pos in station_cells and energy[v]<full
            gain=min(8,full-energy[v]);energy[v]+=gain;charged+=gain;plugged=True
        elif mode!='等待':
            consumed+=1;energy[v]-=1
            if mode in ('取笼','放笼'):moving_load=True
        assert 0<=energy[v]<=full
        previous[v]=pos
    concurrent+=int(plugged and moving_load)
assert len(done)==len(jobs) and concurrent>0
assert charged+sum(soc0.values())-consumed==sum(energy.values())
depreciation=sum(120000 if models[v]=='全向' else 100000 for v in ids)/12000
print(f'100辆AGV，8个充电位各服务2车，{len(jobs)}笼全部按时完成。顶点冲突0，对向交换0。')
print(f'有{concurrent}秒同时发生充电与取放。工作耗电{consumed/3600:.3f}千瓦时，电费{consumed/3600*.8:.2f}元，1小时折旧{depreciation:.2f}元。')
