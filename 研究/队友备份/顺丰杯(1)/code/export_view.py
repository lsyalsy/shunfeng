# -*- coding: utf-8 -*-
"""
export_view.py —— 生成零依赖的 HTML 回放页面（双击即可打开，无需装任何东西）

用法:  python export_view.py
产出:  viewer.html   —— 左侧地图逐秒播放 AGV 位置，右侧实时指标
"""
from __future__ import annotations

import json
import random

from fast_planner import Grid, Job, build_schedule, evaluate


def build(nx=60, ny=40, obstacle=0.06, n_agv=8, n_task=25, seed=2026):
    rng = random.Random(seed)
    blocked = [(x, y) for x in range(nx) for y in range(ny) if rng.random() < obstacle]
    bset = set(blocked)
    pool = [(x, y) for x in range(nx) for y in range(ny) if (x, y) not in bset]
    rng.shuffle(pool)
    starts = pool[:n_agv]
    jobs = []
    for k in range(n_task):
        p = rng.choice(pool[n_agv:])
        d = rng.choice(pool[n_agv:])
        jobs.append(Job(-1, p, d, deadline=rng.choice([1200, 1800, None]),
                        task_id=f"T{k+1:03d}"))
    grid = Grid(nx, ny, blocked)
    st, served, unserved = build_schedule(grid, jobs, n_agv, starts)
    return nx, ny, blocked, starts, jobs, st, served, unserved


TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>AGV 搬运仿真回放</title>
<style>
  body{margin:0;background:#0e1420;color:#dbe6f5;font:14px/1.5 "Microsoft YaHei",sans-serif}
  .wrap{display:flex;gap:16px;padding:16px}
  canvas{background:#141d2e;border:1px solid #25334d;border-radius:6px}
  .panel{min-width:280px}
  h2{margin:6px 0 12px;font-size:16px;color:#7ec8ff;font-weight:600}
  .row{display:flex;justify-content:space-between;padding:5px 0;border-bottom:1px solid #1d2941}
  .k{color:#8aa0bd}.v{color:#eaf3ff;font-weight:600}
  .bar{height:8px;background:#1d2941;border-radius:4px;overflow:hidden;margin-top:6px}
  .bar>i{display:block;height:100%;background:linear-gradient(90deg,#2f80ed,#56ccf2);width:0%}
  button{background:#1f6feb;color:#fff;border:0;padding:7px 14px;border-radius:5px;cursor:pointer;margin-right:8px}
  button:hover{background:#2f80ed}
  .legend span{display:inline-block;margin-right:12px;font-size:12px;color:#8aa0bd}
  .dot{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:4px;vertical-align:-1px}
</style></head><body>
<div class="wrap">
  <div>
    <canvas id="cv" width="720" height="480"></canvas>
    <div style="margin-top:10px">
      <button id="play">暂停</button>
      <button id="reset">重播</button>
      <span class="legend">
        <span><i class="dot" style="background:#243d5c"></i>障碍</span>
        <span><i class="dot" style="background:#2f80ed"></i>AGV</span>
        <span><i class="dot" style="background:#f2c94c"></i>取笼中</span>
        <span><i class="dot" style="background:#27ae60"></i>放笼中</span>
      </span>
    </div>
  </div>
  <div class="panel">
    <h2>实时指标</h2>
    <div class="row"><span class="k">时间</span><span class="v" id="m_t">0 s</span></div>
    <div class="row"><span class="k">已完成任务</span><span class="v" id="m_done">0 / 0</span></div>
    <div class="row"><span class="k">移动总步数</span><span class="v" id="m_moves">0</span></div>
    <div class="row"><span class="k">使用车辆</span><span class="v" id="m_agv">0</span></div>
    <div style="margin-top:10px" class="k">进度</div>
    <div class="bar"><i id="bar"></i></div>
    <h2 style="margin-top:22px">图例说明</h2>
    <div style="color:#8aa0bd;font-size:13px">
      每格 1 米，每秒移动一格。AGV 遇到占用会原地等待（画面上表现为停住），
      这就是"沿路让行"的冲突消解过程。
    </div>
  </div>
</div>
<script>
const DATA = __DATA__;
const cv = document.getElementById('cv'), ctx = cv.getContext('2d');
const CW = cv.width, CH = cv.height;
// 自动缩放到 AGV 活动范围（四周留 15% 余量）
let minX = 1e9, minY = 1e9, maxX = -1e9, maxY = -1e9;
DATA.agvs.forEach(a => a.trail.forEach(([t, x, y]) => {
  if (x < minX) minX = x; if (x > maxX) maxX = x;
  if (y < minY) minY = y; if (y > maxY) maxY = y;
}));
if (minX > maxX) { minX = 0; minY = 0; maxX = DATA.nx - 1; maxY = DATA.ny - 1; }
const padX = (maxX - minX) * 0.15 + 3, padY = (maxY - minY) * 0.15 + 3;
minX = Math.max(0, minX - padX); maxX = Math.min(DATA.nx - 1, maxX + padX);
minY = Math.max(0, minY - padY); maxY = Math.min(DATA.ny - 1, maxY + padY);
const spanX = Math.max(4, maxX - minX), spanY = Math.max(4, maxY - minY);
const CELL = Math.min(CW / spanX, CH / spanY);
const OX = -(minX * CELL) + (CW - spanX * CELL) / 2;
const OY = -(minY * CELL) + (CH - spanY * CELL) / 2;
const cell = CELL;
const ox = (CW - cell * DATA.nx) / 2, oy = (CH - cell * DATA.ny) / 2;
const blocked = new Set(DATA.blocked.map(p => p[0] + ',' + p[1]));
const COLORS = ['#2f80ed','#56ccf2','#9b51e0','#eb5757','#f2994a','#27ae60','#00b8a9','#bb6bd9'];

// 预处理：每台车每秒的位置与状态
const frames = {};
DATA.agvs.forEach((agv, i) => {
  agv.trail.forEach(([t, x, y, kind]) => {
    frames[t] = frames[t] || [];
    frames[t].push({i, x, y, kind, id: agv.id});
  });
});
const T_MAX = DATA.t_max;

let t = 0, playing = true, doneCount = 0;
const doneAt = {};
DATA.served.forEach(([agvIdx, tid, tDone]) => { doneAt[tDone] = (doneAt[tDone]||0) + 1; });

function draw() {
  ctx.clearRect(0, 0, CW, CH);
  // 障碍
  ctx.fillStyle = '#243d5c';
  blocked.forEach(k => {
    const [x, y] = k.split(',').map(Number);
    if (x < minX - 1 || x > maxX + 1 || y < minY - 1 || y > maxY + 1) return;
    ctx.fillRect(OX + x*CELL, OY + y*CELL, CELL, CELL);
  });
  // 网格线
  ctx.strokeStyle = 'rgba(255,255,255,0.035)';
  ctx.beginPath();
  for (let x = Math.floor(minX); x <= Math.ceil(maxX); x++) { ctx.moveTo(OX+x*CELL, OY+Math.floor(minY)*CELL); ctx.lineTo(OX+x*CELL, OY+(Math.ceil(maxY)+1)*CELL); }
  for (let y = Math.floor(minY); y <= Math.ceil(maxY); y++) { ctx.moveTo(OX+Math.floor(minX)*CELL, OY+y*CELL); ctx.lineTo(OX+(Math.ceil(maxX)+1)*CELL, OY+y*CELL); }
  ctx.stroke();
  // AGV（固定像素大小，保证任何缩放下都看得见）
  (frames[t] || []).forEach(f => {
    let c = COLORS[f.i % COLORS.length];
    if (f.kind === 'pick') c = '#f2c94c';
    if (f.kind === 'drop') c = '#27ae60';
    if (f.kind === 'charge') c = '#bb6bd9';
    if (f.kind === 'wait') c = '#eb5757';
    const px = OX + f.x * CELL, py = OY + f.y * CELL;
    ctx.beginPath();
    ctx.arc(px + CELL / 2, py + CELL / 2, Math.max(4, CELL * 0.9), 0, Math.PI * 2);
    ctx.fillStyle = c;
    ctx.fill();
    ctx.strokeStyle = 'rgba(0,0,0,0.55)';
    ctx.lineWidth = 1;
    ctx.stroke();
    if (CELL > 9) {
      ctx.fillStyle = '#0e1420';
      ctx.font = 'bold ' + Math.max(8, CELL * 0.5) + 'px sans-serif';
      ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
      ctx.fillText(f.id, px + CELL / 2, py + CELL / 2);
    }
  });
  // 指标
  document.getElementById('m_t').textContent = t + ' s';
  document.getElementById('m_done').textContent = doneCount + ' / ' + DATA.served.length;
  document.getElementById('m_moves').textContent = (frames[t]||[]).length ? countMoves(t) : countMoves(t);
  document.getElementById('m_agv').textContent = (frames[t]||[]).length;
  document.getElementById('bar').style.width = Math.min(100, t / T_MAX * 100) + '%';
document.getElementById('m_t').textContent = t + ' s / ' + T_MAX + ' s';
}

function countMoves(tt) {
  let n = 0;
  for (let k = 1; k <= tt; k++) {
    (frames[k]||[]).forEach(f => { if (f.kind === 'move') n++; });
  }
  return n;
}

function step() {
  if (!playing) return;
  t++;
  if (doneAt[t]) doneCount += doneAt[t];
  if (t > T_MAX) { playing = false; t = T_MAX; document.getElementById('play').textContent = '重播'; }
  draw();
  if (playing) setTimeout(step, DATA.speed);
}

document.getElementById('play').onclick = () => {
  if (t >= T_MAX) { t = 0; doneCount = 0; playing = true; draw(); step(); }
  else { playing = !playing; document.getElementById('play').textContent = playing ? '暂停' : '继续'; if (playing) step(); }
};
document.getElementById('reset').onclick = () => { t = 0; doneCount = 0; playing = true; document.getElementById('play').textContent = '暂停'; draw(); step(); };

draw();
step();
</script></body></html>
"""


def main():
    nx, ny, blocked, starts, jobs, st, served, unserved = build()
    m = evaluate(st, served, unserved)
    agvs = []
    for i, s in st.items():
        agvs.append(dict(id=i, trail=[[t, c[0], c[1], k] for (t, c, k) in s.trail]))
    data = dict(nx=nx, ny=ny, blocked=blocked, agvs=agvs,
                t_max=max((s.t for s in st.values()), default=1),
                served=[[i, j.task_id, t] for (i, j, t) in served],
                speed=60)
    html = TEMPLATE.replace("__DATA__", json.dumps(data, ensure_ascii=False))
    with open("viewer.html", "w", encoding="utf-8") as f:
        f.write(html)
    print(f"已生成 viewer.html（双击打开）")
    print(f"场景 {nx}x{ny}，障碍 {len(blocked)} 格，{len(starts)} 车，{len(jobs)} 任务")
    print(f"指标：完成 {m['served']}/{len(jobs)}，makespan {m['makespan']}s，"
          f"冲突 {m['conflicts']}，移动 {m['moves']} 格")


if __name__ == "__main__":
    main()

def render_viewer(st, served, nx, ny, blocked, out="viewer.html", speed=60):
    """把求解结果渲染成可播放的 HTML（复用本文件顶部模板）。"""
    import json as _json
    agvs = []
    for i, s in st.items():
        agvs.append(dict(id=i, trail=[[t, c[0], c[1], k] for (t, c, k) in s.trail]))
    data = dict(nx=nx, ny=ny, blocked=[list(b) for b in blocked], agvs=agvs,
                t_max=max((s.t for s in st.values()), default=1),
                served=[[i, j.task_id, t] for (i, j, t) in served],
                speed=speed)
    html = TEMPLATE.replace("__DATA__", _json.dumps(data, ensure_ascii=False))
    with open(out, "w", encoding="utf-8") as f:
        f.write(html)
    return out
