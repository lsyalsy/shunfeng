# 顺丰杯赛题 1.3 算法代码交接说明

- **交接包**：`顺丰杯_算法代码交接包_3dea546_20261215`
- **代码版本**：`3dea54692a2e901c81f780d8fee7c38e56ea21bf`（分支 `fix/generalized-scheduling`，位于 `v1.3.0-official` 之后 9 个提交）
- **生成日期**：2026-12-15
- **快照方式**：用 `git archive` 从上述 commit 导出 `研究/code/*.py` 与 `requirements.txt`，不是复制工作区。包内代码文件与该 commit 的版本一致；工作区未提交改动（仅 `.gitignore`）不在包内。
- **包的性质**：研究分支代码快照，**不是** `v1.3.0-official` 正式冻结交付包。本次推荐测试的新候选是 `sipp200_research`（M10_3000、200 台、SIPP 预设参数，见第 4 节）。

> 代码未经修改即可运行本说明中的命令。若需要加日志或调试，请先复制一份到独立目录，并在反馈中附上 `git diff` 或修改说明，不要直接改本包内的文件。

## 1. 包内容

```text
顺丰杯_算法代码交接包_3dea546_20261215/
├─ README_交接说明.md             本文件
├─ VERSION.txt                    版本、commit、推荐预设
├─ SHA256SUMS.txt                 包内文件 SHA256（不含本文件自身）
├─ code/                          算法与运行/校验/测试代码
│  ├─ run_real.py                 主入口：读数据 → 求解 → 导出 → 独立校验 → 指标
│  ├─ planner.py / core.py        调度求解器
│  ├─ data_io.py / fast_kernels.py
│  ├─ verifier.py                 内部独立逐秒校验器（自查用）
│  ├─ selftest.py                 小图全流程自检
│  ├─ run_matrix.py               批量实验入口
│  ├─ test_*.py                   回归测试
│  └─ requirements.txt            依赖
├─ data/正式实验/                 官方正式实验数据（地图 M05/M10/M20、任务、车队）
├─ docs/                          研究分支说明与 v1.3.0 冻结结果说明（供对照）
└─ reference/
   ├─ 参考结果.csv                 已验证配置的预期指标摘要
   └─ m10_3000_200agv_sipp200_证据_20261213.json  200 台 SIPP 候选的历史复跑 metrics
```

说明：

- 包内**不包含** `code/output/` 下的历史结果、plan/paths 大文件、调参实验记录和 `__pycache__`，避免把旧结果或本机路径带入测试环境。
- `data/正式实验/` 与官方源数据一致，用于直接复跑；如测试环境已有同一套数据，也可用 `--base <数据根目录>` 指向自己的数据。
- `reference/` 里的历史 JSON 含有原机器绝对路径，仅作指标对照，**不要**用其中的路径找文件。
- `docs/` 是研究分支的上下文文档；其中“v1.3.0 冻结结果”是另一条已发布线的成绩，不是本包的测试结果。

## 2. 环境与安装

- Python 3.10 及以上；已验证 Python 3.13.18。
- 必需依赖：`numpy>=1.24,<3`（已验证 2.5.4）。
- 可选加速：`numba>=0.60`（已验证 0.68.1）；缺失或导入失败时自动回退，不影响结果正确性。
- 不需要 GPU、数据库或联网。
- 建议设置 `PYTHONHASHSEED=0`，以保持确定性。

```powershell
cd code
python -m pip install -r requirements.txt
```

## 3. 快速自检

```powershell
cd code
$env:PYTHONHASHSEED = "0"
python selftest.py
```

- 自检通过时退出码为 0；请把完整输出回传。
- 主入口运行成功且内部校验通过时退出码为 0；退出码 2 表示求解完成但校验失败；退出码 3 表示未执行独立校验（本包包含 `verifier.py`，正常应返回 0）。建议不要用 `--no-verify`。

## 4. 本次推荐测试版本：M10_3000 · 200 台 SIPP 研究候选

在 `code` 目录执行：

```powershell
$env:PYTHONHASHSEED = "0"
python run_real.py --map M10 --case 3000 --agv 200 `
  --set tail_guard=50 --set window_boost=60 `
  --set spacetime_fallback=true --set sipp_weight=2 --set sipp_time_ms=80 `
  --tag M10_3000_200agv_research-handover `
  --output-dir output/handover_sipp200 --json output/handover_sipp200/metrics_sipp200.json
```

参数含义：

- `spacetime_fallback=true`：允许时空回退搜索；`sipp_weight=2`：加权启发式，优先更快找到可行绕行。
- `sipp_time_ms=80`：SIPP 单次搜索的墙钟保护上限；**不同机器/负载下轨迹和指标可能不同**，这是已知边界，请如实记录实际值。
- `tail_guard=50`、`window_boost=60`：沿用该候选的历史预设，不是按算例编号写死。

预期结果（来自同一 commit `3dea546`、同一预设的 2026-12-13 复跑，见 `reference/m10_3000_200agv_sipp200_证据_20261213.json`）：

| 指标 | 预期值 |
|---|---:|
| 总任务 / 送达 | 3695 / 3695 |
| 按时率 / 迟到 | 100% / 0 |
| 窗内完成（600<t≤4200） | 3005 |
| 积压 600 / 4200 / 4800 秒 | 39 / 34 / 0 |
| 最长单笼 | 298 s |
| 末放（放笼完成） | 4742 s |
| 总里程 | 430,879 m |
| 求解 / 导出 / 独立校验 | 9.92 s / 0.63 s / 3.89 s |
| 独立校验状态 | `passed`，`errors=[]`，同格/对向冲突均为 0 |
| 最低剩余电量 | 68.653%（无充电） |
| 观察到的 `step_max` / `attempt_max` | 99.59 ms / 98.17 ms（2026-12-13）；155.64 ms / 153.13 ms（2026-12-15 复验） |

注意：

- 上表是历史复跑值，**不是**对任意机器、任意负载的保证；求解时间、单步峰值和 SIPP 轨迹可能随 CPU 负载变化。2026-12-15 复验中结果指标一致，但求解变为 15.11 s、`step_max` 变为 155.64 ms，详见 `打包验证记录.md`。
- 官方“单步决策 ≤100 ms”的精确定义尚未确认；上表只是整单派单和单车次尝试两种计时口径，不能据此宣称 100% 满足官方单步门槛。
- 该版本是研究候选，不是 v1.3.0 正式冻结结果，也不是数学意义上的最少车数或全局最优。

## 5. 其他已验证研究配置（可选，不是本次必测）

以下均为同一代码版本、`PYTHONHASHSEED=0`、内部校验 `passed` 的历史结果，可用于交叉验证；除 M10_6000@300 外，N 都不是官方 100/200/300/400/500 档位，只能作为研究实验。

| 算例 | N | 关键配置（在公共参数之外） | 窗内 | 积压 600/4200/4800 | 最长单笼 | 末放 | 里程 | 求解 |
|---|---:|---|---:|---|---:|---:|---:|---:|
| M10_3000 | 147 | 无（公共参数 `sipp_time_ms=0, sipp_max_states=3000`） | 3005 | 37/32/0 | 330 s | 4759 s | 471,090 m | 12.43 s |
| M10_4500 | 220 | `window_boost_all=1`、`home_bonus=20` | 4501 | 39/38/0 | 321 s | 4724 s | 624,800 m | 25.14 s |
| M10_6000 | 295 | `window_boost_all=1`、`destroy_rounds=1`、`restart_time_s=0` | 6004 | 36/32/0 | 328 s | 4735 s | 816,870 m | 45.84 s |
| M10_6000 | 300 | `window_boost_all=1` | 6005 | 37/32/0 | 295 s | 4746 s | 818,313 m | 45.82 s |
| M05_4500 | 220 | `home_bonus=20` | 4502 | 40/38/0 | 314 s | 4727 s | 618,726 m | 29.44 s |
| M20_4500 | 230 | `window_boost_all=1` | 4502 | 39/37/0 | 300 s | 4732 s | 653,349 m | 31.49 s |

公共参数：

```text
--set tail_guard=50 --set window_boost=60 \
--set spacetime_fallback=true --set sipp_weight=2 \
--set sipp_time_ms=0 --set sipp_max_states=3000
```

例如 M10_3000@147：

```powershell
python run_real.py --map M10 --case 3000 --agv 147 `
  --set tail_guard=50 --set window_boost=60 `
  --set spacetime_fallback=true --set sipp_weight=2 `
  --set sipp_time_ms=0 --set sipp_max_states=3000 `
  --tag M10_3000_147agv_research-handover `
  --output-dir output/handover_147 --json output/handover_147/metrics_147.json
```

其余 220/295/300/230 配置可按上表加 `--set`，并把 `--tag`、`--output-dir`、`--json` 换成对应算例；完整说明见 `docs/运行与结果说明.md` 的“研究分支 SIPP 复现”一节。

## 6. 测试完成后请回传

请尽量按下面清单反馈，便于复现与定位：

1. 运行环境：操作系统、Python、numpy、numba 版本，是否设置 `PYTHONHASHSEED=0`。
2. 实际执行的完整命令（含所有 `--set` 参数，不要只写“跑通了”）。
3. 退出码、完整控制台输出/日志。
4. `metrics_*.json`（本次生成的，不要用历史 JSON 代替）。
5. 若需要回传计划/路径，请给出 `plan_*.csv`、`paths_*.csv` 及它们的 SHA256；文件较大时可只回传哈希和大小。
6. 实际耗时、峰值内存，以及与本说明第 4 节预期值的差异。
7. 任何报错、缺失、迟到、冲突、校验失败或与本机环境相关的问题；如改了代码，附 `git diff`。

## 7. 口径与边界

- 本包只使用官方前 N 台和原始车型配比；`--limit` 仅用于调试，不能用于推断全量吞吐或正式成绩。
- 任意整数 N（如 147/220/295/230）只属于研究实验，不能写成“官方最小可行车数”；官方档位是 100/200/300/400/500。
- 本包未实现充电站选择/FIFO 排队混合初始电量回充调度；历史结果最低剩余电量约 68%，不触发 20% 回充。
- 内部 `verifier.py` 是自查工具，不等同于赛务官方校验器；正式合规以官方/独立校验方结果为准。
- `v1.3.0-official` 的冻结结果、论文和交付 ZIP 不因本交接包而改变。

## 8. 完整性校验

`SHA256SUMS.txt` 列出包内每个文件的相对路径和 SHA256（不包括该清单自身）。发送/接收后可用任意 SHA256 工具核对，例如 PowerShell：

```powershell
Get-Content SHA256SUMS.txt | ForEach-Object {
  $hash, $path = $_ -split '  ', 2
  $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $path).Hash.ToLower()
  if ($actual -ne $hash) { "MISMATCH: $path" }
}
```

如需重新压缩或转发，请保持目录结构不变；哈希不一致时不要用于评测。
