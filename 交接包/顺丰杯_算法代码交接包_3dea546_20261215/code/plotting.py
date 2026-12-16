# -*- coding: utf-8 -*-
"""出图：甘特图与时空路径图。"""
from __future__ import annotations

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager, rcParams


def _setup_font():
    for name in ("Microsoft YaHei", "SimHei", "Noto Sans CJK SC", "Arial Unicode MS"):
        if any(f.name == name for f in font_manager.fontManager.ttflist):
            rcParams["font.sans-serif"] = [name]
            break
    rcParams["axes.unicode_minus"] = False


def plot_gantt(cars, plan_rows, path, title):
    """每台车一行，色块表示任务占用区间。"""
    _setup_font()
    idx = {c.agv: i for i, c in enumerate(cars)}
    fig, ax = plt.subplots(figsize=(11, max(3.0, 0.22 * len(cars))))
    for r in plan_rows:
        i = idx.get(r["agv"])
        if i is None:
            continue
        ax.barh(i, r["finish"] - r["start"], left=r["start"],
                height=0.7, color="#2f80ed", alpha=0.85)
        ax.barh(i, r["finish"] - r["pick"], left=r["pick"],
                height=0.7, color="#f2c94c", alpha=0.9)
    ax.set_xlabel("时间（秒）")
    ax.set_ylabel("AGV")
    ax.set_title(title)
    ax.set_yticks(range(len(cars)))
    ax.set_yticklabels([c.agv for c in cars], fontsize=6)
    ax.grid(axis="x", alpha=0.3)
    fig.tight_layout()
    fig.savefig(path, dpi=140)
    plt.close(fig)


def plot_time_space(cars, path, title):
    """横轴时间、纵轴横坐标，展示车流在场地上的往返节奏。"""
    _setup_font()
    fig, ax = plt.subplots(figsize=(11, 5))
    for c in cars:
        ts, xs = [], []
        for (t0, t1, cell, act, head) in c.segs:
            if act == "move":
                ts.append(t0)
                xs.append(cell[0])
        if ts:
            ax.plot(ts, xs, lw=0.6, alpha=0.75)
    ax.set_xlabel("时间（秒）")
    ax.set_ylabel("横坐标（米）")
    ax.set_title(title)
    ax.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(path, dpi=140)
    plt.close(fig)
