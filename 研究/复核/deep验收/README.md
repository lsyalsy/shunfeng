# deep 验收数据与复算

[代码说明](../../../README.md) · [运行入口](../../code/run_real.py) · [基准归档](../主分支验收/summary.csv)

以 2026-12-26 的全量验收为准。`baseline` 对应 bf376d2，`deep` 对应本分支，`dh` 和 `deep_hybrid` 对应仅用于比较的联合候选。按完成时刻落在 (600, 4200] 秒计窗内吞吐量。报告按时率时使用全部已发布订单作分母。

| 文件 | 用途 |
|---|---|
| [summary.csv](summary.csv)、[profiles.json](profiles.json)、[sources.json](sources.json) | deep 固定车数 25 档，含失败原因、计划与轨迹 SHA-256、每档配置和源码指纹。 |
| [matrix_25_compare.csv](matrix_25_compare.csv) | 三版本逐档对照。五个 100 台档和 M10_6000 的 200 台档未通过。联合候选在上述六个输入均额外损失吞吐量。 |
| [deep_checks.json](deep_checks.json)、[deep_hybrid_checks.json](deep_hybrid_checks.json) | 自检、单测、随机差分、混合电量和独立回放摘录。前者单测 239/239，通过全部 25 档回放一致性核对。后者单测 238/239。回放一致只代表复核结果可重复。 |
| [serial_bench.csv](serial_bench.csv) | 三版本同机单进程计时。只用 m6000_r1 至 r3，按轮次与基准配对算降幅后取中位数，排除 rec 开头的单次检查和并行计时。deep 相对 baseline 求解耗时降低 10.32%，SIPP 降低 32.15%。若直接比较两组求解时间中位数，降幅为 10.29%。 |
| [stability_compare.csv](stability_compare.csv) | 标准压力 9 例，已知扰动 6 例和新增扰动 6 例。deep 在三组分别通过 7、2、4 例，联合候选通过 7、5、5 例。保留表现变差的输入。 |
| [r2_benchmark.csv](r2_benchmark.csv)、[r2_methods.csv](r2_methods.csv) | 同输入静态最短路加合法等待、局部时空 A*、轻量 ALNS 和机制对照。source 区分轮次，方法表中 off 为禁用常规 SIPP 回退。 |
| [r2_mix.csv](r2_mix.csv)、[r2_dynamic.csv](r2_dynamic.csv)、[r2_practice.csv](r2_practice.csv) | 辅助实验。配比采用第一轮组合策略。动态表中 off 为关闭回程改派，hybrid 未叠加 deep。练习记录按不同维度重复分组，不能跨维度相加。 |

## 分步复算

在仓库根目录设置好环境。研究/.gitattributes 保留源码原始换行，字节核对要求与归档完全一致，Windows 首次克隆可使用 `git -c core.autocrlf=false clone --branch perf/deep-sipp-acceptance https://github.com/lsyalsy/shunfeng.git`。

~~~powershell
$env:PYTHONUTF8 = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'
python -B 研究/复核/deep验收/verify.py
Push-Location 研究/code
try {
    python -B -m unittest discover
    if ($LASTEXITCODE -ne 0) { throw '单元测试失败' }
} finally { Pop-Location }
$out = Join-Path 'log' ('deep_matrix_' + (Get-Date -Format 'yyyyMMdd_HHmmss_fff'))
python -B 研究/code/scan_arrival.py --workers 3 --output $out
if ($LASTEXITCODE -ne 0) { throw '请检查逐档日志' }
python -B 研究/复核/deep验收/verify.py $out
~~~

[verify.py](verify.py) 默认核对源码、既有摘要和回放记录，带新目录时还逐档比较状态、轨迹和计划摘要、完成量与里程。完整仿真由 scan_arrival.py 执行。回放记录来自验收时的冻结校验器。大体积逐秒路径、缓存和本机路径日志没有重复上传，复跑时会在指定输出目录生成新的计划和轨迹。
