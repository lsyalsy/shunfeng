"""离线检查绘图数据、输出尺寸、字形嵌入、图册页码和链接。"""
import csv, re
from statistics import median
from pathlib import Path
import xml.etree.ElementTree as ET
from PIL import Image
import fitz
from catalog import items

root=Path(__file__).resolve().parents[1]
def data(table):
    with (root/'数据'/(table+'.csv')).open(encoding='utf-8-sig',newline='') as f:
        return list(csv.DictReader(f))

if not __debug__:
    raise RuntimeError('请打开 Python 断言')
matrix=data('matrix')
assert len(matrix)==25 and sum(r['status']=='pass' for r in matrix)==19
for row in matrix:
    assert abs(int(row['goal'])-int(row['case'][-4:]))==0
    if row['status']=='pass':assert row['served']==row['tasks'] and int(row['window'])>=int(row['goal'])
assert sum(int(v['steps']) for v in data('space'))==sum(int(v['meters']) for v in data('fleet'))==755462
assert sum(int(v['jobs']) for v in data('fleet'))==sum(int(v['count']) for v in data('phase'))==6695
assert len(data('backlog'))==4801
for t,pair in [(600,[36,36]),(4200,[1045,33]),(4800,[939,0])]:
    assert [int(data('backlog')[t][k]) for k in ('N200','N300')]==pair
for p in ['高','中','低']:
    vs=[v for v in data('ecdf') if v['priority']==p]
    assert vs[-1]['finish_count']==vs[-1]['slack_count']==vs[-1]['n']
    for key in ['finish_count','slack_count']:
        assert all(int(a[key])<=int(b[key]) for a,b in zip(vs,vs[1:]))
for name,paired,group in [('solve_s',10.32,10.29),('sipp_s',32.15,32.15),('peak_ms',36.20,36.20)]:
    a,b=[{int(v['trial']):float(v[name]) for v in data('performance') if v['method']==m} for m in ('baseline','deep')]
    assert a.keys()==b.keys()=={1,2,3}
    assert round(median(100*(1-b[t]/a[t]) for t in a),2)==paired
    assert round(100*(1-median(b.values())/median(a.values())),2)==group
for layout,n in [('std9',9),('dyn1',6),('dyn2',6)]:
    assert len([v for v in data('stress') if v['suite']==layout])==n
doc=fitz.open(root/'论文插图选编.pdf')
assert len(doc)==12 and len(doc.get_toc())==12
links=doc[0].get_links()
assert [l['page'] for l in links]==[i//2+1 for i in range(22)]
assert len(list((root/'SVG').glob('*.svg')))==len(list((root/'PNG').glob('*.png')))==len(items)==22
for i,(slug,sec,title,body,src) in enumerate(items):
    path=f'F{i+1:02}_{slug}'
    assert data(src)
    with Image.open(root/'PNG'/(path+'.png')) as im:
        assert abs(im.width-148/25.4*600)<2 and abs(im.info['dpi'][0]-600)<1
        im.verify()
    svg=ET.parse(root/'SVG'/(path+'.svg'))
    assert svg.find('.//{*}path') is not None
    assert svg.find('.//{*}image') is None and svg.find('.//{*}text') is None
    for node in svg.iter():
        assert all(v.startswith('#') for k,v in node.attrib.items() if k.endswith('href'))
    page=doc[1+i//2]
    assert page.get_links()[0]['page']==0
    assert title.replace(' ','') in ''.join(page.get_text().split()), (path,title)
    assert src+'.csv' in page.get_text()
    assert len(page.get_images())==0
    assert all(font[1]!='n/a' or font[3]=='Helvetica' for font in page.get_fonts(full=True))
for path in re.findall(r'\]\(([^)]+)\)',(root/'README.md').read_text(encoding='utf-8')):
    assert (root/path).exists(),path
print('校验通过。22 张 600 DPI PNG，22 张矢量 SVG，12 页图册，33 个内部链接。')
