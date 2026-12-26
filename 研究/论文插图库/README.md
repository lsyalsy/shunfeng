# 多 AGV 在线调度论文插图库

[打开 12 页图册](论文插图选编.pdf) · [矢量图](SVG/) · [600 DPI 位图](PNG/) · [绘图数据](数据/) · [生成脚本](脚本/)

22 张图均按 148 mm 宽度设计，图号只用于挑选。Word 优先插入 SVG，字体已转为轮廓。打印或兼容旧版软件可选 PNG。独立图片省去总标题和脚注，正式排版时在图下添加题注。图册提供标题、统计口径和适用章节。

## 版面有限时的选法

| 正文要回答的问题 | 建议图片 | 使用提示 |
|---|---|---|
| 比固定最短路加等待好多少 | F07 | 五组相同输入的对照。不要把这项差异归于 SIPP 加速。 |
| 为什么推荐 300 台 | F10、F12 | 保留规模曲线，配一张实际积压过程图。F09 和 F11 可用于附录。 |
| 改变车型配比能否降低成本 | F14 | 替换只对照两种配比的旧图，并注明来自第二轮辅助试验。 |
| 计算改动是否有效 | F17、F18 | 版面紧张时保留 F17。三轮原始点和中位数同时展示。 |
| 何时会失效 | F20 或 F22 | 扰动与练习分开解释，不外推为正式输入的通过概率。 |

![同输入基准对照](SVG/F07_baseline.svg)

![高负载逐秒积压](SVG/F12_backlog.svg)

## 逐图索引

| 编号 | 建议位置 | 建议图题 | 下载 | 数据 |
|---|---|---|---|---|
| F01 | 2.1 | 作业点分布与车辆通行强度 | [SVG](SVG/F01_space.svg) · [PNG](PNG/F01_space.png) | [space](数据/space.csv) |
| F02 | 2.3 | 三种目标强度下的分批到单过程 | [SVG](SVG/F02_arrival.svg) · [PNG](PNG/F02_arrival.png) | [demand](数据/demand.csv) |
| F03 | 3.1 | 不同优先级任务的平均时间分解 | [SVG](SVG/F03_deadlines.svg) · [PNG](PNG/F03_deadlines.png) | [phase](数据/phase.csv) |
| F04 | 附录 A | 基础算例的三车路径与作业时序 | [SVG](SVG/F04_basic.svg) · [PNG](PNG/F04_basic.png) | [basic](数据/basic.csv) |
| F05 | 4.4 | 局部栅格的时空占用和连续空闲区间 | [SVG](SVG/F05_reservation.svg) · [PNG](PNG/F05_reservation.png) | [occupancy](数据/occupancy.csv) |
| F06 | 4.1 / 5.1 | 初始调位与首批任务发布后的 25 秒 | [SVG](SVG/F06_startup.svg) · [PNG](PNG/F06_startup.png) | [startup](数据/startup.csv) |
| F07 | 5.1 | 同输入下固定最短路与在线方案的表现 | [SVG](SVG/F07_baseline.svg) · [PNG](PNG/F07_baseline.png) | [baseline](数据/baseline.csv) |
| F08 | 5.1 / 5.4 | 六种调度与路由设置的吞吐差和漏单数 | [SVG](SVG/F08_methods.svg) · [PNG](PNG/F08_methods.png) | [methods](数据/methods.csv) |
| F09 | 5.2 / 附录 A | 五个算例在规定车队档位下的窗内完成量 | [SVG](SVG/F09_matrix.svg) · [PNG](PNG/F09_matrix.png) | [matrix](数据/matrix.csv) |
| F10 | 5.2 | 车队规模与吞吐量、总成本及利用率 | [SVG](SVG/F10_fleet.svg) · [PNG](PNG/F10_fleet.png) | [matrix](数据/matrix.csv) |
| F11 | 5.2 / 6 | 未达标档位的必要车秒与运力缺口 | [SVG](SVG/F11_capacity.svg) · [PNG](PNG/F11_capacity.png) | [capacity](数据/capacity.csv) |
| F12 | 5.2 / 6 | 高负载下两种车队规模的逐秒积压 | [SVG](SVG/F12_backlog.svg) · [PNG](PNG/F12_backlog.png) | [backlog](数据/backlog.csv) |
| F13 | 5.3 | 三张不同障碍率地图的吞吐、最长单笼耗时和里程 | [SVG](SVG/F13_obstacles.svg) · [PNG](PNG/F13_obstacles.png) | [matrix](数据/matrix.csv) |
| F14 | 5.4 | 两种到单强度下的车型配比、吞吐余量与成本 | [SVG](SVG/F14_mix.svg) · [PNG](PNG/F14_mix.png) | [mix](数据/mix.csv) |
| F15 | 5.2 / 5.6 | 单笼耗时与剩余时限的经验累积分布 | [SVG](SVG/F15_priority.svg) · [PNG](PNG/F15_priority.png) | [ecdf](数据/ecdf.csv) |
| F16 | 5.4 | 两类车辆的单车任务量、里程与作业时间占比 | [SVG](SVG/F16_vehicles.svg) · [PNG](PNG/F16_vehicles.png) | [fleet](数据/fleet.csv) |
| F17 | 5.5 | 三轮交替串行复测的求解耗时与单任务峰值 | [SVG](SVG/F17_timing.svg) · [PNG](PNG/F17_timing.png) | [performance](数据/performance.csv) |
| F18 | 4.7 / 5.5 | SIPP 分阶段调用次数与累计耗时 | [SVG](SVG/F18_stages.svg) · [PNG](PNG/F18_stages.png) | [stages](数据/stages.csv) |
| F19 | 5.5 | 25 档实时决策峰值与连续时段计算开销 | [SVG](SVG/F19_realtime.svg) · [PNG](PNG/F19_realtime.png) | [matrix](数据/matrix.csv) |
| F20 | 5.6 | 不同扰动输入下两种候选的窗内吞吐余量 | [SVG](SVG/F20_stress.svg) · [PNG](PNG/F20_stress.png) | [stress](数据/stress.csv) |
| F21 | 4.5 / 5.6 | 双车同到时的充电顺序与等待时间 | [SVG](SVG/F21_charge.svg) · [PNG](PNG/F21_charge.png) | [charge](数据/charge.csv) |
| F22 | 5.6 / 6 | 练习回合的漏单率及优先级差异 | [SVG](SVG/F22_practice.svg) · [PNG](PNG/F22_practice.png) | [practice](数据/practice.csv) |

## 数据来源与解释

- 正式档位采用 deep 全量验收。五个算例各测五档车数，19 档达标，25 档均复核了与原定版相同的计划和轨迹摘要。F09 深色表示给定档位内的最小通过数。F11 的下界来自必要车秒核验。
- F01、F03、F05、F12、F15、F16 由正式验收的订单、计划及轨迹汇总。F05 选择通行频繁的格，按分钟统计中心格从空闲变为占用的次数，同次数按周边占用量选择。它是最终轨迹切片，并不表示某一次搜索的内部预约表。F04 为基础题程序重算的 0 至 25 秒，F06 为正式数据两段独立时间窗。
- F07、F08 复用前两轮的同输入对照。F08 的 off 对应关闭常规 SIPP 回退。F14 使用第一轮组合缓存版的车型敏感性试验，保持车号、位置、朝向和电量不变。与官方原配比直接对应的只有 75% 组。
- F17、F18 用同机串行的三轮计时。原版是 bf376d2，deep 是缓存与 SIPP 实现优化，联合候选另有回程改派和动态合批。逐轮计算相对原版的降幅后再取中位数，求解时间下降 10.32%。如果直接用两组时间的中位数计算，降幅为 10.29%。F19 为三进程验收记录。F20 正负号为相对目标的差，联合候选在扰动中有改善，也有退化，未纳入 deep 默认策略。
- F21 是混合电量专项，F22 是既有在线练习诊断。CSV 只保留绘图所需的统计字段。[来源摘要](数据/sources.csv) 记录本地输入的相对位置与 SHA-256。公开插图库不含逐车原始轨迹、逐单原始任务或原始地图文件。

## 复现

从本目录运行。现成图可直接取用。使用 Python 3.13、NumPy 2.5.4、Matplotlib 3.11.2，制册另需 ReportLab 与 PyMuPDF。原图使用 Windows 微软雅黑和 Arial。脚本支持常见替代中文字体，使用其他字体后应复核字宽。制册默认读取 Windows 字体。

~~~powershell
python -m pip install -r 脚本/requirements.txt
python -B 脚本/figures.py
python -B 脚本/book.py
python -B 脚本/check.py
~~~

单独重画可用 `python -B 脚本/figures.py 07 12`。追加 `--preview` 仅在 .cache 写预览。制册前需完整生成全部单图。复画依赖本目录的 CSV，无需下载原始实验轨迹或重新求解。只有具备完整本地实验归档时，才可先运行 `python -B 脚本/extract.py` 从原始记录重建 CSV。该脚本核对原始指纹和关键统计，保留未通过组，不改求解器或归档。
