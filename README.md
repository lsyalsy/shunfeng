# 顺丰杯赛题 1.3：转笼中心多 AGV 调度

本目录是完整研究工作区。正式发布线为 `release/official-1.3`，版本为 `v1.3.0-official`。当前唯一建议提交的压缩包是根目录 `顺丰杯_赛题1.3_交付包.zip`。

## 当前正式结果

正式结果只使用官方规定的前 **100/200/300/400/500 台**档位，保留原始车型配比。下表为 25 档扫描后每例最小通过档位的冻结结果：

| 算例 | N | 窗内完成 | 积压 600/4200/4800 | 最长单笼 | 最后放笼 | 总里程 | 求解耗时 |
|---|---:|---:|---:|---:|---:|---:|---:|
| M10_3000 | 200 | 3002 | 37/35/0 | 322 s | 4743 s | 459,589 m | 7.80 s |
| M10_4500 | 300 | 4501 | 40/39/0 | 292 s | 4760 s | 710,553 m | 20.46 s |
| M10_6000 | 400 | 6001 | 36/35/0 | 278 s | 4762 s | 944,855 m | 29.51 s |
| M05_4500 | 300 | 4501 | 39/38/0 | 278 s | 4731 s | 638,514 m | 13.13 s |
| M20_4500 | 300 | 4503 | 41/38/0 | 293 s | 4755 s | 811,703 m | 20.64 s |

五套结果均全部送达、100% 按时、终点积压为 0、同格冲突和对向交换为 0，并通过研究环境的独立逐秒校验。吞吐、期初/期末积压、单笼、末放和里程均不劣于官方参照。最耗电单车约 1.20–1.28 kWh，最低剩余电量约 68.1%–70.0%。

总求解时间均低于 120 秒。整单派单峰值为 60.04/153.85/106.55/163.23/101.95 ms；单车次尝试峰值均低于 100 ms。两种口径都保留在结果表中，未把“单车次”冒充官方“单步决策”定义。

详细数字与限制见：

- [最终结果说明](研究/最终结果说明.md)
- [运行与结果说明](研究/文档/readme.md)
- [赛题要求全景](研究/文档/赛题要求全景.md)
- [环境配置与验证](研究/文档/环境配置与验证.md)
- [版本记录](版本记录.md)
- [论文 PDF](研究/论文/赛题1.3_论文.pdf)
- [一页总结 PDF](研究/论文/一页总结.pdf)

## 目录

```text
顺丰杯/
├─ 研究/                     源码、官方数据、分析脚本、实验记录与论文
│  ├─ code/                  求解器、内部校验器、测试与输出指标
│  ├─ 最终冻结/              五套 metrics、日志、冻结记录与 SHA256 依据
│  ├─ 官方档位扫描/          25 档日志与基线证据
│  ├─ 文档/                  交付说明、规则梳理、算法设计与环境验证
│  ├─ requirements-research.txt  分析与论文可选依赖
│  ├─ 构建交付包.ps1          Windows：从最终选型生成干净 ZIP
│  ├─ 构建交付包.py           跨平台（Linux/macOS 同样可用）构建脚本
│  └─ 一键运行.sh             Linux/macOS 一键自检 + M10_3000@200
├─ .env.example              运行环境变量示例（复制为 .env 使用）
├─ VERSION                   当前版本、提交与数据口径
├─ 交付包/                   构建产物，不要手改（不入库）
├─ 顺丰杯_赛题1.3_交付包.zip  当前正式 ZIP（构建生成，不入库）
├─ 交付包SHA256.txt          当前 ZIP 的哈希与大小（构建生成，不入库）
└─ OLD/                      旧版本地归档，禁止提交或投放
```

## 环境准备与启动

Linux / macOS（本仓库已在 Python 3.13.5 云端 Linux 沙箱验证）：

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r 研究/code/requirements.txt
# 可选：分析、出图、论文与发布检查工具
.venv/bin/python -m pip install -r 研究/requirements-research.txt

# 可选环境变量（一键脚本会自动加载根目录 .env）
cp .env.example .env

# 启动：小图自检 + 官方 M10_3000@200 全流程
bash 研究/一键运行.sh
```

Windows 可用原项目脚本：

```powershell
python -m pip install -r 研究\code\requirements.txt
研究\一键运行.bat
```

`研究/code/requirements.txt` 只含必需依赖 `numpy` 与加速依赖 `numba`。完整算例在 `研究/code` 下运行，例如：

```bash
cd 研究/code
PYTHONHASHSEED=0 ../../.venv/bin/python run_real.py --map M10 --case 3000 --agv 200 --tag M10_3000_200agv_research-rerun
```

Windows 原作者环境曾使用 `C:\Users\lsy\.conda\envs\Shunfeng_env\python.exe`（Python 3.13.18 / NumPy 2.5.4 / Numba 0.68.1）；任何 Python 3.10+ 环境均可，按实际解释器替换即可。

退出码：`0` 表示内部独立校验通过，`2` 表示校验失败，`3` 表示未执行独立校验（缺少 verifier 或显式 `--no-verify`）。自研校验器不等同于赛务官方校验器。

## 构建交付包与发布前检查

`plan_*.csv`、`paths_*.csv`、`交付包/`、ZIP 与 `交付包SHA256.txt` 均被 `.gitignore` 排除，克隆后需本地重建。五套冻结轨迹可按下表用相同标签重新求解（`PYTHONHASHSEED=0` 下与冻结 SHA256 逐字节一致）：

```bash
cd 研究/code
for spec in "M10 3000 200" "M10 4500 300" "M10 6000 400" "M05 4500 300" "M20 4500 300"; do
  set -- $spec
  PYTHONHASHSEED=0 ../../.venv/bin/python run_real.py \
    --map "$1" --case "$2" --agv "$3" --tag "${1}_${2}_${3}agv_final"
done
cd ..
../../.venv/bin/python 构建交付包.py          # 生成 交付包/、ZIP 与 交付包SHA256.txt
```

Windows 可用 `研究\构建交付包.ps1`。发布前检查（在仓库根目录执行）：

```bash
.venv/bin/python 研究/分析脚本/check_release.py
.venv/bin/python 研究/分析脚本/cmp_ref.py --final
.venv/bin/python 研究/code/test_verifier.py
.venv/bin/python 研究/code/test_matrix_release.py
```

本地有未提交改动、仅作预检时，`构建交付包.py` 与 `check_release.py` 均支持 `--allow-dirty`；正式发布必须干净提交、且 `v1.3.0-official` 指向 HEAD。

`153/160/225/227/335/340/220/221/261/263` 等任意整数 N 仅用于明确标识的研究实验，不是官方测试档位，也不进入正式最小车数结论。
