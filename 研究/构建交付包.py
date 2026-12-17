# -*- coding: utf-8 -*-
"""跨平台从最终冻结结果生成干净交付包与 ZIP（对应 构建交付包.ps1）。

用法（在研究/ 目录）：
    python 构建交付包.py              # 生成 交付包/ 和 顺丰杯_赛题1.3_交付包.zip
    python 构建交付包.py --no-zip     # 只生成目录
    python 构建交付包.py --allow-dirty  # 本地预检：允许工作区未提交改动

只复制 最终选型.json 中的五套 plan/paths，不混入实验输出。
不随包分发内部 verifier、批量实验工具、研究结论和任意 N 主表。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import shutil
import subprocess
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
PKG = os.path.join(ROOT, "交付包")
ZIP_PATH = os.path.join(ROOT, "顺丰杯_赛题1.3_交付包.zip")
VERSION = "v1.3.0-official"
CODE_FILES = ["core.py", "data_io.py", "fast_kernels.py", "planner.py",
              "requirements.txt", "run_real.py", "selftest.py"]
SUMMARY_FILES = ["结果摘要.csv", "成本对比.csv", "性能与内存.csv", "电量核验.csv"]
DOC_FILES = ["readme.md", "使用说明.md", "赛题要求全景.md"]
FORBIDDEN = {"verifier.py", "run_matrix.py", "test_verifier.py",
             "fleet_bench.py", "freeze_final.py", "debug.log", "task_trace"}
SCAN_COLS = ["算例", "N", "状态", "失败项", "window", "b0", "b1", "bf",
             "served", "tasks", "late", "single", "last", "distance",
             "cell_conf", "edge_conf", "errors", "solve_s", "step_max_ms",
             "peak_mem_mb"]


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(8 << 20), b""):
            h.update(block)
    return h.hexdigest()


def read_csv(path: str) -> list[dict]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path: str, header: list[str], rows: list[list[str]]) -> None:
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(header)
        w.writerows(rows)


def git_out(*args: str) -> str:
    p = subprocess.run(["git", "-C", ROOT, *args], capture_output=True,
                       text=True, encoding="utf-8", errors="replace")
    if p.returncode != 0:
        raise SystemExit(f"git {' '.join(args)} 失败：{p.stderr.strip()}")
    return p.stdout.strip()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-zip", action="store_true", help="只生成目录，不打包")
    ap.add_argument("--allow-dirty", action="store_true",
                    help="本地预检：允许工作区未提交改动（正式发布不得使用）")
    args = ap.parse_args(argv)

    print("== 1/6 读取最终选型 ==")
    selection_path = os.path.join(HERE, "code", "output", "最终选型.json")
    if not os.path.isfile(selection_path):
        raise SystemExit(f"缺少 {selection_path}，请先运行 gen_delivery_tables.py --final")
    with open(selection_path, encoding="utf-8") as f:
        selection = json.load(f).get("selection", [])
    if len(selection) != 5:
        raise SystemExit(f"最终选型必须恰好 5 套，实际 {len(selection)}")

    print("== 2/6 清空旧交付包 ==")
    if os.path.isdir(PKG):
        shutil.rmtree(PKG)
    os.makedirs(PKG)

    print("== 3/6 复制代码与官方数据 ==")
    code_dst = os.path.join(PKG, "code")
    os.makedirs(code_dst)
    for name in CODE_FILES:
        shutil.copy2(os.path.join(HERE, "code", name),
                     os.path.join(code_dst, name))
    shutil.copytree(os.path.join(HERE, "data"), os.path.join(PKG, "data"))

    out_dst = os.path.join(code_dst, "output")
    os.makedirs(out_dst)
    for item in selection:
        tag = item["tag"]
        for kind in ("plan", "paths"):
            src = os.path.join(HERE, "code", "output", f"{kind}_{tag}.csv")
            if not os.path.isfile(src):
                raise SystemExit(f"缺少冻结轨迹：{src}")
            std_tag = f"{item['case']}_{item['N']}agv"
            shutil.copy2(src, os.path.join(out_dst, f"{kind}_{std_tag}.csv"))
    for name in SUMMARY_FILES:
        src = os.path.join(HERE, "code", "output", name)
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(out_dst, name))

    hash_src = os.path.join(HERE, "code", "output", "SHA256SUMS.csv")
    if os.path.isfile(hash_src):
        mapped = []
        for h in read_csv(hash_src):
            std_file = h["文件"].replace("_final.csv", ".csv")
            physical = os.path.join(out_dst, std_file)
            if not os.path.isfile(physical):
                raise SystemExit(f"哈希清单找不到包内文件：{std_file}")
            mapped.append([h["算例"], h["类型"], std_file,
                           sha256_file(physical).lower()])
        write_csv(os.path.join(out_dst, "SHA256SUMS.csv"),
                  ["算例", "类型", "文件", "SHA256"], mapped)

    scan_src = os.path.join(HERE, "code", "output", "官方档位扫描_official.csv")
    if os.path.isfile(scan_src):
        rows = read_csv(scan_src)
        write_csv(os.path.join(out_dst, "官方档位扫描摘要.csv"), SCAN_COLS,
                  [[r.get(c, "") for c in SCAN_COLS] for r in rows])

    print("== 4/6 复制文档与版本 ==")
    for name in DOC_FILES:
        shutil.copy2(os.path.join(HERE, "文档", name), os.path.join(PKG, name))
    shutil.copy2(os.path.join(HERE, "一键运行.bat"), os.path.join(PKG, "一键运行.bat"))
    sh_path = os.path.join(HERE, "一键运行.sh")
    if os.path.isfile(sh_path):
        shutil.copy2(sh_path, os.path.join(PKG, "一键运行.sh"))
    shutil.copy2(os.path.join(HERE, "最终结果说明.md"),
                 os.path.join(PKG, "结果说明.md"))

    status = git_out("status", "--porcelain")
    describe = git_out("describe", "--tags", "--always", "--dirty")
    if status and not args.allow_dirty:
        raise SystemExit("工作区存在未提交改动，不能构建正式包：\n" + status +
                         "\n请先提交并在最终提交上重建。")
    if "dirty" in describe and not args.allow_dirty:
        raise SystemExit(f"Git 版本仍为 dirty：{describe}；请先提交全部正式文件。")
    commit = git_out("rev-parse", "HEAD")
    version_text = "\n".join([
        f"version={VERSION}",
        f"git_commit={commit}",
        f"git_describe={describe}",
        "data=研究/data/正式实验（官方原始数据，未修改）",
        "fleet_policy=前 N 台、原始车型配比",
        "official_n=100/200/300/400/500",
        "",
    ])
    with open(os.path.join(PKG, "VERSION"), "w", encoding="utf-8") as f:
        f.write(version_text)
    shutil.copy2(os.path.join(ROOT, "版本记录.md"),
                 os.path.join(PKG, "版本记录.md"))

    print("== 5/6 清理并核对文件 ==")
    for base, dirs, _ in os.walk(PKG):
        for d in list(dirs):
            if d == "__pycache__":
                shutil.rmtree(os.path.join(base, d))
                dirs.remove(d)
    for base, _, names in os.walk(PKG):
        for name in names:
            if name in FORBIDDEN:
                raise SystemExit(f"交付包不应包含 {name}")
    plans = [n for n in os.listdir(out_dst) if n.startswith("plan_")]
    paths = [n for n in os.listdir(out_dst) if n.startswith("paths_")]
    if len(plans) != 5 or len(paths) != 5:
        raise SystemExit(f"结果文件数量异常 plan={len(plans)} paths={len(paths)}")
    total = 0
    count = 0
    for base, _, names in os.walk(PKG):
        for name in names:
            count += 1
            total += os.path.getsize(os.path.join(base, name))
    print(f"   交付包 {count} 个文件，{total / 1048576:.1f} MB，5 套 plan/paths")
    if args.no_zip:
        print("== 已跳过打包（--no-zip）==")
        return 0

    print("== 6/6 打包 ==")
    if os.path.isfile(ZIP_PATH):
        os.remove(ZIP_PATH)
    with zipfile.ZipFile(ZIP_PATH, "w", zipfile.ZIP_DEFLATED,
                         compresslevel=6) as zf:
        for base, _, names in os.walk(PKG):
            for name in sorted(names):
                full = os.path.join(base, name)
                arc = os.path.relpath(full, PKG).replace(os.sep, "/")
                zf.write(full, arc)
    zsize = os.path.getsize(ZIP_PATH) / 1048576
    digest = sha256_file(ZIP_PATH).upper()
    with open(os.path.join(ROOT, "交付包SHA256.txt"), "w",
              encoding="utf-8") as f:
        f.write(f"{VERSION}  {digest}  {zsize:.2f} MB  {commit}\n")
    print(f"   {ZIP_PATH}")
    print(f"   {zsize:.2f} MB  SHA256 {digest}")
    print("== 完成 ==")
    return 0


if __name__ == "__main__":
    sys.exit(main())
