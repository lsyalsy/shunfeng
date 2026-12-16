# -*- coding: utf-8 -*-
"""交付一致性自动检查；任何失败返回 1。

    python check_release.py --allow-dirty   # 本地开发预检
    python check_release.py                # 发布检查：要求干净、已打 tag

检查范围：25 档、五套冻结指标与哈希、参照对比、文档口径、Git、ZIP 内容和
ZIP 内 SHA256SUMS。不会把“文件存在”当成“内容一致”。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import subprocess
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
RES = os.path.abspath(os.path.join(HERE, ".."))
ROOT = os.path.abspath(os.path.join(RES, ".."))
CODE = os.path.join(RES, "code")
OUT = os.path.join(CODE, "output")
DOCS = os.path.join(RES, "文档")
FREEZE = os.path.join(RES, "最终冻结")
sys.path.insert(0, HERE)
sys.path.insert(0, CODE)

from data_io import OFFICIAL_FLEET_SIZES, parse_case_tag, validate_case_tag  # noqa: E402

CASES = ["M10_3000", "M10_4500", "M10_6000", "M05_4500", "M20_4500"]
EXPECTED_N = {"M10_3000": 200, "M10_4500": 300, "M10_6000": 400,
              "M05_4500": 300, "M20_4500": 300}
errors = []
notes = []


def check(cond, msg):
    if not cond:
        errors.append(msg)


def rows(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def sha_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(8 << 20), b""):
            h.update(block)
    return h.hexdigest()


def relpath_root(path):
    try:
        return os.path.relpath(path, ROOT)
    except ValueError:
        return os.path.abspath(path)


def git(*args):
    p = subprocess.run(["git", "-C", ROOT, *args], capture_output=True,
                       text=True, encoding="utf-8", errors="replace")
    return p.returncode, p.stdout.strip(), p.stderr.strip()


def load_metrics(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def parse_version_text(text):
    values = {}
    for line in text.lstrip("\ufeff").splitlines():
        key, sep, value = line.partition("=")
        if sep:
            values[key.strip()] = value.strip()
    return values


def check_version_identity(text, head=None, describe=None):
    """核对版本字段；发布模式还必须匹配当前 HEAD/tag。"""
    v = parse_version_text(text)
    check(v.get("version") == "v1.3.0-official", "版本号不是 v1.3.0-official")
    if head is not None:
        check(v.get("git_commit") == head, "VERSION git_commit 与当前 HEAD 不一致")
    if describe is not None:
        check(v.get("git_describe") == describe,
              f"VERSION git_describe 应为 {describe}")
    return v


def version_tuple(values):
    return tuple(values.get(k) for k in ("version", "git_commit", "git_describe"))


def check_same_package_version(dir_values, zip_values):
    left, right = version_tuple(dir_values), version_tuple(zip_values)
    check(left == right, f"ZIP 与解压目录 VERSION 不一致：{left} != {right}")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--allow-dirty", action="store_true",
                    help="开发阶段允许工作区有改动；正式发布不得使用")
    ap.add_argument("--skip-zip", action="store_true",
                    help="只检查研究区；不检查 ZIP 和解压目录")
    ap.add_argument("--historical-release", action="store_true",
                    help="仅复核 v1.3.0 历史产物；豁免新增性能/充电字段，"
                         "但仍核对冻结哈希，不代表全项官方验收")
    args = ap.parse_args(argv)

    scan_path = os.path.join(OUT, "官方档位扫描_official.csv")
    scan = rows(scan_path)
    check(len(scan) == 25, f"官方扫描应为 25 行，实际 {len(scan)}")
    for case in CASES:
        case_rows = [r for r in scan if r["算例"] == case]
        ns = sorted(int(r["N"]) for r in case_rows)
        check(ns == [100, 200, 300, 400, 500], f"{case} 档位不全：{ns}")
        for r in case_rows:
            parsed = parse_case_tag(f"{r['算例']}_{r['N']}agv_{r['口径']}")
            legal, why = validate_case_tag(parsed)
            check(legal, f"扫描标签非法：{r['算例']} N={r['N']}：{why}")
            check(r["状态"] in ("pass", "fail", "timeout", "error"),
                  f"{case} N={r['N']} 状态异常：{r['状态']}")
        passing = [int(r["N"]) for r in case_rows if r["状态"] == "pass"]
        if passing:
            check(min(passing) == EXPECTED_N[case],
                  f"{case} 扫描最小通过 N={min(passing)}，与冻结选型不符")

    freeze = rows(os.path.join(FREEZE, "冻结记录.csv"))
    final = {}
    for r in freeze:
        if r["status"] == "pass":
            final.setdefault(r["case"], r)
    check(set(final) == set(CASES), f"冻结 pass 算例不完整：{sorted(final)}")

    summary = rows(os.path.join(OUT, "结果摘要.csv"))
    check(len(summary) == 5, f"结果摘要应 5 行，实际 {len(summary)}")
    summary_by_case = {r["算例"]: r for r in summary}
    frozen_metrics = {}
    for case in CASES:
        f = final.get(case)
        if not f:
            continue
        n = int(f["N"])
        check(n == EXPECTED_N[case], f"{case} 冻结 N 不是 {n}")
        tag = f"{case}_{n}agv_final"
        mp = os.path.join(FREEZE, f"metrics_{tag}.json")
        d = load_metrics(mp)
        frozen_metrics[case] = d
        check(d["agv"] == n and d["map"] == case.split("_")[0]
              and d["case"] == case.split("_")[1], f"{case} metrics 身份不符")
        check(d["served"] == d["tasks"] and d["late"] == 0,
              f"{case} 缺单或迟到")
        check(d["backlog_final"] == 0 and not d.get("errors"),
              f"{case} 终点积压或校验错误")
        check(d["cell_conflicts"] == d["edge_conflicts"] == 0,
              f"{case} 存在冲突")
        check(d["last_finish"] <= 4800 and d.get("beyond_horizon", 0) == 0,
              f"{case} 动作/放笼超出 4800 秒")
        check(d["solve_s"] <= 120, f"{case} 求解超过 120 秒")
        if not args.historical_release:
            check(d.get("verification_state") == "passed",
                  f"{case} 未记录为已独立校验")
            check(d.get("energy_checked") is True,
                  f"{case} 未记录电量核验通过")
            check(d.get("charge_compliance") == "passed",
                  f"{case} 缺少完整充电/FIFO 合规证据")
            for field in ("step_max_ms", "attempt_max_ms"):
                value = d.get(field)
                check(isinstance(value, (int, float)) and value <= 100,
                      f"{case} {field} 缺失或超过内部加严 100ms：{value}")
        else:
            notes.append(f"{case} 按历史模式复核；新增性能/充电证据不作为 v1.3.0 重发依据")
        for kind, field in (("plan", "plan_sha256"), ("paths", "paths_sha256")):
            p = os.path.join(OUT, f"{kind}_{tag}.csv")
            check(os.path.isfile(p), f"缺少冻结轨迹：{p}")
            if os.path.isfile(p):
                actual = sha_file(p)
                check(actual == f[field],
                      f"{case} {kind} SHA256 与冻结记录不一致")
        s = summary_by_case.get(case)
        if s:
            check(int(s["投入车辆数"]) == d["agv"], f"{case} 摘要 N 不一致")
            check(int(s["计量窗完成数(600<t<=4200)"]) == d["window"],
                  f"{case} 摘要 window")
            check(int(s["总行驶距离(m)"]) == d["distance"], f"{case} 摘要里程")
            check(int(s["最后放笼时刻(s)"]) == d["last_finish"],
                  f"{case} 摘要末放")
            check(abs(float(s["求解耗时(s)"]) - float(f["solve_s"])) <= 0.051,
                  f"{case} 摘要求解耗时不是冻结值（允许一位小数舍入）")
            check(s["口径"].startswith("官方测试档位"), f"{case} 口径缺失")

    hash_rows = rows(os.path.join(OUT, "SHA256SUMS.csv"))
    check(len(hash_rows) == 10, f"研究区 SHA256SUMS 应 10 行，实际 {len(hash_rows)}")
    for h in hash_rows:
        p = os.path.join(OUT, h["文件"])
        check(os.path.isfile(p), f"SHA256 清单文件不存在：{h['文件']}")
        if os.path.isfile(p):
            check(sha_file(p) == h["SHA256"].lower(),
                  f"SHA256 清单不匹配：{h['文件']}")

    # 直接复用参照脚本的距离计算与判定，避免检查口径分裂。
    try:
        import cmp_ref
        for case in CASES:
            f = final.get(case)
            if not f:
                continue
            tag = f"{case}_{f['N']}agv_final"
            _, key, m = cmp_ref.metrics(tag)
            failed = cmp_ref.compare(key, m)
            check(not failed, f"{case} 参照对照退化：{failed}")
            verification, verify_errors = cmp_ref.verify_tag(tag)
            check(not verify_errors, f"{case} 完整轨迹/见证校验失败：{verify_errors[:3]}")
            check(verification["energy_checked"], f"{case} 电量未核验")
            d = frozen_metrics.get(case, {})
            check(m["window"] == d.get("window")
                  and m["b0"] == d.get("backlog_begin")
                  and m["b1"] == d.get("backlog_end")
                  and m["dist"] == d.get("distance"),
                  f"{case} 独立从 CSV 重算的指标与 metrics 不一致")
    except Exception as exc:  # noqa: BLE001 - 发布检查要汇总所有失败
        errors.append(f"参照检查无法执行：{type(exc).__name__}: {exc}")

    # 文档只检查当前交付文档与根 README；历史归档单独标注，不逐字扫描旧正文。
    texts = {}
    for base, names in ((DOCS, ["readme.md", "使用说明.md", "赛题要求全景.md",
                                "需求分析与算法设计.md"]),
                        (RES, ["最终结果说明.md", "赛题1.3_效果说明.md"]),
                        (ROOT, ["README.md", "版本记录.md"])):
        for name in names:
            p = os.path.join(base, name)
            if os.path.exists(p):
                texts[relpath_root(p)] = open(
                    p, encoding="utf-8-sig").read()
    current_docs = "\n".join(t for n, t in texts.items()
                             if not n.endswith("赛题1.3_效果说明.md"))
    check("0.45 kWh" not in current_docs, "当前文档仍有 0.45 kWh 错误")
    for name, text in texts.items():
        if name.endswith("赛题1.3_效果说明.md"):
            check("历史版本，非当前成绩" in text.splitlines()[0],
                  "旧效果说明未明确标为历史版本")
    positive_claims = []
    for name, text in texts.items():
        if name.endswith("赛题1.3_效果说明.md"):
            continue
        for line in text.splitlines():
            if "充电逻辑已" in line and not any(
                    neg in line for neg in ("未实现", "不能", "没有", "并非")):
                positive_claims.append((name, line.strip()))
    check(not positive_claims, f"肯定的充电已实现表述：{positive_claims[:2]}")
    check("76–112" not in current_docs and "76-112" not in current_docs,
          "当前文档仍把 76–112 秒作为结果")
    check("1.20–1.28" in current_docs or "1.20-1.28" in current_docs,
          "当前文档缺少实测电量范围")

    # 论文与一页总结必须存在且可解析；详细版式由论文生成器另行检查。
    try:
        import fitz
        one = os.path.join(RES, "论文", "一页总结.pdf")
        paper = os.path.join(RES, "论文", "赛题1.3_论文.pdf")
        def check_pdf_margins(doc, label):
            left_margin = 2.54 * 72 / 2.54
            page_w, page_h = fitz.paper_size("a4")
            bad = []
            for page_no, page in enumerate(doc, 1):
                for block in page.get_text("dict")["blocks"]:
                    for line in block.get("lines", []):
                        x0, y0, x1, y1 = line["bbox"]
                        if y0 > page_h - left_margin:  # 页脚页码不在正文框内
                            continue
                        if (x0 < left_margin - 0.5
                                or x1 > page_w - left_margin + 0.5
                                or y0 < left_margin - 0.5
                                or y1 > page_h - left_margin + 0.5):
                            bad.append((page_no, tuple(
                                round(v, 1) for v in line["bbox"])))
            check(not bad, f"{label} 有 {len(bad)} 行越出 2.54cm 边距：{bad[:3]}")

        with fitz.open(one) as doc:
            check(doc.page_count == 1, f"一页总结应为 1 页，实际 {doc.page_count}")
            check_pdf_margins(doc, "一页总结")
        with fitz.open(paper) as doc:
            check(1 <= doc.page_count <= 20, f"论文页数异常：{doc.page_count}")
            text = "".join(page.get_text() for page in doc)
            for token in ("3002", "4501", "6001", "4503"):
                check(token in text, f"论文缺少最终结果数字 {token}")
            check_pdf_margins(doc, "论文")
    except ImportError:
        notes.append("未安装 PyMuPDF，跳过 PDF 内容解析")
    except Exception as exc:  # noqa: BLE001
        errors.append(f"PDF 检查失败：{exc}")

    # Git：正式检查要求无未提交改动、tag 指向 HEAD 且 VERSION 一致。
    rc, head, err = git("rev-parse", "HEAD")
    check(rc == 0, f"无法读取 Git HEAD：{err}")
    rc, status, _ = git("status", "--porcelain")
    if status and not args.allow_dirty:
        errors.append(f"Git 工作区有未提交改动：\n{status[:2000]}")
    elif status:
        notes.append(f"allow-dirty：忽略 {len(status.splitlines())} 项未提交改动")
    rc, describe, _ = git("describe", "--tags", "--always", "--dirty")
    if not args.allow_dirty:
        check("dirty" not in describe, f"Git describe 为 dirty：{describe}")
        rc, tag_commit, _ = git("rev-list", "-n", "1", "v1.3.0-official")
        check(rc == 0 and tag_commit == head,
              "annotated tag v1.3.0-official 不存在或未指向 HEAD")
        rc, tag_type, _ = git("cat-file", "-t", "v1.3.0-official")
        check(rc == 0 and tag_type == "tag", "v1.3.0-official 必须是 annotated tag")

    pkg = os.path.join(ROOT, "交付包")
    zip_path = os.path.join(ROOT, "顺丰杯_赛题1.3_交付包.zip")
    if not args.skip_zip:
        check(os.path.isdir(pkg), f"缺少交付目录：{pkg}")
        check(os.path.isfile(zip_path), f"缺少正式 ZIP：{zip_path}")
    check(args.allow_dirty or os.path.isfile(os.path.join(ROOT, "交付包SHA256.txt")),
          "缺少 交付包SHA256.txt")
    if not args.skip_zip and os.path.isdir(pkg):
        version_path = os.path.join(pkg, "VERSION")
        check(os.path.isfile(version_path), "交付包缺 VERSION")
        if os.path.isfile(version_path):
            vtext = open(version_path, encoding="utf-8-sig").read()
            if not args.allow_dirty:
                pkg_version = check_version_identity(vtext, head, describe)
            else:
                pkg_version = check_version_identity(vtext)
            pkg_identity = version_tuple(pkg_version)

        files = []
        for base, _, names in os.walk(pkg):
            files += [os.path.relpath(os.path.join(base, n), pkg) for n in names]
        plans = [f for f in files if os.path.basename(f).startswith("plan_")]
        paths = [f for f in files if os.path.basename(f).startswith("paths_")]
        check(len(plans) == 5 and len(paths) == 5,
              f"交付轨迹数量异常 plan={len(plans)} paths={len(paths)}")
        check(not any("verifier" in f or "debug.log" in f for f in files),
              "交付包含 verifier/debug.log")
        check(os.path.isfile(os.path.join(pkg, "code", "output", "SHA256SUMS.csv")),
              "包内缺 SHA256SUMS.csv")
        pkg_scan_path = os.path.join(pkg, "code", "output", "官方档位扫描摘要.csv")
        check(os.path.isfile(pkg_scan_path), "包内缺 官方档位扫描摘要.csv")
        if os.path.isfile(pkg_scan_path):
            ps = rows(pkg_scan_path)
            check(len(ps) == 25, f"包内扫描摘要应 25 行，实际 {len(ps)}")
            for r in ps:
                for col in ("b0", "b1", "bf", "window", "served", "tasks",
                            "late", "single", "last", "distance"):
                    check(r.get(col, "") != "",
                          f"包内扫描 {r.get('算例')} N={r.get('N')} 的 {col} 为空")
        pkg_hash_path = os.path.join(pkg, "code", "output", "SHA256SUMS.csv")
        if os.path.isfile(pkg_hash_path):
            for h in rows(pkg_hash_path):
                p = os.path.join(pkg, "code", "output", h["文件"])
                check(os.path.isfile(p), f"包内清单文件名不存在：{h['文件']}")
                if os.path.isfile(p):
                    check(sha_file(p) == h["SHA256"].lower(),
                          f"包内哈希不匹配：{h['文件']}")

    if not args.skip_zip and os.path.isfile(zip_path):
        try:
            zf_context = zipfile.ZipFile(zip_path)
        except zipfile.BadZipFile as exc:
            errors.append(f"ZIP 无法打开：{exc}")
            zf_context = None
        if zf_context is not None:
            with zf_context as zf:
                bad = zf.testzip()
                check(bad is None, f"ZIP CRC 检查失败：{bad}")
                names = [n for n in zf.namelist() if not n.endswith("/")]
                check(len([n for n in names if "/plan_" in n]) == 5,
                      "ZIP 内 plan 文件不是 5 个")
                check(len([n for n in names if "/paths_" in n]) == 5,
                      "ZIP 内 paths 文件不是 5 个")
                check(not any("verifier" in n or "debug.log" in n for n in names),
                      "ZIP 含 verifier/debug.log")
                sums_name = next((n for n in names if n.endswith(
                    "code/output/SHA256SUMS.csv")), None)
                check(sums_name is not None, "ZIP 缺 SHA256SUMS.csv")
                if sums_name:
                    content = zf.read(sums_name).decode("utf-8-sig")
                    zrows = list(csv.DictReader(content.splitlines()))
                    check(len(zrows) == 10,
                          f"ZIP 哈希清单应 10 行，实际 {len(zrows)}")
                    prefix = sums_name[:-len("SHA256SUMS.csv")]
                    for h in zrows:
                        member = prefix + h["文件"]
                        check(member in names, f"ZIP 清单文件不存在：{h['文件']}")
                        if member in names:
                            check(sha_bytes(zf.read(member)) == h["SHA256"].lower(),
                                  f"ZIP 内文件哈希不匹配：{h['文件']}")
                scan_name = next((n for n in names if n.endswith(
                    "code/output/官方档位扫描摘要.csv")), None)
                check(scan_name is not None, "ZIP 缺 官方档位扫描摘要.csv")
                if scan_name:
                    srows = list(csv.DictReader(
                        zf.read(scan_name).decode("utf-8-sig").splitlines()))
                    check(len(srows) == 25, f"ZIP 扫描摘要应 25 行，实际 {len(srows)}")
                    for r in srows:
                        for col in ("b0", "b1", "bf", "window", "served", "tasks"):
                            check(r.get(col, "") != "",
                                  f"ZIP 扫描 {r.get('算例')} N={r.get('N')} {col} 为空")
                version_name = next((n for n in names if n.endswith("VERSION")), None)
                check(version_name is not None, "ZIP 缺 VERSION")
                if version_name:
                    zvals = parse_version_text(
                        zf.read(version_name).decode("utf-8-sig"))
                    if not args.allow_dirty:
                        check_version_identity(
                            zf.read(version_name).decode("utf-8-sig"),
                            head, describe)
                    else:
                        check_version_identity(
                            zf.read(version_name).decode("utf-8-sig"))
                    if 'pkg_identity' in locals():
                        check_same_package_version(pkg_version, zvals)
        sha_path = os.path.join(ROOT, "交付包SHA256.txt")
        check(os.path.isfile(sha_path), "根目录缺 交付包SHA256.txt")
        if os.path.isfile(sha_path):
            line = open(sha_path, encoding="utf-8-sig").read().strip()
            recorded = line.split()[1].upper() if len(line.split()) > 1 else ""
            check(recorded == sha_file(zip_path).upper(),
                  "交付包SHA256.txt 与当前 ZIP 不一致")

    print(f"官方扫描 {len(scan)} 行；冻结 {len(final)} 例；摘要 {len(summary)} 行")
    for note in notes:
        print("提示：", note)
    if errors:
        print(f"一致性检查失败（{len(errors)} 项）：")
        for e in errors:
            print(" -", e)
        return 1
    print("交付一致性检查通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
