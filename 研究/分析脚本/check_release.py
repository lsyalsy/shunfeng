# -*- coding: utf-8 -*-
"""交付一致性自动检查；任何失败返回非零。"""
import csv, json, os, re, sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
OUT = os.path.join(ROOT, "code", "output")
DOCS = os.path.join(ROOT, "文档")
errors = []


def check(cond, msg):
    if not cond:
        errors.append(msg)


def rows(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


scan = rows(os.path.join(OUT, "官方档位扫描_official.csv"))
check(len(scan) == 25, f"官方扫描应为 25 行，实际 {len(scan)}")
for case in ["M10_3000", "M10_4500", "M10_6000", "M05_4500", "M20_4500"]:
    ns = sorted(int(r["N"]) for r in scan if r["算例"] == case)
    check(ns == [100, 200, 300, 400, 500], f"{case} 档位不全：{ns}")

freeze = rows(os.path.join(ROOT, "最终冻结", "冻结记录.csv"))
final = {}
for r in freeze:
    if r["status"] == "pass":
        final.setdefault(r["case"], r)
check(len(final) == 5, f"冻结 pass 算例数 {len(final)}")
expected = {"M10_3000": 200, "M10_4500": 300, "M10_6000": 400,
            "M05_4500": 300, "M20_4500": 300}
for case, n in expected.items():
    check(case in final and int(final[case]["N"]) == n,
          f"{case} 冻结 N 不是 {n}")

summary = rows(os.path.join(OUT, "结果摘要.csv"))
check(len(summary) == 5, f"结果摘要应 5 行，实际 {len(summary)}")
for r in summary:
    case = r["算例"]
    f = final.get(case)
    if not f:
        continue
    d = json.load(open(os.path.join(ROOT, "最终冻结",
                                    f"metrics_{case}_{f['N']}agv_final.json"),
                       encoding="utf-8"))
    check(int(r["投入车辆数"]) == d["agv"], f"{case} 摘要 N 不一致")
    check(int(r["计量窗完成数(600<t<=4200)"]) == d["window"], f"{case} 摘要 window")
    check(int(r["总行驶距离(m)"]) == d["distance"], f"{case} 摘要里程")
    check(int(r["最后放笼时刻(s)"]) == d["last_finish"], f"{case} 摘要末放")
    check(r["口径"].startswith("官方测试档位"), f"{case} 口径缺失")

# 文档不得再出现已知错误表述（历史实验记录不在此列）。
texts = {}
for name in ["readme.md", "使用说明.md", "赛题要求全景.md", "需求分析与算法设计.md"]:
    p = os.path.join(DOCS, name)
    if os.path.exists(p):
        texts[name] = open(p, encoding="utf-8-sig").read()
all_docs = "\n".join(texts.values())
check("0.45 kWh" not in all_docs, "文档仍有 0.45 kWh 错误")
positive_charge_claims = []
for name, text in texts.items():
    for line in text.splitlines():
        if "充电逻辑已" in line and not any(neg in line for neg in ("未实现", "不能", "没有", "并非")):
            positive_charge_claims.append((name, line.strip()))
check(not positive_charge_claims, f"存在肯定的充电已实现表述：{positive_charge_claims[:2]}")
check("numpy` 是唯一必需依赖" not in all_docs, "依赖说明仍写 numpy 唯一必需")
check("1.20–1.28" in all_docs or "1.20-1.28" in all_docs, "缺少实测电量范围")
check("153/225" not in all_docs or "不是官方" in all_docs or "不属于官方" in all_docs,
      "任意 N 口径需明确")

# 交付目录与 ZIP 如存在，检查只含五套标准轨迹。
pkg = os.path.join(os.path.dirname(ROOT), "交付包")
if os.path.isdir(pkg):
    files = []
    for base, _, names in os.walk(pkg):
        files += [os.path.relpath(os.path.join(base, n), pkg) for n in names]
    plans = [f for f in files if os.path.basename(f).startswith("plan_")]
    paths = [f for f in files if os.path.basename(f).startswith("paths_")]
    check(len(plans) == 5 and len(paths) == 5,
          f"交付轨迹数量异常 plan={len(plans)} paths={len(paths)}")
    check(not any("verifier" in f or "debug.log" in f for f in files),
          "交付包含 verifier/debug.log")
    check(os.path.exists(os.path.join(pkg, "VERSION")), "交付包缺 VERSION")

print(f"官方扫描 {len(scan)} 行；冻结 {len(final)} 例；摘要 {len(summary)} 行")
if errors:
    print("一致性检查失败：")
    for e in errors:
        print(" -", e)
    sys.exit(1)
print("交付一致性检查通过")
