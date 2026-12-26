"""论文备用图。运行 python -B 脚本/figures.py，追加 01 02 等编号可单独重画。"""
from style import *
import ast

def space():
    f=fig(76)
    src=data('space')
    for i,(k,s,ticks,colors) in enumerate([
        ('workpoints','取放作业点密度',[0,1,2,3],[HOT[0],HOT[2],HOT[3],HOT[5]]),
        ('steps','车辆移动到达次数',[0,2000,4000,6000],HOT)]):
        x=10+73*i
        panel(f,x,71.8,'ab'[i],s+'（坐标单位 m）')
        a=ax(f,x,25,61,61*2/3,None)
        z=np.array([r[k] for r in src]).reshape(20,30)
        cm=ListedColormap(colors) if i==0 else LinearSegmentedColormap.from_list('steps',colors)
        norm=BoundaryNorm(np.arange(-.5,4),4) if i==0 else mpl.colors.Normalize(0,np.ceil(z.max()/100)*100)
        mesh=a.pcolormesh(np.arange(31)*10,np.arange(21)*10,z,shading='flat',cmap=cm,norm=norm,linewidth=0,antialiased=False)
        mesh.set_edgecolor('face')
        mesh.set_linewidth(.15)
        a.set(xlim=(0,300),ylim=(200,0),xticks=[0,100,200,300],yticks=[0,100,200])
        a.spines[['top','right']].set_visible(True)
        a.tick_params(labelsize=8)
        bar=ax(f,x+3,12,56,2.5,None)
        cb=f.colorbar(mesh,cax=bar,orientation='horizontal',ticks=ticks)
        cb.solids.set_rasterized(False)
        cb.solids.set_edgecolor('face')
        cb.outline.set_linewidth(.35);bar.tick_params(labelsize=8,pad=1.5,length=1.8)
        note(f,x+31,2.6,['作业点数 / 个','移动步数 / 步'][i],ha='center',fs=8.3)
    export(f,'F01_space')

def demand():
    f=fig(77)
    rows=data('demand')
    for i,c in enumerate(CASES[:3]):
        a=ax(f,21,52-20*i,123,15.4)
        band(a)
        q=[r for r in rows if r['case']==c]
        a.bar([r['minute']-.5 for r in q],[r['orders'] for r in q],width=.83,color=BLUE,lw=0,zorder=2)
        a.set(ylim=(0,140),yticks=[0,60,120])
        if i<2:a.tick_params(labelbottom=False,length=0,axis='x')
        else:a.set_xlabel('仿真时间 / min')
        note(f,5.8,61.5-20*i,str(LEVELS[i]),weight='bold',ha='center')
        note(f,5.8,57.4-20*i,'笼/h',fs=7.8,ha='center')
    note(f,1,72.7,'目标',fs=8.1)
    for t,x in [('预热',28.7),('计量窗内每分钟到单数 / 单',82.5),('收尾',136.3)]:note(f,x,72.7,t,ha='center',fs=8.4)
    export(f,'F02_arrival')

def phase():
    f=fig(58);a=ax(f,21,13,123,33,'x');r=data('phase')
    y=np.array([2,1,0]);left=np.zeros(3);items=[]
    for k,s,c,edge,h in [('dispatch','等待出发',INK,'none',''),('empty','空驶',MID,BLUE,'////'),
        ('service','取笼至放毕',BLUE,'none',''),('slack','剩余时限',PALE,STEEL,'')]:
        v=np.array([u[k] for u in r])
        a.barh(y,v,left=left,height=.53,facecolor=c,edgecolor=edge,lw=.47,hatch=h)
        items.append(chip(s,c,edge,h))
        for xi,yi,l in zip(v,y,left):
            if xi>20:a.text(l+xi/2,yi,f'{xi:.1f}',ha='center',va='center',fontsize=8.4,color=WHITE if k=='service' else INK)
        left+=v
    for yi,end in zip(y,left):label(a,end,yi,f'{end:.1f}',5,0,ha='left')
    a.set(yticks=y,yticklabels=[s['priority']+'优先级' for s in r],xlabel='自任务发布起的平均时长 / s',
          xlim=(0,250),ylim=(-.53,2.53),xticks=np.arange(0,251,50))
    a.tick_params(axis='y',length=0)
    legend(f,53,items,handlelength=1.6)
    export(f,'F03_deadlines')

def basic():
    f=fig(83)
    info=data('basic')
    style={'move':(BLUE,'行驶',''),'pick':(MID,'取笼','////'),'drop':(RUST,'放笼',''),'park':(PALE,'停放','')}
    a=ax(f,15,12,129,25,'x')
    for j in range(3):
        k='AGV'+str(j+1)
        g=ax(f,14+44*j,47,27,27,None)
        g.set(xlim=(-.4,4.4),ylim=(4.4,-.4),xticks=range(5),yticks=range(5))
        g.grid(color=GRID,ls='-',lw=.5);g.tick_params(labelsize=7.4,pad=2,length=0)
        g.spines[['left','bottom']].set_visible(False)
        note(f,27.5+44*j,79,k,weight='bold',ha='center')
        path=[ast.literal_eval(row[k].rsplit(' ',1)[0]) for row in info]
        actions=[row[k].split()[-1] for row in info[1:]]
        # 以动作结束秒 t 对应 (t-1,t] 的物理动作。来回通过同一边时仅偏置线段。
        for t,(p,q) in enumerate(zip(path,path[1:])):
            if p==q:continue
            p,q=np.array(p,float),np.array(q,float)
            if j==2 and p[1]==q[1]==2:
                offset=.078 if q[0]>p[0] else -.078
                p[1]+=offset;q[1]+=offset
            if j==1 and p[0]==q[0] and (p[0]==2 or min(p[1],q[1])==0):
                offset=.082 if q[1]>p[1] else -.082
                p[0]+=offset;q[0]+=offset
            g.annotate('',q,p,arrowprops=dict(arrowstyle='-|>',lw=.97,color=BLUE,mutation_scale=6.0,
                                               shrinkA=0,shrinkB=0))
        g.plot(*path[0],marker='o',ms=4.7,color=INK,mfc='white',zorder=5)
        g.plot(*path[-1],marker='s',ms=4.1,color=RUST,zorder=5)
        left=0
        for mode,grp in groupby(actions):
            width=len(list(grp));color,_,hatch=style[mode]
            a.barh(2-j,width,left=left,height=.59,color=color,hatch=hatch,
                   edgecolor=INK if hatch else WHITE,linewidth=.45)
            left+=width
    a.set(yticks=[2,1,0],yticklabels=['AGV1','AGV2','AGV3'],xticks=[0,4,8,12,16,20,22,25],
          xlim=(0,25),xlabel='时刻 / s',ylim=(-.52,2.52))
    a.tick_params(axis='y',length=0)
    for x in (12,22):dash(a,x,'x')
    legend(f,41.4,[key('起点',INK,'o','',False),key('终点',RUST,'s','')]+[
        chip(s,c,INK if h else 'none',h) for c,s,h in style.values()],handlelength=1.35,columnspacing=1.5)
    export(f,'F04_basic')

def occupancy():
    f=fig(68);r=data('occupancy')
    z=np.array([v['occupied'] for v in r]).reshape(7,60)
    a=ax(f,16,25,127,33,None)
    a.pcolormesh(np.arange(61),np.arange(8),z,cmap=ListedColormap([BG,BLUE]),
                 edgecolor='white',linewidth=.3,antialiased=True)
    a.set(yticks=np.arange(7)+.5,yticklabels=['−3','−2','−1','0','+1','+2','+3'],xticks=[],
          ylabel='横向偏移 / 格',ylim=(7,0))
    a.add_patch(Rectangle((0,3),60,1,fill=False,color=INK,lw=.65,clip_on=False))
    a.tick_params(axis='y',length=0)
    a.spines[['left','bottom']].set_visible(False)
    b=ax(f,16,12,127,8,None)
    start=0
    for k,grp in groupby(z[3]):
        v=len(list(grp))
        b.barh(.5,v,left=start,height=.77,color=BLUE if k else PALE,edgecolor=WHITE,lw=.35)
        if not k: b.text(start+.5*v,.5,str(v),ha='center',va='center',fontsize=8.3)
        start+=v
    b.set(xlim=(0,60),ylim=(0,1),yticks=[.5],yticklabels=['中心格'],xticks=range(0,61,10),
          xticklabels=range(r[0]['t']-1,r[-1]['t']+1,10),xlabel='仿真时刻 / s')
    b.spines['left'].set_visible(False);b.tick_params(axis='y',length=0)
    legend(f,63.3,[chip('已占用',BLUE),chip('邻格空闲',BG,GRID),chip('中心格空闲（标注连续秒数）',PALE,GRID)],handlelength=1.45)
    export(f,'F05_reservation')

def startup():
    f=fig(67)
    rows=data('startup')
    for i,(q,t) in enumerate([('move_steps','初始调位累计步数 / 步'),('pick','已开始取笼的任务数 / 单')]):
        x=[13,87][i];panel(f,x,62,'ab'[i],t)
        a=ax(f,x,20,56,36)
        for method,(c,marker,ls) in zip(['fixed','astar','deep'],[style3[1],style3[2],style3[0]]):
            r=[u for u in rows if u['method']==method and (0<=u['t']-i*60<=25)]
            assert len(r)==26
            a.step(np.arange(26),[u[q] for u in r],where='post',ls=ls,marker=marker,markevery=(2,5),
                   color=c,ms=3.4,mfc=WHITE if method!='deep' else c,lw=1.02)
        a.set(xlim=(0,25.6),xticks=range(0,26,5),xlabel=['仿真时刻 / s','距首批发布的时间 / s'][i])
        a.set_ylim(0,[5800,60][i]);a.set_yticks([0,1500,3000,4500,] if not i else [0,15,30,45,60])
    legend(f,4.0,[key('最短路加等待',*style3[1],False),key('局部时空 A*',*style3[2],False),key('在线方案',*style3[0])])
    export(f,'F06_startup')


def baseline():
    f=fig(66);rows=data('baseline')
    for i,(metric,title) in enumerate([('ontime_pct','全任务按时率 / %'),('window','计量窗完成量 / 笼')]):
        x=[25,88][i]
        panel(f,x,61,'ab'[i],title)
        a=ax(f,x,16,[53,57][i],39,'x')
        a.set(yticks=range(5),yticklabels=labels if i==0 else ['']*5,ylim=(4.55,-.55))
        clean(a)
        a.set_xlim([(51,114),(1350,6960)][i])
        a.set_xticks([[60,70,80,90,100],[2000,3000,4000,5000,6000]][i])
        for j,r in enumerate(rows):
            old,new=(r[k+'_'+metric] for k in ['fixed','deep'])
            a.plot([old,new],[j,j],lw=1.35,color='#97A9B3')
            for value,c,m,side in [(old,RUST,'s',-1),(new,BLUE,'o',1)]:
                a.plot(value,j,m,color=c,mfc=WHITE if side<0 else c,ms=4.4)
                label(a,value,j,f'{value:.1f}' if not i else value,5*side,0,ha=('right' if side<0 else 'left'),c=c)
    legend(f,4,[key('最短路加等待',RUST,'s','',False),key('在线方案',BLUE,'o','')])
    export(f,'F07_baseline')

def methods():
    f=fig(72)
    rows=data('methods')
    modes=['deep','alns','astar','off','noauction','fixed']
    lab=['在线方案','轻量 ALNS','局部时空 A*','关闭 SIPP 回退','取消首选车竞价','最短路加等待']
    cases=['M10_3000','M10_6000','M20_4500']
    a=ax(f,28,11,118,50,None);clean(a)
    a.set(xlim=(0,3),ylim=(6,0),xticks=[],yticks=np.arange(6)+.5,yticklabels=lab)
    a.tick_params(axis='y',pad=6)
    for j,c in enumerate(cases):
        xx=28+118/3*(j+.5)
        note(f,xx,68,c.replace('_',' · '),ha='center',weight='bold')
        note(f,xx-6,63.4,'目标差 / 笼',ha='center',c=MUTED,fs=8)
        note(f,xx+10.5,63.4,'漏单 / 单',ha='center',c=MUTED,fs=8)
        for i,mode in enumerate(modes):
            r,=[r for r in rows if r['case']==c and r['method']==mode]
            success=r['status']=='pass'
            diff=r['window']-int(c[-4:])
            a.add_patch(Rectangle((j,i),1,1,color=PALE if success else (BG if i%2 else WHITE),ec=WHITE,lw=1))
            a.plot(j+.115,i+.5,'o' if success else 'x',ms=4.4,mew=1,color=BLUE if success else RUST)
            a.text(j+.35,i+.5,fixneg(f'{diff:+d}'),va='center',ha='center',color=INK)
            a.text(j+.77,i+.5,r['tasks']-r['served'],va='center',ha='center',color=INK)
        if j>0:a.axvline(j,color=GRID,lw=.5)
    for y in [0,6]:a.axhline(y,color=MUTED,lw=.7,clip_on=False)
    legend(f,4.4,[key('综合通过',BLUE,'o',''),key('未通过',RUST,'x','')])
    export(f,'F08_methods')

def matrix():
    f=fig(65);rows=data('matrix')
    a=ax(f,27,13,119,41,None)
    clean(a);a.xaxis.tick_top()
    a.set(xticks=np.arange(5)+.5,xticklabels=FLEETS,yticks=np.arange(5)+.5,yticklabels=labels,
          xlim=(0,5),ylim=(5,0))
    a.tick_params(pad=5)
    note(f,2,57.5,'车队规模 / 台',fs=8.4)
    for i,c in enumerate(CASES):
        for j,n in enumerate(FLEETS):
            r,=[r for r in rows if r['case']==c and r['n']==n]
            ok=r['status']=='pass'
            first=n==N[i]
            a.add_patch(Rectangle((j,i),1,1,facecolor=BLUE if first else (PALE if ok else PALE2),
                                  edgecolor='white',linewidth=1.5))
            if not ok:a.plot(j+.18,i+.5,'x',ms=4.1,color=RUST,mew=1.0)
            a.text(j+.52,i+.5,str(r['window']),ha='center',va='center',fontsize=9,
                   weight='bold' if first else 'normal',color=WHITE if first else (INK if ok else RUST))
    legend(f,5.2,[key('未达标',RUST,'x',''),chip('最小通过档',BLUE),chip('其余通过档',PALE,GRID)],handlelength=1.65)
    export(f,'F09_matrix')

def trends():
    f=fig(67);rows=data('matrix')
    for i,(k,s) in enumerate(zip(['window','total_cost','utilization'],['窗内完成量 / 笼','全程成本 / 元','车队利用率 / %'])):
        x=[10.5,61,109][i];panel(f,x,62,'abc'[i],s)
        a=ax(f,x,20,36.3,36)
        a.set(xticks=FLEETS,xlim=(76,524),xlabel='车队规模 / 台')
        a.tick_params(axis='x',labelsize=7.8)
        a.set_ylim([(1800,6500),(900,7000),(0,104)][i])
        a.set_yticks([[2000,3000,4500,6000],[1000,3000,5000,7000],[0,25,50,75,100]][i])
        if not i:
            for target in LEVELS:dash(a,target)
        for j,c in enumerate(CASES[:3]):
            q=[r for r in rows if r['case']==c]
            ys=[r[k]*(100 if i==2 else 1) for r in q]
            col,marker,ls=style3[j]
            a.plot(FLEETS,ys,color=col,ls=ls,lw=1)
            for n,y,r in zip(FLEETS,ys,q):
                # 成本和利用率非常接近时保留外圈轮廓
                a.plot(n,y,marker,ms=[5.1,4.4,3.6][j],mec=col,mew=.8,mfc=WHITE if r['status']=='fail' else col)
    legend(f,4,[key(str(l)+' 笼/h',*sty) for l,sty in zip(LEVELS,style3)]+[key('未达标档',INK,'o','',False)],columnspacing=1.25)
    export(f,'F10_fleet')

def capacity():
    f=fig(67);rows=data('capacity')
    a=ax(f,34,13,82,44,'x')
    a.set(xlim=(0,220),ylim=(5.5,-.5),xticks=[0,50,100,150,200],
          yticks=range(6),yticklabels=[r['case'].replace('_',' · ')+'    '+str(r['n']) for r in rows],
          xlabel='必要车秒下界占可用车秒的比例 / %')
    a.tick_params(axis='y',length=0,pad=6)
    for j,r in enumerate(rows):
        frac=r['required']/r['capacity']*100
        a.barh(j,100,height=.45,color=LGRAY)
        a.barh(j,frac-100,left=100,height=.45,color=RUST)
        a.plot(frac,j,'|',color=RUST,ms=9)
        label(a,frac,j,f'{frac:.1f}',4,0,ha='left')
        note(f,143,57-44*(j+.5)/6,f"{r['shortage']:,}",ha='right',fs=8.5)
    dash(a,100,'x',INK)
    note(f,16.5,62.5,'算例',ha='center',fs=8.4);note(f,31.5,62.5,'台数',ha='right',fs=8.4)
    note(f,143,62.5,'缺口 / 车秒',ha='right',fs=8.4)
    legend(f,62.5,[chip('可用',LGRAY),chip('不足',RUST)],x=73,handlelength=1.5)
    export(f,'F11_capacity')

def backlog():
    f=fig(68);r=data('backlog');t=np.arange(len(r))/60
    a=ax(f,15,13,128,45)
    band(a)
    for k,c,s in [('N200',RUST,'-'),('N300',BLUE,'-')]:
        y=np.array([v[k] for v in r])
        a.step(t,y,where='post',lw=.61,color=c,ls=s)
        for j in [4200,4800]:
            a.plot(t[j],y[j],'o' if k=='N300' else 's',color=c,ms=3.2,clip_on=False)
            label(a,t[j],y[j],y[j],-3 if j==4800 else 2,8 if k=='N200' or j==4800 else 12,
                  ha='right' if j==4800 else 'left',c=c,bbox=dict(fc=WHITE,ec='none',pad=.35))
    a.set(ylim=(0,1370),yticks=[0,300,600,900,1200],ylabel='未完成任务数 / 单',xlabel='仿真时间 / min')
    legend(f,63,[key('200 台',RUST,'s'),key('300 台',BLUE,'o'),chip('预热及收尾',BG,GRID)])
    export(f,'F12_backlog')


def obstacles():
    f=fig(60)
    rows=[r for r in data('matrix') if r['n']==200 and r['goal']==4500]
    rows.sort(key=lambda r:r['case'])
    for i,(col,s,lim,ticks) in enumerate([
        ('window','窗内完成量 / 笼',(4498.8,4502.6),[4499,4500,4501,4502]),
        ('max_single_cage','最长单笼耗时 / s',(279,308),[280,290,300]),
        ('distance','总里程 / km',(570,610),[570,580,590,600,610])]):
        x=[11.5,60,108][i];panel(f,x,55.2,'abc'[i],s)
        a=ax(f,x,13,37,36)
        a.set(xticks=[5,10,20],xlim=(1,24),yticks=ticks,ylim=lim,xlabel='障碍率 / %')
        if not i:dash(a,4500)
        for r in rows:
            px=int(r['case'][1:3])
            val=r[col]/1000 if i==2 else int(r[col])
            a.plot(px,val,'o',color=BLUE,zorder=5)
            label(a,px,val,f'{val:.2f}' if i==2 else val,(-3 if px==5 else 3) if i==2 else 0,7,c=BLUE)
    export(f,'F13_obstacles')

def mix():
    f=fig(68);rows=data('mix')
    for i,s in enumerate(['窗内完成量与目标之差 / 笼','全程成本 / 元']):
        x=[10,87][i];panel(f,x,63.2,'ab'[i],s)
        a=ax(f,x,20,56,37)
        a.set(xticks=[0,25,50,75,100],xlim=(-6,106),xlabel='全向车占比 / %')
        a.set_ylim((2100,4500) if i else (-10,6))
        a.set_yticks([2200,2700,3200,3700,4200] if i else [-10,-5,0,5])
        if not i: dash(a,0)
        for j,c in enumerate((CASES[0],CASES[2])):
            q=sorted([r for r in rows if r['case']==c],key=lambda r:r['arg'])
            x0=[r['arg'] for r in q]
            y=[r['total_cost'] if i else r['window']-int(c[-4:]) for r in q]
            color,mark,style=style3[j]
            a.plot(x0,y,color=color,ls=style,lw=1.05)
            for m,n,r in zip(x0,y,q):
                s=r['status']=='pass'
                a.plot(m,n,mark,ms=5.5 if j==0 else 3.6,mfc=color if s else WHITE,mec=color,mew=.94)
                if i and r['arg'] in ((25,75) if j==0 else (50,75)):
                    label(a,m,n,round(n),dy=8 if j else -9,c=color)
    legend(f,4,[key('3000 笼/h，200 台',*style3[0]),key('6000 笼/h，300 台',*style3[1]),
                key('空心为未达标档',INK,'o','',False)],columnspacing=1.2)
    export(f,'F14_mix')

def priority():
    f=fig(66);rows=data('ecdf')
    groups=['高','中','低'];keys=[]
    for i,(metric,s) in enumerate([('finish_count','发布至放笼完成'),('slack_count','放笼完成至截止时刻')]):
        x=[16,87][i];panel(f,x,61,'ab'[i],s)
        a=ax(f,x,19,56,37)
        a.set(xlim=(0,280),ylim=(0,104),xlabel='时间 / s',xticks=range(0,281,70),yticks=[0,25,50,75,100])
        if not i:a.set_ylabel('累计任务占比 / %')
        for j,p in enumerate(groups):
            c,m,ls=style3[j]
            q=[r for r in rows if r['priority']==p]
            n=q[0]['n']
            t=[r['t'] for r in q]+[280]
            y=[100*r[metric]/n for r in q]+[100]
            a.step(t,y,where='post',color=c,ls=ls,lw=1.02,marker=m,ms=3.4,
                   mfc=WHITE,markevery=[k for k in range(j*10+8,len(t),48) if .5<y[k]<99.9])
            if not i:keys.append(key(f'{p}优先级（{n} 单）',c,m,ls,False))
    legend(f,3.6,keys,columnspacing=1.2)
    export(f,'F15_priority')

def vehicles():
    f=fig(68);rows=data('fleet')
    a=ax(f,13,20,55,37)
    panel(f,13,63,'a','单车任务量与行驶里程')
    a.set(xticks=range(10,41,10),yticks=[1,1.5,2,2.5,3,3.5],xlim=(5,41),ylim=(.8,3.55),
          xlabel='完成任务数 / 单',ylabel='行驶里程 / km')
    b=ax(f,88,20,56,37)
    panel(f,88,63,'b','单车作业时间占比')
    b.set(yticks=[0,25,50,75,100],xticks=[20,40,60,80,100],xlim=(20,100),ylim=(0,104),
          xlabel='作业时间占比 / %',ylabel='累计车辆占比 / %')
    keys=[]
    for j,k in enumerate(['全向','差速']):
        c,m,ls=style3[j]
        q=[r for r in rows if r['kind']==k]
        n=len(q)
        a.scatter([u['jobs'] for u in q],[u['meters']/1000 for u in q],s=10.5,marker=m,
                  facecolors='none',edgecolors=c,lw=.58,alpha=.82)
        v=sorted(r['active_s']/48 for r in q)
        assert 20<=min(v)<=max(v)<=100
        b.step([20]+v+[100],np.r_[0,np.arange(1,n+1)*100/n,100],ls=ls,color=c)
        keys.append(key(f'{k}车（{n} 台）',c,m,ls,False))
    legend(f,4,keys)
    export(f,'F16_vehicles')

def timing():
    f=fig(70);rows=data('performance')
    for i,(k,s,limits,ticks) in enumerate([
        ('solve_s','总求解 / s',(14.7,17.8),[15,16,17]),
        ('sipp_s','SIPP / s',(3.1,5.9),[3.5,4.5,5.5]),
        ('peak_ms','整单峰值 / ms',(15,34),[16,20,24,28,32])]):
        x=[9,59,108][i];panel(f,x,65,'abc'[i],s)
        a=ax(f,x,21,38,38)
        a.set(xticks=[0,1,2],xticklabels=['原版','deep','联合'],xlim=(-.38,2.4),ylim=limits,yticks=ticks)
        a.tick_params(axis='x',length=0,pad=4)
        vv=[]
        for t in [1,2,3]:
            v=[next(r[k] for r in rows if r['trial']==t and r['method']==mode) for mode in MODES]
            vv.append(v)
        for j,(method,y) in enumerate(zip(MODES,np.array(vv).T)):
            pos=j+np.array([-.155,0,.155])
            a.hlines(median(y),j-.24,j+.24,color=INK,lw=.96,zorder=1)
            for xx,yy,(c,m,ls) in zip(pos,y,style3):a.plot(xx,yy,m,ms=4,mec=c,mfc='white')
            md=median(y)
            label(a,j,max(y),f'{md:.2f}',dy=8,c=INK,fs=8.3)
    legend(f,5,[key('第'+str(i+1)+'轮',c,m,'',False) for i,(c,m,ls) in enumerate(style3)]+[
        key('中位数',INK)],columnspacing=1.35,handlelength=1.45)
    export(f,'F17_timing')

def stages():
    f=fig(63);rows=data('stages')
    q=['loaded','return','empty','other']
    y=np.arange(4)[::-1]
    a=ax(f,15,13,52,39,'x')
    panel(f,15,58,'a','SIPP 调用次数 / 次')
    a.set(xlim=(0,2200),xticks=[0,500,1000,1500,2000],yticks=y,
          yticklabels=['载货','回程','空驶','其他'],ylim=(-.5,3.5))
    b=ax(f,85,13,58,39,'x');panel(f,85,58,'b','SIPP 累计耗时中位数 / s')
    b.set(xlim=(0,3.15),ylim=(-.5,3.5),yticks=y,yticklabels=['载货','回程','空驶','其他'],xticks=[0,1,2,3])
    a.tick_params(axis='y',length=0);b.tick_params(axis='y',length=0)
    for idx,k in enumerate(q):
        part=[r for r in rows if r['stage']==k]
        n,=set(r['calls'] for r in part)
        a.barh(y[idx],n,.43,color=BLUE)
        label(a,n,y[idx],n,4,0,ha='left')
        for j,m in enumerate(MODES[:2]):
            yy=y[idx]+.16-.32*j
            t=median(r['seconds'] for r in part if r['method']==m)
            b.barh(yy,t,.245,color=[STEEL,BLUE][j])
            label(b,t,yy,f'{t:.3f}',4,0,ha='left',fs=7.9)
    note(f,40,3.3,'原版与 deep 调用次数相同',ha='center',fs=8.2)
    legend(f,3.3,[chip('原版',STEEL),chip('deep',BLUE)],x=111,handlelength=1.5)
    export(f,'F18_stages')


def realtime():
    f=fig(79);rows=data('matrix')
    for j,c in enumerate(CASES):
        x=11+27.5*j
        note(f,x+11.8,75,labels[j],ha='center',weight='bold',fs=8.4)
        q=[r for r in rows if r['case']==c]
        for i in [0,1]:
            a=ax(f,x,[46,20][i],23.6,23)
            a.set_xlim(65,535);a.set_xticks([100,300,500])
            if not i:
                a.set_ylim(0,105);a.set_yticks([0,50,100])
                dash(a,100)
                a.tick_params(axis='x',labelbottom=False)
                for k,style in [('task_step_total_max_ms',style3[0]),('attempt_max_ms',style3[1])]:
                    a.plot(FLEETS,[u[k] for u in q],color=style[0],marker=style[1],ls=style[2],ms=3.2,lw=.95)
            else:
                a.set_ylim(0,16);a.set_yticks([0,8,16])
                a.plot(FLEETS,[u['adjacent_s'] for u in q],color=TEAL,marker='^',lw=.95,ms=3.45)
            a.tick_params(labelsize=7.9)
            if j:a.tick_params(labelleft=False)
    note(f,78,9.8,'车队规模 / 台',ha='center')
    legend(f,3.7,[key('单任务累计峰值 / ms',*style3[0]),key('单车尝试峰值 / ms',*style3[1]),
                  key('相邻两段耗时和上界 / s',TEAL,'^')],columnspacing=1.25,handlelength=1.65)
    export(f,'F19_realtime')

def stress():
    f=fig(77)
    info=data('stress')
    names={'combined':'复合','mirror':'镜像','shuffle':'重排'}
    for j,(suite,title) in enumerate(zip(['std9','dyn1','dyn2'],['标准压力组','已知扰动组','新增扰动组'])):
        x=1+49*j
        rows=[r for r in info if r['suite']==suite]
        panel(f,x+2,72,'abc'[j],title)
        q=ax(f,x+1,11,46,51,None);q.axis('off')
        q.set(xlim=(0,46),ylim=(9,0))
        for px,head in zip([6,17,29,40],['地图','操作' if not j else '种子','deep','联合']):
            note(f,x+1+px,65.5,head,c=MUTED,ha='center',fs=8.1)
        for i,row in enumerate(rows):
            yy=i+.5
            q.text(6,yy,row['case'][:3],ha='center',va='center',fontsize=8)
            q.text(17,yy,names[row['variant']] if not j else row['seed'],ha='center',va='center',fontsize=8)
            for px,side in zip([29,40],['deep','dh']):
                v=row[side+'_win']-4500
                assert (v>=0)==(row[side+'_pass']=='True')
                q.add_patch(Rectangle((px-5,i+.045),10,.91,fc=PALE2 if v<0 else (PALE if v>0 else BG),ec='none'))
                q.text(px,yy,fixneg(f'{v:+d}') if v else '0',ha='center',va='center',
                       color=RUST if v<0 else (BLUE if v>0 else MUTED),fontsize=8.6)
        q.axhline(0,color=MUTED,lw=.74,clip_on=False);q.axhline(len(rows),color=MUTED,lw=.5,clip_on=False)
        if j:
            q.text(12,7,'通过组数',ha='center',va='center',fontsize=8.2)
            for px,side in zip([29,40],['deep','dh']):
                q.text(px,7,str(sum(r[side+'_pass']=='True' for r in rows))+'/6',ha='center',va='center',weight='bold')
    legend(f,4.6,[chip('低于目标',PALE2),chip('恰好达标',BG,GRID),chip('超过目标',PALE)],handlelength=1.5)
    export(f,'F20_stress')

def charge():
    f=fig(58);r=sorted(data('charge'),key=lambda v:v['rank'])
    a=ax(f,17,12,126,31,'x')
    a.set(xlim=(0,3100),ylim=(-.5,1.6),yticks=[1,0],yticklabels=['首车','次车'],
          xticks=range(0,3001,500),xlabel='到达充电区后的时刻 / s')
    a.tick_params(axis='y',length=0)
    for j,row in enumerate(r):
        left,right=row['first'],row['last']
        assert row['arrive']==0
        if j:
            a.barh(0,left,height=.4,color=PALE,edgecolor=MUTED,lw=.5,hatch='///')
            a.text(left/2,0,f'{left} s',ha='center',va='center',bbox=dict(fc=PALE,ec='none',pad=2),fontsize=8.4)
        a.barh(1-j,right-left,left=left,height=.4,color=BLUE)
        a.text((left+right)/2,1-j,f'{left}–{right} s',color=WHITE,ha='center',va='center')
    a.axvline(r[0]['last'],color=MUTED,lw=.7,ls='--')
    a.annotate('首车结束后 2 s，次车开始充电',xy=(r[0]['last'],1),xytext=(2350,1.12),
               ha='center',va='center',fontsize=8.2,arrowprops=dict(arrowstyle='->',color=MUTED,lw=.77))
    legend(f,52,[chip('到达至开始充电（含进站）',PALE,MUTED,'///'),chip('充电记录区间',BLUE)])
    export(f,'F21_charge')

def practice():
    f=fig(64);rows=data('practice')
    for j,(head,sel) in enumerate([('按练习回合分组',rows[:5]),('按任务优先级分组',rows[5:8])]):
        x=[13,88][j];panel(f,x,59,'ab'[j],head)
        a=ax(f,x,13,56,39,'x')
        assert sum(r['tasks'] for r in sel)==5000 and sum(r['missed'] for r in sel)==320
        a.set(xticks=[0,5,10,15,20],xlim=(0,20),ylim=(len(sel)-.5,-.5),yticks=range(len(sel)),
              yticklabels=[r['group'] if not j else '等级 '+r['group'][-1] for r in sel],xlabel='漏单率 / %')
        a.tick_params(axis='y',length=0)
        overall=100*sum(r['missed'] for r in sel)/sum(r['tasks'] for r in sel)
        dash(a,overall,'x',STEEL)
        for k,r in enumerate(sel):
            n=r['miss_pct']
            a.hlines(k,0,n,color=MID,lw=1.5)
            a.plot(n,k,'o',ms=4.5,color=BLUE)
            label(a,n,k,f"{n:.1f}  ({r['missed']}/{r['tasks']})", -5 if n>11 else 5, 0 if n<11 else -8,
                  ha='right' if n>11 else 'left',fs=8.0,bbox=dict(fc=WHITE,ec='none',pad=.2))
    export(f,'F22_practice')

ALL=[space,demand,phase,basic,occupancy,startup,baseline,methods,matrix,trends,capacity,backlog,
     obstacles,mix,priority,vehicles,timing,stages,realtime,stress,charge,practice]
if __name__=='__main__':
    ids=[int(v) for v in sys.argv[1:] if v.isdigit()]
    for number,fn in enumerate(ALL,1):
        if not ids or number in ids:fn()
