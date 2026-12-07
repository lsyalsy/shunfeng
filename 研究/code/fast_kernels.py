# -*- coding: utf-8 -*-
"""可选的 Numba 热点内核。

仅在 Planner(numba_bfs=True) 时延迟导入；没有安装 numba 的环境仍可使用
core.py 中的 NumPy/纯 Python 实现。内核只做纯粹的数组计算，不读取预约表。
"""
from __future__ import annotations

import numpy as np
from numba import njit


@njit(cache=True)
def bfs_field(walk, gx: int, gy: int, sx: int, sy: int, inf: int):
    """从 goal 反向扩展的最短步数场；发现 src 后立即停止。

    walk 已包含静态障碍与本次 avoid，goal/src 由调用方强制置为可通行。
    sx/sy 为 -1 时遍历整个连通区域。队列最多访问每个格子一次。
    """
    h, w = walk.shape
    dist = np.full((h, w), inf, dtype=np.int32)
    qx = np.empty(h * w, dtype=np.int32)
    qy = np.empty(h * w, dtype=np.int32)
    head = 0
    tail = 1
    qx[0] = gx
    qy[0] = gy
    dist[gx, gy] = 0
    if gx == sx and gy == sy:
        return dist
    while head < tail:
        x = qx[head]
        y = qy[head]
        head += 1
        nd = dist[x, y] + 1
        for k in range(4):
            if k == 0:
                nx = x
                ny = y - 1
            elif k == 1:
                nx = x + 1
                ny = y
            elif k == 2:
                nx = x
                ny = y + 1
            else:
                nx = x - 1
                ny = y
            if nx < 0 or nx >= h or ny < 0 or ny >= w:
                continue
            if not walk[nx, ny] or dist[nx, ny] != inf:
                continue
            dist[nx, ny] = nd
            if nx == sx and ny == sy:
                return dist
            qx[tail] = nx
            qy[tail] = ny
            tail += 1
    return dist


@njit(cache=True)
def greedy_path(free, field, sx: int, sy: int, gx: int, gy: int,
                head: int, out):
    """按 Grid.path 的固定平局规则沿距离场下降。

    out 是调用方提供的 (nx*ny, 2) 工作区；返回路径点数，0 表示无路。
    路径上距离严格下降，因此不会成环，也不会超过格子总数。
    """
    h, w = free.shape
    if field[sx, sy] >= 1 << 20:
        return 0
    x, y = sx, sy
    hd = head
    out[0, 0] = x
    out[0, 1] = y
    n = 1
    while x != gx or y != gy:
        bd = field[x, y]
        best_dir = -1
        best_x = -1
        best_y = -1
        for i in range(4):
            if i == 0:
                nx = x
                ny = y - 1
            elif i == 1:
                nx = x + 1
                ny = y
            elif i == 2:
                nx = x
                ny = y + 1
            else:
                nx = x - 1
                ny = y
            if nx < 0 or nx >= h or ny < 0 or ny >= w:
                continue
            if not free[nx, ny] or field[nx, ny] >= bd:
                continue
            if best_dir < 0 or (i == hd and best_dir != hd):
                best_dir = i
                best_x = nx
                best_y = ny
        if best_dir < 0:
            return 0
        hd = best_dir
        x = best_x
        y = best_y
        out[n, 0] = x
        out[n, 1] = y
        n += 1
    return n
