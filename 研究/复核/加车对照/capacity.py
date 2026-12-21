"""事后核对全量履约所需的最少车时。只读地图、任务和归档表，不参与派单。"""
import argparse
import csv
import hashlib
import json
from pathlib import Path


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def distance(a, b):
    return abs(a[0] - b[0]) + abs(a[1] - b[1])


def bounds(u, d, stations, params):
    # 全向可不转车头，差速遇到必需的方向变化至少转一次。
    pick = params["取笼耗时(秒)"]
    turn = params["旋转耗时(秒)"]["差速"]
    handling = min(pick["全向"], pick["差速"])
    loaded = distance(u, d)
    base = handling + loaded + params["放笼耗时(秒)"]

    def extra(v):
        empty = distance(d, v)
        must_turn = loaded + empty > distance(u, v)
        return empty + min(pick["全向"], pick["差速"] + turn * must_turn) - handling

    return base, min(extra(v) for v in stations)


def calculate(data, case, identity, warm=600, end=4200):
    site, _ = case.split("_")
    mp = data / "地图" / (site + ".json")
    tp = data / "任务" / (case + ".csv")
    fp = data / "车队" / (site + "_期初.csv")
    h = hashlib.sha256()
    for key, path in (("map", mp), ("tasks", tp), ("fleet", fp)):
        h.update(key.encode("ascii") + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    if identity != h.hexdigest():
        raise ValueError(f"{case} 与归档输入不同")
    m, tasks = json.loads(mp.read_text("utf-8-sig")), read_csv(tp)
    params = m["运行参数"]
    if params["行驶速度(米/秒)"] != 1 or m["单元边长(米)"] != 1:
        raise ValueError("本证明仅适用四邻接每秒一格的规则")
    if not tasks or len({t["任务编号"] for t in tasks}) != len(tasks):
        raise ValueError("任务表为空或任务重复")

    def points(group):
        return {v["编号"]: (v["横坐标"], v["纵坐标"]) for v in m[group]}

    up, drop = points("上料点"), points("下料点")
    begin = min((int(t["到达时刻(秒)"]) for t in tasks if warm < int(t["到达时刻(秒)"]) < end),
                default=warm)
    legs, base, links = {}, 0, []
    for row in tasks:
        arrival = int(row["到达时刻(秒)"])
        due = min(int(row["发车时刻(秒)"]), arrival + int(params["单笼时限(秒)"]))
        if row["最晚完成时刻(秒)"].strip():
            due = min(due, int(row["最晚完成时刻(秒)"]))
        if arrival < begin or due > end:
            continue
        key = up[row["上料点"]], drop[row["下料点"]]
        if key not in legs:
            legs[key] = bounds(*key, up.values(), params)
        service, link = legs[key]
        base += service
        links.append(link)
    return len(tasks), begin, end, base, sorted(links, reverse=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--research", type=Path, required=True)
    ap.add_argument("--output", type=Path, required=True)
    args = ap.parse_args()
    base = args.research / "全档结果"
    profiles = json.loads((base / "profiles.json").read_text("utf-8-sig"))
    inputs = {(p["case"], p["n"]): p["data_sha256"] for p in profiles}
    rows, cached, used = [], {}, set()
    for r in read_csv(base / "summary.csv"):
        case, n = r["case"], int(r["agv"])
        key = (case, n)
        if key in used or key not in inputs or n <= 0:
            raise ValueError(key)
        used.add(key)
        data_key = case, inputs[key]
        if data_key not in cached:
            cached[data_key] = calculate(args.research / "data/正式实验", *data_key)
        tasks, begin, end, service, links = cached[data_key]
        credit = sum(links[:n])
        need = service + sum(links) - credit
        available = n * (end - begin)
        if tasks != int(r["tasks"]) or (need > available and r["status"] == "pass"):
            raise ValueError(f"{case} / {n} 计算与原档位证据矛盾")
        on_time = int(r["served"]) - int(r["late"])
        rows.append(dict(算例=case, 台数=n, 原判定=r["status"], 任务数=tasks, 按时完成=on_time,
                         全部任务按时率=f"{on_time/tasks:.4%}", 窗内完成=r["window"],
                         分析起点秒=begin, 分析终点秒=end, 必须在段内完成=len(links),
                         取放与载货车秒下界=service, 接驳合计车秒=sum(links), 末单减免车秒=credit,
                         必要车秒=need, 可用车秒=available, 至少缺少车秒=max(0, need-available),
                         运力判定="已证实无法全部按时" if need > available else "下界未排除"))
    if len(rows) != len(profiles):
        raise ValueError("遗漏档位")
    with args.output.open("x", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    print(f'核对 {len(rows)} 档，车时不足 {sum(r["至少缺少车秒"] > 0 for r in rows)} 档')


if __name__ == "__main__":
    main()
