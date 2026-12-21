# 顺丰杯 1.3 运行与结果说明

> **当前主分支结果**见[统一验收报告](../复核/主分支验收/验收报告.md)。下文历史版本数据仅供追溯。


版本：正式冻结结果为 `v1.3.0-official`；当前说明同时适用于 `fix/generalized-scheduling` 研究分支。

本工程读取官方正式实验数据，生成调度计划与逐段路径，并按赛题口径统计指标。正式主结果只使用官方规定的前 **100/200/300/400/500 台**测试档位和原始车型配比；任意整数 N 仅用于明确标记的研究实验，不覆盖正式结果。

## 一、快速运行

```powershell
# 建议 Python 3.13；在 code 目录执行
python -m pip install -r requirements.txt   # 仅 numpy 必需；numba 为可选加速
python selftest.py                          # 小图全流程自检
python run_real.py --map M10 --case 3000 --agv 200
```

Windows 可双击 `一键运行.bat`，先运行自检，再运行 M10_3000@200。

小样本调试：

```powershell
python run_real.py --map M10 --case 3000 --agv 200 --limit 500 --tag smoke500
```

`--limit` 只用于调试，不能用于正式成绩或推断全量吞吐。

## 二、正式运行配置

| 算例 | 官方档位 N | 车型配比 | 运行命令（在 code 目录） |
|---|---:|---|---|
| M10_3000 | 200 | 全向 150 / 差速 50 | `python run_real.py --map M10 --case 3000 --agv 200` |
| M10_4500 | 300 | 全向 225 / 差速 75 | `python run_real.py --map M10 --case 4500 --agv 300` |
| M10_6000 | 400 | 全向 300 / 差速 100 | `python run_real.py --map M10 --case 6000 --agv 400` |
| M05_4500 | 300 | 全向 225 / 差速 75 | `python run_real.py --map M05 --case 4500 --agv 300` |
| M20_4500 | 300 | 全向 225 / 差速 75 | `python run_real.py --map M20 --case 4500 --agv 300` |

这是 v1.3.0 冻结时完整 25 档扫描实际通过的最小 N；**不表示 147/220/295 等任意整数实验结果属于官方档位**。当前研究分支已让 M10_6000@300 通过，详见下文“研究分支 SIPP 复现”；在重建并审核正式结果前，不修改 v1.3.0 冻结表。

为避免覆盖随包结果，复跑时建议加独立标签：

```powershell
python run_real.py --map M10 --case 3000 --agv 200 --tag rerun_m10_3000
```

## 二之二、研究分支 SIPP 复现

以下命令在 `研究/code` 下执行；标签中的 N 与 `--agv` 一致，且使用 `research-*` 后缀。它们是研究复现命令，不是 v1.3.0 正式包默认配置。

```powershell
$py = "D:\SoftWare\Anaconda\anaconda\envs\Shunfeng_env\python.exe"
$common = @("--set","tail_guard=50","--set","window_boost=60",
           "--set","spacetime_fallback=true","--set","sipp_weight=2",
           "--set","sipp_time_ms=0","--set","sipp_max_states=3000")

& $py -u run_real.py --map M10 --case 3000 --agv 147 @common `
  --tag M10_3000_147agv_research-rerun --json output\metrics_M10_3000_147agv_research-rerun.json
& $py -u run_real.py --map M10 --case 4500 --agv 220 @common `
  --set window_boost_all=1 --set home_bonus=20 `
  --tag M10_4500_220agv_research-rerun --json output\metrics_M10_4500_220agv_research-rerun.json
& $py -u run_real.py --map M10 --case 6000 --agv 300 @common `
  --set window_boost_all=1 `
  --tag M10_6000_300agv_research-rerun --json output\metrics_M10_6000_300agv_research-rerun.json
& $py -u run_real.py --map M05 --case 4500 --agv 220 @common `
  --set home_bonus=20 `
  --tag M05_4500_220agv_research-rerun --json output\metrics_M05_4500_220agv_research-rerun.json
& $py -u run_real.py --map M20 --case 4500 --agv 230 @common `
  --set window_boost_all=1 `
  --tag M20_4500_230agv_research-rerun --json output\metrics_M20_4500_230agv_research-rerun.json
```

- `window_boost_all=1` 把“静态最早完成可能超过 4200”的提前排序从晚到批次扩展到所有到达批次；默认 `false`，保持历史行为。
- `sipp_time_ms>0` 是墙钟保护上限；`0` 表示关闭墙钟截断，仅由 `sipp_max_states` 限制搜索。后者只保证 SIPP 子搜索不随 CPU 负载提前退出；其它 wall-clock 预算（如 `restart_time_s`）仍需显式设为 0 才能消除对应截断。
- `sipp_weight=2` 使用加权启发式，优先更快找到可行绕行；不改变任何时空约束，也不保证最早到达。
- 同次运行的 metrics 记录 plan/paths 的 SHA256。`cmp_ref.py` 会核对该绑定；缺 metrics 的旧 `original` 结果保持兼容，非 original 旧结果缺同次身份时会拒绝按 original 误验。
- 任意整数 N 的通过不代表所有更小 N 不可行。历史 80 ms 墙钟版部分低点曾因负载产生不同轨迹，因此不再把 145/215/225 等单次最好成绩列为稳健推荐。

## 三、环境与资源

| 项 | 说明 |
|---|---|
| 系统 | Windows 10/11；Python 3.10+，已验证 3.13.18 |
| 必需依赖 | `numpy>=1.24,<3`（实测 2.5.4） |
| 可选加速 | `numba>=0.60`（实测 0.68.1）；缺失或导入失败时自动回退，不改变结果 |
| 内存 | 最终五例实测峰值工作集约 0.84–1.50 GB；建议预留 4 GB 以上 |
| 其他 | 不需要 GPU、数据库或联网 |
| 确定性 | 推荐设置 `PYTHONHASHSEED=0`；M10_3000 两次冻结运行的 plan/paths SHA256 完全一致 |

缓存默认有界：局部距离场预算 128 MB，静态路径最多 20,000 条。可用 `--set local_cache_mb=64`、`--set path_cache_size=10000` 调整。

## 四、输出文件

运行后在 `code/output/` 生成：

- `plan_<标签>.csv`：每笼的 AGV、开始空驶、开始取笼、放笼完成时刻。
- `paths_<标签>.csv`：每台车各时间段的格点、动作、朝向和车型。
- `metrics_<标签>.json`：任务、吞吐、积压、时限、里程、成本、计时、缓存与 SIPP 统计；同次导出时含 plan/paths 的 SHA256。
- 可用 `--output-dir <目录>` 将上述三个文件写到隔离目录；默认仍是 `code/output/`。指定其它目录时，`--json` 的路径也需按该目录单独传入。

随包冻结结果使用 `*_final.csv` 文件名，并另存为正式提交所需的标准标签：

| 文件 | 内容 |
|---|---|
| `结果摘要.csv` | 五例吞吐、积压、按时率、单笼、末放、里程、求解时间 |
| `成本对比.csv` | 能耗、电费、折旧、总成本 |
| `性能与内存.csv` | 总求解时间、峰值内存、整单/单车次耗时、缓存统计 |
| `电量核验.csv` | 最耗电车辆、作业秒、估算耗电与最低剩余电量 |
| `官方档位扫描摘要.csv` | 100/200/300/400/500 共 25 档的通过/失败状态与关键指标 |
| `SHA256SUMS.csv` | 五套 plan/paths 的冻结哈希 |
| `VERSION`、`版本记录.md` | 版本、Git 提交、数据来源和复现说明 |

## 五、统计口径

- 仿真 0–4800 秒；前 600 秒预热；计量窗 `600 < t ≤ 4200`，按放笼完成时刻归窗。
- 时刻 t 积压 = 已到达且尚未放毕的笼数，报告 600/4200/4800 三个时点。
- 单笼截止 = `min(到达+1200, 发车时刻, 非空最晚完成时刻)`；放笼完成必须不晚于截止。
- 总里程只统计移动格数；等待、转向、取放不计里程。
- 作业功率 1 kW、等待 0；电费 0.8 元/kWh；全向/差速折旧按官方价格和 5 年×300 天×8 小时分摊，投入车辆即使停放也计入 4800 秒折旧。
- 正式车队满电起步。冻结结果中最耗电单车作业 4319–4591 秒，约 **1.20–1.28 kWh**，最低剩余约 **68.1%–70.0%**，高于 20% 回充阈值。
- **未实现**混合初始电量下的回充调度、充电站排队；充电专项和练习 P01–P05 不在本包范围。

## 六、性能数据的两种计时口径

1. **总求解时间 `solve_s`**：从读入地图后开始预处理到调度与回程规划结束，不含 CSV 导出和逐秒校验。最终五例为 **7.80–29.51 秒**，均低于 120 秒。
2. **整单派单耗时 `step_max_ms`**：从候选车评估到该任务所有车辆尝试结束的最长时间，包含同一单连续尝试多台车。最终为 60.0/153.9/106.6/163.2/102.0 ms。
3. **单车次尝试 `attempt_max_ms`**：一台车对一个任务的一次完整 serve 规划，v1.3.0 冻结结果为 34.7/60.9/57.5/94.8/83.3 ms，均低于 100 ms。

仓库现有材料未包含完整赛题正文对“单步决策”的精确定义，因此不把以上任一指标冒称为官方口径已通过。实现没有截断困难任务或限制候选车数量；若按整单峰值严格要求，v1.3.0 的 M10_4500、M10_6000、M05、M20 已超过 100 ms；本轮 SIPP 低车数候选的部分整单/单车次峰值更高（见各自 metrics），仍需进一步优化或由赛务确认计时边界。总求解时间与单步峰值必须分开报告。

## 七、数据路径

默认读取 `code/../data/正式实验/`。也可把官方 `赛题1.3配套材料` 放到工程同级，或使用：

```powershell
python run_real.py --base "D:\官方材料\赛题1.3配套材料" --map M05 --case 4500 --agv 300
```

正式数据未被修改。`data/正式实验/数据说明.md` 是规则与参照指标的权威来源。

## 八、常见问题

| 现象 | 处理 |
|---|---|
| `ModuleNotFoundError: numpy` | `python -m pip install numpy` |
| 没有 numba | 可直接运行；会回退到 NumPy，速度较慢 |
| 中文乱码 | 先执行 `chcp 65001`，设置 `PYTHONIOENCODING=utf-8` |
| 内存不足 | `--set local_cache_mb=64 --set path_cache_size=10000` |
| 想复现实验矩阵 | 研究环境使用 `run_matrix.py`；交付包为保持简洁不包含批量实验脚本 |
| 校验 | 研究环境可运行 `python test_verifier.py` 和 `分析脚本/check_basic.py`；交付包不含内部 verifier，路径合规由校验方按官方规则复核 |

## 九、适用边界

- 覆盖正式五例；`--limit`、非官方 N、全向优先/全向/差速实验不能替代正式原始配比结果。
- 不把“全部任务完成”与“全面优于参照”混为一谈；每例是否达到吞吐、积压、单笼、末放和里程要求以 `官方档位扫描摘要.csv` 为准。
- 本工程的内部校验用于自查，不等同于赛务官方校验器。
