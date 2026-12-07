# -*- coding: utf-8 -*-
"""生成自包含 HTML 动态回放（Canvas），可直接双击打开。"""
from __future__ import annotations

import json

TPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>AGV 搬运仿真回放</title>
<style>
 body{margin:0;background:#0e1420;color:#dbe6f5;font:14px/1.5 "Microsoft YaHei",sans-serif}
 .wrap{display:flex;gap:16px;padding:16px}
 canvas{background:#141d2e;border:1px solid #25334d;border-radius:6px}
 .panel{min-width:260px}
 h2{margin:6px 0 12px;font-size:16px;color:#7ec8ff;font-weight:600}
 .row{display:flex;justify-content:space-between;padding:5px 0;border-bottom:1px solid #1d2941}
 .k{color:#8aa0bd}.v{color:#eaf3ff;font-weight:600}
 button{background:#1f6feb;color:#fff;border:0;padding:7px 14px;border-radius:6px;cursor:pointer;margin-right:8px}
 .legend span{display:inline-block;margin-right:12px;font-size:12px;color:#8aa0bd}
 .dot{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:4px;vertical-align:-1px}
</style></head><body>
<div class="wrap">
  <div>
    <canvas id="cv" width="__CW__" height="__CH__"></canvas>
    <div style="margin-top:10px">
      <button id="play">暂停</button><button id="reset">重播</button>
      <span class="legend">
        <span><i class="dot" style="background:#243d5c"></i>障碍</span>
        <span><i class="dot" style="background:#2f80ed"></i>行驶</span>
        <span><i class="dot" style="background:#f2c94c"></i>取笼</span>
        <span><i class="dot" style="background:#27ae60"></i>放笼</span>
      </span>
    </div>
  </div>
  <div class="panel">
    <h2>__TITLE__</h2>
    <div class="row"><span class="k">时刻</span><span class="v" id="tv">0</span></div>
    <div class="row"><span class="k">累计放笼</span><span class="v" id="dv">0</span></div>
    <div class="row"><span class="k">在途车辆</span><span class="v" id="mv">0</span></div>
    <div class="row"><span class="k">总任务</span><span class="v">__NTASK__</span></div>
  </div>
</div>
<script>
const DATA = __DATA__;
const cv = document.getElementById('cv'), ctx = cv.getContext('2d');
const S = DATA.scale, NX = DATA.nx, NY = DATA.ny, T_MAX = DATA.tmax;
let t = 0, playing = true, doneCount = 0;
function draw(){
  ctx.clearRect(0,0,cv.width,cv.height);
  ctx.fillStyle = '#243d5c';
  for (const b of DATA.blocked){ ctx.fillRect(b[0]*S, b[1]*S, S, S); }
  ctx.fillStyle = '#3a4a66';
  for (const u of DATA.U){ ctx.fillRect(u[0]*S, u[1]*S, S, S); }
  ctx.fillStyle = '#2c5a44';
  for (const d of DATA.D){ ctx.fillRect(d[0]*S, d[1]*S, S, S); }
  let moving = 0;
  for (const c of DATA.cars){
    const p = c.path[t]; if(!p) continue;
    const a = c.act[t];
    ctx.fillStyle = a===4?'#f2c94c':(a===5?'#27ae60':(a===2?'#2f80ed':'#6b7a94'));
    if(a===2) moving++;
    ctx.fillRect(p[0]*S, p[1]*S, Math.max(S,2), Math.max(S,2));
  }
  document.getElementById('tv').textContent = t;
  document.getElementById('dv').textContent = doneCount;
  document.getElementById('mv').textContent = moving;
}
function step(){
  if(!playing) return;
  t++;
  if(DATA.doneAt[t]) doneCount += DATA.doneAt[t];
  if(t > T_MAX){ playing = false; t = T_MAX; document.getElementById('play').textContent='重播'; }
  draw();
  if(playing) setTimeout(step, DATA.speed);
}
document.getElementById('play').onclick = function(){
  if(t >= T_MAX){ t=0; doneCount=0; playing=true; draw(); step(); }
  else { playing = !playing; this.textContent = playing?'暂停':'继续'; if(playing) step(); }
};
document.getElementById('reset').onclick = function(){ t=0; doneCount=0; playing=true;
  document.getElementById('play').textContent='暂停'; draw(); step(); };
draw(); step();
</script></body></html>
"""


def export_html(path, scene, cars, plan_rows, horizon, speed=60, title="AGV 回放"):
    nx, ny = scene.nx, scene.ny
    scale = max(1, min(6, int(720 / max(nx, ny))))
    data = dict(
        nx=nx, ny=ny, scale=scale, tmax=horizon, speed=speed,
        blocked=[[x, y] for (x, y) in scene.blocked],
        U=[list(c) for c in scene.upoints.values()],
        D=[list(c) for c in scene.dpoints.values()],
        cars=[], doneAt={},
    )
    for c in cars:
        p, a = [], []
        for (t0, t1, cell, act, head) in c.segs:
            code = {"start": 0, "wait": 1, "move": 2, "turn": 3,
                    "pick": 4, "drop": 5, "charge": 6}[act]
            for t in range(t0, t1 + 1):
                if t > horizon:
                    break
                while len(p) <= t:
                    p.append(None)
                    a.append(1)
                p[t] = [cell[0], cell[1]]
                a[t] = code
        while len(p) <= horizon:
            p.append(p[-1] if p and p[-1] else [0, 0])
            a.append(1)
        data["cars"].append(dict(agv=c.agv, path=p, act=a))
    for r in plan_rows:
        if r["finish"] <= horizon:
            data["doneAt"][r["finish"]] = data["doneAt"].get(r["finish"], 0) + 1
    html = (TPL.replace("__CW__", str(nx * scale))
               .replace("__CH__", str(ny * scale))
               .replace("__TITLE__", title)
               .replace("__NTASK__", str(len(plan_rows)))
               .replace("__DATA__", json.dumps(data, ensure_ascii=False)))
    with open(path, "w", encoding="utf-8") as f:
        f.write(html)
