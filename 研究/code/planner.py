# -*- coding: utf-8 -*-
"""调度与轨迹规划。

设计要点
--------
1. 停车位预置：任务松紧度极紧（最紧的单只留 33 秒给空驶+等待），因此空闲车
   不停在放笼点，而是停在取笼点旁「背货侧」的停车格，空驶几乎为 0。
2. 回程不占时限：放笼完成后才回停车位，回程距离不消耗单笼截止。
3. 全向车保持朝向平移（官方口径转向 0 耗时），差速车按 90°/2 秒转向。
4. 严格到达约束：到达 U 的时刻不早于任务到达时刻，之后才开始取笼。
5. 逐秒无冲突：时空预约表同时管「有限时段占用」「无限期停车占位」「对向边」。
   所有寻路距离场都把停车格当作障碍，避免车流穿过停车带；走不通就等待，
   超过阈值改道，仍不行则换车；整单全部规划成功才提交，失败不留半截状态。
"""
from __future__ import annotations

import gc
import time
from collections import OrderedDict

import numpy as np

from core import Car, DIRS, DIR_OF, Grid, INF, Reservation, rot_seconds

Coord = tuple[int, int]


def clip_return(occ, horizon):
    """截断回程。若下一步移动在窗外，就不启动为这一步准备的转向。"""
    prefix = [step for step in occ if step[0] <= horizon]
    # turn 记录旧朝向，随后的 move 才记录新朝向。保留每秒占格和旧朝向，
    # 在提交预约、计算作业时长与电量之前就决定在最后一个格静止等待。
    for i in range(len(prefix) - 1, -1, -1):
        t, cell, action, head = prefix[i]
        if action != "turn":
            break
        prefix[i] = (t, cell, "wait", head)
    return prefix


def peak_parking(tasks, fleet_size, window):
    """在总负荷最高的连续时间窗内，按相邻取笼点的累计份额分配车辆。

    以往返曼哈顿距离加 34 秒估算工作量（取放 26 秒、进出车位
    及转向预留 8 秒）。只决定初始布车，不作为实际耗时或可行性下界。
    """
    if window <= 0:
        raise ValueError("高峰窗口必须为正")
    events = []
    for t in tasks:
        distance = abs(t.pick[0] - t.drop[0]) + abs(t.pick[1] - t.drop[1])
        events.append((t.arrive, t.pick, 2 * distance + 34))
    events.sort()
    left = work = peak = 0
    bounds = (0, 0)
    for right, (arrival, _, cost) in enumerate(events):
        work += cost
        while arrival - events[left][0] >= window:
            work -= events[left][2]
            left += 1
        if work > peak:
            peak = work
            bounds = left, right + 1
    weights = dict.fromkeys((u for _, u, _ in events), 0)
    begin, end = bounds
    for _, u, cost in events[begin:end]:
        weights[u] += cost
    # 若车辆充足，先固定不足一台的稀疏点，再按剩余份额重新分配。
    need = {}
    remaining = fleet_size
    if fleet_size >= len(weights):
        for u in sorted(weights, key=weights.get):
            if remaining * weights[u] >= peak:
                break
            need[u] = 1
            remaining -= 1
            peak -= weights.pop(u)
    cumulative = allocated = 0
    for u, weight in sorted(weights.items()):
        cumulative += weight
        # 累计四舍五入，同一列相邻点共享舍入余量，末项恰好用尽配额。
        target = (remaining * cumulative + peak // 2) // peak
        need[u] = target - allocated
        allocated = target
    return need


class Planner:
    def __init__(self, scene, grid: Grid, cars: list, tasks: list,
                 horizon: int = 4800, log=print,
                 max_wait: int = 20, max_wait_target: int = 200,
                 max_reroute: int = 4, cand: int = 16,
                 use_astar: bool = False, local_cache: bool = True,
                 python_small: bool = False, return_mode: str = "home",
                 return_avoid_u: bool = True, field_cache: bool = False,
                 avoid_keep: int = 0, path_cache: bool = True,
                 numba_bfs: bool = True, numba_path: bool = True,
                 reserve_tail: bool = True, tail_reserve_window: float = 0.0,
                 single_limit: int = 0,
                 order: str = "arrive", tail_guard: int = 300,
                 single_hard: bool = False, detour_radius: int = 6,
                 wait_empty: int = 60, wait_loaded: int = 90,
                 allow_late_fallback: bool = False,
                 energy_guard: bool = True,
                 repair_rounds: int = 3,
                 batch_repair_rounds: int = 0,
                 spacetime_fallback: bool = False,
                 sipp_repair_only: bool = False,
                 sipp_urgent_slack: float = 0.0,
                 sipp_urgent_max_candidates: int = 0,
                 wait_return: int = 180, order_window: int = 300,
                 parking: str = "count", park_radius_max: int = 0,
                 trace_failures: bool = False,
                 near_radius: int = 8, near_max: int = 10,
                 tail_extra: int = 0, window_boost: int = 0,
                 home_bonus: int = 0, path_cache_size: int = 20000,
                 local_cache_mb: int = 128,
                 dispatch_mode: str = "batch",
                 sipp_max_states: int = 20000,
                 sipp_time_ms: int = 250,
                 sipp_weight: float = 1.0,
                 axis_routing: bool = False,
                 event_lookahead: int = 0,
                 event_must_window: int = 120,
                 event_cand: int = 0,
                 event_expand: bool = False,
                 restart_rounds: int = 0,
                 restart_first_seed: int = 0,
                 restart_jitter: int = 60,
                 restart_time_s: float = 90.0,
                 restart_accept_best: bool = False,
                 quality_last: int = 0, quality_single: int = 0,
                 quality_window: int = 0,
                 dispatch_time_s: float = 0.0,
                 candidate_order: str = "finish",
                 destroy_rounds: int = 0,
                 destroy_size: int = 4,
                 sipp_boost_only: bool = False,
                 early_home: int = 0,
                 initial_affinity: int = 0,
                 home_near_fallback: bool = False,
                 urgent_reserve: int = 0,
                 batch_lookahead: int = 0,
                 urgent_boost: int = 0,
                 portfolio: bool = False,
                 tail_late_boost: int = 0,
                 window_boost_all: bool = False,
                 quick_cand: int = 0,
                 d_window_order: bool = False,
                 constrained_order: bool = False,
                 d_window_guard: bool = False,
                 candidate_eta: bool = False,
                 sipp_return: bool = True,
                 sipp_empty: bool = True,
                 u_window_order: bool = False,
                 safe_drop_standby: bool = False,
                 deadline_lower_bound: bool = False,
                 candidate_window_guard: bool = False,
                 urgent_wait_empty: int = 0,
                 urgent_wait_slack: float = 300.0,
                 tail_wait_empty: int = 0,
                 long_task_threshold: int = 0,
                 tail_long_order: bool = False,
                 tail_long_window: float = 300.0,
                 defer_uncertain_candidates: bool = False,
                 per_car_u_window: bool = False,
                 candidate_diversify_after: int = 0,
                 recent_failure_penalty: int = 0,
                 recent_failure_window: float = 300.0,
                 route_success_affinity: int = 0,
                 route_success_window: float = 1200.0,
                 route_success_max_jobs: int = 0,
                 task_attempt_budget_ms: float = 0.0,
                 task_attempt_slice: int = 0,
                 batch_slice_continue: bool = False,
                 tail_match_first: bool = False,
                 single_deadline_order: bool = False,
                 single_order_limit: int = 0,
                 single_order_worst_pickup: bool = False,
                 dynamic_constrained_order: bool = False,
                 sipp_after_candidates: int = 0,
                 slice_min_task_duration: int = 0,
                 reuse_empty_failures: bool = False,
                 slice_after_attempts: int = 0,
                 sipp_attempt_states: int = 0,
                 sipp_task_states: int = 0,
                 candidate_u_eta: bool = False,
                 home_match_window: float = 0.0,
                 reuse_resource_failures: bool = False,
                 batch_slice_to_arrival_end: bool = False,
                 resume_urgency_boost: int = 0,
                 reserve_next_urgent: bool = False,
                 reserve_urgent_slack: float = 300.0,
                 reserve_horizon: float = 180.0,
                 cycle_weight: float = 0.0,
                 long_home_distance: int = 0,
                 parking_window: int = 3000):
        self.sc = scene
        self.g = grid
        self.cars = cars
        self.tasks = tasks
        self.decision_time = 0
        self.rt = scene.params
        self.horizon = horizon
        self.log = log
        self.max_wait = max_wait
        self.max_wait_target = max_wait_target
        self.max_reroute = max_reroute
        self.cand = cand
        # 批量派单的候选分块大小；<=0 表示保持一次扫描全部候选。
        # 分块只影响观测/预算检查的粒度，失败后仍继续后续候选。
        self.quick_cand = max(0, quick_cand)
        self.d_window_order = bool(d_window_order)
        self.constrained_order = bool(constrained_order)
        self.d_window_guard = bool(d_window_guard)
        self.candidate_eta = bool(candidate_eta)
        # 排序时把 U 点完整取笼窗纳入预计完成；只改变尝试顺序，不删除
        # 车辆，也不把该估计当作最终可行性证明。
        self.candidate_u_eta = bool(candidate_u_eta)
        self.sipp_return = bool(sipp_return)
        self.sipp_empty = bool(sipp_empty)
        self.u_window_order = bool(u_window_order)
        # 回程失败后是否允许在 D 点安全待命。默认关闭，便于同输入 A/B；
        # 开启后仍必须通过与永久停车相同的未来占用检查。
        self.safe_drop_standby = bool(safe_drop_standby)
        # 使用四向曼哈顿距离作为剩余路程下界，保证与 avoid/局部场无关。
        self.deadline_lower_bound = bool(deadline_lower_bound)
        # 候选阶段的 U/D 完整保持窗下界；只在 on_time_only 预筛中使用。
        self.candidate_window_guard = bool(candidate_window_guard)
        # 紧迫任务可单独获得更长的原路径等待预算；0 表示沿用 wait_empty。
        # 这是通用截止余量规则，不按地图、任务编号或车辆编号特判。
        self.urgent_wait_empty = max(0, urgent_wait_empty)
        self.urgent_wait_slack = max(0.0, float(urgent_wait_slack))
        self.tail_wait_empty = max(0, tail_wait_empty)
        self.long_task_threshold = max(0, long_task_threshold)
        self.tail_long_order = bool(tail_long_order)
        self.tail_long_window = max(0.0, float(tail_long_window))
        self._last_task_arrive = max((t.arrive for t in tasks), default=0.0)
        self.defer_uncertain_candidates = bool(defer_uncertain_candidates)
        self.per_car_u_window = bool(per_car_u_window)
        self.candidate_diversify_after = max(0, candidate_diversify_after)
        self.recent_failure_penalty = max(0, int(recent_failure_penalty))
        self.recent_failure_window = max(0.0, float(recent_failure_window))
        # (car, U) -> 最近失败任务到达时刻；仅用于候选排序。
        self._recent_route_failures: dict[tuple[int, Coord], float] = {}
        self.route_success_affinity = max(0, int(route_success_affinity))
        self.route_success_window = max(0.0, float(route_success_window))
        self.route_success_max_jobs = max(0, int(route_success_max_jobs))
        # (car, U, D) -> 最近成功放笼完成时刻；只影响候选顺序。
        self._route_success_at: dict[tuple[int, Coord, Coord], float] = {}
        self._route_success_streak: dict[tuple[int, Coord, Coord], int] = {}
        # >0 时，单个任务在一轮中的候选尝试累计达到预算后暂停，留到后续
        # 轮次从游标继续；不是永久放弃或缩小总候选集合。候选池试完时清除
        # 游标，普通修复轮仍可在新预约状态下从头重试。0 保持原行为。
        self.task_attempt_budget_ms = max(0.0, float(task_attempt_budget_ms))
        self.task_attempt_slice = max(0, int(task_attempt_slice))
        self.batch_slice_continue = bool(batch_slice_continue)
        self.tail_match_first = bool(tail_match_first)
        # 仅用于任务排序的内部单笼目标；不改变 task.deadline、迟到判定或
        # 官方 1200s 单笼硬约束。0 表示不启用。
        self.single_deadline_order = bool(single_deadline_order)
        self.single_order_limit = max(0, int(single_order_limit))
        self.single_order_worst_pickup = bool(single_order_worst_pickup)
        self.dynamic_constrained_order = bool(dynamic_constrained_order)
        self.sipp_after_candidates = max(0, int(sipp_after_candidates))
        self.slice_min_task_duration = max(0, int(slice_min_task_duration))
        self.reuse_empty_failures = bool(reuse_empty_failures)
        self.reuse_resource_failures = bool(reuse_resource_failures)
        # True 时，次数/时间片暂停的任务排到同一到达批次末尾，而不是
        # 立即续片。游标保留，同一轮不会重复尝试已试车；其他任务提交
        # 后再继续剩余候选。只改变未处理任务顺序，不删除任务或候选。
        self.batch_slice_to_arrival_end = bool(batch_slice_to_arrival_end)
        # >0 时，暂停过的任务在当前到达批次内获得该秒数的排序提前量，
        # 避免一直被推到队尾导致取放等待过长。只影响同批顺序，不改变
        # 官方 deadline、候选集合或已提交轨迹。
        self.resume_urgency_boost = max(0, int(resume_urgency_boost))
        self.reserve_next_urgent = bool(reserve_next_urgent)
        self.cycle_weight = max(0.0, cycle_weight)
        self.long_home_distance = max(0, long_home_distance)
        self._long_homes = set()
        self.parking_window = max(1, parking_window)
        self.reserve_urgent_slack = max(0.0, float(reserve_urgent_slack))
        self.reserve_horizon = max(0.0, float(reserve_horizon))
        self.slice_after_attempts = max(0, int(slice_after_attempts))
        # 确定性状态预算：0 表示不额外限制。attempt 是一次 plan_leg 的
        # 展开上限；task 是同一任务同一轮所有候选的 SIPP 展开总量。
        # 用尽只停止 SIPP 兜底，不删除车辆，也不跳过贪心搜索或硬校验。
        self.sipp_attempt_states = max(0, int(sipp_attempt_states))
        self.sipp_task_states = max(0, int(sipp_task_states))
        self._sipp_task_spent: dict[tuple[str, int], int] = {}
        self._sipp_state_budget_exhausted = 0
        self._empty_failure_cache: dict[tuple, None] = {}
        self.empty_failure_cache_hits = 0
        self._task_attempt_cursor: dict[str, int] = {}
        self._task_attempted_ids: dict[str, set[int]] = {}
        self._task_attempt_counts: dict[str, int] = {}
        self.task_budget_pauses: list = []
        self.use_astar = use_astar
        self.local_cache = local_cache
        self.python_small = python_small
        self.return_mode = return_mode
        self.return_avoid_u = return_avoid_u
        self.field_cache = field_cache
        self.avoid_keep = avoid_keep
        self.path_cache = path_cache
        self.path_cache_size = max(0, path_cache_size)
        if dispatch_mode not in ("batch", "event"):
            raise ValueError("dispatch_mode 只能是 batch 或 event")
        self.dispatch_mode = dispatch_mode
        self.sipp_max_states = max(100, sipp_max_states)
        # 0 表示不使用墙钟截断，只由 sipp_max_states 限定搜索；用于需要
        # 跨 CPU 负载复现的实验。默认仍保留 250 ms 保护性上限。
        self.sipp_time_s = (0.0 if sipp_time_ms <= 0
                            else max(0.01, sipp_time_ms / 1000.0))
        self.sipp_weight = max(1.0, float(sipp_weight))
        self.axis_routing = axis_routing
        self.event_lookahead = max(0, event_lookahead)
        self.event_must_window = max(0, event_must_window)
        self.event_cand = max(0, event_cand)
        self.event_expand = event_expand
        self.restart_rounds = max(0, restart_rounds)
        self.restart_first_seed = max(0, int(restart_first_seed))
        self.restart_jitter = max(0, restart_jitter)
        self.restart_time_s = max(0.0, restart_time_s)
        # False 保持“完成单数最多”的历史选择；True 时完整且零迟到的
        # 候选解继续按官方参照相关指标比较，缺单/迟到永远不会因里程低
        # 或末放早而获胜。
        self.restart_accept_best = bool(restart_accept_best)
        self.quality_last = max(0, int(quality_last))
        self.quality_single = max(0, int(quality_single))
        self.quality_window = max(0, int(quality_window))
        # 单次完整派单的可选墙钟上限。默认 0 保持确定性结果，不因机器
        # 负载截断；发布的性能结论必须另看实测总耗时。设置正数时，超时
        # 只停止开启新任务并保留 unserved，绝不会放行迟到或冲突任务。
        self.dispatch_time_s = max(0.0, dispatch_time_s)
        if candidate_order not in ("finish", "distance", "arrival", "pickup"):
            raise ValueError("candidate_order 只能是 finish/distance/arrival/pickup")
        if order not in ("arrive", "deadline", "must", "window", "long",
                         "arrive_priority", "arrive_must"):
            raise ValueError("未知任务 order")
        self.candidate_order = candidate_order
        self.destroy_rounds = max(0, destroy_rounds)
        self.destroy_size = max(1, destroy_size)
        self.sipp_boost_only = sipp_boost_only
        self.early_home = max(0, early_home)
        self.initial_affinity = max(0, initial_affinity)
        self.home_near_fallback = home_near_fallback
        self.urgent_reserve = max(0, urgent_reserve)
        self.batch_lookahead = max(0, batch_lookahead)
        self.urgent_boost = max(0, urgent_boost)
        self.portfolio = portfolio
        self.tail_late_boost = max(0, tail_late_boost)
        self._urgent_by_u: dict[Coord, list] = {}
        self._idle_by_home_u: dict[Coord, list[int]] = {}
        self.priority_boost: set[str] = set()
        self.restart_seed = 0
        self._run_started = time.perf_counter()
        self.restart_history: list[dict] = []
        self.g.local_cache_budget = max(0, local_cache_mb) * 1024 * 1024
        self.reserve_tail = reserve_tail
        self.tail_reserve_window = max(0.0, float(tail_reserve_window))
        self.single_limit = single_limit
        self.single_hard = single_hard
        self.window_boost_all = window_boost_all
        self.order = order
        self.tail_guard = tail_guard
        self.detour_radius = detour_radius
        self.wait_empty = wait_empty
        self.wait_loaded = wait_loaded
        self.wait_return = wait_return
        self.allow_late_fallback = allow_late_fallback
        self.energy_guard = energy_guard
        self._capacity_ws = float(self.rt.get("满电容量(千瓦时)", 4.0)) * 3600.0
        self._reserve_ws = self._capacity_ws * float(
            self.rt.get("低电量触发(%)", 20.0)) / 100.0
        self._charge_rate_ws = float(self.rt.get("充电功率(千瓦)", 8.0))
        self._work_rate_ws = float(self.rt.get("工作功率(千瓦)", 1.0))
        self.repair_rounds = max(0, repair_rounds)
        self.batch_repair_rounds = max(0, batch_repair_rounds)
        self.batch_repair_history: list[dict] = []
        self.spacetime_fallback = spacetime_fallback
        self.sipp_repair_only = bool(sipp_repair_only)
        self.sipp_urgent_slack = max(0.0, float(sipp_urgent_slack))
        self.sipp_urgent_max_candidates = max(0, int(sipp_urgent_max_candidates))
        self._active_candidate_count = 0
        self._active_task = None
        self._dispatch_round = 0
        self.order_window = order_window
        self.parking_mode = parking
        self.park_radius_max = max(0, park_radius_max)
        self.trace_failures = trace_failures
        self.near_radius = near_radius
        self.near_max = near_max
        self.tail_extra = tail_extra
        self.window_boost = window_boost
        self.home_bonus = home_bonus
        # >0 时，同 home_u 的车辆只有在预计完成不超过当前最优估计
        # home_match_window 秒时才享受 home_bonus；避免为了停车组匹配
        # 把明显更慢的车强行提前。0 保持原行为。
        self.home_match_window = max(0.0, float(home_match_window))
        self.task_trace: dict = {}
        self.failure_trace: dict = {}
        self._last_reason_counts: dict = {}
        self.g.use_numba = numba_bfs
        self.g.use_numba_path = numba_path
        if numba_path:
            self.g.warm_numba_path()
        self._static_paths: OrderedDict = OrderedDict()
        self.path_cache_hits = 0
        self.path_cache_evictions = 0
        self.attempt_ms: list = []
        self.charge_attempt_ms: list = []
        self.slow_steps: list = []
        self.slow_attempts: list = []
        self._reroute_fields: dict = {}
        self.field_cache_hits = 0

        self.res = Reservation(horizon=horizon)
        self._reservation_rev = 0
        # SIPP 安全区间只由他车已提交区间、永久停车和 horizon 决定。
        # key=(rev, me, cell, horizon)；任何成功提交/回滚都会推进 rev。
        self._safe_interval_cache: dict[tuple, list] = {}
        self._safe_interval_cache_rev = -1
        self.safe_interval_cache_hits = 0
        self._failed_attempts: set[tuple] = set()
        self.fU: dict = {}
        self.fD: dict = {}
        self.fP: dict = {}
        # 仅供 SIPP 启发式使用的静态目标场；不能写入 fP，否则回程
        # greedy 的 _field_for 可能把“无额外 avoid”的场误用于 base 避让。
        self._sipp_h_fields: dict = {}
        self.parking: set = set()
        self.standby_cells: dict = {}
        self.special = (set(scene.upoints.values()) | set(scene.dpoints.values())
                        | set(scene.cards.values()) | set(scene.chargers)
                        | set(scene.waits))
        self.Ucells = set(scene.upoints.values())
        self._legfail: dict = {}
        # 仅观测 SIPP 的搜索成本与成功率，不参与路径/派单决策。
        self.sipp_stats: dict[str, dict] = {}
        self.charge_receipts: list = []
        self.charge_blocked: list = []
        # 可选的初始站点映射 {car.i: station}，用于官方专项公开的目标站；
        # 未提供时使用最近可达站，不做跨队列的负载均衡。
        self.initial_charge_targets: dict[int, str] = {}
        self._charger_dist_cache: dict[Coord, int] = {}
        self._charge_failed_ids: set[int] = set()
        self._charge_failed_rev: dict[int, int] = {}
        self.plan_rows: list = []
        # 每单提交后的车辆/预约检查点，供局部任务链撤销。键为 tid。
        self.task_checkpoints: dict[str, dict] = {}
        self.step_ms: list = []
        # 同一任务可能因确定性候选分片经历多个调度步骤。step_ms 记录
        # 每片耗时，这里额外累计整个派单过程的跨片成本，防止只报告单片
        # 峰值而掩盖同一任务的总搜索开销。
        self.task_step_ms: dict[str, float] = {}
        self.task_attempt_ms: dict[str, float] = {}
        self.task_candidate_ms: dict[str, float] = {}
        self.task_step_counts: dict[str, int] = {}
        # (tid, round) -> 本轮所有续片累计耗时。分片只是把同一轮的候选
        # 搜索拆成多个步骤，不能用较小的单片峰值冒充整单开销下降。
        self.task_round_step_ms: dict[tuple[str, int], float] = {}
        self.unserved: list = []
        self.fail_reasons: dict = {}
        self.stage_stats: dict = {}
        self.stage_time: dict = {}
        self.allow_late = False
        self._park: frozenset = frozenset()
        self._static_park: frozenset = frozenset()
        self.tail_cars: dict = {}
        self.tail_reserved_u: dict[int, Coord] = {}
        self._tail_reserve_from = 0.0
        self._tmin: dict = {}
        self._must: dict = {}
        self._official_must: dict = {}
        self._pos = np.array([[c.pos[0], c.pos[1]] for c in cars], dtype=np.int32)
        self._initial_pos = {c.i: c.pos for c in cars}

    def _fail(self, why: str):
        self.fail_reasons[why] = self.fail_reasons.get(why, 0) + 1
        return False

    def _dispatch_budget_exhausted(self) -> bool:
        return (self.dispatch_time_s > 0 and time.perf_counter() - self._run_started
                > self.dispatch_time_s)

    @staticmethod
    def _priority_rank(task) -> int:
        """数值 1 最高；中文高/中/低同样映射到 0/1/2。未知值按普通级。"""
        value = str(getattr(task, "priority", "中")).strip()
        if value in ("1", "高", "H", "high", "HIGH"):
            return 0
        if value in ("2", "中", "M", "medium", "MEDIUM"):
            return 1
        if value in ("3", "低", "L", "low", "LOW"):
            return 2
        return 1

    def _stage(self, name: str, seconds: float = 0.0):
        self.stage_stats[name] = self.stage_stats.get(name, 0) + 1
        self.stage_time[name] = self.stage_time.get(name, 0.0) + seconds

    # ------------------------------------------------------------------ 预处理
    def prepare(self):
        self._assign_parking()
        park = frozenset(self.parking)
        self._park = park
        t0 = time.perf_counter()
        for c in set(t.pick for t in self.tasks):
            self.fU[c] = self.g.field(c)
        if self.long_home_distance:
            self._long_homes = set(self.fU)
            for t in self.tasks:
                if self.fU[t.pick][t.drop] < self.long_home_distance:
                    self._long_homes.discard(t.pick)
        for c in set(t.drop for t in self.tasks):
            # 距离场只把“初始确有车辆停放”的车位作为静态障碍。空车位是否
            # 可走由逐秒预约决定，不能把全部规划车位在整个时域永久封死。
            # home 只是车辆当前的停放点，不是永久道路障碍。实际占用由
            # Reservation 的逐秒 occ/park 管理；静态距离场若绕开全部 home，
            # 会在车辆离开后仍无故缩小路网，窄通道场景尤其容易改道耗尽。
            self._static_park = frozenset()
            self.fD[c] = self.g.field(c, self._static_park)
        ds = int(self.rt["放笼耗时(秒)"])
        psd = int(self.rt["取笼耗时(秒)"]["差速"])
        fixed = 0
        for t in self.tasks:
            f = self.fD[t.drop]
            d = int(f[t.pick[0], t.pick[1]])
            if d >= INF:                            # 停车带把路堵死，退回不避让的场
                f = self.g.field(t.drop)
                self.fD[t.drop] = f
                d = int(f[t.pick[0], t.pick[1]])
                fixed += 1
            self._tmin[t.tid] = psd + d + ds
            self._must[t.tid] = t.deadline - self._tmin[t.tid]
            self._official_must[t.tid] = self._must[t.tid]
        if self.single_deadline_order and self.single_order_limit > 0:
            # 参照单笼值是评分/质量目标，不是新的官方截止。仅收紧排序用
            # 的最晚开始估计；serve 与 verifier 仍使用原 task.deadline。
            pickup_allowance = psd
            if self.single_order_worst_pickup:
                pickup_allowance = max(
                    int(v) for v in self.rt["取笼耗时(秒)"].values())
            for t in self.tasks:
                # _tmin 已含 psd；保守车型口径只替换取笼时间差。
                tmin_order = self._tmin[t.tid] + pickup_allowance - psd
                quality_must = (t.arrive + self.single_order_limit
                                - tmin_order)
                self._must[t.tid] = min(self._must[t.tid], quality_must)
        self.log(f"  距离场：U {len(self.fU)} + D {len(self.fD)}"
                 f"（载货场避让 {len(park)} 个停车格，回退 {fixed} 次），"
                 f"耗时 {time.perf_counter() - t0:.1f}s")
        self._reposition()
        self._initial_charge_pass()
        self._initial_snapshot = (
            self._snapshot()
            if (self.restart_rounds > 0 or self.destroy_rounds > 0
                or self.restart_accept_best) else None)
        self.log(f"  累计 BFS {self.g.bfs_count} 次 / {self.g.bfs_time:.1f}s")

    # ---------------------------------------------------------------- 充电闭环
    def _charge_path_fn(self, target: Coord):
        def fn(cur, av, hd):
            return self.g.path(cur, target, self.g.field(target, av), hd)
        return fn

    def charge_car(self, car, bay, *, leave: bool = True) -> bool:
        """计时包装；充电决策也是候选规划的一部分，不能排除在峰值之外。"""
        started = time.perf_counter()
        ok = self._charge_car(car, bay, leave=leave)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        self.attempt_ms.append(elapsed_ms)
        self.charge_attempt_ms.append(elapsed_ms)
        if elapsed_ms >= 40 and len(self.slow_attempts) < 300:
            self.slow_attempts.append({
                "task": "CHARGE", "car": car.agv, "round": -1,
                "ms": round(elapsed_ms, 2), "ok": bool(ok),
                "station": bay.station, "jobs": car.jobs,
            })
        return ok

    def _charge_car(self, car, bay, *, leave: bool = True) -> bool:
        """让一辆已到本站队首的车完成充电并退出，全部成功后才提交。

        调用方负责按 FIFO 选择车辆与目标站点。本函数只使用现有逐秒
        Reservation 和 plan_leg；任何路径、充电位或退出冲突都返回 False，
        不留下半截 SOC、轨迹或预约。充满前绝不生成退出移动。
        """
        queue_arrival_t = car.t
        if car.pos == bay.charger:
            arrive_occ, t_arrive, head = [], car.t, car.head
        else:
            arrive_occ, t_arrive, head = [], car.t, car.head
            # 从队尾到队首逐格前进。不能把队首/队尾当成可穿过的空格：
            # 若前车尚未离开，plan_leg 会等待或失败，调用方显式 blocked。
            targets = list(reversed(bay.waits)) + [bay.charger]
            if car.pos in targets:
                targets = targets[targets.index(car.pos) + 1:]
            for target in targets:
                fn = self._charge_path_fn(target)
                r = self.plan_leg(car.pos if not arrive_occ else r_end_pos,
                                  head, car.kind, car.i, target, fn, t_arrive,
                                  max_wait=self.horizon,
                                  max_wait_target=self.horizon,
                                  route_kind="charge")
                if r is None:
                    return False
                arrive_occ += r[0]
                t_arrive, head = r[1], r[2]
                r_end_pos = target
        # arrive_occ 尚未 commit，必须把到站移动/转向/取放的能耗计入
        # SOC，否则会少充到站消耗的秒数。等待不耗电，charge 也不扣工作电。
        arrival_work = sum(1 for _t, _c, a, _h in arrive_occ if a != "wait")
        soc_at_charger = car.soc - arrival_work * self._work_rate_ws
        if soc_at_charger < 0:
            return False
        need = int((self._capacity_ws - soc_at_charger
                    + self._charge_rate_ws - 1e-9) // self._charge_rate_ws)
        if t_arrive + need > self.horizon:
            return False
        charge_occ = [(t, bay.charger, "charge", head)
                      for t in range(t_arrive + 1, t_arrive + need + 1)]
        exit_occ = []
        t_end = t_arrive + need
        charger_release_t = t_arrive + need
        final_pos, final_head = bay.charger, head
        if leave:
            exit_index = sum(1 for r in self.charge_receipts
                             if r["station"] == bay.station)
            ordered = getattr(bay, "ordered_exits", ())
            if ordered:
                exit_cell = ordered[min(exit_index, len(ordered) - 1)]
            elif len(bay.exits) > 1:
                # 兼容仅暴露“先车/后车” exits 顺序的站点模型。
                exit_cell = bay.exits[min(exit_index, len(bay.exits) - 1)]
            else:
                exit_cell = next((c for c in bay.exits if c not in self.special),
                                 bay.exits[0] if bay.exits else None)
            if exit_cell is None:
                return False
            fn = self._charge_path_fn(exit_cell)
            r = self.plan_leg(bay.charger, head, car.kind, car.i, exit_cell, fn,
                              t_end, max_wait=self.horizon,
                              max_wait_target=self.horizon,
                              route_kind="charge")
            if r is None:
                return False
            exit_occ, t_end, final_head = r
            # exit_occ 的首个时刻通常是充满后在充电位的等待/转向秒；
            # 首次真正离开充电位要找第一条坐标不同的移动记录。
            charger_release_t = next(
                (t for t, c, a, h in exit_occ if c != bay.charger),
                t_end)
            final_pos = exit_cell
        occ = arrive_occ + charge_occ + exit_occ
        # 原子提交前的冲突闸门；本车旧段不视为他车占用。
        for t, cell, _a, _h in occ:
            p = self.res.park.get(cell)
            if p is not None and p[0] != car.i and t >= p[1]:
                return False
            row = self.res.occ.get(cell)
            if row is not None and row[t]:
                other = any(o != car.i and t0 <= t <= t1
                            for t0, t1, o in self.res.interval_index.get(cell, ()))
                if other:
                    return False
        if not self._park_future_free(final_pos, t_end, car.i):
            return False
        old_home = car.home
        if car.pos != old_home:
            self.res.clear_park(car.pos, car.i)
        self.commit(car, occ, prev=(car.t, car.pos))
        # 充电同样新增未来占用并改变车辆可用时刻，必须让任务路径失败
        # 缓存失效；res.revision 已驱动 SIPP 区间缓存，这里同步任务层
        # 版本，避免 reuse_empty_failures 复用充电前的旧失败。
        self._reservation_rev += 1
        self._empty_failure_cache.clear()
        car.pos, car.t, car.head = final_pos, t_end, final_head
        # 充电后的临时停留点不是原 home；释放旧 home，避免永久封住车位。
        self.res.clear_park(old_home, car.i)
        self.res.set_park(final_pos, car.i, t_end)
        car.home = final_pos
        self._pos[car.i, 0] = final_pos[0]
        self._pos[car.i, 1] = final_pos[1]
        self.charge_receipts.append({
            "station": bay.station, "vehicle": car.agv,
            "assigned_station": bay.station,
            "arrive_queue_t": queue_arrival_t,
            "arrive_charger_t": t_arrive,
            "charge_start_t": t_arrive + 1,
            "charge_end_t": t_arrive + need,
            "full_t": t_arrive + need,
            "leave_charger_t": charger_release_t,
            "leave_t": charger_release_t,
            "exit_arrive_t": t_end if leave else None,
            "charger": list(bay.charger), "exit_cell": list(final_pos),
            "soc_start": round(soc_at_charger / self._capacity_ws, 6),
            "soc_end": round(car.soc / self._capacity_ws, 6),
        })
        return True

    def _initial_charge_pass(self):
        """正式派单前服务所有低电车辆；按站点、到站先后和车辆编号公平处理。"""
        if not self.energy_guard or not self.sc.charge_bays:
            return 0
        threshold = self._reserve_ws
        low = [c for c in self.cars if c.soc < threshold]
        if not low:
            return 0
        bays = sorted(self.sc.charge_bays.values(), key=lambda b: b.station)
        # 先按初始位置到站距离分配站点，再按 (站点, 编号) 顺序提交。这里
        # 不声称全局最优；任何无法安全到站的车都会留下 blocked 并最终使
        # 严格运行失败，而不是带着低 SOC 继续接单。
        assignments = {}
        for car in low:
            forced_sid = self.initial_charge_targets.get(car.i)
            if forced_sid in self.sc.charge_bays:
                assignments[car.i] = self.sc.charge_bays[forced_sid]
                continue
            reachable = []
            for bay in bays:
                f = self.g.field(bay.charger)
                d = int(f[car.pos[0], car.pos[1]])
                if d < INF and car.soc - d * self._work_rate_ws >= 0:
                    reachable.append((d, bay.station, bay))
            if not reachable:
                self.charge_blocked.append({"vehicle": car.agv,
                                            "reason": "无法到达任何充电站"})
                continue
            reachable.sort()
            # 通用场景选择最近可达站；队列容量由到站后的真实等待处理。
            _d, _sid, bay = reachable[0]
            assignments[car.i] = bay
        by_bay = {}
        for i, bay in assignments.items():
            by_bay.setdefault(bay.station, []).append(self.cars[i])
        done = 0
        for sid, cars in sorted(by_bay.items()):
            bay = self.sc.charge_bays[sid]
            for car in self._timed_initial(sorted(cars, key=lambda c: (
                    0 if bay.waits and car.pos == bay.waits[0] else
                    1 if bay.waits and car.pos == bay.waits[-1] else 2,
                    c.agv))):
                if not self.charge_car(car, bay, leave=True):
                    self.charge_blocked.append({
                        "vehicle": car.agv, "station": sid,
                        "reason": "充电路线/队列/退出无法安全提交"})
                    continue
                done += 1
        self.log(f"  初始充电：{done}/{len(low)} 辆完成，"
                 f"blocked={len(self.charge_blocked)}")
        return done

    def _nearest_charge_distance(self, cell: Coord) -> int:
        """D 到最近充电位的静态最短格数；无站/无路返回 INF。"""
        if not self.sc.charge_bays:
            return INF
        cached = self._charger_dist_cache.get(cell)
        if cached is not None:
            return cached
        best = INF
        for bay in self.sc.charge_bays.values():
            f = self.g.field(bay.charger)
            d = int(f[cell[0], cell[1]])
            if d < best:
                best = d
        self._charger_dist_cache[cell] = best
        return best

    def _recharge_before_dispatch(self, car) -> bool:
        """低电车先回充；失败时本单不派发并记录 blocked。"""
        if not self.energy_guard or not self.sc.charge_bays:
            return False
        if car.i in self._charge_failed_ids:
            if self._charge_failed_rev.get(car.i) == self._reservation_rev:
                return False
            # 其他车辆成功提交/撤段后，预约状态已经变化；允许基于新
            # 状态重新规划一次，而不是永久禁止该车自动回充。
            self._charge_failed_ids.discard(car.i)
            self._charge_failed_rev.pop(car.i, None)
        bay = min(self.sc.charge_bays.values(), key=lambda b: (
            int(self.g.field(b.charger)[car.pos[0], car.pos[1]]), b.station))
        if self.charge_car(car, bay, leave=True):
            self._charge_failed_ids.discard(car.i)
            self._charge_failed_rev.pop(car.i, None)
            return True
        self._charge_failed_ids.add(car.i)
        self._charge_failed_rev[car.i] = self._reservation_rev
        self.charge_blocked.append({"vehicle": car.agv, "station": bay.station,
                                    "reason": "运行中回充无法安全提交"})
        return False

    # -------------------------------------------------------------- 停车位分配
    def _park_pool(self, u: Coord, side: int, R: int = 4):
        """取笼点旁的候选停车格，只放在背货侧、且不占取笼点所在列。"""
        out = []
        for dx in range(-R, R + 1):
            if dx == 0 or (dx > 0) == (side > 0):
                continue
            for dy in range(-(R - abs(dx)), R - abs(dx) + 1):
                x, y = u[0] + dx, u[1] + dy
                if not (0 <= x < self.g.nx and 0 <= y < self.g.ny):
                    continue
                if not self.g.free[x, y] or (x, y) in self.special:
                    continue
                open4 = 0
                for ddx, ddy in DIRS:
                    xx, yy = x + ddx, y + ddy
                    if (0 <= xx < self.g.nx and 0 <= yy < self.g.ny
                            and self.g.free[xx, yy]):
                        open4 += 1
                score = (abs(dx) + abs(dy)) + (0 if open4 == 4 else 2.0)
                out.append((score, (x, y)))
        out.sort()
        return [c for _, c in out]

    def _assign_parking(self):
        n = len(self.cars)
        # 充电专项只有两个上料点、16 个任务，却投入 100 台车。按正式
        # 高强度货流的公式把所有车压到 U 旁会造成大规模归位死锁。稀疏
        # 任务保留官方初始车位作为待命点；正式五例（84 个 U）不进入此分支。
        if self.tasks and len({t.pick for t in self.tasks}) <= 2:
            for car in self.cars:
                car.home = car.pos
                car.home_u = min(
                    (t.pick for t in self.tasks),
                    key=lambda u: abs(u[0] - car.pos[0]) + abs(u[1] - car.pos[1]))
            self.parking = {car.pos for car in self.cars}
            self.log(f"  稀疏任务待命：{n} 台车保留初始车位")
            return
        cnt: dict = {}
        for t in self.tasks:
            cnt[t.pick] = cnt.get(t.pick, 0) + 1
        total = max(len(self.tasks), 1)
        if self.parking_mode == "peak":
            need = peak_parking(self.tasks, n, self.parking_window)
        elif self.parking_mode == "work":
            weight = {}
            for t in self.tasks:
                loaded = abs(t.pick[0] - t.drop[0]) + abs(t.pick[1] - t.drop[1])
                weight[t.pick] = weight.get(t.pick, 0) + loaded + 40
            total_weight = max(sum(weight.values()), 1)
            need = {u: max(1, int(round(n * w / total_weight)))
                    for u, w in weight.items()}
        elif self.parking_mode == "count0":
            need = {u: int(n * c / total) for u, c in cnt.items()}
        else:
            need = {u: max(1, int(round(n * c / total))) for u, c in cnt.items()}
        while sum(need.values()) > n:
            u = max((u for u in need if need[u] > (0 if self.parking_mode == "count0" else 1)),
                    key=lambda k: need[k], default=None)
            if u is None:
                u = max(need, key=lambda k: need[k])
            need[u] -= 1
        while sum(need.values()) < n:
            u = max(need, key=lambda k: need[k])
            need[u] += 1

        acc = {}
        for t in self.tasks:
            acc[t.pick] = acc.get(t.pick, 0) + t.drop[0] - t.pick[0]
        self._place_cars(need, {u: 1 if v >= 0 else -1 for u, v in acc.items()})

    def _place_cars(self, need, side):
        n = len(self.cars)
        # 车 → 取笼点：按曼哈顿距离贪心匹配
        pairs = []
        for car in self.cars:
            sx, sy = car.pos
            for u in need:
                pairs.append((abs(sx - u[0]) + abs(sy - u[1]), car.i, u))
        pairs.sort()
        left = dict(need)
        for d, ci, u in pairs:
            if left.get(u, 0) <= 0:
                continue
            car = self.cars[ci]
            if car.home_u is not None:
                continue
            car.home_u = u
            left[u] -= 1
        for car in self.cars:
            if car.home_u is None:
                car.home_u = max(need, key=lambda k: need[k])

        starts = {c.pos for c in self.cars}
        # 停车格半径随车数自适应：车越多停车带越密，密到一定程度车就回不到
        # 自己的取笼点，所以按「每个取笼点摊到几台车」放大搜索半径。
        per_u = n / max(len(need), 1)
        R = 4 if per_u <= 3.0 else int(-(-(per_u / 0.12) ** 0.5 // 1))
        if self.park_radius_max > 0:
            R = min(R, self.park_radius_max)
        self.log(f"  停车格半径 R={R}（每个取笼点约 {per_u:.1f} 台车）")
        used: set = set()

        def clash(cell, d=1):
            for dx in range(-d, d + 1):
                for dy in range(-(d - abs(dx)), d - abs(dx) + 1):
                    if (cell[0] + dx, cell[1] + dy) in used:
                        return True
            return False

        pools: dict = {}
        local_count = {}
        for car in self.cars:
            u = car.home_u
            if self.parking_mode == "density":
                # 只在近端布置与格点相邻方向数相当的车辆，余车保留初始位参与派单。
                local_count[u] = local_count.get(u, 0) + 1
                if local_count[u] > len(DIRS):
                    car.home = car.pos
                    used.add(car.pos)
                    continue
            if u not in pools:
                pools[u] = self._park_pool(u, side.get(u, 1), R)
            pool = pools[u]
            cell = None
            if car.pos in pool and not clash(car.pos):
                cell = car.pos                    # 起点本身合格，原地当停车位
            else:
                # 停车格之间保持至少 1 格间隔，保证每台车都有路回到自己的取笼点
                for c in pool:
                    if c not in used and c not in starts and not clash(c):
                        cell = c
                        break
                if cell is None and self.parking_mode == "density":
                    # 近端已满时留出间隔，避免把通道填成连续的停车带。
                    cell = car.pos
                if cell is None:
                    for c in pool:
                        if c not in used and c not in starts:
                            cell = c
                            break
                if cell is None:
                    for c in pool:
                        if c not in used:
                            cell = c
                            break
            if cell is None:
                cell = car.pos
            used.add(cell)
            car.home = cell
        self.parking = used

    def _box(self, cur: Coord, goal: Coord, m: int = 20):
        """改道用的局部搜索窗口：cur/goal 包围盒外扩 m 格。"""
        return (max(0, min(cur[0], goal[0]) - m),
                max(0, min(cur[1], goal[1]) - m),
                min(self.g.nx, max(cur[0], goal[0]) + m + 1),
                min(self.g.ny, max(cur[1], goal[1]) + m + 1))

    def _field_for(self, cache: dict, goal: Coord, base_avoid, extra=frozenset(),
                   cur: Coord | None = None, m: int = 20):
        """取到 goal 的距离场；带改道时只在局部窗口内重算并提前收工。"""
        if not extra:
            f = cache.get(goal)
            if f is None:
                f = self.g.field(goal, base_avoid)
                cache[goal] = f
            return f
        if self.field_cache:
            key = (goal, base_avoid, frozenset(extra))
            f = self._reroute_fields.get(key)
            if f is not None:
                self.field_cache_hits += 1
                return f
            f = self.g.field(goal, base_avoid | extra)
            if len(self._reroute_fields) >= 4000:
                self._reroute_fields.clear()
            self._reroute_fields[key] = f
            return f
        return self.g.field(goal, base_avoid | extra, self._box(cur, goal, m), cur)

    def _free_window(self, cell: Coord, t_from: int, dur: int, me: int) -> int:
        """返回最小的 t >= t_from，使 cell 在 [t, t+dur] 内对本车可用。"""
        t = t_from
        horizon = self.horizon
        row = self.res.occ.get(cell)
        p = self.res.park.get(cell)
        if p is not None and p[0] != me and t >= p[1]:
            return horizon + 1
        while t <= horizon:
            if p is not None and p[0] != me and t >= p[1]:
                return horizon + 1
            # 永久停车可能在当前保持窗口开始之后才生效。只在入口检查
            # t>=p[1] 会漏掉这种情况，导致规划阶段误以为 [t,t+dur] 空闲。
            if (p is not None and p[0] != me and t < p[1]
                    and t + dur >= p[1]):
                t = p[1]
                continue
            if row is not None:
                # 找 [t, t+dur] 内第一个已占用时刻；bytes.find 由 C 实现。
                end = min(horizon, t + dur)
                bad = row.find(b"\x01", t, end + 1)
                if bad < 0:
                    if t + dur <= horizon:
                        return t
                    return horizon + 1
                # bad 是当前保持区间内的第一个占用秒。原实现从 bad+1
                # 重新扫描；若后续是连续占用，会逐秒重复 find。这里直接
                # 跳到 bad 之后首个空闲字节，数学上等价于跳过连续 1 段。
                nxt = row.find(b"\x00", bad + 1, horizon + 1)
                if nxt < 0:
                    t = horizon + 1
                else:
                    t = nxt
            else:
                if t + dur <= horizon:
                    return t
                return horizon + 1
        return horizon + 1

    # ---------------------------------------------------------------- 初始归位
    def _timed_initial(self, cars):
        for car in cars:
            start = time.perf_counter()
            yield car
            elapsed = (time.perf_counter() - start) * 1000
            self.initial_max_ms = max(getattr(self, "initial_max_ms", 0), elapsed)

    def _reposition(self):
        """t=0 时每台车从官方初态格开到自己的停车格。"""
        for car in self.cars:
            self.res.set_park(car.pos, car.i, 0)
            if car.home != car.pos:
                self.res.set_park(car.home, car.i, 0)
            car.occupy(0, 0, car.pos, "start", car.head)
        park = frozenset(self.parking)
        moved = 0
        done = []
        for car in self._timed_initial(self.cars):
            if car.pos == car.home:
                car.t = 0
                continue
            u = car.home_u

            def fn(cur, av, hd, uu=u):
                f = self._field_for(self.fU, uu, frozenset(), av, cur)
                p = self.g.path(cur, uu, f, hd)
                if p is None and av:
                    p = self.g.path(cur, uu, self.g.field(uu, av), hd)
                return p

            r = self.plan_leg(car.pos, car.head, car.kind, car.i, u, fn, 0)
            if r is None:
                self.res.clear_park(car.home, car.i)
                car.home = car.pos
                car.t = 0
                continue
            occ_a, t_u, head_a = r
            other = park - {car.home}

            def fn2(cur, av, hd, hm=car.home, o=other):
                return self.g.local_path(cur, hm, 10, o | av, hd)

            r = self.plan_leg(u, head_a, car.kind, car.i, car.home, fn2, t_u)
            if r is None:
                self.res.clear_park(car.home, car.i)
                car.home = car.pos
                car.t = 0
                continue
            occ_b, t_home, head_b = r
            if (self.energy_guard and car.soc - sum(
                    1 for _t, _c, a, _h in occ_a + occ_b if a != "wait")
                    < self._reserve_ws):
                # 归位不是任务，但同样不能把低电车开到无法执行回充的位置。
                self.res.clear_park(car.home, car.i)
                car.home = car.pos
                car.t = 0
                continue
            self.commit(car, occ_a + occ_b, prev=(0, car.pos))
            car.head = head_b
            done.append((car, car.segs[0][2], t_home))
            moved += 1
        for car, start, t_home in done:
            self.res.clear_park(start, car.i)
            self.res.add([(0, start)])
            car.pos = car.home
            car.t = t_home
            self.res.set_park(car.home, car.i, t_home)
        for car in self.cars:
            self._pos[car.i, 0] = car.pos[0]
            self._pos[car.i, 1] = car.pos[1]
        self.log(f"  初始归位：{moved} 台车移动到停车格")

    def _nearby_standby(self, D: Coord, car: Car, park: frozenset,
                        occupied: frozenset):
        """在 D 附近找不挡装卸的临时等待格；只返回当前明确空闲的格子。"""
        R = self.near_radius
        x0, y0 = max(0, D[0] - R), max(0, D[1] - R)
        x1, y1 = min(self.g.nx, D[0] + R + 1), min(self.g.ny, D[1] + R + 1)
        out = []
        for x in range(x0, x1):
            for y in range(y0, y1):
                c = (x, y)
                if c == D or c in self.special or c in park or c in occupied:
                    continue
                if not self.g.free[x, y]:
                    continue
                if self.res.park.get(c) is not None:
                    continue
                out.append((abs(x - D[0]) + abs(y - D[1]), c))
        out.sort()
        return out[:self.near_max]

    # ------------------------------------------------------------------ 轨迹段
    def _plan_leg_greedy(self, start: Coord, head: int, kind: str, me: int,
                         target: Coord, path_fn, t0: int, hold: int = 0,
                         max_wait: int | None = None, route_kind=None,
                         cache_tag: str = "static", initial_path=None,
                         latest_target: int | None = None,
                         remaining_field=None, max_wait_target: int | None = None):
        """沿 path_fn(当前格, avoid) 给出的路径行走，遇阻等待、超时改道。

        hold 表示到达 target 后还要在该格连续占用多少秒（取笼/放笼），
        最后一步会连同这段占位一起检查。
        返回 (occ, 到达时刻, 到达朝向)，occ 覆盖 t0+1..到达。
        """
        self._prune_detail = None
        res = self.res
        occ_get = res.occ.get
        park_get = res.park.get
        edges = res.edges
        horizon = self.horizon
        cur, t = start, t0
        cur_row = occ_get(cur)
        cur_park = park_get(cur)
        # 失败候选占多数，不能在尚未确认整条路径成功前为每秒等待创建
        # tuple。steps 只记录每次真实移动及其等待/转向秒数；成功后再按
        # 原顺序展开为 occ，失败时直接丢弃，不影响 Reservation。
        steps: list[tuple] = []
        avoid: set = set()
        reroutes = 0
        mw = self.max_wait if max_wait is None else max_wait
        if self.decision_time and kind == "omni":
            # 全向车横移绕过单格阻塞只多走两格，长等待前先尝试绕行。
            mw = min(mw, 2)
        # static 与 serve() 的预估算路径共享；axis:<路段> 必须独立，
        # 否则同起终点的普通路径会绕过轴序包装 path_fn。
        cache_key = ((start, target, head, kind, cache_tag)
                     if self.path_cache else None)
        # initial_path 要么来自 _initial_static_path 新建的列表，要么由
        # 调用方一次性传入；本函数只读取并在改道时整体替换 path，不会
        # 原地修改，因此无需再复制。缓存命中分支仍会复制 LRU 中的 tuple。
        path = initial_path
        if path is None:
            path = self._static_paths.get(cache_key) if cache_key else None
            if path is not None:
                self.path_cache_hits += 1
                self._static_paths.move_to_end(cache_key)
                path = list(path)
            else:
                path = path_fn(start, frozenset(), head)
                if path is None:
                    return None
                if cache_key is not None and self.path_cache_size > 0:
                    self._static_paths[cache_key] = tuple(path)
                    self._static_paths.move_to_end(cache_key)
                    while len(self._static_paths) > self.path_cache_size:
                        self._static_paths.popitem(last=False)
                        self.path_cache_evictions += 1
        i = 1
        while i < len(path):
            if latest_target is not None and self.deadline_lower_bound:
                # 只能对“当前格/当前时刻”做整段否决：从这里出发的任何
                # 四向路径都至少还需曼哈顿距离那么多秒。不能对某个候选
                # 下一整段设界，因为换邻格/换路线仍可能成功。
                remaining = (abs(cur[0] - target[0])
                             + abs(cur[1] - target[1]))
                if t + remaining > latest_target:
                    self._prune_detail = (
                        target, cur, t, t, remaining, latest_target,
                        cur == target, True)
                    self._legfail["超过最晚到达"] = self._legfail.get(
                        "超过最晚到达", 0) + 1
                    return None
            nxt = path[i]
            nxt_row = occ_get(nxt)
            nxt_park = park_get(nxt)
            nd = DIR_OF[(nxt[0] - cur[0], nxt[1] - cur[1])]
            turn = 0 if kind == "omni" else rot_seconds(head, nd, "diff", self.rt)
            te = t + turn + 1
            last = (nxt == target)
            wmax = ((self.max_wait_target if max_wait_target is None
                     else max_wait_target) if last else mw)
            ok = False
            w = 0
            cur_scan_from = t + 1
            cur_bad_t = INF
            while w <= wmax:
                if latest_target is not None:
                    # 对 target==nxt，te 是这条路线的实际最早到达时刻；
                    # 终点被占/方向转向导致的超时可以安全否决本路线。
                    earliest_arrival = te if last else None
                    # 非终点的整段下界检查只放在 while 的当前格入口；
                    # 不能因 nxt 这一条候选路径来不及就否决所有路线。
                    if (earliest_arrival is not None
                            and earliest_arrival > latest_target):
                        self._prune_detail = (
                            target, nxt, t0, te, 0,
                            latest_target, last, self.deadline_lower_bound)
                        self._legfail["超过最晚到达"] = self._legfail.get(
                            "超过最晚到达", 0) + 1
                        return None
                parked_other = (nxt_park is not None and te >= nxt_park[1]
                                and nxt_park[0] != me)
                if parked_other or (nxt_row is not None and te <= horizon
                                    and nxt_row[te]):
                    # 他车无限期停车占位在本候选规划期间不会消失；占用
                    # 一直延伸到 horizon 时也同样不可能等到空闲。直接结束
                    # 本次等待尝试，但仍按原 wmax 判定为等待耗尽并改道，
                    # 不改变最大等待策略或失败语义。
                    if parked_other:
                        w = wmax + 1
                        break
                    if te >= horizon:
                        w = wmax + 1
                        break
                    # 内联 next_free：此处已经持有该格 row/park，避免在
                    # 每秒百万级查询中重复查字典和函数调用。从 te+1 找
                    # 首个零字节，跳过整个连续占用区间；w 按真实等待秒数
                    # 累加，不能把 bytes.find 的跳跃误记为 1 秒。
                    nf = nxt_row.find(b"\x00", te + 1, horizon + 1)
                    if nf < 0:
                        w = wmax + 1
                        break
                    step = max(1, nf - te)
                    te += step
                    w += step
                    continue
                if (nxt, cur, te - 1) not in edges:
                    good = True
                    k0, k1 = t + 1, te - 1
                    if k0 <= k1:
                        if (cur_park is not None and cur_park[0] != me
                                and k1 >= cur_park[1]):
                            good = False
                            cur_bad_t = min(cur_bad_t, cur_park[1])
                        elif cur_row is not None and k1 >= cur_scan_from:
                            # k0 固定为 t+1，k1 随 te 单调增大。只扫描
                            # 上次右端之后的新后缀；首次发现占用后，
                            # 它必然一直落在后续等待区间内。
                            scan_end = min(horizon, k1) + 1
                            if cur_scan_from < scan_end:
                                bad = cur_row.find(
                                    b"\x01", cur_scan_from, scan_end)
                                if bad >= 0 and bad < cur_bad_t:
                                    cur_bad_t = bad
                                cur_scan_from = scan_end
                            if cur_bad_t <= k1:
                                good = False
                    if good and last and hold:
                        k1 = te + hold
                        if (nxt_park is not None and nxt_park[0] != me
                                and k1 >= nxt_park[1]):
                            good = False
                        elif nxt_row is not None and te <= horizon:
                            if nxt_row.find(b"\x01", te,
                                            min(horizon, k1) + 1) >= 0:
                                good = False
                    if good:
                        ok = True
                        break
                    if not good and cur_bad_t <= te - 1:
                        # 当前格等待区间已经包含他车占用；继续增加 te
                        # 不会让该占用离开 [t+1,te-1]，只能换路线。
                        self._legfail["当前格等待被占提前改道"] = (
                            self._legfail.get("当前格等待被占提前改道", 0) + 1)
                        w = wmax + 1
                        break
                te += 1
                w += 1
            if not ok:
                if last:
                    self._legfail["终点被占"] = self._legfail.get("终点被占", 0) + 1
                    return None
                reroutes += 1
                if reroutes > self.max_reroute:
                    self._legfail["改道耗尽"] = self._legfail.get("改道耗尽", 0) + 1
                    return None
                # 先做局部绕行：小窗口内绕开阻塞格，再接回原路径。
                # 整段重算的窗口在长距离载货段上几乎等于全图，代价高一个量级。
                j = min(i + self.detour_radius, len(path) - 1)
                if j > i:
                    det = self.g.local_path(cur, path[j], self.detour_radius,
                                             avoid | {nxt}, head,
                                             use_cache=self.local_cache,
                                             python_small=self.python_small)
                    if det is not None and len(det) > 1:
                        path = [cur] + det[1:] + path[j + 1:]
                        i = 1
                        continue
                avoid.add(nxt)
                if self.avoid_keep > 0 and len(avoid) > self.avoid_keep:
                    # 只保留最近几个阻塞格：它们只是某一时刻被占，并非永久障碍。
                    avoid = set(list(avoid)[-self.avoid_keep:])
                if self.use_astar:
                    p2 = self.g.astar_path(
                        cur, target, avoid,
                        self._box(cur, target, 20), head)
                else:
                    p2 = path_fn(cur, frozenset(avoid), head)
                if p2 is None or len(p2) < 2:
                    self._legfail["改道无路"] = self._legfail.get("改道无路", 0) + 1
                    return None
                path = p2
                i = 1
                continue
            wait = te - (t + turn + 1)
            nh = nd if kind != "omni" else head     # 全向车保持朝向平移
            steps.append((t, te, cur, nxt, head, nh, wait, turn))
            t, cur, head = te, nxt, nh
            cur_row, cur_park = nxt_row, nxt_park
            i += 1
        occ: list = []
        for prev_t, te, cell, nxt, old_head, new_head, wait, turn_s in steps:
            for k in range(prev_t + 1, prev_t + 1 + wait):
                occ.append((k, cell, "wait", old_head))
            for k in range(prev_t + 1 + wait, te):
                occ.append((k, cell, "turn", old_head))
            occ.append((te, nxt, "move", new_head))
        return occ, t, head

    def _axis_path(self, start: Coord, target: Coord, kind: str):
        """统一的正交轴序路径，不读取任务编号或点位历史。

        empty/return 先 y 后 x，loaded 先 x 后 y；若任一格被障碍占用，
        返回 None，由距离场绕行，避免在非网格地图上生造非法路径。
        """
        if kind == "loaded":
            axes = (0, 1)
        else:
            axes = (1, 0)
        path = [start]
        x, y = start
        for axis in axes:
            goal = target[axis]
            if (x, y)[axis] == goal:
                continue
            step = 1 if goal > (x, y)[axis] else -1
            n = abs(goal - (x, y)[axis])
            for _ in range(n):
                if axis == 0:
                    x += step
                else:
                    y += step
                if not (0 <= x < self.g.nx and 0 <= y < self.g.ny
                        and self.g.free[x, y]):
                    return None
                path.append((x, y))
        return path

    def plan_leg(self, start: Coord, head: int, kind: str, me: int,
                 target: Coord, path_fn, t0: int, hold: int = 0,
                 max_wait: int | None = None, route_kind: str | None = None,
                 tid: str | None = None, initial_path=None,
                 latest_target: int | None = None, remaining_field=None,
                 max_wait_target: int | None = None):
        """先跑快速贪心；失败时用完整时空 A* 兜底。

        两种方法使用同一 Reservation 约束。A* 只是寻找另一条合法的等待/
        绕行序列，不会降低截止、占用或对向边标准。
        """
        axis_active = False
        if self.axis_routing and route_kind:
            axis = self._axis_path(start, target, route_kind)
            if axis is not None and len(axis) > 1:
                original_fn = path_fn

                def path_fn(cur, av, hd, p=axis, fn=original_fn):
                    # 初始路径使用统一轴序；需要绕开具体阻塞时仍回到
                    # 距离场，不能让轴序规则忽略 av 中的实际占用。
                    if av:
                        return fn(cur, av, hd)
                    return list(p)

                axis_active = True
        sipp_allowed = self.spacetime_fallback and not (
            self.sipp_boost_only and me >= 0
            and tid not in self.priority_boost)
        if (self.sipp_after_candidates > 0
                and getattr(self, "_active_attempt_index", 0)
                < self.sipp_after_candidates):
            sipp_allowed = False
        if (self.sipp_repair_only and self._dispatch_round == 0
                and not self.priority_boost
                and not (self.sipp_after_candidates > 0
                         and getattr(self, "_active_attempt_index", 0)
                         >= self.sipp_after_candidates)):
            # 普通任务首轮先扫描车辆；显式设置紧迫余量时，截止余量小的
            # 任务可在首轮直接使用 SIPP，避免拥堵导致无车可派。
            urgent_task = (self.sipp_urgent_slack > 0
                            and self._active_task is not None
                            and self._active_task.deadline
                            - self._active_task.arrive
                            <= self.sipp_urgent_slack)
            if (urgent_task and self.sipp_urgent_max_candidates > 0
                    and self._active_candidate_count
                    > self.sipp_urgent_max_candidates):
                urgent_task = False
            if not urgent_task:
                sipp_allowed = False
        if route_kind == "return" and not self.sipp_return:
            sipp_allowed = False
        if route_kind == "empty" and not self.sipp_empty:
            sipp_allowed = False
        failure_cache_key = None
        cache_eligible = (
            (self.reuse_empty_failures and route_kind == "empty"
             and latest_target is not None and max_wait is not None)
            or (self.reuse_resource_failures
                and route_kind in ("empty", "loaded", "return")
                and max_wait is not None))
        if cache_eligible:
            resource_scope = bool(
                self.reuse_resource_failures
                and route_kind in ("empty", "loaded", "return"))
            # 纯资源失败只有在 _prune_detail is None 时才写入，因此可在
            # resource 作用域省略 latest_target；旧 empty 缓存仍保留截止
            # 键。路径函数可能因 U/D、base 避让或 axis 包装不同而不同，
            # route_kind、target 和等待配置均进入键。
            deadline_key = None if resource_scope else latest_target
            failure_cache_key = (
                self._reservation_rev,
                "resource" if resource_scope else "deadline",
                me, start, target, head, kind, t0,
                hold, max_wait, deadline_key, self.max_reroute,
                self.detour_radius, self.avoid_keep, self.axis_routing,
                bool(self.spacetime_fallback), self.sipp_repair_only,
                self.sipp_after_candidates, self._dispatch_round,
                route_kind, max_wait_target,
                self.sipp_attempt_states, self.sipp_task_states,
                self.sipp_max_states, self.sipp_weight,
                bool(sipp_allowed))
            if failure_cache_key in self._empty_failure_cache:
                self.empty_failure_cache_hits += 1
                return None
        r = self._plan_leg_greedy(
            start, head, kind, me, target, path_fn, t0, hold, max_wait,
            route_kind=route_kind if axis_active else None,
            cache_tag=f"axis:{route_kind}" if axis_active else "static",
            initial_path=initial_path, latest_target=latest_target,
            remaining_field=remaining_field,
            max_wait_target=max_wait_target)
        if r is not None or not sipp_allowed:
            if r is None and failure_cache_key is not None and self._prune_detail is None:
                self._remember_empty_failure(failure_cache_key)
            return r
        task_key = None
        state_budget = self.sipp_attempt_states
        if self.sipp_task_states > 0:
            task = getattr(self, "_active_task", None)
            if task is not None:
                # 在线修复仍属于同一次决策，共享原任务的搜索预算。
                task_key = (task.tid, 0 if self.decision_time else getattr(self, "_dispatch_round", 0))
                spent = self._sipp_task_spent.get(task_key, 0)
                remaining = self.sipp_task_states - spent
                if remaining <= 0:
                    self._sipp_state_budget_exhausted += 1
                    if failure_cache_key is not None and self._prune_detail is None:
                        self._remember_empty_failure(failure_cache_key)
                    return None
                state_budget = (remaining if state_budget <= 0
                                else min(state_budget, remaining))
        stats = self.sipp_stats.setdefault(
            route_kind or "other",
            dict(calls=0, ok=0, fail=0, timeout=0, states=0, seconds=0.0,
                 max_ms=0.0, max_states=0))
        stats["calls"] += 1
        self._sipp_last_states = 0
        self._sipp_last_timeout = False
        started = time.perf_counter()
        if state_budget > 0:
            previous_state_budget = self.sipp_max_states
            self.sipp_max_states = min(previous_state_budget, state_budget)
        previous_deadline = getattr(self, "_active_deadline", self.horizon)
        if self.decision_time and latest_target is not None:
            # 空驶到达后还须完成装卸和载货，不能把整单截止都给空驶搜索。
            self._active_deadline = min(previous_deadline, latest_target + hold)
        try:
            sr = self._plan_leg_sipp(start, head, kind, me, target, t0, hold,
                                     route_kind=route_kind)
        finally:
            self._active_deadline = previous_deadline
            if state_budget > 0:
                self.sipp_max_states = previous_state_budget
        if task_key is not None:
            self._sipp_task_spent[task_key] = (
                self._sipp_task_spent.get(task_key, 0)
                + self._sipp_last_states)
        call_ms = (time.perf_counter() - started) * 1000.0
        stats["seconds"] += call_ms / 1000.0
        stats["max_ms"] = max(stats["max_ms"], round(call_ms, 3))
        stats["states"] += self._sipp_last_states
        stats["max_states"] = max(stats["max_states"], self._sipp_last_states)
        if self._sipp_last_timeout:
            stats["timeout"] += 1
        if sr is None:
            stats["fail"] += 1
            if failure_cache_key is not None and self._prune_detail is None:
                self._remember_empty_failure(failure_cache_key)
        else:
            stats["ok"] += 1
            if failure_cache_key is not None:
                self._empty_failure_cache.pop(failure_cache_key, None)
        return sr

    def _remember_empty_failure(self, key):
        """只记录完整搜索（含启用的兜底）均失败的纯资源路径结果。"""
        self._empty_failure_cache[key] = None
        if len(self._empty_failure_cache) > 200000:
            self._empty_failure_cache.clear()

    def _safe_intervals(self, cell: Coord, me: int, horizon: int, start: int = 0):
        """返回 cell 对 me 开放的连续整数区间 [a,b]（含端点）。

        他车 occ 的 1 与 park 的永久占位是阻塞；本车旧预约不阻塞。区间
        仅计算 [start, horizon] 的交集。SIPP 的到达时刻单调递增，
        已经结束的历史预约无需参与排序、合并和邻居扩展。
        """
        reservation_rev = self.res.revision
        if self._safe_interval_cache_rev != reservation_rev:
            self._safe_interval_cache.clear()
            self._safe_interval_cache_rev = reservation_rev
        cache_key = (me, cell, start, horizon)
        cached = self._safe_interval_cache.get(cache_key)
        if cached is not None:
            self.safe_interval_cache_hits += 1
            return cached
        # 已经过期的预约无需逐条扫描。occ 是所有车辆的并集，
        # 只有全空时才能跳过区间索引，永久停车仍独立截断。
        row = self.res.occ.get(cell)
        if row is not None and row.find(b"\x01", start, horizon + 1) < 0:
            p = self.res.park.get(cell)
            end = min(horizon, p[1]-1) if p and p[0] != me else horizon
            return [(start, end)] if start <= end else []
        blocked = []
        for a, b, other in self.res.interval_index.get(cell, ()):
            if b >= start and a <= horizon and other != me:
                blocked.append((max(start, a), min(horizon, b)))
        p = self.res.park.get(cell)
        if p is not None and p[0] != me and p[1] <= horizon:
            blocked.append((max(start, p[1]), horizon))
        blocked.sort()
        merged = []
        for a, b in blocked:
            if merged and a <= merged[-1][1] + 1:
                if b > merged[-1][1]:
                    merged[-1] = (merged[-1][0], b)
            else:
                merged.append((a, b))
        free = []
        cur = start
        for a, b in merged:
            if cur < a:
                free.append((cur, a - 1))
            cur = max(cur, b + 1)
            if cur > horizon:
                break
        if cur <= horizon:
            free.append((cur, horizon))
        self._safe_interval_cache[cache_key] = free
        # 单次 SIPP 可能访问大量格；限制每个预约版本的缓存规模，避免把
        # 全图 × 多 horizon 的区间长期保留。提交/回滚会整体清空。
        if len(self._safe_interval_cache) > 60000:
            self._safe_interval_cache.clear()
        return free

    def _row_intervals(self, cell, me, start, horizon, own):
        # 字节行是所有车的并集。涉及本车已提交段或没有属主的占用时按原索引精确识别。
        if cell in own or cell in self.res.anonymous:
            return self._safe_intervals(cell, me, horizon, start)
        park = self.res.park.get(cell)
        if park and park[0] != me and park[1] <= horizon:
            horizon = park[1] - 1
        if start > horizon:
            return []
        row = self.res.occ.get(cell)
        if row is None:
            return [(start, horizon)]
        # 直接找 0→1、1→0 边界，避免遍历和排序历史区间。
        stop = horizon + 1
        a = row.find(1, start, stop)
        if a < 0:
            return [(start, horizon)]
        free = []
        while a >= 0:
            if a > start:
                free.append((start, a - 1))
            start = row.find(0, a + 1, stop)
            if start < 0:
                return free
            a = row.find(1, start + 1, stop)
        free.append((start, horizon))
        return free

    def _plan_leg_sipp(self, start: Coord, head: int, kind: str, me: int,
                       target: Coord, t0: int, hold: int = 0,
                       route_kind: str | None = None, avoid_cell=None):
        """有界 SIPP：以 (cell, 安全区间, 朝向) 为状态。

        等待可以在同一安全区间内完成，因此不必逐秒扩展。转向占用当前格，
        移动在 nt 时刻到达新格；对向边按离开时刻 nt-1 检查。父链保存
        实际等待/转向秒数，最终展开成与 greedy 相同的逐秒 occ。
        """
        import heapq

        self._sipp_last_states = 0
        self._sipp_last_timeout = False
        deadline = min(self.horizon, int(getattr(self, "_active_deadline",
                                                  self.horizon)))
        horizon = deadline
        if t0 > horizon:
            return None
        started = time.perf_counter()
        # 长距离路段仍允许全程搜索，但状态数/墙钟有硬上限。距离启发式
        # 使用静态场；没有目标场时退化为曼哈顿距离。
        f = self.fD.get(target)
        if f is None:
            f = self.fU.get(target)
        if f is None:
            f = self._sipp_h_fields.get(target)
            if f is None:
                f = self.g.field(target)
                self._sipp_h_fields[target] = f

        def h(cell):
            v = int(f[cell[0], cell[1]])
            return v if v < INF else abs(cell[0] - target[0]) + abs(cell[1] - target[1])

        intervals = {}
        own = {pos for a,b,pos in self.res.car_intervals.get(me, ()) if b >= t0 and a <= horizon}
        edges = self.res.edges
        diff = kind == "diff"
        if diff:
            quarter = int(self.rt["旋转耗时(秒)"]["差速"])
            turns = (0,quarter,2*quarter,quarter)

        def safe(cell):
            out = intervals.get(cell)
            if out is None:
                out = self._row_intervals(cell, me, t0, horizon, own)
                intervals[cell] = out
            return out

        def containing(cell, t):
            for a, b in safe(cell):
                if a <= t <= b:
                    return (a, b)
            return None

        if t0 + h(start) + hold > horizon:
            return None
        start_iv = containing(start, t0)
        if start_iv is None:
            return None
        # state=(cell, head, iv_a, iv_b)；值为最早到达时间。同一状态保留
        # 多个到达时间没有必要：更早到达可等待到任意较晚可行出发时刻。
        s0 = (start, head, start_iv[0], start_iv[1])
        best = {s0: t0}
        # 父链必须区分同一状态的不同到达时刻。后继可能先于前驱被更新而
        # 展开；若只以 state 为键，前驱后来取得更早 arr 会改写父链，使
        # 已生成后继的 tprev 与上一步 arr 脱节。
        parent = {}
        neighbors = self.__dict__.setdefault("_static_adj", {})
        w = self.sipp_weight
        heap = [(t0 + w * h(start), t0, start, head,
                 start_iv[0], start_iv[1])]
        explored = 0
        target_state = None
        target_key = None
        max_states = self.sipp_max_states

        while heap and explored < max_states:
            _, t, cur, hd, ia, ib = heapq.heappop(heap)
            state = (cur, hd, ia, ib)
            if best.get(state) != t:
                continue
            explored += 1
            if cur == target:
                # 到达后还需连续 hold 秒。当前区间必须覆盖整个占用；若
                # 区间不够，不能寄希望于“目标格被占时继续装卸”。
                if t + hold <= ib and t + hold <= horizon:
                    target_state = state
                    target_key = (state, t)
                    break
            if (self.sipp_time_s > 0
                    and time.perf_counter() - started > self.sipp_time_s):
                self._sipp_last_timeout = True
                self._legfail["SIPP超时"] = self._legfail.get("SIPP超时", 0) + 1
                break
            adjacent = neighbors.get(cur)
            if adjacent is None:
                adjacent = []
                for nd, (dx,dy) in enumerate(DIRS):
                    nx, ny = cur[0]+dx, cur[1]+dy
                    if 0 <= nx < self.g.nx and 0 <= ny < self.g.ny and self.g.free[nx,ny]:
                        adjacent.append((nd,(nx,ny)))
                neighbors[cur] = adjacent
            for nd, nxt in adjacent:
                if nxt == avoid_cell:
                    continue
                if diff:
                    nh, extra = nd, turns[(nd-hd) & 3]
                else:
                    nh, extra = hd, 0
                # arr0 是到达邻格的最早时刻，arr0-1 是当前格最后被占用
                # 的时刻。安全区间包含 ib，所以 arr0-1 == ib 仍可离开；
                # 例如无转向、t=ib 时可在 ib 出发、ib+1 到达邻格。
                arr0 = t + 1 + extra
                if arr0 - 1 > ib:
                    # 当前安全区间内无法完成转向/离开；等待到下一区间也
                    # 不能在已阻塞的当前格中进行，因此该方向无解。
                    continue
                # 在到达格的安全区间内选择最早到达时刻，同时满足对向边。
                # 区间已按时间升序排列，最早到达超过 ib+1 就不能再等。
                spans = intervals.get(nxt)
                if spans is None:
                    spans = intervals[nxt] = self._row_intervals(nxt, me, t0, horizon, own)
                for na, nb in spans:
                    if na > ib + 1:
                        break
                    if nb < arr0:
                        continue
                    arr = arr0 if arr0 >= na else na
                    if (nxt, cur, arr - 1) in edges:
                        # 对向边只在该离开时刻冲突；尝试当前区间内更晚
                        # 的到达时刻，而不是立刻放弃整个安全区间。
                        arr += 1
                        while arr <= nb and arr - 1 <= ib:
                            if (nxt, cur, arr - 1) not in edges:
                                break
                            arr += 1
                        else:
                            continue
                    if arr > nb or arr - 1 > ib:
                        continue
                    nstate = (nxt, nh, na, nb)
                    if arr >= best.get(nstate, horizon + 1):
                        continue
                    remaining = h(nxt)
                    if arr + remaining + hold > horizon:
                        break
                    best[nstate] = arr
                    parent[(nstate, arr)] = (
                        (state, t), t, arr, extra, cur, nxt, hd, nh)
                    heapq.heappush(heap, (arr + w * remaining, arr, nxt,
                                          nh, na, nb))
                    break
        self._sipp_last_states = explored
        if target_state is None:
            self._legfail["SIPP失败"] = self._legfail.get("SIPP失败", 0) + 1
            return None

        # 回溯：每一步给出上一状态的到达时刻 t、本状态到达 arr、转向秒数。
        steps = []
        key = target_key
        while key in parent:
            prev_key, tprev, arr, extra, cur, nxt, hd, nh = parent[key]
            steps.append((tprev, arr, extra, cur, nxt, hd, nh))
            key = prev_key
        steps.reverse()
        expected_t = t0
        for tprev, arr, *_ in steps:
            if tprev != expected_t or arr <= tprev:
                self._legfail["SIPP父链断裂"] = (
                    self._legfail.get("SIPP父链断裂", 0) + 1)
                return None
            expected_t = arr
        occ = []
        for tprev, arr, extra, cur, nxt, hd, nh in steps:
            # arr-extra 为移动前最后时刻；tprev+1..arr-1 在当前格等待/转向。
            move_te = arr
            for tt in range(tprev + 1, move_te):
                act = "turn" if extra > 0 and tt >= arr - extra else "wait"
                # 与 greedy 一致：转向过程中保持旧朝向，移动到新格时才
                # 记录新朝向；验证器据此核对最后 extra 秒均为 turn。
                occ.append((tt, cur, act, hd))
            occ.append((move_te, nxt, "move", nh))
        return occ, best[target_state], target_state[1]

    def _plan_leg_spacetime(self, start: Coord, head: int, kind: str, me: int,
                            target: Coord, t0: int, hold: int = 0):
        """在 (x,y,朝向/时间) 上做有界 A*，允许等待、转向和四邻接移动。

        状态按时间分层；同一格子、同一朝向保留最早到达即可，因为更早到达
        总能通过等待重现较晚状态。搜索上限为 horizon，不读取任何算例常数。
        """
        import heapq

        res = self.res
        # 只在局部邻域和本任务截止时间内搜索。全图、整轮的时空 A* 状态数
        # 不可控；这里的职责是解决“一小段路被其他任务短暂占用”，而不是
        # 在数千台车间做全局路径规划。
        radius = 24
        x0 = max(0, min(start[0], target[0]) - radius)
        y0 = max(0, min(start[1], target[1]) - radius)
        x1 = min(self.g.nx, max(start[0], target[0]) + radius + 1)
        y1 = min(self.g.ny, max(start[1], target[1]) + radius + 1)
        horizon = min(self.horizon, int(getattr(self, "_active_deadline",
                                                self.horizon)))
        if not (x0 <= target[0] < x1 and y0 <= target[1] < y1):
            return None
        rt = self.rt
        ps_turn = int(rt["旋转耗时(秒)"]["全向" if kind == "omni" else "差速"])
        # 候选距离用静态曼哈顿下界；障碍地图只会增加真实代价。
        h0 = abs(start[0] - target[0]) + abs(start[1] - target[1])
        start_state = (t0, start, head)
        # 时间是状态的一部分：晚到的同一格/朝向可能对应不同的被占用窗口，
        # 不能仅保留最早到达而丢弃。父链保存完整状态。
        best = {start_state: 0}
        parent = {}
        heap = [(t0 + h0, t0, start, head)]
        target_state = None
        explored = 0
        max_states = 20000

        def cell_free(cell, t_from, t_to, allow_me=True):
            if t_from < 0 or t_to > horizon:
                return False
            row = res.occ.get(cell)
            if row is not None:
                end = min(horizon, t_to)
                if t_from <= end and row.find(b"\x01", t_from, end + 1) >= 0:
                    return False
            p = res.park.get(cell)
            if (p is not None and (allow_me and p[0] != me)
                    and t_to >= p[1]):
                return False
            return True

        while heap and explored < max_states:
            item = heapq.heappop(heap)
            _, t, cur, hd = item
            if not isinstance(hd, int):
                raise RuntimeError(f"bad heap item={item!r}")
            state = (t, cur, hd)
            if state not in best:
                continue
            explored += 1
            if cur == target:
                # 到达目标后，hold 时段必须一直可占用。
                if cell_free(target, t, t + hold, allow_me=False):
                    target_state = state
                    break
            if t >= horizon:
                continue
            # 普通等待/转向同样占用当前格，不能因为不移动就跳过检查。
            if not cell_free(cur, t + 1, t + 1):
                continue

            # 等待一秒；原地转向作为连续等待处理，不改变位置。
            # event=(类型, 旧格, 新格, 旧朝向, 新朝向)。
            candidates = [(cur, hd, t + 1, ("wait", cur, cur, hd, hd))]
            for nd, (dx, dy) in enumerate(DIRS):
                nx_, ny_ = cur[0] + dx, cur[1] + dy
                if not (x0 <= nx_ < x1 and y0 <= ny_ < y1):
                    continue
                if not self.g.free[nx_, ny_]:
                    continue
                nt = t + 1
                nh = hd
                if kind == "diff" and nd != hd:
                    nt += ps_turn * min(abs(nd - hd), 4 - abs(nd - hd))
                    nh = nd
                nxt = (nx_, ny_)
                if nt > horizon:
                    continue
                # 当前格在转向/等待期间持续占用，目标格在到达时刻占用。
                if not cell_free(cur, t + 1, nt):
                    continue
                if not cell_free(nxt, nt, nt):
                    continue
                # 对向边按实际离开当前格的时刻 t_move 检查，而不是转向前
                # 的 t；移动事件的前一时刻为 nt-1。
                t_move = nt - 1
                if (nxt, cur, t_move) in res.edges:
                    continue
                candidates.append((nxt, nh, nt, ("move", cur, nxt, hd, nh)))

            for nxt, nh, nt, event in candidates:
                nstate = (nt, nxt, nh)
                if nstate in best:
                    continue
                best[nstate] = len(best)
                parent[nstate] = (state, event)
                h = abs(nxt[0] - target[0]) + abs(nxt[1] - target[1])
                heapq.heappush(heap, (nt + h, nt, nxt, nh))

        if target_state is None:
            self._legfail["时空搜索失败"] = self._legfail.get("时空搜索失败", 0) + 1
            return None

        # 回溯事件并展开成逐秒 (t, cell, action, head)。
        events = []
        key = target_state
        while key in parent:
            prev_key, event = parent[key]
            events.append((prev_key[0], key[0], event))
            key = prev_key
        events.reverse()
        occ = []
        arrival = t0
        final_head = target_state[2]
        for t_before, t_after, event in events:
            kind_event, old_cell, cell, old_head, nh = event
            if kind_event == "wait":
                act = "turn" if nh != old_head else "wait"
                for tt in range(t_before + 1, t_after + 1):
                    occ.append((tt, old_cell, act, nh))
            else:
                # t_before+1 .. t_after-1 为差速转向，最后一秒移动。
                for tt in range(t_before + 1, t_after):
                    occ.append((tt, old_cell, "turn", old_head))
                occ.append((t_after, cell, "move", nh))
            arrival = t_after
        return occ, arrival, final_head

    def _park_future_free(self, cell: Coord, t0: int, me: int) -> bool:
        """检查车辆从 t0 起持续停在 cell 是否撞上车他已承诺的轨迹。

        park 表示无限期占位。只检查本次回程最后一秒是不够的：先提交的
        其他车辆可能已经预约该格的未来时刻，必须拒绝这种永久占位。
        """
        if not (0 <= t0 <= self.horizon):
            return False
        p0 = self.res.park.get(cell)
        if p0 is not None and p0[0] != me and self.horizon >= p0[1]:
            return False
        for a, b, other in self.res.interval_index.get(cell, ()):
            if other != me and b >= t0:
                return False
        return True

    def commit(self, car: Car, occ: list, prev=None, me=None):
        self.res.add([(t, c) for t, c, _, _ in occ], prev,
                     me=car.i if me is None else me)
        for t, c, a, h in occ:
            car.occupy(t, t, c, a, h)
            if a == "move":
                car.dist += 1
            if a != "wait":
                if a != "charge":
                    car.work += 1
                    car.soc -= 1
                else:
                    car.charges += 1
                    car.soc = min(self._capacity_ws,
                                  car.soc + self._charge_rate_ws)

    def _initial_static_path(self, start: Coord, target: Coord, head: int,
                             kind: str, path_fn):
        """取得候选首段静态路径，并写入与 plan_leg 相同的 LRU。"""
        cache_key = ((start, target, head, kind, "static")
                     if self.path_cache else None)
        if cache_key is not None:
            cached = self._static_paths.get(cache_key)
            if cached is not None:
                self.path_cache_hits += 1
                self._static_paths.move_to_end(cache_key)
                return list(cached)
        path = path_fn(start, frozenset(), head)
        if (path is not None and cache_key is not None
                and self.path_cache_size > 0):
            self._static_paths[cache_key] = tuple(path)
            self._static_paths.move_to_end(cache_key)
            while len(self._static_paths) > self.path_cache_size:
                self._static_paths.popitem(last=False)
                self.path_cache_evictions += 1
        return path

    def _path_turn(self, path, head: int, kind: str) -> int:
        if kind == "omni":
            # 原实现对全向车只更新 h，tot 始终为 0；无需遍历路径求方向。
            return 0
        tot, h = 0, head
        for i in range(1, len(path)):
            nd = DIR_OF[(path[i][0] - path[i - 1][0], path[i][1] - path[i - 1][1])]
            if kind != "omni":
                tot += rot_seconds(h, nd, "diff", self.rt)
            h = nd
        return tot

    # -------------------------------------------------------------------- 派单
    def _reserve_tail(self):
        """为最后一批任务预留专车。

        最后一批任务到达时，停在它取笼点的车往往都在忙别的，空驶延误能到
        100 秒以上，直接决定「最后放笼时刻」。这里给最后一批涉及的每个取笼点
        按任务数预留车，并禁止它们接会拖到最后的活，保证任务到达时车就在旁边。
        """
        self.tail_cars: dict = {}
        self.tail_reserved_u: dict[int, Coord] = {}
        self._tail_reserve_from = 0.0
        if not self.tasks:
            return
        last_arr = max(t.arrive for t in self.tasks)
        reserve_from = last_arr - self.tail_reserve_window
        self._tail_reserve_from = reserve_from
        need: dict = {}
        for t in self.tasks:
            if t.arrive >= reserve_from:
                need[t.pick] = need.get(t.pick, 0) + 1
        used: set = set()
        for u, k in sorted(need.items(), key=lambda z: -z[1]):
            cand = []
            for car in self.cars:
                if car.i in used:
                    continue
                d = abs(car.home[0] - u[0]) + abs(car.home[1] - u[1])
                cand.append((0 if car.home_u == u else 1, d, car.i))
            cand.sort()
            for _, _, i in cand[:k + self.tail_extra]:
                used.add(i)
                self.tail_cars[i] = last_arr
                self.tail_reserved_u[i] = u
        self.log(f"  尾批预留：{len(self.tail_cars)} 台车专供到达 "
                 f"{reserve_from:.0f}–{last_arr:.0f} 的 {sum(need.values())} 单")

    def _u_free(self, task) -> dict:
        """取笼点最早什么时候能空出 ps 秒（按取笼耗时分两档）。每单只算一次。"""
        U = task.pick
        out: dict = {}
        for ps in set(int(v) for v in self.rt["取笼耗时(秒)"].values()):
            out[ps] = self._free_window(U, max(self.decision_time, int(task.arrive)), ps, -1)
        return out

    def _candidates(self, task, limit: int | None = None,
                    on_time_only: bool = False, tu: dict | None = None,
                    single_only: bool = False, cars=None) -> list:
        """候选车按「能否按时」排序；on_time_only 时直接剔除注定超时的车。"""
        U, D = task.pick, task.drop
        fU, fD = self.fU[U], self.fD[D]
        d = fU[self._pos[:, 0], self._pos[:, 1]]
        loaded = int(fD[U[0], U[1]])
        loaded_turns = 0
        if self.decision_time:
            route = self.g.path(U, D, fD, 0)
            if route and len(route) > 1:
                first = DIR_OF[(route[1][0] - U[0], route[1][1] - U[1])]
                loaded_turns = self._path_turn(route[1:], first, "diff")
        ds = int(self.rt["放笼耗时(秒)"])
        tu = tu or self._u_free(task)
        out = []
        for car in (self.cars if cars is None else cars):
            if car.t >= self.horizon:
                continue          # 已退役：回程来不及，原地待命到仿真结束
            dd = int(d[car.i])
            if dd >= INF:
                continue
            ps = int(self.rt["取笼耗时(秒)"][
                "全向" if car.kind == "omni" else "差速"])
            # 可行性 late 必须使用乐观下界：差速车首向可能已对准路径，
            # 固定加 4 秒会误删本可按时完成的车。原 fin 同时承担默认
            # 排序启发式，保留旧的 4 秒估计以避免无关的顺序扰动。
            available = max(car.t, self.decision_time)
            safe_arr = max(available + dd, tu[ps])
            if safe_arr > self.horizon:
                continue          # 取笼开始就已超出仿真时长，必然无法完成
            safe_fin = safe_arr + ps + loaded + ds
            late = safe_fin > task.deadline
            sort_arr = max(available + dd + (0 if car.kind == "omni" else 4),
                           tu[ps])
            fin = sort_arr + ps + loaded + ds
            conservative_late = fin > task.deadline
            if self.u_window_order or self.candidate_u_eta:
                # 以该车乐观到达 U 的时刻重新找完整取笼窗；tu[ps] 只是
                # 任务到达后的第一个公共窗口，未区分不同车辆的到达时刻。
                u_free = self._free_window(U, safe_arr, ps, car.i)
                if u_free <= self.horizon:
                    fin = max(fin, u_free + ps + loaded + ds)
            if self.candidate_eta:
                # 比静态距离排序多考虑两件确定信息：当前车辆可用时刻，
                # 以及 D 点从乐观载货到达起的完整放笼窗口。只改变尝试
                # 顺序，不排除任何候选，也不改变最终硬约束。
                drop_eta = safe_arr + ps + loaded
                drop_free = self._free_window(D, drop_eta, ds, car.i)
                if drop_free <= self.horizon:
                    fin = max(fin, drop_free + ds)
            if self.candidate_window_guard and not late:
                # U 窗从“不计转向/拥堵的最早到达”开始查找。_free_window
                # 对同一 car.i 忽略本车 park/occ；候选尚未提交新路段，
                # 因此不会把本车未来的合法旧预约当成他车障碍。
                u_free = self._free_window(U, safe_arr, ps, car.i)
                if u_free > self.horizon:
                    late = True
                elif u_free + ps + loaded + ds > task.deadline:
                    late = True
                else:
                    # 最早载货到达 = U 取笼完成 + 静态最短载货距离。
                    # D 窗同样忽略本车旧占位；实际路线若更晚，只会得到
                    # 不早的可行窗口，因此这里排不下即可安全排除。
                    drop_eta = u_free + ps + loaded
                    drop_free = self._free_window(D, drop_eta, ds, car.i)
                    if (drop_free > self.horizon
                            or drop_free + ds > task.deadline):
                        late = True
            if self.d_window_order or self.d_window_guard:
                # 仅用于排序/排除的乐观估计：arr 已包含 U 点占用窗和
                # 静态空驶距离；实际路径等待与转向只会更晚。D 窗查询从
                # 乐观载货到达开始，寻找完整 ds 秒的空闲区间。
                drop_eta = safe_arr + ps + loaded
                drop_free = self._free_window(D, drop_eta, ds, -1)
                if (self.d_window_guard and not late
                        and drop_free + ds > task.deadline):
                    late = True
                if self.d_window_order and drop_free <= self.horizon:
                    fin = max(fin, drop_free + ds)
            tl = self.tail_cars.get(car.i)
            if tl is not None and task.arrive < tl and fin + self.tail_guard > tl:
                continue          # 尾批专车：不接会拖到最后的活
            if late and on_time_only:
                continue
            if ((self.urgent_reserve > 0 or self.reserve_next_urgent)
                    and car.jobs == 0):
                reserved = False
                for urgent in self._urgent_by_u.get(car.home_u, ()):
                    if urgent.tid == task.tid or urgent.arrive < task.arrive:
                        continue
                    reserve_window = (self.reserve_horizon
                                      if self.reserve_next_urgent else 30.0)
                    if not (0 <= urgent.arrive - task.arrive
                            <= reserve_window):
                        continue
                    # 只预留该 U 点最近的一台未接单车辆，且仅当当前任务
                    # 的预计完成已经超过紧急单最晚开始时刻。
                    mate_ids = self._idle_by_home_u.get(urgent.pick, ())
                    if not mate_ids:
                        continue
                    nearest = min((self.cars[ci] for ci in mate_ids), key=lambda c: (
                        abs(c.pos[0] - urgent.pick[0])
                        + abs(c.pos[1] - urgent.pick[1]), c.i))
                    if nearest.i == car.i and task.arrive <= urgent.arrive:
                        if self.reserve_next_urgent:
                            # 当前任务若会把这辆车推到紧急单最晚必须开始
                            # 之后，则保护它。使用官方静态 must，不能使用
                            # 单笼质量排序界；这里只是候选顺序/预留启发式，
                            # 最终紧急单仍由完整 serve 和 deadline 判定。
                            urgent_must = self._official_must.get(
                                urgent.tid, self._must.get(urgent.tid, 0))
                            should_reserve = fin > urgent_must
                        else:
                            should_reserve = fin > urgent.arrive + 30
                        if should_reserve:
                            reserved = True
                            break
                if reserved:
                    continue
            over_single = (self.single_limit > 0
                           and fin - task.arrive > self.single_limit)
            if over_single and single_only:
                continue
            effective_fin = fin
            if self.decision_time and car.kind == "diff":
                effective_fin += loaded_turns
            # 全部线路都很长的取笼点，留给空驶和等待的时间少。
            # 其驻点车辆仍可跨区兜底，但在其他点的同组候选中排在最后。
            if self._long_homes and car.home_u != U and car.home_u in self._long_homes:
                effective_fin += 1_000_000
            if self.cycle_weight:
                # 将接单空驶和放笼后回位的增量距离纳入排序。沿途停车的
                # 邻组车可低成本支援，反方向的远车则优先留给后续任务。
                hx, hy = car.home
                back = abs(hx - D[0]) + abs(hy - D[1])
                if self.decision_time:
                    back = int(fD[hx, hy])
                effective_fin += self.cycle_weight * (back if self.decision_time else dd + back)
            if (self.tail_match_first
                    and task.arrive >= self._tail_reserve_from
                    and self.tail_reserved_u.get(car.i) == U):
                # 预留不是只用于禁止接早活：尾批到达后，同一 U 的预留车
                # 在按时候选组内优先。仅改变尝试顺序，不排除任何车辆。
                effective_fin -= 1_000_000
            if self.route_success_affinity > 0:
                success_at = self._route_success_at.get((car.i, U, D))
                streak = self._route_success_streak.get((car.i, U, D), 0)
                if (success_at is not None
                        and 0 <= task.arrive - success_at
                        <= self.route_success_window
                        and (self.route_success_max_jobs <= 0
                             or streak < self.route_success_max_jobs)):
                    effective_fin -= self.route_success_affinity
            if self.recent_failure_penalty > 0:
                failed_at = self._recent_route_failures.get((car.i, U))
                if (failed_at is not None
                        and 0 <= task.arrive - failed_at
                        <= self.recent_failure_window):
                    effective_fin += self.recent_failure_penalty
            if self.restart_jitter > 0 and self.restart_seed > 0:
                # 确定性的候选优先级扰动：同一任务/车/种子可复现，不使用
                # 全局随机状态，也不改变可行性和 deadline 判定。
                import hashlib
                digest = hashlib.blake2b(
                    f"{self.restart_seed}:{task.tid}:{car.i}".encode("utf-8"),
                    digest_size=4).digest()
                effective_fin += int.from_bytes(digest, "little") % (
                    self.restart_jitter + 1)
            if self.initial_affinity > 0 and car.jobs == 0:
                # 首次接单优先使用初始驻留点旁的车。只在预计按时的候选
                # 内生效，不把任务交给必然迟到的车。
                ip = self._initial_pos[car.i]
                initial_d = abs(ip[0] - U[0]) + abs(ip[1] - U[1])
                effective_fin -= self.initial_affinity * max(0, 3 - initial_d)
            if (self.home_bonus > 0 and car.home_u == U
                    and self.home_match_window <= 0):
                effective_fin -= self.home_bonus
            # defer=False 时保持旧排序的 late 分组，只修正最终排除条件；
            # defer=True 时把“旧估计迟到但乐观下界可行”的车再后置。
            sort_late = late if self.defer_uncertain_candidates else conservative_late
            uncertain = (self.defer_uncertain_candidates and not late
                         and conservative_late)
            if self.single_limit > 0:
                out.append((sort_late, over_single, effective_fin, dd, car,
                            uncertain))
            else:
                out.append((sort_late, False, effective_fin, dd, car,
                            uncertain))
        if self.home_bonus > 0 and self.home_match_window > 0:
            # 先在同一 late/uncertain 分组内找原始预计完成最小值，再决定
            # 同组车是否有资格获得空间匹配奖励。奖励只改变顺序，不删除
            # 任何候选，也不改变任务 deadline。
            best_fin = {}
            for z in out:
                group = (z[0], z[5])
                best_fin[group] = min(best_fin.get(group, z[2]), z[2])
            adjusted = []
            for z in out:
                car = z[4]
                group = (z[0], z[5])
                fin = z[2]
                if (car.home_u == U
                        and fin <= best_fin[group] + self.home_match_window):
                    fin -= self.home_bonus
                adjusted.append((z[0], z[1], fin, z[3], z[4], z[5]))
            out = adjusted
        # z[5] 仅在 defer_uncertain_candidates 为真时区分“原保守估计
        # 按时”与“仅乐观下界可行”；为假时全为 False，不改变原排序。
        if self.candidate_order == "distance":
            out.sort(key=lambda z: (z[0], z[5], z[3], z[2], z[4].i))
        elif self.candidate_order in ("arrival", "pickup"):
            # arrival 使用未含转向的 car.t+dd；pickup 进一步按车型计入
            # 转向和 U 点已知占用窗，二者都只是优先顺序，不是可行证明。
            if self.candidate_order == "pickup":
                out.sort(key=lambda z: (
                    z[0], z[5], max(z[4].t + z[3] + (
                        0 if z[4].kind == "omni" else 4), tu[
                            int(self.rt["取笼耗时(秒)"][
                                "全向" if z[4].kind == "omni" else "差速"])]),
                    z[2], z[3], z[4].i))
            else:
                out.sort(key=lambda z: (z[0], z[5], z[4].t + z[3],
                                        z[3], z[2]))
        elif self.single_limit > 0:
            out.sort(key=lambda z: (z[0], z[5], z[1], z[2], z[3]))
        else:
            # 默认仍是原实现：是否超时、预计完成、空驶距离。
            out.sort(key=lambda z: (z[0], z[5], z[2], z[3]))
        if self.candidate_diversify_after > 0 and len(out) > 1:
            # 在每个原 late 分组内保留前 K 台，其余按任务/种子固定哈希
            # 交错；绝不把保守估计迟到的车插到按时车前。只改变尝试顺序，
            # 不删除候选，也不使用全局随机状态。
            import hashlib
            groups = []
            for late_flag in (False, True):
                group = [z for z in out if z[0] == late_flag]
                if not group:
                    continue
                k = min(self.candidate_diversify_after, len(group))
                head, tail = group[:k], group[k:]
                salt = f"{task.tid}:{self.restart_seed}".encode("utf-8")
                tail.sort(key=lambda z: (late_flag, hashlib.blake2b(
                    salt + b":" + str(z[4].i).encode("ascii"),
                    digest_size=8).digest()))
                groups.extend(head + tail)
            out = groups
        preferred = getattr(self, "preferred", {}).get(task.tid)
        if preferred is not None and self.single_order_limit:
            car = self.cars[preferred]
            optimistic = max(self.decision_time, car.t) + int(d[preferred]) + self._tmin[task.tid]
            if optimistic > task.arrive + self.single_order_limit:
                preferred = None
        if preferred is not None:
            out.sort(key=lambda z: (z[0], z[4].i != preferred))
        chosen = out[:limit or self.cand]
        if self.initial_affinity > 0 and not single_only:
            # 候选上限之外补入最近的未接单车辆，避免近车在“预计完成”
            # 排序阶段就被远端车挤出尝试池。
            unused = [z for z in out if z[4].jobs == 0]
            unused.sort(key=lambda z: (
                abs(self._initial_pos[z[4].i][0] - U[0])
                + abs(self._initial_pos[z[4].i][1] - U[1]), z[4].i))
            have = {z[4].i for z in chosen}
            for z in unused[:4]:
                if z[4].i not in have:
                    chosen.append(z)
        return [z[4] for z in chosen]

    def serve(self, car: Car, task, tu: dict | None = None) -> bool:
        previous_active_task = getattr(self, "_active_task", None)
        previous_attempt_index = getattr(self, "_active_attempt_index", 0)
        self._active_task = task
        try:
            return self._serve_impl(car, task, tu)
        finally:
            self._active_task = previous_active_task
            self._active_attempt_index = previous_attempt_index

    def _serve_impl(self, car: Car, task, tu: dict | None = None) -> bool:
        rt = self.rt
        kind = car.kind
        ps = int(rt["取笼耗时(秒)"]["全向" if kind == "omni" else "差速"])
        ds = int(rt["放笼耗时(秒)"])
        U, D = task.pick, task.drop
        loaded = int(self.fD[D][U[0], U[1]])
        # 最晚 U/D 到达时刻只用于提前放弃必然超时的候选；最终仍以完整
        # 轨迹的 finish > task.deadline 硬检查为准。allow_late_fallback
        # 的诊断轮不启用该剪枝，保留历史实验语义。
        latest_pick = (None if self.allow_late else
                       int(task.deadline - ps - loaded - ds))
        latest_drop = (None if self.allow_late else
                       int(task.deadline - ds))
        previous_deadline = getattr(self, "_active_deadline", self.horizon)
        wait_empty = self.wait_empty
        if (self.urgent_wait_empty > 0
                and task.deadline - task.arrive <= self.urgent_wait_slack):
            wait_empty = max(wait_empty, self.urgent_wait_empty)
        if self.tail_wait_empty > 0 and task.arrive == self._last_task_arrive:
            # 只对最后到达批次增加原路径等待，避免全局跨批重排。
            wait_empty = max(wait_empty, self.tail_wait_empty)
        if (self.energy_guard and self.sc.charge_bays
                and car.soc < self._reserve_ws):
            if car.t < self.decision_time:
                # 等待期间停车位一直保留，不能因本批派单把回充写到过去。
                idle = [(t, car.pos, "wait", car.head)
                        for t in range(car.t + 1, self.decision_time + 1)]
                self.commit(car, idle, prev=(car.t, car.pos), me=car.i)
                car.t = self.decision_time
            if not self._recharge_before_dispatch(car):
                return self._fail("低电回充失败，拒绝派单")
        # 与稳定版一致：空驶/载货的时空搜索以本单截止为界；回程前再放宽
        # 到仿真 horizon，因为截止只约束放笼完成，不约束回程。
        self._active_deadline = min(self.horizon, int(task.deadline))
        # prepare() 后 parking 不再变化；复用不可变集合，避免每次候选
        # serve 都复制数百个车位。局部差值仍生成新集合，不修改原集合。
        park = self._park
        home = car.home
        start, shead = car.pos, car.head
        # 若上一单没有回程，车停在放笼点 D，那里有一个临时 park 占位；
        # 本单出发时释放它，后续 occ 会登记离开前的等待段。
        old_standby = self.standby_cells.get(car.i)
        # 注意：start 的 park 必须等整单成功后再释放；提前释放会让失败
        # 候选车的真实停留位置在预约表中变成空位。
        # 1) 停车格 → U → 取笼（先小窗口寻路，失败再退到全域距离场）
        def fn1(cur, av, hd):
            if abs(cur[0] - U[0]) + abs(cur[1] - U[1]) <= 14:
                for R in (10, 20):
                    p = self.g.local_path(cur, U, R, av, hd,
                                          use_cache=self.local_cache,
                                          python_small=self.python_small)
                    if p is not None:
                        return p
            p = self.g.path(cur, U, self._field_for(self.fU, U, frozenset(), av, cur), hd)
            if p is None:
                p = self.g.path(cur, U, self.fU[U], hd)
            return p

        path = self._initial_static_path(start, U, shead, kind, fn1)
        if path is None:
            return self._fail("停车格到取笼点无路")
        d = len(path) - 1
        # 取笼点最早什么时候能空出 ps 秒：车按这个时刻抵达，不做无谓的原地等待
        t_tgt = max(int(task.arrive), (tu or self._u_free(task))[ps])
        if self.per_car_u_window:
            # 从本车最早可能到达 U 的时刻起找完整取笼窗。car.t 之后本车
            # 没有已提交的未来段，因此 me=car.i 不会忽略他车占用。
            earliest_u = max(int(task.arrive), car.t + d)
            t_tgt = self._free_window(U, earliest_u, ps, car.i)
        t_dep = t_tgt - d - self._path_turn(path, shead, kind)
        t_dep = max(t_dep, car.t, self.decision_time)
        r = None
        _ts = time.perf_counter()
        for _ in range(6):
            if t_dep > car.t:
                # 与提交前检查使用相同条件，但放在每次空驶规划之前。
                # t_dep 可能因“早于取笼窗口”在循环中后移，因此不能只
                # 在 serve 入口检查一次。提前返回不改变最终硬门槛。
                row = self.res.occ.get(start)
                if row is not None and row.find(
                        b"\x01", car.t + 1,
                        min(self.horizon, t_dep) + 1) >= 0:
                    return self._fail("出发等待位被占")
                p0 = self.res.park.get(start)
                if (p0 is not None and p0[0] != car.i
                        and t_dep >= p0[1] and p0[1] > car.t):
                    return self._fail("出发车位被占")
            r = self.plan_leg(start, shead, kind, car.i, U, fn1, t_dep,
                              hold=ps, max_wait=wait_empty,
                              route_kind="empty", tid=task.tid,
                              initial_path=path if _ == 0 else None,
                              latest_target=latest_pick,
                              remaining_field=self.fU[U])
            if r is None:
                self._stage("empty_fail", time.perf_counter() - _ts)
                return self._fail("空驶段规划失败")
            if r[1] >= t_tgt:
                break
            t_dep += t_tgt - r[1]
        else:
            self._stage("arrival_fail", time.perf_counter() - _ts)
            return self._fail("到达约束无法满足")
        self._stage("empty_ok", time.perf_counter() - _ts)
        occ1, t_arr, head1 = r
        if not self.allow_late and t_arr + ps + loaded + ds > task.deadline:
            return self._fail("超时")
        pick_occ = [(t, U, "pick", head1)
                    for t in range(t_arr + 1, t_arr + ps + 1)]

        # 2) U → D → 放笼（载货距离场绕开停车带）
        def fn2(cur, av, hd):
            f = self._field_for(self.fD, D, self._static_park, av, cur)
            p = self.g.path(cur, D, f, hd)
            if p is None and av:
                p = self.g.path(cur, D, self._field_for(
                    self.fD, D, self._static_park, av, cur, m=45), hd)
            if p is None:
                p = self.g.path(cur, D, self._field_for(
                    self.fD, D, frozenset(), av, cur, m=45), hd)
            if p is None:        # 车被停车格围死：不避让停车格，靠等待与改道
                p = self.g.path(cur, D, self.g.field(D), hd)
            return p

        # 放笼点若被长期占用，直接判失败，不必先花时间规划载货段
        t_d = self._free_window(D, t_arr + ps + loaded, ds, car.i)
        if not self.allow_late and t_d + ds > task.deadline:
            return self._fail("放笼点被占")
        if (latest_drop is not None
                and t_arr + ps + loaded > latest_drop):
            # 只用全域最短格数、忽略后续转向；当前路径的额外转向不能
            # 用来否定另一条同长度、少转向的可行路线。此检查必须早于
            # 载货静态路径/BFS：已经必然超时时，寻路没有任何意义。
            return self._fail("超时")
        loaded_path = self._initial_static_path(U, D, head1, kind, fn2)
        if loaded_path is None:
            return self._fail("载货段规划失败")
        _ts = time.perf_counter()
        r = self.plan_leg(U, head1, kind, car.i, D, fn2, t_arr + ps,
                          hold=ds, max_wait=self.wait_loaded,
                          route_kind="loaded", tid=task.tid,
                          initial_path=loaded_path,
                          latest_target=latest_drop,
                          remaining_field=self.g.field(D))
        if r is None:
            self._stage("loaded_fail", time.perf_counter() - _ts)
            return self._fail("载货段规划失败")
        self._stage("loaded_ok", time.perf_counter() - _ts)
        occ2, t_darr, head2 = r
        drop_occ = [(t, D, "drop", head2)
                    for t in range(t_darr + 1, t_darr + ds + 1)]
        finish = t_darr + ds
        if finish > self.horizon:
            return self._fail("超出仿真时长")
        if not self.allow_late and finish > task.deadline:
            return self._fail("超时")
        if (self.single_limit > 0 and self.single_hard
                and not self.allow_late
                and finish - task.arrive > self.single_limit):
            return self._fail("超单笼示例时长")

        # 3) D → 停车格（回程：避开其他车停车格与全部取笼点，避免与出货车流对冲）
        self._active_deadline = self.horizon
        near_done = False
        return_failed = False
        retired = False

        def try_near():
            nonlocal occ3, t_home, head3, home, near_done
            occupied = {c.pos for c in self.cars if c.i != car.i}
            for _, spot in self._nearby_standby(D, car, park, occupied):
                if self.res.blocked(spot, finish + 1, car.i):
                    continue

                def fn_near(cur, av, hd, spot=spot):
                    return self.g.local_path(cur, spot, self.near_radius,
                                             (park - {home}) | av, hd)

                r = self.plan_leg(D, head2, kind, car.i, spot, fn_near,
                                  finish, max_wait=30, tid=task.tid)
                if (r is not None and r[1] <= self.horizon
                        and self._park_future_free(spot, r[1], car.i)):
                    occ3, t_home, head3 = r
                    home = spot
                    near_done = True
                    return True
            return False

        if self.return_mode == "u_side" and self.parking:
            # 不在 D/装卸区停留：从本车已有 U 侧停车候选中，选离当前
            # D 最近且尚未被他车永久占用的 home。只改变下一次空驶起点，
            # 回程仍使用同一预约、截止和未来占位检查。
            candidates = []
            for spot in self.parking:
                if spot in self.Ucells or spot == D:
                    continue
                p_other = self.res.park.get(spot)
                if p_other is not None and p_other[0] != car.i:
                    continue
                if not self._park_future_free(spot, finish + 1, car.i):
                    continue
                candidates.append((abs(spot[0] - D[0])
                                   + abs(spot[1] - D[1]), spot))
            if candidates:
                home = min(candidates)[1]
        use_near = self.return_mode == "near" and not (
            self.early_home > 0 and task.arrive < self.early_home)
        if use_near:
            try_near()
        if near_done:
            pass
        elif self.return_mode == "none":
            # 不规划回程：车停在 D，下一单直接从 D 空驶到 U。这里不写
            # “60 秒后自动释放”的虚假空档；commit 后由 park 从 finish
            # 起持续占位，直到下一单成功提交并释放 start。
            occ3 = []
            t_home, head3 = finish, head2
            home = D
            retired = False
        else:
            base = (self._static_park - {home})
            if self.return_avoid_u:
                base = base | self.Ucells

            def fn3(cur, av, hd):
                f = self._field_for(self.fP, home, base, av, cur)
                p = self.g.path(cur, home, f, hd)
                if p is None and av:
                    p = self.g.path(cur, home, self._field_for(
                        self.fP, home, base, av, cur, m=45), hd)
                if p is None:        # 车被围死：退回不避让的场
                    p = self.g.path(cur, home, self.g.field(home), hd)
                return p

            _ts = time.perf_counter()
            r = self.plan_leg(D, head2, kind, car.i, home, fn3, finish,
                              max_wait=self.wait_return, tid=task.tid,
                              route_kind="return")
            if r is None:
                if (self.home_near_fallback and (not self.decision_time or self._dispatch_round > 0)
                        and try_near()):
                    self._stage("return_near_fallback",
                                time.perf_counter() - _ts)
                else:
                    # 回程失败时不能无条件在共享 D 点“就地永久停车”：
                    # 其他车辆可能已预约该格的未来时段。只有未来区间和
                    # park 都明确空闲时，才允许把 D 作为本次任务后的
                    # 待命点；否则整个候选保持未提交。
                    if (self.safe_drop_standby
                            and self._park_future_free(D, finish, car.i)):
                        self._stage("return_drop_standby",
                                    time.perf_counter() - _ts)
                        occ3 = []
                        t_home, head3 = finish, head2
                        home = D
                    else:
                        self._stage("return_fail", time.perf_counter() - _ts)
                        return self._fail("回程段规划失败")
            else:
                self._stage("return_ok", time.perf_counter() - _ts)
                occ3, t_home, head3 = r
            return_failed = False
            retired = False
            if t_home > self.horizon:
                # 回程来不及在仿真结束前走完：把回程截断到 horizon。
                # 官方《回放练习.py》要求每台车的全部动作都在仿真时长内结束，
                # 超出 4800 秒的轨迹会被判违规。
                # 不能改成「原地待命到结束」——那样会用一段超长等待永久占死放笼点，
                # 让别的车无法在此卡点完成（实测会丢单）。
                occ3 = clip_return(occ3, self.horizon)
                last = occ3[-1] if occ3 else (finish, D, "wait", head2)
                home, head3 = last[1], last[3]
                # 车辆轨迹最后一个真实时刻是 last[0]，不能把 car.t 直接推到
                # horizon，否则导出文件补等待的位置与预约位置可能不一致。
                t_home = min(self.horizon, last[0])
                retired = True

        # 全部规划成功才提交（等待段一并提交，保证段间移动边也登记）。
        # 出发前的等待不是“免费”的：若 start 在该时段已被其他车辆预约，
        # 必须拒绝当前候选，不能在 commit 时覆盖出两车同格。
        if t_dep > car.t:
            row = self.res.occ.get(start)
            if row is not None and row.find(
                    b"\x01", car.t + 1, min(self.horizon, t_dep) + 1) >= 0:
                return self._fail("出发等待位被占")
            p0 = self.res.park.get(start)
            if (p0 is not None and p0[0] != car.i
                    and t_dep >= p0[1] and p0[1] > car.t):
                return self._fail("出发车位被占")
        all_occ = []
        if t_dep > car.t:
            all_occ += [(t, start, "wait", shead)
                        for t in range(car.t + 1, t_dep + 1)]
        all_occ += occ1 + pick_occ + occ2 + drop_occ + occ3
        # 原子提交前最后一道硬闸门：本次新增的每个 (t,cell) 都必须未被
        # 其他车辆占用。不能只依赖各段规划时的局部检查——出发前等待、
        # 截断回程和相邻段拼接都可能绕过它。发现冲突则整单不提交。
        for t, cell, _act, _head in all_occ:
            if not (0 <= t <= self.horizon):
                return self._fail("提交前时刻越界")
            p0 = self.res.park.get(cell)
            if (p0 is not None and p0[0] != car.i and t >= p0[1]):
                return self._fail("提交前停车占位冲突")
            row = self.res.occ.get(cell)
            if row is not None and row[t]:
                # occ 位是包含本车旧预约的快速汇总。正常候选在 car.t 之后
                # 没有本车未来区间；若测试桩或特殊状态存在本车旧预约，
                # 再查区间索引区分，保持原判定完全一致。无冲突时不再逐
                # 秒扫描该格的全部历史区间。
                occupied_by_other = any(
                    other != car.i and t0 <= t <= t1
                    for t0, t1, other in self.res.interval_index.get(cell, ()))
                if occupied_by_other:
                    return self._fail("提交前车辆占用冲突")
        # 任务结束后的待命位置也要与已有未来轨迹相容。否则后提交的
        # “永久停车”会与先提交车辆经过该格的未来时段冲突。
        # 无论回家、就近还是就地待命，commit 后都会登记 home 的无限期
        # park，因此所有模式都必须检查 home 之后的他车未来轨迹。
        if home is not None:
            if not self._park_future_free(home, t_home, car.i):
                return self._fail("停车位置与他车未来轨迹冲突")
        if self.energy_guard:
            # 官方派单余量：从计划开始时空驶到 U、取放、载货至 D 的
            # 作业能耗，加 D 到可用充电站的路径余量。回程发生在放笼
            # 完成之后，不属于“本单 + 到站”的截止任务链；若回程耗能
            # 导致低电，下一次接单前会先回充。等待为 0。
            # finish 是 drop 最后一秒；occ3 回程从其后开始。按时间截切
            # all_occ 可保证出发等待、空驶、取笼、载货、放笼只统计一次。
            added_work = sum(1 for t, _c, a, _h in all_occ if t <= finish
                             and a in ("move", "turn", "pick", "drop"))
            charge_dist = self._nearest_charge_distance(D)
            required_ws = ((added_work + charge_dist)
                           * self._work_rate_ws)
            if car.soc - required_ws < -1e-6:
                return self._fail("派单电量不足以完成任务并到达充电站")
        self.commit(car, all_occ, prev=(car.t, start), me=car.i)
        self._reservation_rev += 1
        self._empty_failure_cache.clear()
        if self.route_success_affinity > 0:
            route_key = (car.i, task.pick, task.drop)
            self._route_success_at[route_key] = finish
            self._route_success_streak[route_key] = (
                self._route_success_streak.get(route_key, 0) + 1)
        self._failed_attempts.clear()
        # 车辆已离开原 home（或本段不回 home）：原车位不再是从 t=0 起的
        # 永久占位。all_occ 已覆盖离开前的真实停留，因此不会释放仍在使用
        # 的时段；其他车只能预约该车实际离开之后的空闲区间。
        if start != home:
            self.res.clear_park(start, car.i)
        car.pos, car.t, car.head = home, t_home, head3
        if old_standby is not None and old_standby != home:
            self.res.clear_park(old_standby, car.i)
            self.standby_cells.pop(car.i, None)
        if near_done:
            self.standby_cells[car.i] = home
        if retired:
            # 车停在回程途中，不再回原停车格：释放旧 home，并在实际终点
            # 保持占用，直到下一单成功离开。
            self.res.clear_park(car.home, car.i)
            self.res.set_park(home, car.i, t_home)
        else:
            # 包括 return_mode=none 和回程失败：车辆实际停在 home/D，必须
            # 持续占位。下一单成功离开后才释放 start；若下一单规划失败，
            # 预约仍保留，不能让其他车以为这里是空位。
            self.res.set_park(home, car.i, t_home)
        self._pos[car.i, 0] = home[0]
        self._pos[car.i, 1] = home[1]
        was_idle = car.jobs == 0
        car.jobs += 1
        if was_idle:
            idle = self._idle_by_home_u.get(car.home_u)
            if idle and car.i in idle:
                idle.remove(car.i)
        self.plan_rows.append(dict(
            agv=car.agv, tid=task.tid, start=t_dep,
            pick=t_arr, finish=finish, home_t=t_home))
        self._active_deadline = previous_deadline
        return True

    def _snapshot(self):
        """保存派单状态，供局部 destroy-and-repair 原子回滚。

        大数组 occ 使用 copy-on-write 思路：快照只在恢复时复制，试验期间
        不做全图深拷贝；车辆分段与计划行采用不可变长度标记，回滚时截断。
        """
        return {
            "occ": {c: bytes(row) for c, row in self.res.occ.items()},
            "park": dict(self.res.park),
            "edges": set(self.res.edges),
            "car_intervals": {k: list(v) for k, v in
                              self.res.car_intervals.items()},
            "plan_len": len(self.plan_rows),
            "plan_rows": [dict(r) for r in self.plan_rows],
            "unserved": list(self.unserved),
            "cars": [(c.pos, c.t, c.head, c.home, c.home_u, c.jobs,
                      c.dist, c.work, c.soc, len(c.segs), c.charges)
                     for c in self.cars],
            "car_segs": [list(c.segs) for c in self.cars],
            "pos": self._pos.copy(),
            "tail_cars": dict(self.tail_cars),
            "tail_reserved_u": dict(self.tail_reserved_u),
            "tail_reserve_from": self._tail_reserve_from,
            "standby_cells": dict(self.standby_cells),
            "route_success_at": dict(self._route_success_at),
            "route_success_streak": dict(self._route_success_streak),
            "recent_route_failures": dict(self._recent_route_failures),
            # 诊断/性能证据必须随最优 seed 一起恢复，不能导出最后一个
            # 试验 seed 的计时与失败轨迹。
            "timing": {
                "step_ms": list(self.step_ms),
                "attempt_ms": list(self.attempt_ms),
                "task_step_ms": dict(self.task_step_ms),
                "task_attempt_ms": dict(self.task_attempt_ms),
                "task_candidate_ms": dict(self.task_candidate_ms),
                "task_step_counts": dict(self.task_step_counts),
                "task_round_step_ms": dict(self.task_round_step_ms),
            },
            "diagnostics": {
                "slow_steps": [dict(z) for z in self.slow_steps],
                "slow_attempts": [dict(z) for z in self.slow_attempts],
                "failure_trace": {k: list(v) for k, v in
                                  self.failure_trace.items()},
                "task_trace": {k: dict(v) for k, v in
                               self.task_trace.items()},
                "fail_reasons": dict(self.fail_reasons),
                "stage_stats": dict(self.stage_stats),
                "stage_time": dict(self.stage_time),
                "sipp_stats": {k: dict(v) for k, v in
                               self.sipp_stats.items()},
                "task_budget_pauses": [dict(z) for z in
                                       self.task_budget_pauses],
                "charge_receipts": [dict(z) for z in self.charge_receipts],
                "charge_blocked": list(self.charge_blocked),
            },
        }

    def _restore(self, snap):
        self.res.occ = {c: bytearray(row) for c, row in snap["occ"].items()}
        self.res.park = dict(snap["park"])
        self.res.edges = set(snap["edges"])
        self.res.car_intervals = {k: list(v) for k, v in
                                  snap.get("car_intervals", {}).items()}
        self.res.rebuild_index()
        self._reservation_rev += 1
        self._empty_failure_cache.clear()
        self._failed_attempts.clear()
        if "plan_rows" in snap:
            self.plan_rows = [dict(r) for r in snap["plan_rows"]]
        else:
            del self.plan_rows[snap["plan_len"]:]
        self.unserved = list(snap["unserved"])
        for c, segs in zip(self.cars, snap.get("car_segs", [])):
            c.segs = list(segs)
        for c, state in zip(self.cars, snap["cars"]):
            (c.pos, c.t, c.head, c.home, c.home_u, c.jobs, c.dist,
             c.work, c.soc, _seg_len, *charges) = state
            if charges:
                c.charges = charges[0]
        self._pos[:] = snap["pos"]
        self.tail_cars = dict(snap["tail_cars"])
        self.tail_reserved_u = dict(snap.get("tail_reserved_u", {}))
        self._tail_reserve_from = snap.get("tail_reserve_from", 0.0)
        self._idle_by_home_u = {}
        for c in self.cars:
            if c.jobs == 0:
                self._idle_by_home_u.setdefault(c.home_u, []).append(c.i)
        self.standby_cells = dict(snap.get("standby_cells", {}))
        self._route_success_at = dict(snap.get("route_success_at", {}))
        self._route_success_streak = dict(snap.get("route_success_streak", {}))
        self._recent_route_failures = dict(snap.get("recent_route_failures", {}))
        timing = snap.get("timing")
        if timing:
            self.step_ms = list(timing.get("step_ms", ()))
            self.attempt_ms = list(timing.get("attempt_ms", ()))
            for name in ("task_step_ms", "task_attempt_ms",
                          "task_candidate_ms", "task_step_counts",
                          "task_round_step_ms"):
                getattr(self, name).clear()
                getattr(self, name).update(timing.get(name, {}))
        diagnostics = snap.get("diagnostics")
        if diagnostics:
            self.slow_steps = [dict(z) for z in
                               diagnostics.get("slow_steps", ())]
            self.slow_attempts = [dict(z) for z in
                                  diagnostics.get("slow_attempts", ())]
            self.failure_trace = {
                k: list(v) for k, v in
                diagnostics.get("failure_trace", {}).items()}
            self.task_trace = {
                k: dict(v) for k, v in
                diagnostics.get("task_trace", {}).items()}
            for name in ("fail_reasons", "stage_stats", "stage_time",
                         "sipp_stats"):
                getattr(self, name).clear()
                getattr(self, name).update(diagnostics.get(name, {}))
            self.task_budget_pauses = [
                dict(z) for z in diagnostics.get("task_budget_pauses", ())]
            self.charge_receipts = [
                dict(z) for z in diagnostics.get("charge_receipts", ())]
            self.charge_blocked = list(
                diagnostics.get("charge_blocked", ()))

    def _dispatch_event(self, urgency):
        """事件驱动的空闲车派单（实验性通用模式）。

        每次只允许 car.t <= now 的车接单；now 取最早可分配时刻，而不是把
        未来任务一次性串到同一辆车上。失败任务保留到下一个事件时刻重试，
        所有成功提交仍经过 serve() 的截止与原子冲突闸门。
        """
        pending = sorted(self.tasks, key=urgency)
        unscheduled = list(pending)
        done = 0
        now = 0
        max_events = max(1, len(self.tasks) * 4 + len(self.cars) * 4)

        def next_event_time():
            times = [c.t for c in self.cars if c.t > now]
            # 前瞻只决定能否提前派单，不能限制时钟跳转；否则所有车空闲、
            # 下一批任务尚在前瞻窗口之外时会被误判为“没有下一事件”。
            times += [int(t.arrive) for t in unscheduled if t.arrive > now]
            return min(times) if times else None

        for _event in range(max_events):
            if not unscheduled:
                break
            if self._dispatch_budget_exhausted():
                self._fail("求解墙钟预算耗尽，剩余任务未派单")
                break
            ready = [c for c in self.cars if c.t <= now and c.t < self.horizon]
            if not ready:
                nxt = next_event_time()
                if nxt is None or nxt > self.horizon:
                    break
                now = nxt
                continue
            # 同一事件时刻按优先级完整扫描；每提交一单就从 ready 中移除
            # 该车，但不回到队首重复尝试失败任务。
            hit_any = False
            available_tasks = sorted(
                (t for t in unscheduled
                 if t.arrive <= now
                 or (self.event_lookahead > 0
                     and t.arrive <= now + self.event_lookahead
                     and self._official_must.get(t.tid, self._must[t.tid])
                     <= now + self.event_must_window)),
                key=urgency)
            for task in available_tasks:
                if not ready:
                    break
                event_task_t0 = time.perf_counter()
                event_attempt_base = len(self.attempt_ms)
                tu = self._u_free(task)
                # 只有当所有可用车自身的空闲时刻都晚于静态最晚开始时间，
                # 才跳过本轮；now 可能只是事件时钟，空闲车仍可从更早的
                # car.t 出发，不能用 now 代替每辆车的实际可出发时刻。
                if all(c.t > self._official_must.get(
                        task.tid, self._must[task.tid]) for c in ready):
                    # 乐观下界已来不及，本事件不必再试；但不能永久删除，
                    # 因为其他车辆的 car.t/位置可能更有利，下一事件重试。
                    self.step_ms.append(
                        (time.perf_counter() - event_task_t0) * 1000.0)
                    continue
                quick_limit = self.event_cand or len(ready)
                for pool_round in range(2):
                    if pool_round == 1 and not (
                            self.event_expand and self.event_cand
                            and quick_limit < len(ready)):
                        break
                    limit = len(ready) if pool_round else quick_limit
                    pool = self._candidates(
                        task, limit, True, tu,
                        single_only=(self.single_limit > 0 and self.single_hard),
                        cars=ready)
                    if self.trace_failures and not pool and pool_round == 0:
                        all_pool = self._candidates(task, len(ready), False, tu,
                                                    cars=ready)
                        self.failure_trace.setdefault(task.tid, []).append({
                            "event": now, "ready": len(ready), "pool": 0,
                            "estimated": len(all_pool),
                            "must": self._must[task.tid],
                            "earliest_car_t": min((c.t for c in ready), default=None),
                        })
                    assigned = False
                    for car in pool:
                        # attempt_key 不包含 now：车辆未提交新任务时，serve
                        # 的出发时刻由 car.t 和任务到达决定。
                        attempt_key = (task.tid, car.i, self._reservation_rev,
                                       car.t, car.pos)
                        if attempt_key in self._failed_attempts:
                            continue
                        attempt_t0 = time.perf_counter()
                        served_ok = self.serve(car, task, tu)
                        self.attempt_ms.append(
                            (time.perf_counter() - attempt_t0) * 1000.0)
                        if served_ok:
                            done += 1
                            if done % 100 == 0:
                                self.log(f"  事件排程 {done}/{len(self.tasks)}，"
                                         f"now={now}，遗留 {len(unscheduled) - 1}")
                            hit_any = True
                            unscheduled.remove(task)
                            ready = [c for c in ready if c.i != car.i]
                            assigned = True
                            break
                        self._failed_attempts.add(attempt_key)
                    if assigned:
                        break
                event_elapsed = (time.perf_counter() - event_task_t0) * 1000.0
                self.step_ms.append(event_elapsed)
                if event_elapsed > 50:
                    self.slow_steps.append({
                        "task": task.tid, "round": 0, "event": now,
                        "ms": round(event_elapsed, 2),
                        "attempts": len(self.attempt_ms) - event_attempt_base,
                        "hit": assigned,
                    })
            nxt = next_event_time()
            if nxt is None:
                break
            if nxt <= now:
                nxt = now + 1
            if nxt > self.horizon:
                break
            now = nxt
        self.allow_late = False
        self.unserved = unscheduled
        return done

    def _dispatch_once(self, *, incremental=False):
        """截止期驱动的多轮修复；默认绝不提交超时方案。

        第一轮按“优先级 + 最晚必须开始 + 到达”排单。失败任务在后续轮次
        重新评估车辆当前状态和预约，而不是在同一轮末尾无条件延后；每轮
        都重新按紧迫度排序。只有显式设置 allow_late_fallback 才保留旧的
        诊断兜底，正式结果不得使用。
        """
        done = 0
        # 每次完整派单（包括多起点重启的每个 seed）都是全新的候选扫描；
        # 游标和已试身份只在本次调用的修复轮之间保留。
        self._task_attempt_cursor.clear()
        self._task_attempted_ids.clear()
        self._task_attempt_counts.clear()
        if not incremental:
            self.task_step_ms.clear()
            self.task_attempt_ms.clear()
            self.task_candidate_ms.clear()
            self.task_step_counts.clear()
            self.task_round_step_ms.clear()
        self._sipp_task_spent.clear()
        self._recent_route_failures.clear()
        self._route_success_at.clear()
        self._route_success_streak.clear()
        if self.reserve_tail:
            self._reserve_tail()
        self._urgent_by_u = {}
        if self.urgent_reserve > 0 or self.reserve_next_urgent:
            for t in self.tasks:
                # 新规则按官方截止余量识别紧单；旧 urgent_reserve 保持
                # 原阈值语义，供历史 A/B 复现。
                if ((self.reserve_next_urgent
                     and t.deadline - t.arrive <= self.reserve_urgent_slack)
                        or (not self.reserve_next_urgent
                            and self.urgent_reserve > 0
                            and t.deadline - t.arrive <= self.urgent_reserve)):
                    self._urgent_by_u.setdefault(t.pick, []).append(t)
        # 同一 home_u 的未接单车辆只在派单成功时减少；候选失败不会改变
        # jobs，因此无需为每台候选车重新扫描全部车辆。
        self._idle_by_home_u = {}
        for c in self.cars:
            if c.jobs == 0:
                self._idle_by_home_u.setdefault(c.home_u, []).append(c.i)

        def urgency(t):
            if self.priority_boost:
                # 邻域修复轮只在同一到达批次内提前失败单。
                return (t.arrive,
                        0 if t.tid in self.priority_boost else 1,
                        self._must[t.tid], self._priority_rank(t))
            # 与正式冻结版本一致：最晚必须开始时刻优先。
            return (self._must[t.tid], self._priority_rank(t), t.arrive)

        if self.order in ("deadline", "must"):
            pending = sorted(self.tasks,
                             key=lambda t: (self._must[t.tid],
                                            self._priority_rank(t), t.arrive))
        elif self.order == "window":
            # 只把「最晚开始」已进入当前到达时刻附近的任务提前，
            # 其余任务仍按到达批次处理，避免全局未来任务挤占当前运力。
            pending = sorted(
                self.tasks,
                key=lambda t: (t.arrive // self.order_window,
                               self._must[t.tid]))
        elif self.order == "long":
            pending = sorted(self.tasks,
                             key=lambda t: (t.arrive,
                                            -int(self.fD[t.drop][t.pick[0], t.pick[1]]),
                                            self._must[t.tid]))
        elif self.order == "arrive_priority":
            pending = sorted(self.tasks,
                             key=lambda t: (t.arrive, self._priority_rank(t),
                                            self._must[t.tid]))
        elif self.order == "arrive_must":
            # 不跨到达批次；批内按最晚必须开始（含可选质量排序界）排序，
            # 优先级只用于同 must 的决胜，避免低优先级紧单被长期压后。
            pending = sorted(self.tasks,
                             key=lambda t: (max(t.arrive, self.decision_time), self._must[t.tid],
                                            self._priority_rank(t), t.arrive, t.tid))
        else:
            # 滚动到达顺序：先按到达批次，批次内按截止余量与优先级。
            # 不把很远未来的紧急任务一次性提到当前，避免它们占住车辆和
            # 通道；失败任务在修复轮才提升到队首。
            if self.urgent_boost > 0:
                pending = sorted(self.tasks, key=lambda t: (
                    t.arrive,
                    self._must[t.tid] - (
                        self.urgent_boost
                        if t.deadline - t.arrive <= 300 else 0),
                    self._priority_rank(t)))
            else:
                pending = sorted(
                    self.tasks,
                    key=lambda t: (t.arrive, self._must[t.tid],
                                   self._priority_rank(t)))
        if self.constrained_order:
            # 同一到达批次内，把乐观按时候选较少的任务提前。候选数仅由
            # 当前 car.t、静态最短距离和公共 U 窗估计，不删除任何候选，
            # 最终仍由完整 serve/verify 判定。只在显式实验时启用。
            constraint_cache: dict[str, int] = {}
            for t in pending:
                if t.tid in constraint_cache:
                    continue
                tu_est = self._u_free(t)
                pool_est = self._candidates(
                    t, len(self.cars), True, tu_est)
                constraint_cache[t.tid] = len(pool_est)
            pending.sort(key=lambda t: (
                t.arrive, constraint_cache.get(t.tid, len(self.cars)),
                self._must[t.tid], self._priority_rank(t)))
        if self.long_task_threshold > 0:
            # 只把静态最短单笼超过阈值的长任务在同一到达批次内提前；
            # 其他任务保持原顺序，避免 order=long 对全部任务重排。
            threshold = self.long_task_threshold

            def long_rank(t):
                is_long = self._tmin.get(t.tid, 0) > threshold
                return (t.arrive, 0 if is_long else 1,
                        -int(self._tmin.get(t.tid, 0)),
                        self._must[t.tid], self._priority_rank(t))

            pending.sort(key=long_rank)
        if self.tail_long_order:
            # 只重排最后到达窗口内的同批任务，让静态较长的单先占用车辆；
            # 不跨到达批次，也不改变 deadline 或候选可行性。
            tail_from = self._last_task_arrive - self.tail_long_window

            def tail_long_rank(t):
                if t.arrive < tail_from:
                    return (t.arrive, 1, self._must[t.tid])
                return (t.arrive, 0,
                        -int(self._tmin.get(t.tid, 0)),
                        self._must[t.tid])

            pending.sort(key=tail_long_rank)
        if self.batch_lookahead > 0 and self.tasks:
            # 将每个短到达窗口内“最晚必须开始”很近的任务提到该窗口
            # 最前；窗口之外的任务保持原顺序。serve 仍禁止到货前取笼。
            base_arrive = min(t.arrive for t in self.tasks)
            window = max(1, self.batch_lookahead)
            pending.sort(key=lambda t: (
                int((t.arrive - base_arrive) // window),
                0 if t.deadline - t.arrive <= 300 else 1,
                self._must[t.tid] if t.deadline - t.arrive <= 300
                else t.arrive,
                t.arrive))
        if self.window_boost > 0:
            # 只在同一到达批次内部，把可能在 4200 后完成的任务提前；
            # 不跨批次，避免重演全局排序导致的流水紊乱。
            new_pending = []
            i = 0
            while i < len(pending):
                j = i + 1
                while j < len(pending) and pending[j].arrive == pending[i].arrive:
                    j += 1
                group = pending[i:j]
                if (self.window_boost_all and group[0].arrive <= 4200) or (
                        not self.window_boost_all
                        and 4080 <= group[0].arrive <= 4200):
                    # 默认只处理原实现的晚到批次；显式开启 window_boost_all
                    # 后，也覆盖 3840 到达但静态最早 4210 完成的长任务。
                    group.sort(key=lambda t: (
                        0 if t.arrive + self._tmin[t.tid] > 4200 - self.window_boost else 1,
                        self._must[t.tid]))
                new_pending.extend(group)
                i = j
            pending = new_pending
        if self.tail_late_boost > 0:
            # 尾部疏通：只把静态最短完成时间已超过 4200-boost 的任务
            # 提到其到达批次之前的少量位置；不改变截止或强行提交。
            threshold = 4200 - self.tail_late_boost
            late_tasks = {t.tid for t in self.tasks
                          if t.arrive >= 3600
                          and t.arrive + self._tmin[t.tid] > threshold}
            if late_tasks:
                head = [t for t in pending if t.tid in late_tasks]
                rest = [t for t in pending if t.tid not in late_tasks]
                pending = head + rest
        if self.priority_boost:
            # 只在每个到达批次占据的那些序列位置内部重排，不移动该组
            # 之外的任务。这样首批失败单可以插到同批普通单之前，而不会
            # 把过去批次的任务插到未来货流前面。
            positions = {}
            for i, t in enumerate(pending):
                positions.setdefault(t.arrive, []).append(i)
            for arrive, idx in positions.items():
                if not any(pending[i].tid in self.priority_boost for i in idx):
                    continue
                group = [pending[i] for i in idx]
                group.sort(key=lambda t: (
                    0 if t.tid in self.priority_boost else 1,
                    self._must[t.tid], self._priority_rank(t)))
                for i, t in zip(idx, group):
                    pending[i] = t
        if self.dispatch_mode == "event":
            return self._dispatch_event(urgency)
        rounds = 4 if self.allow_late_fallback else 1 + self.repair_rounds
        if self.task_attempt_budget_ms > 0 or self.task_attempt_slice > 0:
            # 分片可能需要多轮才能试完同一任务的全部候选；轮数按
            # 车辆数延长，避免 repair_rounds=3 把未试候选留在游标中。
            # 上界只防止实现缺陷造成无限空转，不减少任何候选。
            rounds += max(1, len(self.cars)) + 1
        for rnd in range(rounds):
            self._dispatch_round = rnd
            done_at_round_start = done
            self.allow_late = bool(self.allow_late_fallback and rnd == rounds - 1)
            left = []
            served_this_pass: set[str] = set()
            batch_retries: dict[str, int] = {}
            budget_exhausted = False
            current_arrive = None
            batch_order_ms = 0.0
            k = 0
            # 可选只读诊断。先拿到实际排序，再在目标单前读取已派前缀。
            probe = getattr(self, "_pair_probe", None) if rnd == 0 else None
            if probe is not None:
                probe.select(self, pending)
            while k < len(pending):
                task = pending[k]
                if task.tid in served_this_pass:
                    k += 1
                    continue
                t0 = time.perf_counter()
                if (self.dynamic_constrained_order and rnd == 0
                        and task.arrive != current_arrive):
                    # 到达批次的边界：只重排当前连续的同到达时刻组。
                    # 排序扫描发生在任何本批任务被分派之前，使用同一时刻
                    # 的车辆状态，不会根据任务编号或地图特判。
                    current_arrive = task.arrive
                    j = k + 1
                    while (j < len(pending)
                           and pending[j].arrive == current_arrive):
                        j += 1
                    order_t0 = time.perf_counter()
                    constraint_rank = {}
                    for bt in pending[k:j]:
                        if bt.tid in served_this_pass:
                            continue
                        tu_b = self._u_free(bt)
                        constraint_rank[bt.tid] = len(self._candidates(
                            bt, len(self.cars), True, tu_b))
                    pending[k:j] = sorted(
                        pending[k:j],
                        key=lambda bt: (constraint_rank.get(bt.tid, 10**9),
                                        self._must[bt.tid],
                                        self._priority_rank(bt), bt.tid))
                    batch_order_ms = (time.perf_counter() - order_t0) * 1000.0
                elif task.arrive != current_arrive:
                    current_arrive = task.arrive
                    batch_order_ms = 0.0
                if k > 0 and self._dispatch_budget_exhausted():
                    self._fail("求解墙钟预算耗尽，剩余任务未派单")
                    left.extend(pending[k:])
                    budget_exhausted = True
                    break
                order_ms = batch_order_ms
                batch_order_ms = 0.0
                if probe is not None and k == probe.index:
                    probe.compare(self, pending[k:k+2])
                attempt_base = len(self.attempt_ms)
                tu_t0 = time.perf_counter()
                tu = self._u_free(task)
                tu_ms = (time.perf_counter() - tu_t0) * 1000.0
                cand_t0 = time.perf_counter()
                pool_limit = (self.quick_cand
                              if rnd == 0 and self.quick_cand > 0 else len(self.cars))
                pool = self._candidates(
                    task, pool_limit, not self.allow_late, tu,
                    single_only=(self.single_limit > 0 and self.single_hard
                                 and rnd < 3))
                cand_ms = (time.perf_counter() - cand_t0) * 1000.0
                self._active_candidate_count = len(pool)
                attempts_ms = 0.0
                hit = False
                round_before_reasons = (dict(self.fail_reasons)
                                         if self.trace_failures else None)
                # 每台车在同一单里只试一次。serve 失败不会提交预约，
                # 因此重复遍历前一档候选只会做完全相同的无效规划。
                first_reason = None
                prior_attempts = self._task_attempt_counts.get(task.tid, 0)
                slice_active = (
                    (self.task_attempt_budget_ms > 0
                     or self.task_attempt_slice > 0)
                    and (self.slice_min_task_duration <= 0
                         or self._tmin.get(task.tid, 0)
                         >= self.slice_min_task_duration)
                    and (self.slice_after_attempts <= 0
                         or prior_attempts >= self.slice_after_attempts))
                tracking_attempts = slice_active or (
                    self.slice_after_attempts > 0
                    and (self.task_attempt_budget_ms > 0
                         or self.task_attempt_slice > 0))
                attempted_ids = (self._task_attempted_ids.setdefault(
                    task.tid, set()) if tracking_attempts else None)
                budget_paused = False
                new_attempts_this_round = 0
                for pool_index, car in enumerate(pool):
                    if attempted_ids is not None and car.i in attempted_ids:
                        continue
                    if self._dispatch_budget_exhausted():
                        self._fail("候选车尝试达到墙钟上限，本单停止搜索")
                        break
                    attempt_t0 = time.perf_counter()
                    self._active_attempt_index = new_attempts_this_round
                    before_reasons = (dict(self.fail_reasons)
                                      if self.trace_failures else None)
                    ok = self.serve(car, task, tu)
                    new_attempts_this_round += 1
                    if self.recent_failure_penalty > 0 and not ok:
                        self._recent_route_failures[(car.i, task.pick)] = (
                            task.arrive)
                    elif ok and self.recent_failure_penalty > 0:
                        self._recent_route_failures.pop(
                            (car.i, task.pick), None)
                    if attempted_ids is not None:
                        attempted_ids.add(car.i)
                    if self.slice_after_attempts > 0:
                        self._task_attempt_counts[task.tid] = (
                            prior_attempts + new_attempts_this_round)
                    attempt_elapsed_ms = (time.perf_counter() - attempt_t0) * 1000
                    attempts_ms += attempt_elapsed_ms
                    self.attempt_ms.append(attempt_elapsed_ms)
                    if not ok and before_reasons is not None:
                        reason_now = None
                        for key, value in self.fail_reasons.items():
                            if value > before_reasons.get(key, 0):
                                reason_now = key
                                break
                        if (attempt_elapsed_ms >= 20
                                and len(self.slow_attempts) < 300):
                            self.slow_attempts.append({
                                "task": task.tid, "car": car.agv,
                                "round": rnd,
                                "ms": round(attempt_elapsed_ms, 2),
                                "ok": False, "jobs": car.jobs,
                                "reason": reason_now,
                                "pos": list(car.pos), "car_t": car.t,
                                "arrive": task.arrive,
                                "deadline": task.deadline,
                            })
                        if first_reason is None:
                            first_reason = reason_now
                    elif attempt_elapsed_ms >= 40 and len(self.slow_attempts) < 300:
                        self.slow_attempts.append({
                            "task": task.tid, "car": car.agv,
                            "round": rnd, "ms": round(attempt_elapsed_ms, 2),
                            "ok": True, "jobs": car.jobs,
                            "arrive": task.arrive, "deadline": task.deadline,
                        })
                    if ok:
                        hit = True
                        self._task_attempt_cursor.pop(task.tid, None)
                        self._task_attempted_ids.pop(task.tid, None)
                        self._task_attempt_counts.pop(task.tid, None)
                        if self.trace_failures:
                            self.task_trace[task.tid] = dict(
                                round=rnd, car=car.i, arrive=task.arrive,
                                must=self._must[task.tid], reason=first_reason)
                        break
                    slice_by_time = (slice_active
                                     and self.task_attempt_budget_ms > 0
                                     and attempts_ms >= self.task_attempt_budget_ms)
                    slice_by_count = (
                        slice_active
                        and self.task_attempt_slice > 0
                        and new_attempts_this_round
                        >= self.task_attempt_slice)
                    if slice_by_time or slice_by_count:
                        remaining = any(
                            c.i not in attempted_ids for c in pool[pool_index + 1:])
                        if remaining:
                            self._task_attempt_cursor[task.tid] = pool_index + 1
                            budget_paused = True
                            self.task_budget_pauses.append({
                                "task": task.tid, "round": rnd,
                                "next_index": pool_index + 1,
                                "pool": len(pool),
                                "attempted": len(attempted_ids),
                                "reason": ("count" if slice_by_count
                                           else "wall_clock_ms"),
                                "attempts_ms": round(attempts_ms, 3),
                            })
                            break
                if not hit and attempted_ids is not None and (
                        all(c.i in attempted_ids for c in pool)
                        or (rnd > 0 and new_attempts_this_round == 0)):
                    # 候选池已完整试完，或本轮没有任何可继续的新候选。
                    # 清除分片状态，避免池缩小/换序导致游标长期空转；
                    # 后续若有其他任务新提交，普通修复轮仍会重新评估。
                    self._task_attempt_cursor.pop(task.tid, None)
                    self._task_attempted_ids.pop(task.tid, None)
                self.step_ms.append((time.perf_counter() - t0) * 1000)
                elapsed_ms = self.step_ms[-1]
                tid = task.tid
                self.task_step_ms[tid] = self.task_step_ms.get(tid, 0.0) + elapsed_ms
                self.task_attempt_ms[tid] = (
                    self.task_attempt_ms.get(tid, 0.0) + attempts_ms)
                self.task_candidate_ms[tid] = (
                    self.task_candidate_ms.get(tid, 0.0) + cand_ms)
                self.task_step_counts[tid] = self.task_step_counts.get(tid, 0) + 1
                round_key = (tid, rnd)
                self.task_round_step_ms[round_key] = (
                    self.task_round_step_ms.get(round_key, 0.0) + elapsed_ms)
                if elapsed_ms > 50:
                    self.slow_steps.append({
                        "task": task.tid, "round": rnd,
                        "ms": round(elapsed_ms, 2), "t_arrive": task.arrive,
                        "candidates": len(pool),
                        "attempts": len(self.attempt_ms) - attempt_base,
                        "hit": hit, "u_free_ms": round(tu_ms, 3),
                        "batch_order_ms": round(order_ms, 3),
                        "candidates_ms": round(cand_ms, 3),
                        "attempts_ms": round(attempts_ms, 3),
                        "task_total_ms": round(self.task_step_ms[tid], 3),
                        "task_steps": self.task_step_counts[tid],
                    })
                if hit:
                    done += 1
                    served_this_pass.add(task.tid)
                else:
                    if self.trace_failures:
                        self.failure_trace.setdefault(task.tid, []).append({
                            "round": rnd, "candidates": len(pool),
                            "attempts": len(self.attempt_ms) - attempt_base,
                            "arrive": task.arrive, "deadline": task.deadline,
                            "must": self._must[task.tid],
                            "first_reason": first_reason,
                            "reasons": {
                                k: v - round_before_reasons.get(k, 0)
                                for k, v in self.fail_reasons.items()
                                if v - round_before_reasons.get(k, 0) > 0
                            } if round_before_reasons is not None else {},
                        })
                    if (self.batch_slice_to_arrival_end and budget_paused
                            and rnd == 0):
                        # 保留 attempted_ids/游标，排到当前到达批次末尾。
                        # 不增加 batch_retries：同一任务可多次暂停/续片，
                        # 直到候选池耗尽或成功；每台车每轮仍只试一次。
                        next_arrive = next(
                            (t.arrive for t in pending[k + 1:]
                             if t.arrive > task.arrive), None)
                        insert_at = len(pending)
                        if next_arrive is not None:
                            insert_at = next(
                                (j for j in range(k + 1, len(pending))
                                 if pending[j].arrive >= next_arrive),
                                len(pending))
                        if self.resume_urgency_boost > 0:
                            boosted_must = (self._must[task.tid]
                                            - self.resume_urgency_boost)
                            j = insert_at - 1
                            while (j > k and pending[j - 1].arrive == task.arrive
                                   and self._must[pending[j - 1].tid]
                                   > boosted_must):
                                pending[j] = pending[j - 1]
                                j -= 1
                            insert_at = j
                        pending.insert(insert_at, task)
                    elif (self.batch_slice_continue and budget_paused
                            and rnd == 0):
                        # 暂停单不进入跨轮 left；在当前位置后立即续片，
                        # 后续到达批次不能越过它。仍记录每片独立 step。
                        pending.insert(k + 1, task)
                    elif (self.batch_repair_rounds > 0 and rnd == 0
                          and batch_retries.get(task.tid, 0)
                          < self.batch_repair_rounds):
                        # 排到当前到达批次末尾，让同批其他任务先改变车辆
                        # 与预约状态，而不是立即重复同一组失败候选。
                        batch_retries[task.tid] = (
                            batch_retries.get(task.tid, 0) + 1)
                        next_arrive = next(
                            (t.arrive for t in pending[k + 1:]
                             if t.arrive > task.arrive), None)
                        insert_at = len(pending)
                        if next_arrive is not None:
                            insert_at = next(
                                (j for j in range(k + 1, len(pending))
                                 if pending[j].arrive >= next_arrive),
                                len(pending))
                        pending.insert(insert_at, task)
                    else:
                        left.append(task)
                k += 1
                if rnd == 0 and (k + 1) % 500 == 0:
                    self.log(f"  排程 {k + 1}/{len(pending)}，已完成 {done}")
            if not left:
                pending = []
                break
            if done == done_at_round_start and not self.allow_late_fallback:
                # 本轮没有新增完成时，已完整试过候选池的任务在相同预约
                # 状态下不必立即重试；但分片任务仍有未试车辆，必须继续。
                # 只有所有暂停游标都到达候选池末尾（或已被清除）才停止。
                unfinished_cursor = False
                for t in left:
                    if t.tid not in self._task_attempted_ids:
                        continue
                    tu_next = self._u_free(t)
                    pool_next = self._candidates(
                        t, len(self.cars), not self.allow_late, tu_next,
                        single_only=(self.single_limit > 0 and self.single_hard
                                     and rnd + 1 < 3))
                    tried = self._task_attempted_ids.get(t.tid, set())
                    if any(c.i not in tried for c in pool_next):
                        unfinished_cursor = True
                        break
                    self._task_attempt_cursor.pop(t.tid, None)
                    self._task_attempted_ids.pop(t.tid, None)
                if unfinished_cursor:
                    self.log(f"  第 {rnd + 1} 轮存在未试候选，"
                             "从游标继续，不缩小候选集合")
                else:
                    pending = left
                    self.log(f"  第 {rnd + 1} 轮无新增完成且候选已耗尽，"
                             "停止重复修复")
                    break
            if budget_exhausted or self._dispatch_budget_exhausted():
                pending = left
                self.log(f"  求解预算停止：遗留 {len(left)} 单未完成")
                break
            self.log(f"  第 {rnd + 1} 轮遗留 {len(left)} 单，按紧迫度重排")
            pending = sorted(left, key=urgency)
        self.allow_late = False
        self.unserved = pending
        return done

    def dispatch(self):
        """确定性多起点优先规划；只保留完成单数最多的一次运行。

        重启从初始归位后的同一快照开始，候选扰动只改变车辆优先顺序，
        不改变截止校验或占用约束。时间预算从 prepare 后开始计算。

        大量临时 tuple/set 会触发分代 GC；实测 gen2 停顿可完整落入某一
        任务的候选阶段并造成虚假的 100ms 峰值。派单前先显式回收，派单
        期间暂停自动循环 GC，结束后恢复原状态并回收。所有 GC 耗时都在
        solve_s 内，且不改变任何业务对象或候选顺序。
        """
        gc.collect()
        gc_was_enabled = gc.isenabled()
        if gc_was_enabled:
            gc.disable()
        try:
            if (self.restart_rounds == 0 and self.destroy_rounds == 0
                    and not self.restart_accept_best):
                self.best_restart_seed = 0
                return self._dispatch_once()
            best_snap = None
            best_done = -1
            best_seed = 0
            best_unserved = []
            best_rank = None
            self.restart_history = []
            attempted = max(1, self.restart_rounds + 1 + self.destroy_rounds)
            first_seed = (self.restart_first_seed
                          if self.restart_accept_best else 0)
            last_seed = first_seed + attempted
            for seed in range(first_seed, last_seed):
                if (seed > first_seed and self.restart_time_s > 0
                        and time.perf_counter() - self._run_started
                        > self.restart_time_s):
                    break
                if seed > first_seed:
                    self._restore(self._initial_snapshot)
                if seed > self.restart_rounds + first_seed:
                    # 邻域轮：把上一最优解中的未完成单在各自到达批次内提前。
                    self.priority_boost = {t.tid for t in best_unserved}
                    self.restart_seed = 0
                else:
                    self.priority_boost = set()
                    self.restart_seed = seed
                done = self._dispatch_once()
                rows = self.plan_rows
                task_by_id = {t.tid: t for t in self.tasks}
                late_count = sum(
                    1 for r in rows
                    if r["finish"] > task_by_id[r["tid"]].deadline)
                last_finish = max((r["finish"] for r in rows), default=0)
                max_single = max((r["finish"] - task_by_id[r["tid"]].arrive
                                  for r in rows), default=0)
                window = sum(1 for r in rows if 600 < r["finish"] <= 4200)
                distance = sum(c.dist for c in self.cars)
                complete_on_time = (done == len(self.tasks) and late_count == 0)
                # 字典序硬优先级：完成数 > 零迟到 > 官方尾部/单笼 >
                # 窗内完成 > 里程。仅在显式开启质量择优时启用后几项。
                rank = (done, -late_count)
                if self.restart_accept_best:
                    last_excess = max(0, last_finish - self.quality_last)
                    single_excess = max(0, max_single - self.quality_single)
                    window_short = max(0, self.quality_window - window)
                    # 先消除末放/单笼/窗内完成的参照超标，再比较绝对值
                    # 和里程；权重只用于不同量纲的字典序分档，不影响可行性。
                    quality_violation = (100000 * (last_excess + single_excess)
                                         + 1000000 * window_short)
                    rank += (complete_on_time, -quality_violation,
                             -last_excess, -single_excess, window, -distance)
                self.restart_history.append({
                    "seed": seed, "done": done, "late": late_count,
                    "last_finish": last_finish,
                    "max_single_cage": max_single, "window": window,
                    "distance": distance,
                })
                better = done > best_done
                if self.restart_accept_best and best_rank is not None:
                    better = rank > best_rank
                if best_rank is None or better:
                    best_done = done
                    best_rank = rank
                    best_seed = seed
                    best_snap = self._snapshot()
                    best_unserved = list(self.unserved)
                if (done == len(self.tasks) and late_count == 0
                        and not self.restart_accept_best):
                    break
            if best_snap is not None:
                self._restore(best_snap)
            self.unserved = list(best_unserved)
            self.restart_seed = best_seed
            self.best_restart_seed = best_seed
            return best_done
        finally:
            if gc_was_enabled:
                gc.enable()
            gc.collect()
