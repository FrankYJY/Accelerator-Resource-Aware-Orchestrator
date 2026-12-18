# -*- coding: utf-8 -*-
"""生成经验分享用的两张示意图（架构图 + 自动化阶梯图）。

跨机器复现：
    python make_figures.py                  # 输出到脚本同级的 images/
    python make_figures.py --outdir ./figs  # 指定输出目录
    python make_figures.py --font "Noto Sans CJK SC"   # 手动指定中文字体

依赖：Python 3 + matplotlib；需要系统里有任意一款中文字体。
"""
import argparse
import os
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch

BASE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(BASE, "images")
DPI = 170

# 常见中文字体候选：Windows / Linux / macOS 都覆盖
FONT_CANDIDATES = [
    "Microsoft YaHei", "SimHei", "SimSun",
    "Noto Sans CJK SC", "Noto Sans SC", "Noto Serif CJK SC",
    "Source Han Sans SC", "Source Han Sans CN",
    "WenQuanYi Zen Hei", "WenQuanYi Micro Hei",
    "PingFang SC", "Hiragino Sans GB", "Arial Unicode MS",
]


def pick_cjk_font(preferred=None):
    available = {f.name for f in font_manager.fontManager.ttflist}
    if preferred:
        if preferred in available:
            return preferred
        raise SystemExit(f"指定的字体不可用: {preferred}")
    for name in FONT_CANDIDATES:
        if name in available:
            return name
    # 模糊匹配常见中文字体名
    for f in font_manager.fontManager.ttflist:
        n = f.name
        if any(k in n for k in ("CJK", "Hei", "Song", "Kai", "Han Sans", "YaHei")):
            return n
    return None


def init_font(preferred=None):
    font = pick_cjk_font(preferred)
    if font is None:
        print("[ERROR] 没有找到可用的中文字体，图片会显示成方块。", file=sys.stderr)
        print("  Ubuntu/Debian: sudo apt-get install -y fonts-noto-cjk", file=sys.stderr)
        print("  CentOS/RHEL:   sudo yum install -y google-noto-sans-cjk-ttc-fonts", file=sys.stderr)
        print("  或用 --font 指定已安装的中文字体名。", file=sys.stderr)
        print("  当前可用字体示例:", file=sys.stderr)
        for name in sorted({f.name for f in font_manager.fontManager.ttflist})[:40]:
            print("   -", name, file=sys.stderr)
        raise SystemExit(2)
    plt.rcParams["font.sans-serif"] = [font, "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    return font

DARK = "#1F2D3D"
GREY = "#606D7B"
BLUE = "#1565C0"
LBLUE = "#E3F2FD"
GREEN = "#2E7D32"
LGREEN = "#E8F5E9"
ORANGE = "#EF6C00"
LORANGE = "#FFF3E0"
PURPLE = "#6A1B9A"
LPURPLE = "#F3E5F5"
LINE = "#90A4AE"


def box(ax, x, y, w, h, title, body="", fc="#FFFFFF", ec=LINE, tc=DARK,
        fs_title=13, fs_body=10, lw=1.5, rounded=0.02):
    p = FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.004,rounding_size=%s" % rounded,
                       linewidth=lw, edgecolor=ec, facecolor=fc)
    ax.add_patch(p)
    if body:
        ax.text(x + w / 2, y + h * 0.62, title, ha="center", va="center",
                fontsize=fs_title, color=tc, fontweight="bold")
        ax.text(x + w / 2, y + h * 0.27, body, ha="center", va="center",
                fontsize=fs_body, color=GREY, linespacing=1.5)
    else:
        ax.text(x + w / 2, y + h / 2, title, ha="center", va="center",
                fontsize=fs_title, color=tc, fontweight="bold")


def arrow(ax, p1, p2, color=BLUE, style="-|>", lw=1.8, ls="-", rad=0.0):
    a = FancyArrowPatch(p1, p2, arrowstyle=style, mutation_scale=14,
                        linewidth=lw, color=color, linestyle=ls,
                        connectionstyle="arc3,rad=%s" % rad, shrinkA=4, shrinkB=4)
    ax.add_patch(a)


def fig_architecture():
    fig, ax = plt.subplots(figsize=(13.2, 8.0))
    ax.set_xlim(0, 13.2)
    ax.set_ylim(0, 8.0)
    ax.axis("off")

    # 顶部：人 / Agent
    box(ax, 0.5, 6.85, 3.9, 0.85, "人（定方向、验收）", "提出假设 / 选择目标 / 判断取舍",
        fc=LBLUE, ec=BLUE)
    box(ax, 4.7, 6.85, 3.9, 0.85, "Agent（执行与研究）", "读代码 / 写配置 / 跑实验 / 初筛结果",
        fc=LPURPLE, ec=PURPLE)
    box(ax, 8.9, 6.85, 3.8, 0.85, "注册表（唯一事实源）", "维度名 / 类型 / 范围 / 历史默认值",
        fc=LGREEN, ec=GREEN)

    # 第二层：两类配置
    box(ax, 0.5, 5.45, 3.9, 0.95, "单实验配置", "一份完整快照\n入口命令可直接复现",
        fc="#FFFFFF", ec=BLUE)
    box(ax, 4.7, 5.45, 3.9, 0.95, "研究配置（study）", "探索空间 / 采样器 / 预算 / 并发",
        fc="#FFFFFF", ec=PURPLE)

    # 编排器
    box(ax, 1.2, 2.55, 10.8, 2.35, "", fc="#FAFBFC", ec=DARK, lw=2.0)
    ax.text(6.6, 4.55, "编排器（Orchestrator）", ha="center", va="center",
            fontsize=16, color=DARK, fontweight="bold")
    comps = [
        ("解析与校验", "配置实例化\n空间展开"),
        ("Trial 生成", "grid / random\n/ TPE"),
        ("资源调度", "GPU 显存 / 卡数\n并发与排队"),
        ("启动与监控", "独立进程\n状态机与日志"),
        ("状态与产物", "幂等键 / 断点续跑\n失败隔离"),
    ]
    x0, y0, w, h, gap = 1.45, 2.8, 1.95, 1.25, 0.24
    for i, (t, b) in enumerate(comps):
        box(ax, x0 + i * (w + gap), y0, w, h, t, b, fc="#FFFFFF", ec=LINE,
            fs_title=11.5, fs_body=8.6, lw=1.2)

    # 资源池
    box(ax, 0.5, 0.95, 3.6, 1.05, "计算资源池", "单机多卡 / 多机队列\nCPU、内存、磁盘配额",
        fc=LORANGE, ec=ORANGE)
    # 产物
    box(ax, 4.55, 0.95, 3.6, 1.05, "每个 trial 的证据", "配置快照 / 日志 / 指标\ncheckpoint / 环境信息",
        fc="#FFFFFF", ec=DARK)
    # 聚合分析
    box(ax, 8.6, 0.95, 4.1, 1.05, "聚合与解读", "一行一 trial 的表\n对比分析 / 图表 / PPT",
        fc=LGREEN, ec=GREEN)

    # 箭头
    arrow(ax, (2.45, 6.85), (2.45, 6.4), BLUE)
    arrow(ax, (6.65, 6.85), (6.65, 6.4), PURPLE)
    arrow(ax, (10.8, 6.85), (10.8, 6.4), GREEN, ls="--")
    arrow(ax, (3.6, 5.45), (2.0, 4.9), BLUE)
    arrow(ax, (7.2, 5.45), (9.6, 4.9), PURPLE)
    arrow(ax, (10.8, 6.4), (11.2, 4.9), GREEN, ls="--")
    arrow(ax, (6.6, 2.55), (2.3, 2.0), ORANGE)
    arrow(ax, (6.6, 2.55), (6.35, 2.0), DARK)
    arrow(ax, (9.6, 2.55), (10.6, 2.0), GREEN)
    arrow(ax, (4.1, 1.47), (4.55, 1.47), ORANGE)
    arrow(ax, (8.15, 1.47), (8.6, 1.47), GREY)
    # 反馈闭环
    arrow(ax, (10.65, 2.0), (12.4, 3.5), GREEN, ls=":", lw=1.6, rad=-0.25)
    arrow(ax, (12.4, 3.5), (12.4, 6.85), GREEN, ls=":", lw=1.6)
    ax.text(12.05, 5.2, "固定优选 /\n下一轮假设", fontsize=8.5, color=GREEN,
            ha="left", va="center")

    ax.set_title("图 1  编排器的三段式结构：实验定义面、探索定义面、执行与证据面",
                 fontsize=15, color=DARK, pad=10)
    fig.tight_layout()
    p = os.path.join(OUT, "fig1_architecture.png")
    fig.savefig(p, dpi=DPI, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return p


def fig_ladder():
    fig, ax = plt.subplots(figsize=(13.2, 7.2))
    ax.set_xlim(0, 13.2)
    ax.set_ylim(0, 7.2)
    ax.axis("off")

    rows = [
        ("L0", "单次实验", "人写配置", "人敲命令", "跑通链路、调试", "#ECEFF1", GREY),
        ("L1", "少量多次", "人改配置", "人逐条启动", "2~5 组对照", "#E3F2FD", BLUE),
        ("L2", "Agent 产配置", "Agent 生成", "人确认后启动", "想法多、启动谨慎", "#E8F5E9", GREEN),
        ("L3", "Agent 全托管", "Agent 生成", "Agent 启动", "重复性批跑、无人值守", "#F3E5F5", PURPLE),
        ("L4", "网格遍历", "代码生成器", "编排器批量启动", "离散组合、小空间", "#FFF3E0", ORANGE),
        ("L5", "随机 / TPE", "study 配置", "编排器搜索", "大空间、连续/离散参数、有目标", "#FCE4EC", "#C2185B"),
    ]
    headers = ["层级", "模式", "谁产生配置", "谁启动", "典型场景"]
    col_x = [0.6, 2.1, 4.4, 7.0, 9.6]
    col_w = [1.2, 2.1, 2.4, 2.4, 3.2]
    y = 6.15
    ax.text(0.35, 6.75, "图 2  从手工到自动搜索的六个台阶：按“配置来源”和“启动权”升级",
            fontsize=14.5, color=DARK, fontweight="bold")
    for j, h in enumerate(headers):
        ax.text(col_x[j] + col_w[j] / 2, 6.35, h, ha="center", va="center",
                fontsize=11, color=DARK, fontweight="bold")

    for i, (lv, name, cfg_by, launch_by, fit, fc, ec) in enumerate(rows):
        yy = 5.55 - i * 0.88
        p = FancyBboxPatch((0.35, yy - 0.36), 12.5, 0.72,
                           boxstyle="round,pad=0.004,rounding_size=0.06",
                           linewidth=1.4, edgecolor=ec, facecolor=fc)
        ax.add_patch(p)
        vals = [lv, name, cfg_by, launch_by, fit]
        for j, v in enumerate(vals):
            ax.text(col_x[j] + col_w[j] / 2, yy, v, ha="center", va="center",
                    fontsize=10.2 if j != 0 else 12,
                    color=DARK if j else ec,
                    fontweight="bold" if j in (0, 1) else "normal")
        if i < len(rows) - 1:
            ax.annotate("", xy=(0.2, yy - 0.72), xytext=(0.2, yy - 0.2),
                        arrowprops=dict(arrowstyle="-|>", color=LINE, lw=1.4))

    ax.text(0.35, 0.32, "升级原则：当前台阶成为瓶颈时再上一级；不要为了“自动化”跳过可复现的单次实验。",
            fontsize=9.8, color=GREY)
    fig.tight_layout()
    p = os.path.join(OUT, "fig2_usecase_ladder.png")
    fig.savefig(p, dpi=DPI, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return p


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="生成经验分享配图")
    ap.add_argument("--outdir", default=OUT, help="输出目录（默认脚本同级 images/）")
    ap.add_argument("--dpi", type=int, default=DPI, help="输出 DPI（默认 170）")
    ap.add_argument("--font", default=None, help="手动指定中文字体名")
    args = ap.parse_args()

    OUT = os.path.abspath(args.outdir)
    DPI = args.dpi
    os.makedirs(OUT, exist_ok=True)
    font = init_font(args.font)
    print("使用字体:", font)
    print("输出目录:", OUT)
    print(fig_architecture())
    print(fig_ladder())
