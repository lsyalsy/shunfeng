# -*- coding: utf-8 -*-
"""官方数据读取：地图 / 任务 / 车队。

坐标约定与官方一致：原点 (0,0) 在西北角，横坐标向东增大，纵坐标向南增大。
朝向编码与官方《回放练习.py》一致：0=北(0,-1) 1=东(1,0) 2=南(0,1) 3=西(-1,0)。
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import os
from dataclasses import dataclass, field

Coord = tuple[int, int]

HEAD_MAP = {"N": 0, "E": 1, "S": 2, "W": 3,
            "北": 0, "东": 1, "南": 2, "西": 3}
KIND_MAP = {"全向": "omni", "差速": "diff"}


@dataclass
class Scene:
    name: str
    nx: int
    ny: int
    blocked: list
    upoints: dict
    dpoints: dict
    cards: dict
    chargers: list
    waits: list
    params: dict
    agv_id: list = field(default_factory=list)
    starts: list = field(default_factory=list)
    kinds: list = field(default_factory=list)
    headings: list = field(default_factory=list)
    soc0: list = field(default_factory=list)
    # 以站点编号为键的 ChargingBay；放在默认字段末尾，保持测试中使用
    # 位置参数构造 Scene 的兼容性。
    charge_bays: dict = field(default_factory=dict)
    station_csv: str | None = None


@dataclass
class Task:
    tid: str
    arrive: float
    depart: float
    pick: Coord
    drop: Coord
    card: str
    flow: str
    priority: str
    latest: float | None
    u_id: str = ""
    d_id: str = ""

    # 由 load_tasks 按地图“单笼时限(秒)”设置；未设置时兼容正式规则 1200。
    horizon_limit: float = 1200.0
    _deadline_cache: tuple | None = field(default=None, repr=False, compare=False)

    @property
    def deadline(self) -> float:
        """单笼截止 = min(到达+地图时限, 发车时刻, 非空最晚完成时刻)。

        派单候选筛选会对每台车重复读取同一任务的截止时刻，因此按四个
        输入做缓存；测试或调用方在构造后修改 horizon_limit/latest 时
        键值变化会自动重算，不会读到过期结果。
        """
        key = (self.arrive, self.depart, self.latest, self.horizon_limit)
        cached = self._deadline_cache
        if cached is not None and cached[0] == key:
            return cached[1]
        c = [self.arrive + float(self.horizon_limit), self.depart]
        if self.latest is not None:
            c.append(self.latest)
        value = min(c)
        self._deadline_cache = (key, value)
        return value


def _cell(o) -> Coord:
    return (int(o["横坐标"]), int(o["纵坐标"]))


def _wait_cells(objects) -> list[Coord]:
    out = []
    for o in objects:
        if "按次序坐标" in o:
            out.extend((int(x), int(y)) for x, y in o["按次序坐标"])
        elif "横坐标" in o and "纵坐标" in o:
            out.append(_cell(o))
    return out


def load_map(path: str) -> Scene:
    with open(path, encoding="utf-8-sig") as f:
        m = json.load(f)
    from charging import load_charging_bays
    for key in ("上料点", "下料点", "发运卡位"):
        ids = [item["编号"] for item in m[key]]
        if len(set(ids)) != len(ids) or any(not str(i).strip() for i in ids):
            raise ValueError(f"{key}编号重复或为空")
    scene = Scene(
        name=str(m.get("地图编号", os.path.splitext(os.path.basename(path))[0])),
        nx=int(m["列数"]), ny=int(m["行数"]),
        blocked=sorted({(int(p[0]), int(p[1])) for p in m["障碍物坐标"]}
                       | {_cell(o) for o in m["发运卡位"]}),
        upoints={o["编号"]: _cell(o) for o in m["上料点"]},
        dpoints={o["编号"]: _cell(o) for o in m["下料点"]},
        cards={o["编号"]: _cell(o) for o in m["发运卡位"]},
        chargers=[_cell(o) for o in m["充电位"]],
        waits=_wait_cells(m["等候格"]),
        params=m["运行参数"],
        charge_bays=load_charging_bays(path),
    )
    # 在构造网格、索引距离场之前拦截越界点，防止负索引落到另一侧。
    endpoints = set(scene.upoints.values()) | set(scene.dpoints.values())
    service = endpoints | set(scene.chargers) | set(scene.waits)
    if any(not (0 <= x < scene.nx and 0 <= y < scene.ny)
           for x, y in service.union(scene.blocked)):
        raise ValueError("地图坐标越界")
    if service.intersection(scene.blocked):
        raise ValueError("作业、充电或等候点与障碍/发运卡位重合")
    return scene


def select_fleet_rows(path: str, max_n: int | None = None,
                      fleet_kind: str = "original") -> list[dict]:
    """读取车队并应用预先声明的敏感性规则。

    original：官方前 N 台及原始配比；omni_first：只在前 N 台内部把全向车
    稳定排前；all_omni/all_diff：仅用于单独标识的配比实验。
    """
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    if max_n is not None and max_n <= 0:
        raise ValueError("车数必须为正")
    if max_n:
        rows = rows[:max_n]
        if fleet_kind == "omni_first":
            rows = sorted(rows, key=lambda r: 0 if r["车型"].strip() == "全向" else 1)
    seen = set()
    for r in rows:
        vid = (r.get("AGV编号") or "").strip()
        if not vid or vid in seen or vid != r["AGV编号"]:
            raise ValueError(f"AGV编号非法或重复：{vid!r}")
        seen.add(vid)
        if (r.get("车型") or "").strip() not in KIND_MAP:
            raise ValueError(f"{vid} 未知车型")
        if (r.get("初始朝向") or "").strip().upper() not in HEAD_MAP:
            raise ValueError(f"{vid} 未知初始朝向")
    if fleet_kind == "all_omni":
        for r in rows:
            r["车型"] = "全向"
    elif fleet_kind == "all_diff":
        for r in rows:
            r["车型"] = "差速"
    return rows


OFFICIAL_FLEET_SIZES = frozenset({100, 200, 300, 400, 500})


def validate_case_tag(parsed, fleet_kind: str = "original"):
    """返回 (是否合法, 口径说明)。

    official 必须是官方五档且使用原始配比；任意整数 N 只能显式标记为
    research-*。这是防误用门槛，不是对轨迹可行性的判断。
    """
    if parsed is None:
        return False, "非标准标签"
    mp, case, n, variant = parsed
    if variant in ("official", "final"):
        if n not in OFFICIAL_FLEET_SIZES:
            return False, f"N={n} 不在官方五档，不能标记 {variant}"
        if fleet_kind != "original":
            return False, "官方原始配比不能使用改车型 fleet_kind"
        scope = ("官方测试档位/原始配比" if variant == "official"
                 else "官方五档冻结结果/原始配比")
        return True, scope
    if variant == "official_home_bonus10":
        # 仅兼容旧参数扫描的准确文件名；它不是默认 official 基线。
        if n not in OFFICIAL_FLEET_SIZES or fleet_kind != "original":
            return False, "official_home_bonus10 仅限官方五档/原始配比的研究对照"
        return True, "历史 home_bonus10 参数对照（非默认 official 基线）"
    if variant.startswith(("official_", "final_")):
        return False, f"不得冒充正式口径的后缀 {variant}"
    if variant.startswith("research-"):
        if variant.startswith(("research-official", "research-final")):
            return False, f"研究变体不得使用 official/final 冒充正式口径：{variant}"
        return True, f"研究变体 {variant}（非官方档位结论）"
    # 只兼容明确枚举的历史/参数实验后缀。其他下划线后缀不得自动视为研究，
    # 否则 153_official_home_bonus10 可绕过门槛。
    research_variants = {
        "small", "safe", "home_bonus10", "home_bonus20", "home5", "home20",
        "order_window", "reroute8", "wait120", "parking_work", "tail0",
        "returnuoff", "omni_first", "releasecheck", "profilecheck", "cachecheck",
        "trace", "trace2",
    }
    if (variant in research_variants or variant.startswith("params-")
            or variant.startswith("subset-")
            or variant.startswith(("o01_", "o02_", "o03_", "o04_", "o05_",
                                    "o06_", "o07_", "o08_", "o09_", "o10_",
                                    "o11_", "o12_", "o13_", "o14_"))):
        return True, f"研究/参数变体 {variant}（非官方档位结论）"
    return False, f"未知或冒充正式口径的后缀 {variant}"


def parse_case_tag(tag: str):
    """解析 M10_3000_200agv、M10_3000_153agv_research-small 等标准标签。

    返回 (map, case, n, variant)；variant 无后缀时为 "official"。
    非标准实验标签返回 None，调用方不得凭固定下标猜测地图和强度。
    """
    import re
    m = re.fullmatch(r"(M\d+)_(\d+)_(\d+)agv(?:_([A-Za-z0-9_-]+))?", tag)
    if not m:
        return None
    return m.group(1), m.group(2), int(m.group(3)), m.group(4) or "official"


def load_fleet(scene: Scene, path: str, max_n: int | None = None,
               fleet_kind: str = "original") -> Scene:
    rows = select_fleet_rows(path, max_n, fleet_kind)
    scene.agv_id = [r["AGV编号"] for r in rows]
    scene.starts = [(int(r["横坐标"]), int(r["纵坐标"])) for r in rows]
    scene.kinds = [KIND_MAP[r["车型"].strip()] for r in rows]
    scene.headings = [HEAD_MAP[r["初始朝向"].strip().upper()] for r in rows]
    banned = set(scene.blocked)
    if len(set(scene.starts)) != len(rows) or any(
            not (0 <= x < scene.nx and 0 <= y < scene.ny) or (x, y) in banned
            for x, y in scene.starts):
        raise ValueError("车辆初始位置重叠、越界或占用障碍/发运卡位")
    scene.soc0 = [float(r["初始电量百分比"]) / 100.0 for r in rows]
    if any(not 0 <= s <= 1 for s in scene.soc0):
        raise ValueError("车辆初始电量百分比非法")
    if not rows:
        raise ValueError(f"车队文件没有可用车辆：{path}（请求 N={max_n}）")
    if max_n and len(rows) < max_n:
        raise ValueError(f"请求 {max_n} 台车，但车队文件只有 {len(rows)} 台")
    return scene


def load_tasks(scene: Scene, path: str, limit: int | None = None,
               strict: bool = True) -> list[Task]:
    """读取任务。strict 时任何未知 U/D、缺字段或非法时刻都直接报错。

    静默跳过未知点位会让输入任务总数变小，并把“少跑单”误报成全部完成，
    因此正式运行默认严格；只有明确做局部诊断时才允许 strict=False。
    """
    out: list[Task] = []
    skipped = []
    seen = set()
    with open(path, encoding="utf-8-sig", newline="") as f:
        for line_no, r in enumerate(csv.DictReader(f), 2):
            try:
                pick = scene.upoints[r["上料点"]]
                drop = scene.dpoints[r["下料点"]]
            except KeyError as exc:
                if strict:
                    raise ValueError(
                        f"任务文件第 {line_no} 行引用未知点位 {exc}；"
                        "请检查地图与任务是否配套，禁止静默丢单") from exc
                skipped.append(line_no)
                continue
            try:
                arrive = float(r["到达时刻(秒)"])
                depart = float(r["发车时刻(秒)"])
                tid = (r.get("任务编号") or "").strip()
                if not tid or tid != r["任务编号"] or tid in seen:
                    raise ValueError("任务编号为空、重复或含首尾空格")
                latest = (r.get("最晚完成时刻(秒)") or "").strip()
                if latest and (not math.isfinite(float(latest)) or float(latest) < arrive):
                    raise ValueError("最晚完成时刻非法")
                if not (math.isfinite(arrive) and math.isfinite(depart) and 0 <= arrive <= depart):
                    raise ValueError("到达/发车时刻非法")
            except (KeyError, TypeError, ValueError) as exc:
                if strict:
                    raise ValueError(f"任务文件第 {line_no} 行时刻非法：{exc}") from exc
                skipped.append(line_no)
                continue
            seen.add(tid)
            task = Task(
                tid=r["任务编号"],
                arrive=arrive,
                depart=depart,
                pick=pick, drop=drop,
                card=r.get("发运卡位", ""),
                flow=r.get("流向编号", ""),
                priority=r.get("优先级", "中"),
                latest=float(latest) if latest else None,
                u_id=r["上料点"], d_id=r["下料点"],
            )
            task.horizon_limit = float(scene.params.get("单笼时限(秒)", 1200))
            out.append(task)
            if limit and len(out) >= limit:
                break
    return out


def find_base(here: str, map_name: str = "M10", case: str = "3000") -> str:
    """定位数据目录：包内 data/ → 同级/上级官方材料，取第一个三件套齐全的。"""
    cands = [
        os.path.join(here, "..", "data"),
        os.path.join(here, "data"),
        os.path.join(here, "..", "赛题1.3配套材料"),
        os.path.join(here, "..", "..", "赛题1.3配套材料"),
        os.path.join(here, "..", "..", "..", "赛题1.3配套材料"),
    ]
    for c in cands:
        c = os.path.abspath(c)
        if os.path.isdir(os.path.join(c, "正式实验")):
            return c
        if all(os.path.exists(p) for p in resolve_paths(c + "|flat",
                                                        map_name, case)):
            return c + "|flat"
    import glob
    hits = glob.glob(os.path.join(here, "..", "**", "赛题1.3配套材料"),
                     recursive=True)
    return os.path.abspath(hits[0]) if hits else "."


def dataset_identity(mp: str, tp: str, fp: str) -> dict:
    """返回三件套的可审计内容身份，供续跑/发布核对，不读取无关文件。"""
    digest = hashlib.sha256()
    files = {}
    for role, path in (("map", mp), ("tasks", tp), ("fleet", fp)):
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(8 << 20), b""):
                h.update(block)
        digest.update(role.encode("ascii") + b"\0" + h.digest())
        files[role] = {"path": os.path.abspath(path), "sha256": h.hexdigest()}
    return {"sha256": digest.hexdigest(), "files": files}


def resolve_paths(base: str, map_name: str, case: str):
    if base.endswith("|flat"):
        flat = base[:-5]
        return (os.path.join(flat, f"{map_name}.json"),
                os.path.join(flat, f"{map_name}_{case}.csv"),
                os.path.join(flat, f"{map_name}_期初.csv"))
    return (os.path.join(base, "正式实验", "地图", f"{map_name}.json"),
            os.path.join(base, "正式实验", "任务", f"{map_name}_{case}.csv"),
            os.path.join(base, "正式实验", "车队", f"{map_name}_期初.csv"))
