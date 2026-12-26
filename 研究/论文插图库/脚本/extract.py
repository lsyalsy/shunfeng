"""从完整的本地验收记录提取绘图表。只读上游数据，公开版重画不需要此步骤。"""
from collections import Counter, defaultdict
from pathlib import Path
import json, csv, hashlib, itertools, math
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT.parent
FULL = RES/'全量提交验收_20261226'
MATRIX = FULL/'deep/matrix_25'
OLD = RES/'第二轮实验/results'
DATA = RES/'data/正式实验'
OUT = ROOT/'数据'
SOURCES = {}
OUT.mkdir(exist_ok=True)
HIGH = 'M10_6000'
CASES = ['M10_3000','M10_4500',HIGH,'M05_4500','M20_4500']
NS = [200,200,300,200,200]
P = ['高','中','低']

def source(f, expected=None):
    rel = f.relative_to(RES).as_posix()
    if rel not in SOURCES:
        with f.open('rb') as stream:
            SOURCES[rel]=hashlib.file_digest(stream,'sha256').hexdigest()
    if expected:
        assert SOURCES[rel]==expected, rel
    return f

def read(f):
    with source(f).open(encoding='utf-8-sig',newline='') as stream:
        return list(csv.DictReader(stream))

def js(f):
    return json.loads(source(f).read_text(encoding='utf-8-sig'))

def save(name, data):
    data=list(data)
    with (OUT/(name+'.csv')).open('w',encoding='utf-8-sig',newline='') as stream:
        w=csv.DictWriter(stream,fieldnames=list(data[0]),lineterminator='\n')
        w.writeheader()
        w.writerows(data)

def project(name, src, fields, filt=lambda r:True):
    save(name,({k:r[k] for k in fields.split()} for r in read(src) if filt(r)))

def one(mask):
    f,=MATRIX.glob(mask)
    return f

def checks():
    rows=read(MATRIX/'summary.csv')
    before=read(RES/'复核/主分支验收/summary.csv')
    status=read(FULL/'results/matrix_25_compare.csv')
    rep=js(FULL/'deep/independent_replay.json')
    assert rep['all_25_replay_ok'] and rep['same_both_count_25']==25
    assert len(rows)==len(before)==len(status)==25 and sum(r['status']=='pass' for r in rows)==19
    ms={}
    keep=[]
    for r,b,comp in zip(rows,before,status):
        case,n=r['case'],int(r['agv'])
        assert all(r[k]==b[k] for k in ['case','agv','plan_sha256','paths_sha256','status','window','distance','served'])
        assert comp['deep_same_sha']=='True' and comp['case']==case and comp['agv']==r['agv']
        m=ms[case,n]=js(one(f'{case}_{n}agv_*.json'))
        assert all(m[k]==int(r[k]) for k in ['tasks','served','distance','window','agv'])
        assert not m['cell_conflicts'] and not m['edge_conflicts']
        assert math.isclose(m['total_cost'],m['depreciation']+m['electricity'])
        assert math.isclose(m['utilization'],m['work_seconds']/n/4800)
        assert m['trajectory']['plan']['sha256']==r['plan_sha256']
        assert m['trajectory']['paths']['sha256']==r['paths_sha256']
        times=[t['elapsed_s'] for t in m['simulation_windows']]
        assert len(times)==8
        keep.append(dict(case=case,n=n,goal=int(case.split('_')[1]),status=r['status'],
            **{k:m[k] for k in 'tasks served window distance backlog_begin backlog_end backlog_final max_single_cage total_cost utilization task_step_total_max_ms attempt_max_ms'.split()},
            adjacent_s=max(a+b for a,b in zip(times,times[1:]))))
    assert [min(x['n'] for x in keep if x['case']==c and x['status']=='pass') for c in CASES]==NS
    save('matrix',keep)
    return ms

def demand(ms):
    arrival=[]
    for c,n in zip(CASES[:3],NS):
        f=DATA/'任务'/(c+'.csv')
        source(f,ms[c,n]['dataset']['files']['tasks']['sha256'])
        tasks=read(f)
        counts=Counter(int(t['到达时刻(秒)']) for t in tasks)
        assert sum(counts.values())==ms[c,n]['tasks']
        assert min(counts)==60 and all(t%60==0 for t in counts)
        assert sum(v for t,v in counts.items() if 600<t<=4200)==int(c[-4:])
        for t in range(60,4801,60):
            arrival.append(dict(case=c,minute=t//60,orders=counts[t]))
    save('demand',arrival)
    # 逐秒重建已到达且尚未放笼完成的任务数，漏单保留至仿真结束。
    B=[]
    for n in [200,300]:
        m=ms[HIGH,n]
        f=source(one(f'plan_{HIGH}_{n}agv_*.csv'),m['trajectory']['plan']['sha256'])
        jobs=read(f)
        assert len(jobs)==m['served']
        done=Counter(int(r['放笼完成时刻(秒)']) for r in jobs)
        assert sum(v for t,v in done.items() if 600<t<=4200)==m['window']
        v=np.cumsum([counts[t]-done[t] for t in range(4801)])
        assert min(v)>=0 and list(v[[600,4200,4800]])==[m['backlog_'+k] for k in ['begin','end','final']]
        B.append(v)
    save('backlog',(dict(t=t,N200=a,N300=b) for t,(a,b) in enumerate(zip(*B))))
    by_id={r['任务编号']:r for r in jobs}
    phase=defaultdict(list)
    for r in tasks:
        j=by_id[r['任务编号']]
        t=int(r['到达时刻(秒)'])
        d=min(int(r['发车时刻(秒)']),int(r['最晚完成时刻(秒)'] or 10000),t+1200)
        depart,pick,drop=[int(j[k]) for k in ('开始空驶时刻(秒)','开始取笼时刻(秒)','放笼完成时刻(秒)')]
        assert t<=depart<=pick<=drop<=d
        phase[r['优先级']].append([depart-t,pick-depart,drop-pick,d-drop,drop-t,d-t])
    rows=[]; dist=[]
    for group in P:
        x=np.array(phase[group])
        means=np.mean(x,axis=0)
        rows.append(dict(priority=group,count=len(x),**dict(zip(['dispatch','empty','service','slack','total','deadline'],means))))
        for t in range(int(x[:,3:5].max())+1):
            dist.append(dict(priority=group,t=t,finish_count=int(sum(x[:,4]<=t)),slack_count=int(sum(x[:,3]<=t)),n=len(x)))
    save('phase',rows)
    save('ecdf',dist)
    return Counter(j['AGV编号'] for j in jobs)

def paths(m,assigned):
    fleet=defaultdict(Counter)
    visits=np.zeros((200,300),dtype=int)
    f=source(one('paths_M10_6000_300agv_*.csv'),m['trajectory']['paths']['sha256'])
    with f.open(encoding='utf-8-sig',newline='') as stream:
        it=csv.reader(stream)
        assert next(it)[2:7]==['起始时刻','结束时刻','横坐标','纵坐标','动作']
        for car,kind,a,b,x,y,act,hd in it:
            ticks=int(b)-int(a)+1
            fleet[car,kind][act]+=ticks
            if act=='move':
                visits[int(y),int(x)]+=ticks
    assert visits.sum()==m['distance'] and len(fleet)==300
    # 按 10 m 方格聚合移动到达次数及工作点密度，不输出原始坐标列表。
    scene=js(source(DATA/'地图/M10.json',m['dataset']['files']['map']['sha256']))
    grid=visits.reshape(20,10,30,10).sum(axis=(1,3))
    nodes=Counter((r['横坐标']//10,r['纵坐标']//10) for k in ['上料点','下料点'] for r in scene[k])
    assert sum(nodes.values())==336
    save('space',(dict(x=10*x,y=10*y,workpoints=nodes[x,y],steps=grid[y,x]) for y,x in np.ndindex(grid.shape)))
    usage=[]
    for (car,kind),cnt in fleet.items():
        usage.append(dict(kind=kind,jobs=assigned[car],meters=cnt['move'],active_s=sum(cnt[k] for k in ('move','turn','pick','drop'))))
    assert sum(x['active_s'] for x in usage)==m['work_seconds'] and sum(x['jobs'] for x in usage)==m['tasks']
    save('fleet',sorted(usage,key=lambda r:(r['kind'],r['meters'])))
    # 围绕移动到达次数最多的格，找计量窗内中心格由空闲切到占用最频繁的完整分钟。
    y0,x0=np.unravel_index(visits.argmax(),visits.shape)
    block=np.zeros((7,3600),dtype=int)
    last={}
    with f.open(encoding='utf-8-sig',newline='') as stream:
        it=csv.reader(stream);next(it)
        for car,kind,a,b,x,y,act,hd in it:
            last[car]=(int(b),int(x),int(y))
            if int(a)>4200 or int(b)<601 or int(y)!=y0 or abs(int(x)-x0)>3:continue
            block[int(x)-x0+3,max(0,int(a)-601):int(b)-600]+=1
    for end,x,y in last.values():
        if end<4200 and y==y0 and abs(x-x0)<=3:
            block[x-x0+3,max(0,end-600):]+=1
    assert block.max()==1
    segments=block.reshape(7,60,60)
    changes=(np.diff(segments[3],axis=1)==1).sum(axis=1)
    minute=np.lexsort((segments.sum(axis=(0,2)),changes))[-1]
    block=segments[:,minute,:]
    save('occupancy',(dict(dx=i-3,t=t+601+60*minute,occupied=block[i,t]) for i,t in np.ndindex(block.shape)))
    print('peak cell',x0,y0,visits[y0,x0],'counts',block.sum(axis=1))


def compare(ms):
    summary=FULL/'results'
    for r in read(OLD/'benchmark.csv'):
        m=ms[r['case'],int(r['n'])]
        assert int(r['deep_window'])==m['window'] and float(r['deep_ontime_pct'])==100
    project('baseline',OLD/'benchmark.csv','case n tasks fixed_missing fixed_ontime_pct deep_ontime_pct fixed_window deep_window window_gain_pct')
    project('methods',OLD/'methods.csv','case method tasks served window status',lambda r:r['case'] in [CASES[i] for i in [0,2,4]])
    project('mix',OLD/'mix.csv','case n arg window total_cost status missing')
    project('practice',OLD/'practice.csv','group tasks missed miss_pct')
    project('startup',OLD/'startup.csv','method t started pick released move_steps done')
    project('basic',OLD/'basic.csv','t AGV1 AGV2 AGV3 done moves',lambda r:r['method']=='deep')
    q=[]
    for r in read(RES/'复核/加车对照/固定档核验.csv'):
        if r['原判定']!='fail': continue
        need,cap,short=[int(r[k]) for k in ('必要车秒','可用车秒','至少缺少车秒')]
        assert need-cap==short>0 and int(r['窗内完成'])==ms[r['算例'],int(r['台数'])]['window']
        q.append(dict(case=r['算例'],n=r['台数'],required=need,capacity=cap,shortage=short))
    assert len(q)==6
    save('capacity',q)
    tests=[r for r in read(summary/'serial_bench.csv') if r['tag'].startswith('m6000_r')]
    assert len(tests)==9 and all(r['passed']=='True' and int(r['window'])==6003 for r in tests)
    perf=[]; parts=[]
    for r in tests:
        method=r['variant'];trial=int(r['tag'][-1])
        data=js(FULL/'serial_bench'/(r['tag']+'_'+method)/'metrics.json')
        assert r['plan_sha256']==ms[HIGH,300]['trajectory']['plan']['sha256']
        stats=data['sipp_stats']
        assert sum(v['calls'] for v in stats.values())==int(r['sipp_calls'])==3340
        assert sum(v['states'] for v in stats.values())==int(r['sipp_states'])==279983
        assert math.isclose(sum(v['seconds'] for v in stats.values()),float(r['sipp_s']),abs_tol=.002)
        perf.append(dict(method=method,trial=trial,solve_s=r['solve_s'],sipp_s=r['sipp_s'],peak_ms=r['task_step_total_max_ms']))
        for k,v in stats.items():
            parts.append(dict(method=method,trial=trial,stage=k,calls=v['calls'],states=v['states'],seconds=v['seconds']))
    save('performance',perf);save('stages',parts)
    project('stress',summary/'stability_compare.csv','suite case variant seed deep_pass deep_win dh_pass dh_win')
    soc=js(FULL/'deep/mixed_soc/metrics.json')
    assert soc['charge_audit']['passed'] and soc['served']==soc['tasks']==16
    groups=Counter((e['slot_rank'],e['arrival_t'],e['charge_start_t'],e['charge_end_t']) for e in soc['charge_audit']['fifo_events'])
    assert len(groups)==2 and min(groups.values())==8
    save('charge',(dict(rank=r,arrive=a,first=s,last=e,n=count) for (r,a,s,e),count in sorted(groups.items())))

if __name__=='__main__':
    if not __debug__: raise RuntimeError('请开启 Python 断言')
    metrics=checks()
    orders=demand(metrics)
    compare(metrics)
    paths(metrics[HIGH,300],orders)
    save('sources',(dict(input_file=p,sha256=h) for p,h in sorted(SOURCES.items())))
    print(len(SOURCES),'source files checked')
