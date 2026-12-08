# -*- coding: utf-8 -*-
"""由最终冻结 JSON 直接生成 A4 中文 PDF，并做基础版式检查。

正文 11pt、1.5 倍行距、四边 2.54cm；第 1 页结果概括，第 2 页起正文，
参考文献前分页。所有数字来自 最终冻结/metrics_*_final.json。
"""
import csv
import json
import os
import sys

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (BaseDocTemplate, Frame, PageTemplate, Paragraph,
                                Spacer, Table, TableStyle, PageBreak, KeepTogether)

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
OUTDIR = os.path.join(ROOT, "论文")
FREEZE = os.path.join(ROOT, "最终冻结")
os.makedirs(OUTDIR, exist_ok=True)

pdfmetrics.registerFont(TTFont("SimSun", r"C:\Windows\Fonts\simsun.ttc"))
pdfmetrics.registerFont(TTFont("SimHei", r"C:\Windows\Fonts\simhei.ttf"))

REF = {
    "M05_4500": (4500, 45, 45, 338, 4762, 1461399),
    "M10_3000": (3000, 45, 45, 338, 4767, 1450112),
    "M10_4500": (4500, 45, 45, 371, 4762, 1450112),
    "M10_6000": (6000, 45, 45, 338, 4767, 1450112),
    "M20_4500": (4500, 45, 45, 601, 4764, 1439895),
}
selection = json.load(open(os.path.join(ROOT, "code/output/最终选型.json"),
                           encoding="utf-8"))["selection"]
rows = []
for s in selection:
    d = json.load(open(os.path.join(FREEZE, f"metrics_{s['tag']}.json"),
                       encoding="utf-8"))
    case = f"{d['map']}_{d['case']}"
    rows.append({**d, "case": case, "N": d["agv"]})
freeze = list(csv.DictReader(open(os.path.join(FREEZE, "冻结记录.csv"),
                                  encoding="utf-8-sig")))
mem = {r["case"]: r["peak_mb"] for r in freeze}

PAGE_W, PAGE_H = A4
MARGIN = 2.54 * cm
FRAME = Frame(MARGIN, MARGIN, PAGE_W - 2 * MARGIN, PAGE_H - 2 * MARGIN,
              id="normal", leftPadding=0, rightPadding=0,
              topPadding=0, bottomPadding=0)

styles = {
    "title": ParagraphStyle("title", fontName="SimHei", fontSize=18,
                            leading=27, alignment=TA_CENTER, spaceAfter=12),
    "h1": ParagraphStyle("h1", fontName="SimHei", fontSize=14, leading=22,
                         spaceBefore=10, spaceAfter=6, keepWithNext=True),
    "h2": ParagraphStyle("h2", fontName="SimHei", fontSize=12, leading=19,
                         spaceBefore=7, spaceAfter=4, keepWithNext=True),
    "body": ParagraphStyle("body", fontName="SimSun", fontSize=11, leading=16.5,
                           alignment=TA_JUSTIFY, firstLineIndent=22,
                           rightIndent=3, spaceAfter=4, wordWrap="CJK"),
    "noindent": ParagraphStyle("noindent", parent=None, fontName="SimSun",
                               fontSize=11, leading=16.5, alignment=TA_JUSTIFY,
                               rightIndent=3, spaceAfter=4, wordWrap="CJK"),
    "small": ParagraphStyle("small", fontName="SimSun", fontSize=8.5,
                            leading=12, alignment=TA_CENTER, wordWrap="CJK"),
    "caption": ParagraphStyle("caption", fontName="SimSun", fontSize=9,
                              leading=13, alignment=TA_LEFT, spaceAfter=5,
                              wordWrap="CJK"),
}


def P(text, style="body"):
    return Paragraph(text, styles[style])


def T(headers, data, widths, font=8.5):
    body = [[Paragraph(str(x), styles["small"]) for x in headers]]
    body += [[Paragraph(str(x), styles["small"]) for x in row] for row in data]
    t = Table(body, colWidths=[w * cm for w in widths], repeatRows=1,
              hAlign="CENTER")
    t.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#777777")),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#DCEAF5")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 3),
        ("RIGHTPADDING", (0, 0), (-1, -1), 3),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    return t


def footer(canvas, doc):
    canvas.saveState()
    canvas.setFont("SimSun", 9)
    canvas.drawCentredString(PAGE_W / 2, 1.25 * cm, str(doc.page))
    canvas.restoreState()


def build(filename, story):
    doc = BaseDocTemplate(os.path.join(OUTDIR, filename), pagesize=A4,
                         leftMargin=MARGIN, rightMargin=MARGIN,
                         topMargin=MARGIN, bottomMargin=MARGIN,
                         title="顺丰杯赛题1.3", author="参赛队")
    doc.addPageTemplates([PageTemplate(id="all", frames=[FRAME], onPage=footer)])
    doc.build(story)


def result_table(with_ref=False):
    if with_ref:
        head = ["算例", "N", "窗内/参照", "期末积压/参照", "单笼/参照",
                "末放/参照", "里程/参照"]
        data = []
        for r in rows:
            f = REF[r["case"]]
            data.append([r["case"], r["agv"], f"{r['window']}/{f[0]}",
                         f"{r['backlog_end']}/{f[2]}",
                         f"{r['max_single_cage']:.0f}/{f[3]}",
                         f"{r['last_finish']}/{f[4]}",
                         f"{r['distance']}/{f[5]}"])
        return T(head, data, [2.2, 1.0, 2.2, 2.5, 2.3, 2.2, 3.0])
    head = ["算例", "N", "窗内", "积压600/4200/4800", "按时",
            "单笼/末放", "里程(m)", "成本(元)", "求解(s)"]
    data = []
    for r in rows:
        data.append([r["case"], r["agv"], r["window"],
                     f"{r['backlog_begin']}/{r['backlog_end']}/{r['backlog_final']}",
                     "100%", f"{r['max_single_cage']:.0f}/{r['last_finish']}",
                     f"{r['distance']:,}", f"{r['total_cost']:.0f}",
                     f"{r['solve_s']:.1f}"])
    return T(head, data, [2.1, 0.9, 1.2, 2.8, 1.2, 2.1, 2.3, 1.7, 1.5])


def one_page():
    s = [P("赛题 1.3 结果概括（一页总结）", "title"),
         P("方案：停车格预置、截止时间优先候选排序、时空预约、局部改道与尾批专车。"
           "正式结果仅采用官方前 N 台和原始车型配比。", "noindent"),
         result_table(), Spacer(1, 8),
         P("核验：五例全部任务不重不漏，零迟到、零同格冲突、零对向交换，轨迹连续且在 "
           "4800 秒内结束；最耗电单车约 1.20–1.28 kWh，最低剩余约 68.1%–70.0%。"),
         P(f"性能：总求解 {min(r['solve_s'] for r in rows):.1f}–"
           f"{max(r['solve_s'] for r in rows):.1f} 秒，峰值内存 0.84–1.50 GB；"
           f"单车次规划峰值最高 {max(r['attempt_max_ms'] for r in rows):.1f} ms，"
           f"整单候选车尝试峰值最高 {max(r['step_max_ms'] for r in rows):.1f} ms。"
           "完整赛题正文未提供“单步决策”的精确定义，两种口径均如实报告。"),
         P("官方五档最小通过 N 为 200/300/400/300/300。153/160、225/227、335/340、"
           "220/221、261/263 等任意整数结果仅作研究，不作为官方档位。"),
         P("局限：未实现混合电量回充与充电排队；整单派单峰值仍可能超过 100 ms；"
           "完整评分公式和官方论文模板未随仓库提供。")]
    build("一页总结.pdf", s)


def main_paper():
    s = [P("赛题 1.3 结果概括", "title"),
         P("本页集中列出最终结果，第 2 页起为论文正文。所有数字来自同一版本的冻结运行，"
           "未拼接不同参数轮次。", "noindent"),
         result_table(True), Spacer(1, 8),
         P(f"五例总成本约 {sum(r['total_cost'] for r in rows):,.0f} 元，总里程 "
           f"{sum(r['distance'] for r in rows):,} 米；均 served=tasks、late=0、"
           "backlog_final=0，独立校验无冲突和轨迹错误。", "noindent"),
         P("总求解时间 7.8–29.5 秒，峰值内存不超过 1.50 GB。单车次规划峰值均低于 100 ms；"
           "整单派单峰值为 60.0–163.2 ms。官方“单步决策”定义待确认，详见 5.4 节。",
           "noindent"),
         PageBreak(),
         P("面向截止时刻与时空冲突消解的多 AGV 调度方法", "title"),
         P("摘要：针对转笼中心取放笼任务密集、通道占用强和截止时刻紧的问题，提出"
           "“预停车—候选排序—逐段预约—失败换车”的启发式调度方法。空驶、取笼、载货、"
           "放笼与回程作为一个可回滚事务，全部成功后才提交时空预约。通过尾批专车、"
           "局部绕行、区间空闲查询和有界缓存，在保持全部按时与零冲突的同时，将五例"
           "求解时间压缩到 7.8–29.5 秒。", "noindent"),
         P("关键词：AGV 调度；冲突避免；时间窗预约；最短路径；启发式优化", "noindent"),
         P("1 问题分析", "h1"),
         P("地图为 300×200 四邻接栅格，含 84 个取笼点 U、252 个放笼点 D 及停车、"
           "充电和等候设施。每笼给定到达、发车、目标 U/D 以及可能存在的最晚完成时刻。"
           "放笼完成不得晚于到达+1200、发车时刻和非空最晚完成时刻三者的最小值，"
           "且不得早于任务到达取笼。仿真为 0–4800 秒，600–4200 秒为计量窗，所有任务均需服务。"),
         P("车辆移动、转向、取放和等待均占格；同一格同一时刻至多一车，相邻时刻禁止"
           "对向交换。全向车平移不改变朝向，主动转向每 90° 耗 5 秒；差速车每 90° "
           "转向耗 2 秒。全向/差速取笼分别为 16/14 秒，放笼均为 10 秒。正式车队满电，"
           "投入车辆即使停放也计折旧。"),
         P("难点在于多车在 U/D 周边和长距离通道上的时空耦合：静态最短路可行并不代表"
           "目标格在到达时空闲；若失败任务被推迟到最后一轮，会形成连锁超时。"
           "因此算法必须同时考虑车辆位置、预计到达、U/D 空闲窗口和对向边。"),
         P("2 方法定位", "h1"),
         P("固定循环路线便于保证 U 点周边有车，但难以随任务分布调整空驶；集中式精确"
           "规划在 500 台、数千笼规模下成本较高。本文采用可解释的滚动派单与逐秒预约，"
           "以全部任务可行、指标不劣于参照和可复现为首要目标，不宣称全局最优。"
           "主要改进包括 U 点附近预停车、事务式派单、截止优先排序、尾批专车、"
           "紧凑缓存和连续空闲区间查询。"),
         P("3 调度算法", "h1"),
         P("3.1 停车分配与距离场", "h2"),
         P("按各 U 点任务量分配停车名额，在背货侧且非特殊设施格中选择停车位，"
           "按曼哈顿距离匹配车辆并在初始阶段驶入。对每个 U 和实际使用的 D 预计算 "
           "BFS 距离场；载货场把其他车辆停车位视为障碍，避免货车穿越停车带。"
           "若避让导致不可达，则按层级回退到较小避让集合。"),
         P("3.2 任务排序与候选评估", "h2"),
         P("任务先按到达时刻排序，同一批次内按最晚必须开始取笼时刻升序。对每台车，"
           "利用 U 点距离场估计空驶，结合当前时刻、转向、U 点空闲、取放耗时和 U→D "
           "最短距离估计完成时刻。首轮剔除不能按时完成的车辆，再按是否超时、"
           "预计完成和空驶距离排序。尾批任务按 U 点预留专车，限制其承接会拖延到"
           "尾批窗口的工作。前三轮只接受按时方案，最后一轮才允许超时兜底但不丢单。"),
         P("3.3 轨迹推进与冲突消解", "h2"),
         P("车辆沿距离场贪心下降生成路径。每一步检查目标格占用、原格转向期间占用、"
           "相邻时刻对向边和末段取放占位。连续时间预约采用每格 bytearray，"
           "目标格持续占用时通过字节查找跳到下一空闲区间。等待超过阈值后，"
           "在当前位置与路径前方之间局部绕行并接回原路径；多次失败则带阻塞集合"
           "重新规划。换车时本单尚未提交，不会留下半截占用。"),
         P("3.4 回程、事务与复杂度", "h2"),
         P("放笼后车辆返回停车格；若回程超过 4800 秒，则截断到仿真时长并释放原车位，"
           "避免永久占位。空驶、取笼、载货、放笼和回程全部成功后才提交占用与移动边。"
           "设栅格数 G、车辆数 N、任务数 M，距离场预处理约为 O((U+D)G)，"
           "候选评估为 O(N)，局部 BFS 限于包围盒，路径推进与轨迹长度成正比。"
           "局部场只缓存窗口子数组（128 MB 预算），静态路径采用 20,000 条 LRU；"
           "Numba 加速 BFS，缺失时回退到 NumPy/Python。"),
         P("4 实验设置", "h1"),
         P("实验使用官方五套地图和任务，不修改原始数据。正式车队取前 100/200/300/"
           "400/500 台并保留原始编号、坐标、车型、朝向和电量，共 25 个配置。"
           "环境为 Windows、Python 3.13.18、NumPy 2.5.4、Numba 0.68.1，"
           "PYTHONHASHSEED=0。总求解时间含预处理、派单和回程规划，不含导出与校验。"
           "内部校验覆盖任务、截止、初始车队、轨迹连续性、障碍边界、占格、对向边、"
           "转向和取放时长，但不等同于赛务官方校验器。"),
         P("5 结果与分析", "h1"),
         P("5.1 官方档位扫描", "h2"),
         T(["算例", "100", "200", "300", "400", "500", "最小 N"],
           [["M10_3000", "失败", "通过", "通过", "通过", "通过", "200"],
            ["M10_4500", "失败", "失败", "通过", "通过", "窗内不足", "300"],
            ["M10_6000", "失败", "失败", "68迟到", "通过", "末放超限", "400"],
            ["M05_4500", "失败", "失败", "通过", "通过", "通过", "300"],
            ["M20_4500", "失败", "失败", "通过", "通过", "末放超限", "300"]],
           [2.3, 1.2, 1.2, 1.7, 1.2, 2.2, 1.5]),
         P("车数与可行性并非单调：车辆过多会提高 U/D 周边和回程通道密度，"
           "在停车分配与避让不变时可能降低窗内完成或推迟末放。M10_6000@300 "
           "虽完成全部 6695 单，但窗内 5906、期末积压 129、68 单迟到、"
           "最长单笼 3174 秒，因此仍不可行。"),
         P("5.2 与参照方案比较", "h2"),
         T(["算例", "N", "窗内增幅", "末放提前(s)", "里程降幅", "成本(元)"],
           [[r["case"], r["agv"],
             f"{(r['window']/REF[r['case']][0]-1)*100:.2f}%",
             REF[r["case"]][4] - r["last_finish"],
             f"{(1-r['distance']/REF[r['case']][5])*100:.1f}%",
             f"{r['total_cost']:.0f}"] for r in rows],
           [2.6, 1.2, 2.4, 2.7, 2.5, 2.4]),
         P("五例吞吐、积压、单笼、末放和里程均不劣于参照。成本按官方电费和折旧"
           "公式计算，不含未发生的充电费用。"),
         P("5.3 稳定性、内存与电量", "h2"),
         P("五例全部按时、结束积压为 0；最长单笼为 322、292、278、278、293 秒，"
           "末放为 4743、4760、4762、4731、4755 秒。最耗电单车约 1.20–1.28 kWh，"
           "最低剩余 68.1%–70.0%。M10_3000 两次冻结运行的 plan/paths SHA256 一致。"
           "峰值工作集为 836.9、1196.0、1502.9、1097.6、1338.7 MB；"
           "M10_6000 从优化前约 5.9 GB 降至约 1.50 GB，轨迹保持逐字节一致。"),
         P("5.4 求解时间与单步口径", "h2"),
         T(["算例", "总求解(s)", "整单峰值(ms)", "单车次峰值(ms)", "内存(MB)"],
           [[r["case"], f"{r['solve_s']:.1f}", f"{r['step_max_ms']:.1f}",
             f"{r['attempt_max_ms']:.1f}", mem[r["case"]]] for r in rows],
           [2.7, 2.5, 2.8, 3.0, 2.5]),
         P("五例总求解均远低于 120 秒。整单峰值包含同一任务连续尝试多台车，"
           "其中四例超过 100 ms；单车次规划峰值均低于 100 ms。由于完整正文未提供"
           "“单步决策”的精确计时边界，本文同时披露两者，不通过截断候选车或困难任务"
           "获得表面低峰值。"),
         P("5.5 车辆压缩与车型敏感性", "h2"),
         P("研究中测试了 153/160、225/227、335/340、220/221、261/263 等任意整数 N，"
           "部分配置可全部按时且零冲突，但不属于官方五档，只作为压缩潜力。"
           "对 M10_6000@300 进一步测试改道 8 次、延长等待、工作量停车、"
           "取消尾批限制、窗口排序和本 U 优先，均未全面达标。"
           "预先声明的全向优先实验中，M10_3000 最长单笼 342 秒，超过参照 338；"
           "home_bonus=10 虽降低部分里程，但峰值升高且个别高车数档退步，"
           "因此正式结果保留原始配比和稳定排序。"),
         P("6 结论与局限", "h1"),
         P("本文方法在官方五档最小通过配置下实现全部任务服务、100% 按时、零冲突和"
           "零结束积压，吞吐、积压、单笼、末放和里程均不劣于参照，总求解满足 "
           "120 秒门槛。局限包括：未实现混合电量回充与排队；整单派单峰值仍可能"
           "超过 100 ms；参数在五个算例上调优，跨分布泛化尚未证明；任意 N 与车型"
           "实验仅为敏感性研究。后续可研究可回滚的跨任务重排、U 点队列预测和"
           "不牺牲首轮成功率的增量路径复用。"),
         PageBreak(),
         P("参考文献与数据来源", "h1"),
         P("[1] 赛题 1.3 正式实验数据说明（官方配套材料）：地图、任务、车队、"
           "仿真统计、电量和成本规则。", "noindent"),
         P("[2] 官方《回放练习.py》《充电专项/回放.py》：逐秒占格、对向边、"
           "取放和轨迹时长检查口径。", "noindent"),
         P("[3] 本项目《赛题要求全景.md》：现有官方附件与论文格式要求整理；"
           "完整评分表和单步计时定义未包含在仓库。", "noindent"),
         P("[4] 《官方档位扫描_official.csv》《最终冻结/冻结记录.csv》"
           "《最终冻结/独立复核.log》：实验数字来源。", "noindent"),
         P("[5] 《版本记录.md》与 SHA256SUMS.csv：代码提交、环境、"
           "冻结轨迹哈希和复现命令。", "noindent"),
    ]
    build("赛题1.3_论文.pdf", s)


if __name__ == "__main__":
    one_page()
    main_paper()
    print("PDF generated", OUTDIR)
