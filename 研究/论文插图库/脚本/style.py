"""所有候选图使用 148 mm 版宽。坐标轴和图例均按实际印刷尺寸排布。"""
from pathlib import Path
import csv, os, sys
ROOT=Path(__file__).resolve().parents[1]
CACHE=ROOT/'.cache'
for p in [CACHE, ROOT/'PNG',ROOT/'SVG']:p.mkdir(exist_ok=True)
os.environ['MPLCONFIGDIR']=str(CACHE/'mpl')
import numpy as np
import matplotlib as mpl
mpl.use('Agg')
from matplotlib import pyplot as plt
from matplotlib import font_manager as fm
from matplotlib.lines import Line2D
from matplotlib.patches import Patch, Rectangle
from matplotlib.colors import LinearSegmentedColormap,ListedColormap,BoundaryNorm
from matplotlib.ticker import MaxNLocator,FuncFormatter
from matplotlib.text import Text
from itertools import groupby
from collections import Counter
from statistics import median

M=25.4
W=148
INK='#182A35'
MUTED='#52616B'
STEEL='#76858E'
BLUE='#16577D'
TEAL='#167269'
RUST='#A54A23'
PALE='#E8F0F4'
PALE2='#F9EDE4'
GRID='#CFD8DD'
BG='#F3F5F6'
LGRAY='#D6DEE2'
MID='#84A8BA'
WHITE='#FFFFFF'
HOT=['#f6f8f9','#dae8ed','#a5c5d2','#5892aa','#235f80','#11324e']
CASES=['M10_3000','M10_4500','M10_6000','M05_4500','M20_4500']
N=[200,200,300,200,200]
LEVELS=[3000,4500,6000]
MODES=['baseline','deep','deep_hybrid']
FLEETS=np.arange(100,501,100)
labels=['M10 · 3000','M10 · 4500','M10 · 6000','M05 · 4500','M20 · 4500']
style3=[(BLUE,'o','-'),(RUST,'s','--'),(TEAL,'^','-.')]
def firstfont(names):
    available={f.name for f in fm.fontManager.ttflist}
    return next(x for x in names if x in available)
CJK=firstfont(['Microsoft YaHei','Noto Sans CJK SC','SimHei','PingFang SC','Source Han Sans SC'])
LATIN=firstfont(['Arial','Liberation Sans','DejaVu Sans'])
mpl.rcParams.update({
    'font.family':[LATIN,CJK], 'font.size':8.7,'axes.labelsize':8.7,
    'font.weight':'normal','axes.linewidth':.6,'axes.edgecolor':MUTED,
    'xtick.labelsize':8.3,'ytick.labelsize':8.3,'text.color':INK,'axes.labelcolor':INK,
    'axes.spines.top':False,'axes.spines.right':False,'axes.axisbelow':True,
    'axes.unicode_minus':True,'xtick.color':INK,'ytick.color':INK,
    'xtick.major.size':2.5,'ytick.major.size':2.5,'xtick.major.pad':3,'ytick.major.pad':3,
    'xtick.major.width':.55,'ytick.major.width':.55,
    'grid.color':GRID,'grid.linewidth':.48,'axes.labelpad':4,
    'lines.linewidth':1.12,'lines.markersize':4.3,'lines.markeredgewidth':.8,
    'legend.fontsize':8.3,'legend.frameon':False,'legend.handletextpad':.55,
    'legend.columnspacing':1.7,'legend.handlelength':2.15,
    'pdf.fonttype':42,'pdf.compression':9,'svg.fonttype':'path',
    'svg.hashsalt':'agv-paper-v1','figure.facecolor':WHITE,'axes.facecolor':WHITE,
    'figure.dpi':160,'savefig.facecolor':WHITE,'hatch.linewidth':.43,
    'path.simplify':False,'mathtext.fontset':'stixsans'
})
def convert(s):
    try:return int(s)
    except ValueError:
        try:return float(s)
        except ValueError:return s

def data(name):
    with (ROOT/'数据'/(name+'.csv')).open(encoding='utf-8-sig',newline='') as stream:
        return [{k:convert(v) for k,v in r.items()} for r in csv.DictReader(stream)]

def fig(h=70):
    f=plt.figure(figsize=(W/M,h/M))
    f.H=h
    return f

def ax(f,x,y,w,h,grid='y'):
    a=f.add_axes([x/W,y/f.H,w/W,h/f.H])
    if grid: a.grid(axis=grid)
    return a

def note(f,x,y,s,c=INK,fs=8.6,ha='left',weight='normal',**kw):
    return f.text(x/W,y/f.H,s,va='center',ha=ha,fontsize=fs,color=c,weight=weight,**kw)

def panel(f,x,y,letter,s):
    note(f,x,y,'('+letter+')',fs=9.1,weight='bold')
    note(f,x+6,y,s,fs=8.8)

def legend(f,y,items,x=W/2,**opts):
    return f.legend(handles=items,loc='center',bbox_to_anchor=(x/W,y/f.H),
                    ncol=len(items),borderaxespad=0,borderpad=0,**opts)
def key(s,c,m='',ls='-',fill=True,**kw):
    return Line2D([],[],label=s,color=c,marker=m,ls=ls,mfc=c if fill else WHITE,mec=c,**kw)
def chip(s,c,edge='none',hatch=''):
    return Patch(label=s,facecolor=c,edgecolor=edge,hatch=hatch,lw=.55)
def dash(a,z,dim='y',c=MUTED):
    return (a.axhline if dim=='y' else a.axvline)(z,ls=(0,(4,2)),color=c,lw=.76,zorder=1)
def label(a,x,y,s,dx=0,dy=5,ha='center',c=INK,fs=8.0,**kw):
    a.annotate(str(s),(x,y),xytext=(dx,dy),textcoords='offset points',ha=ha,va='center',
               color=c,fontsize=fs,**kw)
def clean(a):
    a.spines[['top','right','left','bottom']].set_visible(False)
    a.tick_params(axis='both',length=0)
def band(a):
    for x,y in [(0,10),(70,80)]:a.axvspan(x,y,color=BG,zorder=-5,lw=0)
    for x in (10,70):dash(a,x,'x',STEEL)
    a.set_xlim(0,80);a.set_xticks(np.arange(0,81,10))
def fixneg(n):
    return str(n).replace('-','−')
def export(f,name):
    f.canvas.draw()
    w,h=f.bbox.width,f.bbox.height
    for t in f.findobj(Text):
        if not t.get_text() or not t.get_visible(): continue
        bb=t.get_window_extent(f.canvas.get_renderer())
        if bb.x0<0 or bb.y0<0 or bb.x1>w or bb.y1>h:print('EDGE',name,t.get_text(),[round(v,2) for v in bb.extents])
    f.savefig(CACHE/(name+'.png'),dpi=159)
    if '--preview' not in sys.argv:
        vector=ROOT/'SVG'/(name+'.svg')
        f.savefig(vector,metadata={'Date':None})
        # Matplotlib 路径行常带空格，统一为 LF 便于跨系统复核。
        lines=vector.read_text(encoding='utf8').splitlines()
        vector.write_text(''.join(s.rstrip()+'\n' for s in lines),encoding='utf8',newline='\n')
        f.savefig(CACHE/(name+'.pdf'),metadata={'CreationDate':None})
        f.savefig(ROOT/'PNG'/(name+'.png'),dpi=600,pil_kwargs={'compress_level':9})
    plt.close(f)
    print(name,flush=True)
