# -*- coding: utf-8 -*-
"""plot_v4.py —— 从任意求解结果出图（供 main.py 调用）"""
from __future__ import annotations

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.patches import Patch
from matplotlib.lines import Line2D

for f in (r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simhei.ttf"):
    try:
        font_manager.fontManager.addfont(f)
    except Exception:
        pass
plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False

STYLE = {"move": ("#2f80ed", "行驶"), "tocharge": ("#9b51e0", "前往充电"),
         "topark": ("#56ccf2", "前往停车"), "wait": ("#f2c94c", "等待"),
         "pick": ("#eb5757", "取笼"), "drop": ("#27ae60", "放笼"),
         "charge": ("#bb6bd9", "充电")}


def plot_gantt(st, served, out, title="多 AGV 甘特图"):
    agvs = sorted(st.values(), key=lambda a: a.id)
    t_max = max((a.t for a in agvs), default=1) or 1
    fig, ax = plt.subplots(figsize=(12, max(3.2, 0.42 * len(agvs) + 1.6)), dpi=160)
    for row, agv in enumerate(agvs):
        seq = [(t, c, k) for (t, c, k) in agv.trail if k in STYLE]
        i = 0
        while i < len(seq):
            j = i
            while j + 1 < len(seq) and seq[j + 1][2] == seq[i][2]:
                j += 1
            t0, t1 = seq[i][0], seq[j][0] + 1
            ax.barh(row, max(t1 - t0, 0.6), left=t0, height=0.62,
                    color=STYLE[seq[i][2]][0], edgecolor="none")
            i = j + 1
    ax.set_yticks(range(len(agvs)))
    ax.set_yticklabels([f"AGV{a.id}" for a in agvs], fontsize=8)
    ax.invert_yaxis()
    ax.set_xlim(0, t_max * 1.03)
    ax.set_xlabel("时间 t (秒)", fontsize=10)
    ax.set_title(title, fontsize=12.5, pad=10)
    ax.grid(axis="x", alpha=0.28, ls=":")
    handles = [Patch(facecolor=c, label=l) for (c, l) in STYLE.values()]
    ax.legend(handles=handles, loc="upper left", fontsize=8, ncol=4, framealpha=0.92)
    fig.tight_layout()
    fig.savefig(out, bbox_inches="tight")
    plt.close(fig)


def plot_time_space(st, out, title="AGV 时空路径图", max_agv=8):
    agvs = sorted(st.values(), key=lambda a: a.id)[:max_agv]
    cells = sorted({c for a in agvs for (_, c, _k) in a.trail}, key=lambda c: (c[1], c[0]))
    idx = {c: i for i, c in enumerate(cells)}
    fig, ax = plt.subplots(figsize=(11, 5.4), dpi=160)
    colors = plt.cm.tab10.colors
    for k, agv in enumerate(agvs):
        col = colors[k % len(colors)]
        pos = {}
        for (t, c, _k) in agv.trail:
            pos[t] = idx[c]
        xs, ys = [], []
        last = None
        for t in range(agv.t + 1):
            if t in pos:
                last = pos[t]
            if last is not None:
                xs.append(t)
                ys.append(last)
        if not xs:
            continue
        ax.plot(xs, ys, color=col, lw=1.6, label=f"AGV{agv.id}", zorder=3)
        for (t, c, kind) in agv.trail:
            if kind in ("pick", "drop"):
                ax.plot(t, idx[c], marker="o", ms=6, mfc="white", mec=col, mew=1.4, zorder=4)
    step = max(1, len(cells) // 22)
    ticks = list(range(0, len(cells), step))
    ax.set_yticks(ticks)
    ax.set_yticklabels([f"{cells[i][0]},{cells[i][1]}" for i in ticks], fontsize=7)
    ax.set_xlabel("时间 t (秒)", fontsize=10)
    ax.set_ylabel("场内位置 (x,y)", fontsize=10)
    ax.set_title(title, fontsize=12.5, pad=10)
    ax.grid(alpha=0.28, ls=":")
    handles = [Line2D([], [], color="gray", lw=1.8, label="斜线 = 行驶"),
               Line2D([], [], color="gray", lw=4, alpha=0.4, label="水平 = 等待/作业"),
               Line2D([], [], color="gray", marker="o", ms=6, mfc="white", ls="none",
                      label="空心圆 = 取/放笼")]
    h, l = ax.get_legend_handles_labels()
    ax.legend(h[:5] + handles, l[:5] + [x.get_label() for x in handles],
              fontsize=7.5, ncol=2, loc="upper left", framealpha=0.9)
    fig.tight_layout()
    fig.savefig(out, bbox_inches="tight")
    plt.close(fig)
