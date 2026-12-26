"""从单图矢量输出生成带目录的 A4 图册及 GitHub 选图页。"""
from pathlib import Path
import io, csv
import fitz
from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import A4
from reportlab.lib.colors import HexColor
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from catalog import items,groups
root=Path(__file__).resolve().parents[1]
cache=root/'.cache'
for k,f in [('C','msyh.ttc'),('B','msyhbd.ttc')]:
    pdfmetrics.registerFont(TTFont(k,'C:/Windows/Fonts/'+f,subfontIndex=0))
ink='#192E3A';blue='#175679';muted='#526874';rule='#B6C6CC'
def text(c,x,y,s,size=9,font='C',color=ink,align='left'):
    c.setFillColor(HexColor(color));c.setFont(font,size)
    w=pdfmetrics.stringWidth(s,font,size)/mm
    lo=x-(w if align=='right' else w/2 if align=='center' else 0)
    assert lo>=12 and lo+w<=198,(s,lo,w)
    c.drawString(lo*mm,A4[1]-y*mm,s)

def paragraph(c,x,y,line,width=158,sz=9.4,leading=5.6):
    cuts=[]
    while line:
        n=1
        while n<len(line) and pdfmetrics.stringWidth(line[:n+1],'C',sz)<=width*mm:n+=1
        if n<len(line):
            if line[n] in '），。；、）%)]':n-=1
            while n>1 and (line[n-1] in '（(' or (line[n-1].isascii() and line[n].isascii() and line[n-1]!=' ' and line[n]!=' ')):n-=1
        cuts.append(line[:n].strip());line=line[n:].strip()
    assert len(cuts)<=3,cuts
    for j,s in enumerate(cuts):text(c,x,y+j*leading,s,sz,color=muted)

def line(c,y,clr=rule,weight=.5):
    c.setStrokeColor(HexColor(clr));c.setLineWidth(weight)
    c.line(22*mm,A4[1]-y*mm,188*mm,A4[1]-y*mm)

def filename(i):
    return 'F%02d_%s'%(i+1,items[i][0])

def create():
    buf=io.BytesIO();c=canvas.Canvas(buf,pagesize=A4,pageCompression=1,invariant=1)
    c.setTitle('转笼中心多 AGV 在线调度 · 论文插图选编')
    text(c,22,18,'顺丰杯    /    赛题 1.3',10,'B',blue)
    text(c,188,18,'插图目录      01 / 12',9,'C',muted,'right')
    line(c,22)
    text(c,22,36,'转笼中心多 AGV 在线调度',20,'B')
    text(c,22,46,'论文插图选编',12.5,'B',blue)
    text(c,188,46,'点击图名跳转至对应页面',9,'C',muted,'right')
    headings=[(22,'编号'),(40,'图题'),(151,'建议位置'),(183,'页')]
    for x,s in headings:text(c,x,57,s,8.7,'B',muted)
    line(c,60,ink,.7)
    for i,(_,sec,name,_,_) in enumerate(items):
        y=66+i*8.4
        text(c,22,y,f'F{i+1:02}',9.2,'B',blue)
        text(c,40,y,name,9.6)
        text(c,151,y,sec,8.9,'C',muted)
        text(c,186,y,f'{i//2+2:02}',9.2,'C',ink,'right')
        if i%2==1:line(c,y+3.1,rule,.39)
    text(c,22,255,'读图口径',9.7,'B',blue)
    paragraph(c,22,262,'目标强度的单位为笼/小时，M05、M10、M20 分别表示障碍率 5%、10%、20% 的地图。高负载指 M10 的 6000 笼/小时场景。计量窗按 600 秒后至 4200 秒内的放笼完成量统计。',166)
    text(c,22,284,'图片按 148 mm 宽度排印。编号仅供选图，正式图序随文章调整。',8.6,'C',muted)
    c.showPage()
    for j,g in enumerate(groups):
        text(c,22,15,g,13,'B')
        text(c,188,15,f'返回目录       {j+2:02} / 12',8.8,'C',blue,'right')
        line(c,19,ink,.68)
        for k in (0,1):
            i=j*2+k
            _,sec,name,body,table=items[i]
            y=23+127*k
            text(c,26,y+91,'F%02d'%(i+1),10.1,'B',blue)
            text(c,40,y+91,name,10.4,'B')
            paragraph(c,26,y+98,body)
            text(c,26,y+118,'建议位置    '+sec,8.6,'C',muted)
            text(c,184,y+118,'数据表    '+table+'.csv',8.6,'C',muted,'right')
        line(c,146)
        line(c,276)
        text(c,22,284,'多 AGV 在线调度与效率优化',8.7,'C',muted)
        text(c,188,284,'论文插图选编',8.7,'C',muted,'right')
        c.showPage()
    c.save()
    doc=fitz.open(stream=buf.getvalue(),filetype='pdf')
    def rect(x,y,w,h):return fitz.Rect(x*mm,y*mm,(x+w)*mm,(y+h)*mm)
    for i in range(len(items)):
        p=i//2+1
        with fitz.open(cache/(filename(i)+'.pdf')) as single:
            h=single[0].rect.height/mm
            assert h<85
            doc[p].show_pdf_page(rect(31,23+(i%2)*127+(85-h)/2,148,h),single,0)
        doc[0].insert_link({'kind':fitz.LINK_GOTO,'from':rect(21,60.8+i*8.4,168,8.3),'page':p,'to':fitz.Point(0,0)})
        if i%2==0:
            doc[p].insert_link({'kind':fitz.LINK_GOTO,'from':rect(147,7,42,11),'page':0,'to':fitz.Point(0,0)})
    doc.set_toc([[1,'插图目录',1]]+[[1,s,j+2] for j,s in enumerate(groups)])
    doc.set_metadata({'title':'转笼中心多 AGV 在线调度 · 论文插图选编','subject':'正式输入、路线对照、串行计时与扰动分析'})
    doc.save(root/'论文插图选编.pdf',garbage=4,deflate=True)
    doc.close()

def guide():
    pre='''# 多 AGV 在线调度论文插图库

[打开 12 页图册](论文插图选编.pdf) · [矢量图](SVG/) · [600 DPI 位图](PNG/) · [绘图数据](数据/) · [生成脚本](脚本/)

22 张图均按 148 mm 宽度设计，图号只用于挑选。Word 优先插入 SVG，字体已转为轮廓。打印或兼容旧版软件可选 PNG。独立图片省去总标题和脚注，正式排版时在图下添加题注。图册提供标题、统计口径和适用章节。

## 版面有限时的选法

| 正文要回答的问题 | 建议图片 | 使用提示 |
|---|---|---|
| 比固定最短路加等待好多少 | F07 | 五组相同输入的对照。不要把这项差异归于 SIPP 加速。 |
| 为什么推荐 300 台 | F10、F12 | 保留规模曲线，配一张实际积压过程图。F09 和 F11 可用于附录。 |
| 改变车型配比能否降低成本 | F14 | 替换只对照两种配比的旧图，并注明来自第二轮辅助试验。 |
| 计算改动是否有效 | F17、F18 | 版面紧张时保留 F17。三轮原始点和中位数同时展示。 |
| 何时会失效 | F20 或 F22 | 扰动与练习分开解释，不外推为正式输入的通过概率。 |

![同输入基准对照](SVG/F07_baseline.svg)

![高负载逐秒积压](SVG/F12_backlog.svg)

## 逐图索引

| 编号 | 建议位置 | 建议图题 | 下载 | 数据 |
|---|---|---|---|---|
'''
    for i,(_,sec,name,body,table) in enumerate(items):
        code=filename(i)
        pre+=f'| F{i+1:02} | {sec} | {name} | [SVG](SVG/{code}.svg) · [PNG](PNG/{code}.png) | [{table}](数据/{table}.csv) |\n'
    pre+='''
## 数据来源与解释

- 正式档位采用 deep 全量验收。五个算例各测五档车数，19 档达标，25 档均复核了与原定版相同的计划和轨迹摘要。F09 深色表示给定档位内的最小通过数。F11 的下界来自必要车秒核验。
- F01、F03、F05、F12、F15、F16 由正式验收的订单、计划及轨迹汇总。F05 选择通行频繁的格，按分钟统计中心格从空闲变为占用的次数，同次数按周边占用量选择。它是最终轨迹切片，并不表示某一次搜索的内部预约表。F04 为基础题程序重算的 0 至 25 秒，F06 为正式数据两段独立时间窗。
- F07、F08 复用前两轮的同输入对照。F08 的 off 对应关闭常规 SIPP 回退。F14 使用第一轮组合缓存版的车型敏感性试验，保持车号、位置、朝向和电量不变。与官方原配比直接对应的只有 75% 组。
- F17、F18 用同机串行的三轮计时。原版是 bf376d2，deep 是缓存与 SIPP 实现优化，联合候选另有回程改派和动态合批。逐轮计算相对原版的降幅后再取中位数，求解时间下降 10.32%。如果直接用两组时间的中位数计算，降幅为 10.29%。F19 为三进程验收记录。F20 正负号为相对目标的差，联合候选在扰动中有改善，也有退化，未纳入 deep 默认策略。
- F21 是混合电量专项，F22 是既有在线练习诊断。CSV 只保留绘图所需的统计字段。[来源摘要](数据/sources.csv) 记录本地输入的相对位置与 SHA-256。公开插图库不含逐车原始轨迹、逐单原始任务或原始地图文件。

## 复现

从本目录运行。现成图可直接取用。使用 Python 3.13、NumPy 2.5.4、Matplotlib 3.11.2，制册另需 ReportLab 与 PyMuPDF。原图使用 Windows 微软雅黑和 Arial。脚本支持常见替代中文字体，使用其他字体后应复核字宽。制册默认读取 Windows 字体。

~~~powershell
python -m pip install -r 脚本/requirements.txt
python -B 脚本/figures.py
python -B 脚本/book.py
python -B 脚本/check.py
~~~

单独重画可用 `python -B 脚本/figures.py 07 12`。追加 `--preview` 仅在 .cache 写预览。制册前需完整生成全部单图。复画依赖本目录的 CSV，无需下载原始实验轨迹或重新求解。只有具备完整本地实验归档时，才可先运行 `python -B 脚本/extract.py` 从原始记录重建 CSV。该脚本核对原始指纹和关键统计，保留未通过组，不改求解器或归档。
'''
    (root/'README.md').write_text(pre,encoding='utf8',newline='\n')

if __name__=='__main__':
    create()
    guide()
