"""从完整复算目录生成主分支验收报告。"""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import shutil
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
CASES = ("M10_3000", "M10_4500", "M10_6000", "M05_4500", "M20_4500")
FLEETS = (100, 200, 300, 400, 500)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("run", type=Path)
    run = parser.parse_args().run.resolve()
    with (run / "summary.csv").open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    by_key = {(r["case"], int(r["agv"])): r for r in rows}
    if len(rows) != 25 or set(by_key) != {(c, n) for c in CASES for n in FLEETS}:
        raise ValueError("矩阵不完整")
    sources = json.loads((run / "sources.json").read_text(encoding="utf8"))
    for name, digest in sources.items():
        actual = hashlib.sha256((ROOT / "研究/code" / name).read_bytes()).hexdigest()
        if actual != digest:
            raise ValueError(f"源码已变化 {name}")
    replay = (run / "独立回放.txt").read_text(encoding="utf-8-sig")
    if replay.count("回放一致") != 25:
        raise ValueError("缺少完整独立回放记录")
    winners = {c: next((by_key[c, n] for n in FLEETS
                        if by_key[c, n]["status"] == "pass"), None) for c in CASES}
    if not all(winners.values()):
        raise ValueError("存在无达标方案的算例")
    lines = [
        "# 主分支统一验收报告", "",
        "## 结论", "",
        f"五个算例均有完整达标方案。固定车数矩阵 {sum(r['status'] == 'pass' for r in rows)}/25 档通过。"
        "失败档保留原判定。推荐车数为本次五个测试档位中的最小通过档。",
        "", "## 五个算例的推荐方案", "",
        "|算例|车辆|全任务按时完成|窗内完成/目标|积压 600/4200/4800 秒|最长单笼秒|末次放笼秒|里程米|成本元|单任务累计峰值 ms|",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for c, r in winners.items():
        target = c.split("_")[1]
        lines.append(f"|{c}|{r['agv']}|{int(r['served'])-int(r['late'])}/{r['tasks']}|"
                     f"{r['window']}/{target}|{r['backlog_begin']}/{r['backlog_end']}/{r['backlog_final']}|"
                     f"{float(r['max_single_cage']):.0f}|{r['last_finish']}|{r['distance']}|"
                     f"{float(r['total_cost']):.2f}|{float(r['task_step_total_max_ms']):.2f}|")
    lines += ["", "## 固定车数 25 档", "",
              "|算例|车辆|判定|全任务按时完成|窗内完成|积压末/终|失败项|",
              "|---|---:|---|---:|---:|---:|---|"]
    for c in CASES:
        for n in FLEETS:
            r = by_key[c, n]
            lines.append(f"|{c}|{n}|{r['status']}|{int(r['served'])-int(r['late'])}/{r['tasks']}|"
                         f"{r['window']}|{r['backlog_end']}/{r['backlog_final']}|{r['failures'] or '—'}|")
    lines += ["", "## 口径与复现", "",
              "使用原始输入、编号前 N 台和统一在线默认参数。计量窗为 600＜t≤4200 秒，"
              "全程截至 4800 秒。按时完成率以全部任务为分母。验收同时包含参照指标比较和内部加严计时。"
              "逐秒回放检查轨迹，充电专项另见在线换单收尾说明。",
              "", "固定档失败与加车对照见 [必要车时和加车实验](../加车对照/说明.md)。"
              "加车成绩不计入固定档通过数。动态扰动仍有窗内吞吐不足，未知输入需重新验证。",
              "", "从项目根目录运行", "", "~~~powershell",
              '$env:PYTHONUTF8 = "1"',
              "python 研究/code/scan_arrival.py --workers 3 --output log/新复算",
              "python 研究/复核/在线换单/audit.py --run log/新复算 --replay all | Out-File -Encoding utf8 log/新复算/独立回放.txt",
              "python 研究/复核/主分支验收/生成报告.py log/新复算",
              "~~~", "", "完整指标见 [summary.csv](summary.csv)，源码摘要见 [sources.json](sources.json)，"
              "输入和参数见 [profiles.json](profiles.json)，回放结果见 [独立回放.txt](独立回放.txt)。"
              "测试范围见 [测试说明](测试说明.md)。完整轨迹由复算生成。计时受机器负载影响。", ""]
    for name in ("summary.csv", "sources.json", "profiles.json"):
        shutil.copyfile(run / name, HERE / name)
    if run / "独立回放.txt" != HERE / "独立回放.txt":
        shutil.copyfile(run / "独立回放.txt", HERE / "独立回放.txt")
    (HERE / "验收报告.md").write_text("\n".join(lines), encoding="utf-8")
    # 交付包包含五个推荐方案的完整计划、轨迹与原始指标。
    with zipfile.ZipFile(run / "五方案.zip", "w", zipfile.ZIP_DEFLATED) as z:
        for r in winners.values():
            tag = f"{r['case']}_{r['agv']}agv_research-strict{r['run']}"
            for prefix, key in (("plan", "plan_sha256"), ("paths", "paths_sha256")):
                path = run / f"{prefix}_{tag}.csv"
                h = hashlib.sha256()
                with path.open("rb") as f:
                    for block in iter(lambda: f.read(1024 * 1024), b""):
                        h.update(block)
                if h.hexdigest() != r[key]:
                    raise ValueError(f"轨迹或计划摘要不一致 {path.name}")
                z.write(path, path.name)
            path = run / f"{tag}.json"
            z.write(path, path.name)
        for name in ("summary.csv", "sources.json", "profiles.json", "独立回放.txt"):
            z.write(run / name, name)
    bundle = run / "五方案.zip"
    digest = hashlib.sha256(bundle.read_bytes()).hexdigest()
    (run / "五方案.zip.sha256").write_text(f"{digest}  五方案.zip\n", encoding="utf-8")


if __name__ == "__main__":
    main()
