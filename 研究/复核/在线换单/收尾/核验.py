"""稳定复核包入口。默认核对文件、25 档记录和混合电量专项，不重新求解。"""
import argparse
from hashlib import sha256
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile


def verify_files(root):
    index = root / "SHA256SUMS.txt"
    expected = set()
    for line in index.read_text(encoding="utf-8").splitlines():
        digest, name = line.split("  ", 1)
        path = (root / name).resolve()
        if not path.is_relative_to(root) or path in expected:
            raise ValueError(f"清单文件重复或越界，{name}")
        expected.add(path)
        h = sha256()
        with path.open("rb") as f:
            for block in iter(lambda: f.read(1024 * 1024), b""):
                h.update(block)
        if h.hexdigest() != digest:
            raise ValueError(f"文件内容与清单不一致，{name}")
    code = root / "研究/code"
    audit = root / "研究/复核/在线换单/audit.py"
    if not code.is_dir() or audit not in expected or (code / "arrival.py") not in expected:
        raise ValueError("复核脚本或在线调度源码不在清单中")
    extras = [p.name for p in code.glob("*.py") if p.resolve() not in expected]
    if extras:
        raise ValueError(f"代码目录存在其他版本的脚本，请解压到新目录，{extras}")
    print(f"清单内 {len(expected)} 个文件均一致。", flush=True)
    return expected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent,
                        help="已解压的稳定复核包根目录")
    parser.add_argument("--replay", choices=["selected", "all"],
                        help="追加逐秒回放，selected 为推荐五档，all 为完整 25 档")
    parser.add_argument("--tests", action="store_true", help="追加单元测试")
    args = parser.parse_args()
    root = args.root.resolve()
    files = verify_files(root)
    code = root / "研究/code"
    env = dict(os.environ, PYTHONUTF8="1")
    cmd = [sys.executable, "-B", "-u", "../复核/在线换单/audit.py", "--mixed", "../充电结果"]
    if args.replay:
        cmd.extend(["--replay", args.replay])
    subprocess.run(cmd, cwd=code, env=env, check=True)
    if args.tests:
        # 冻结版故障模拟会输出单单计划。用清单内的源码及输入建临时副本。
        with tempfile.TemporaryDirectory(prefix="agv-tests-") as temp:
            for src in files:
                rel = src.relative_to(root)
                if rel.parts[0] != "研究" or rel.parts[1] in {"复核", "充电结果", "全档结果"}:
                    continue
                dst = Path(temp) / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dst)
            subprocess.run([sys.executable, "-m", "unittest", "discover"],
                           cwd=Path(temp) / "研究/code", env=env, check=True)
    print("核验完成。档位达标情况以全档结果中的 summary.csv 为准。")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(f"核验失败，{exc}")
