"""Visual assets & pure-SVG chart builders for Domain Keyword Radar HTML dashboard."""

from __future__ import annotations

import base64
import html
import math
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import Any

ASSETS_DIR = Path(__file__).resolve().parent / "assets"

COUNTRY_FLAGS: dict[str, str] = {
    "US": "🇺🇸",
    "CA": "🇨🇦",
    "GB": "🇬🇧",
    "UK": "🇬🇧",
    "SG": "🇸🇬",
    "AU": "🇦🇺",
    "DE": "🇩🇪",
    "FR": "🇫🇷",
    "JP": "🇯🇵",
    "NL": "🇳🇱",
    "ES": "🇪🇸",
    "IT": "🇮🇹",
    "KR": "🇰🇷",
    "SE": "🇸🇪",
    "CH": "🇨🇭",
}


def country_flag(gl: str) -> str:
    return COUNTRY_FLAGS.get((gl or "").upper(), "🌐")


@lru_cache(maxsize=16)
def _load_asset_data_uri(filename: str) -> str:
    path = ASSETS_DIR / filename
    if not path.exists():
        return ""
    ext = path.suffix.lower().lstrip(".")
    mime = {
        "png": "image/png",
        "jpg": "image/jpeg",
        "jpeg": "image/jpeg",
        "webp": "image/webp",
        "svg": "image/svg+xml",
    }.get(ext, "application/octet-stream")
    b64 = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{b64}"


def get_product_visual(product_name: str) -> dict[str, str]:
    """Return product hero image data URI, tagline, badge, and accent colors."""
    low = (product_name or "").lower()
    if "f200" in low and "max" in low:
        return {
            "image_uri": _load_asset_data_uri("svea_f200_max.jpg"),
            "scene_uri": "",
            "category": "精准农业 · 旗舰大屏自动转向系统",
            "tagline": "配备 12.1 寸全新大屏终端、全配件/ISOBUS 集成与 ±2.5cm 高精度，面向大型农场与高配拖拉机改装升级。",
            "accent_from": "#0f766e",
            "accent_to": "#0ea5e9",
            "image_fit": "cover",
        }
    if "f200" in low:
        return {
            "image_uri": _load_asset_data_uri("svea_f200.jpg"),
            "scene_uri": "",
            "category": "精准农业 · 主力通用自动转向系统",
            "tagline": "±2.5cm 厘米级 GPS 精准作业、简化安装与直觉操控，承接全球主流拖拉机自动导航主力拉新需求。",
            "accent_from": "#059669",
            "accent_to": "#10b981",
            "image_fit": "cover",
        }
    if "f100c" in low or "rts" in low:
        return {
            "image_uri": _load_asset_data_uri("svea_f100c_rts.jpg"),
            "scene_uri": "",
            "category": "精准农业 · 无网络/无基站星基差分一体机",
            "tagline": "无需蜂窝网络与地面基站即可实现厘米级自动转向，一体机极速安装，直击偏远无信号农田核心痛点。",
            "accent_from": "#0284c7",
            "accent_to": "#4f46e5",
            "image_fit": "cover",
        }
    if "c1" in low:
        return {
            "image_uri": _load_asset_data_uri("trion_c1_alt.webp"),
            "scene_uri": _load_asset_data_uri("trion_c1.png"),
            "category": "室内测绘 · 手持 LiDAR 扫描仪",
            "tagline": "面向建筑翻新、室内设计与房产测绘的高精度手持激光扫描仪，快速生成可编辑平面图与点云模型。",
            "accent_from": "#4f46e5",
            "accent_to": "#06b6d4",
            "image_fit": "contain",
        }
    if "v4e" in low or "go" in low:
        return {
            "image_uri": _load_asset_data_uri("trion_v4e.webp"),
            "scene_uri": "",
            "category": "测绘装备 · GNSS RTK & LiDAR 套件",
            "tagline": "轻量化厘米级 GNSS RTK 与视觉放样测量套件，覆盖工程测绘、土地勘测与室外高精度定位场景。",
            "accent_from": "#0ea5e9",
            "accent_to": "#6366f1",
            "image_fit": "cover",
        }
    if "creative" in low or "portal" in low:
        return {
            "image_uri": _load_asset_data_uri("creative_portal.jpg"),
            "scene_uri": "",
            "category": "3D AI SaaS · 云端空间建模平台",
            "tagline": "一站式 Web 端 AI 3D 建模与室内平面图处理平台，打通扫描导入、模型编辑与 CAD/DXF 导出闭环。",
            "accent_from": "#7c3aed",
            "accent_to": "#0ea5e9",
            "image_fit": "cover",
        }
    if "s100" in low or "sveabot" in low or "clean" in low:
        return {
            "image_uri": _load_asset_data_uri("s100_pro.jpg"),
            "scene_uri": "",
            "category": "商用清洁 · 自动驾驶洗地机器人",
            "tagline": "面向大型商超、工业厂房与写字楼的全自动商用扫洗拖一体机器人，降低人工保洁成本。",
            "accent_from": "#0284c7",
            "accent_to": "#10b981",
            "image_fit": "cover",
        }
    return {
        "image_uri": "",
        "scene_uri": "",
        "category": "Google Ads 智能选词与投放雷达",
        "tagline": "基于真实 Google SERP 证据链、历史转化数据与否词边界规则驱动的 B2B 搜索增长工作台。",
        "accent_from": "#4f46e5",
        "accent_to": "#0ea5e9",
        "image_fit": "cover",
    }


def render_country_bar_svg(countries: list[dict[str, Any]]) -> str:
    """Render a sleek horizontal bar chart comparing country opportunity scores."""
    if not countries:
        return "<div class='empty-chart'>暂无多国家探测数据，运行 <code>probe-markets</code> 后展示分布图。</div>"

    top_c = countries[:8]
    row_h = 34
    pad_top = 18
    pad_bottom = 24
    chart_h = pad_top + len(top_c) * row_h + pad_bottom
    bar_x = 128
    bar_max_w = 270
    svg_w = 485

    grid_lines = []
    for tick in (0, 25, 50, 75, 100):
        x = bar_x + (tick / 100.0) * bar_max_w
        grid_lines.append(
            f"<line x1='{x:.1f}' y1='{pad_top - 4}' x2='{x:.1f}' y2='{chart_h - pad_bottom + 2}' "
            f"stroke='#e2e8f0' stroke-dasharray='3,3' stroke-width='1'/>"
            f"<text x='{x:.1f}' y='{chart_h - 6}' text-anchor='middle' fill='#94a3b8' font-size='10'>{tick}</text>"
        )

    bars = []
    for idx, c in enumerate(top_c):
        y = pad_top + idx * row_h
        score = max(0.0, min(100.0, float(c.get("market_score") or 0.0)))
        w = max(6.0, (score / 100.0) * bar_max_w)
        tier = str(c.get("tier") or "")
        gl = str(c.get("gl") or "").upper()
        cname = str(c.get("country_name") or gl)
        if "Tier 1" in tier:
            fill = "url(#grad-tier1)"
            badge_col = "#15803d"
            tier_short = "T1 主投"
        elif "Tier 2" in tier:
            fill = "url(#grad-tier2)"
            badge_col = "#0369a1"
            tier_short = "T2 测试"
        else:
            fill = "url(#grad-tier3)"
            badge_col = "#64748b"
            tier_short = "T3 观察"

        flag = country_flag(gl)
        label = html.escape(f"{flag} {gl} · {cname[:10]}")
        bars.append(
            f"<g>"
            f"<text x='{bar_x - 10}' y='{y + 16}' text-anchor='end' fill='#1e293b' font-size='12' font-weight='600'>{label}</text>"
            f"<rect x='{bar_x}' y='{y + 4}' width='{bar_max_w}' height='16' rx='8' fill='#f1f5f9'/>"
            f"<rect x='{bar_x}' y='{y + 4}' width='{w:.1f}' height='16' rx='8' fill='{fill}'/>"
            f"<text x='{bar_x + bar_max_w + 10}' y='{y + 16}' fill='#0f172a' font-size='12' font-weight='700'>{score:.1f}</text>"
            f"<text x='{bar_x + bar_max_w + 46}' y='{y + 16}' fill='{badge_col}' font-size='10.5' font-weight='700'>{tier_short}</text>"
            f"</g>"
        )

    return (
        f"<svg viewBox='0 0 {svg_w} {chart_h}' class='svg-chart' role='img' aria-label='国家投放潜力分布图'>"
        f"<defs>"
        f"<linearGradient id='grad-tier1' x1='0' y1='0' x2='1' y2='0'><stop offset='0%' stop-color='#059669'/><stop offset='100%' stop-color='#34d399'/></linearGradient>"
        f"<linearGradient id='grad-tier2' x1='0' y1='0' x2='1' y2='0'><stop offset='0%' stop-color='#0284c7'/><stop offset='100%' stop-color='#38bdf8'/></linearGradient>"
        f"<linearGradient id='grad-tier3' x1='0' y1='0' x2='1' y2='0'><stop offset='0%' stop-color='#94a3b8'/><stop offset='100%' stop-color='#cbd5e1'/></linearGradient>"
        f"</defs>"
        f"{''.join(grid_lines)}"
        f"{''.join(bars)}"
        f"</svg>"
    )


def render_pool_donut_svg(
    state_counts: Counter[str],
    prio_counts: Counter[str],
    total_kw: int,
) -> str:
    """Render a crisp SVG donut chart for keyword pool composition + priority stacked bar."""
    total = max(1, total_kw)
    segments = [
        ("推荐主投", state_counts.get("HIGH_FIT", 0), "#10b981"),
        ("建议测试", state_counts.get("MEDIUM_FIT", 0), "#0ea5e9"),
        ("待筛选", state_counts.get("DISCOVERED", 0), "#94a3b8"),
        ("高危跑偏", state_counts.get("DRIFT_RISK", 0), "#f59e0b"),
        ("已拦截止损", state_counts.get("REJECTED", 0), "#ef4444"),
    ]
    actionable = state_counts.get("HIGH_FIT", 0) + state_counts.get("MEDIUM_FIT", 0)
    actionable_pct = round(actionable / total * 100)

    r = 58
    cx, cy = 78, 78
    circ = 2 * math.pi * r
    offset = 0.0
    arcs = []
    for _lbl, cnt, color in segments:
        if cnt <= 0:
            continue
        frac = cnt / total
        dash = frac * circ
        arcs.append(
            f"<circle cx='{cx}' cy='{cy}' r='{r}' fill='none' stroke='{color}' stroke-width='18' "
            f"stroke-dasharray='{dash:.2f} {circ:.2f}' stroke-dashoffset='{-offset:.2f}' "
            f"transform='rotate(-90 {cx} {cy})'/>"
        )
        offset += dash

    legend_items = []
    for lbl, cnt, color in segments:
        pct = round(cnt / total * 100)
        legend_items.append(
            f"<div class='donut-leg-row'>"
            f"<span class='leg-dot' style='background:{color}'></span>"
            f"<span class='leg-name'>{lbl}</span>"
            f"<span class='leg-val'><b>{cnt}</b> <span class='muted'>({pct}%)</span></span>"
            f"</div>"
        )

    # Stacked priority bar
    prio_defs = [
        ("P0 主投", prio_counts.get("P0", 0), "#4f46e5"),
        ("P1 蓝海", prio_counts.get("P1", 0), "#0ea5e9"),
        ("P2 备选", prio_counts.get("P2", 0), "#94a3b8"),
        ("DROP 拦截", prio_counts.get("DROP", 0), "#ef4444"),
    ]
    prio_segs = []
    prio_tags = []
    for lbl, cnt, color in prio_defs:
        pct = cnt / total * 100
        if cnt > 0:
            prio_segs.append(f"<div style='width:{pct:.1f}%;background:{color}' title='{lbl}: {cnt}'></div>")
        prio_tags.append(
            f"<span class='prio-mini'><i style='background:{color}'></i>{lbl} <b>{cnt}</b></span>"
        )

    return (
        f"<div class='donut-wrap'>"
        f"  <div class='donut-left'>"
        f"    <svg viewBox='0 0 156 156' width='156' height='156' role='img' aria-label='词池健康度环形图'>"
        f"      <circle cx='{cx}' cy='{cy}' r='{r}' fill='none' stroke='#f1f5f9' stroke-width='18'/>"
        f"      {''.join(arcs)}"
        f"      <text x='{cx}' y='{cy - 4}' text-anchor='middle' fill='#0f172a' font-size='22' font-weight='800'>{actionable_pct}%</text>"
        f"      <text x='{cx}' y='{cy + 14}' text-anchor='middle' fill='#64748b' font-size='10.5' font-weight='600'>有效可投 ({actionable}词)</text>"
        f"    </svg>"
        f"  </div>"
        f"  <div class='donut-right'>{''.join(legend_items)}</div>"
        f"</div>"
        f"<div class='prio-stack-wrap'>"
        f"  <div class='prio-stack-title'><span>投放优先级结构 (P0–DROP)</span><span class='muted'>总计 {total_kw} 词</span></div>"
        f"  <div class='prio-stack-bar'>{''.join(prio_segs)}</div>"
        f"  <div class='prio-stack-tags'>{''.join(prio_tags)}</div>"
        f"</div>"
    )


def render_hist_win_svg(winning_rows: list[dict[str, Any]]) -> str:
    """Horizontal bar chart of top converting search terms (conversions & CPL)."""
    if not winning_rows:
        return "<div class='empty-chart'>暂无历史转化词数据。</div>"
    top = winning_rows[:8]
    max_conv = max((float(r["conv"]) for r in top), default=1.0) or 1.0
    row_h = 34
    pad_top, pad_bottom = 14, 14
    chart_h = pad_top + len(top) * row_h + pad_bottom
    bar_x = 178
    bar_max_w = 190
    svg_w = 505

    bars = []
    for idx, r in enumerate(top):
        y = pad_top + idx * row_h
        conv = float(r["conv"])
        cost = float(r["cost"])
        cpl = cost / conv if conv > 0 else 0.0
        w = max(8.0, (conv / max_conv) * bar_max_w)
        kw = str(r["keyword"])
        kw_short = kw if len(kw) <= 24 else kw[:22] + "…"
        bars.append(
            f"<g>"
            f"<text x='{bar_x - 10}' y='{y + 16}' text-anchor='end' fill='#0f172a' font-size='11.5' font-weight='600'>{html.escape(kw_short)}</text>"
            f"<rect x='{bar_x}' y='{y + 4}' width='{bar_max_w}' height='16' rx='8' fill='#ecfdf5'/>"
            f"<rect x='{bar_x}' y='{y + 4}' width='{w:.1f}' height='16' rx='8' fill='url(#grad-win)'/>"
            f"<text x='{bar_x + bar_max_w + 10}' y='{y + 16}' fill='#047857' font-size='11.5' font-weight='800'>{conv:.1f} 转化</text>"
            f"<text x='{bar_x + bar_max_w + 68}' y='{y + 16}' fill='#64748b' font-size='11'>CPL ${cpl:.1f}</text>"
            f"</g>"
        )
    return (
        f"<svg viewBox='0 0 {svg_w} {chart_h}' class='svg-chart' role='img' aria-label='历史出单词转化排行'>"
        f"<defs><linearGradient id='grad-win' x1='0' y1='0' x2='1' y2='0'>"
        f"<stop offset='0%' stop-color='#059669'/><stop offset='100%' stop-color='#34d399'/></linearGradient></defs>"
        f"{''.join(bars)}</svg>"
    )


def render_hist_waste_svg(waste_rows: list[dict[str, Any]]) -> str:
    """Horizontal bar chart of top spend-wasting zero-conversion search terms."""
    if not waste_rows:
        return "<div class='empty-chart'>暂无烧钱 0 转化词记录。</div>"
    top = waste_rows[:8]
    max_cost = max((float(r["cost"]) for r in top), default=1.0) or 1.0
    row_h = 34
    pad_top, pad_bottom = 14, 14
    chart_h = pad_top + len(top) * row_h + pad_bottom
    bar_x = 178
    bar_max_w = 190
    svg_w = 505

    bars = []
    for idx, r in enumerate(top):
        y = pad_top + idx * row_h
        cost = float(r["cost"])
        clicks = int(r["clicks"])
        w = max(8.0, (cost / max_cost) * bar_max_w)
        kw = str(r["keyword"])
        kw_short = kw if len(kw) <= 24 else kw[:22] + "…"
        bars.append(
            f"<g>"
            f"<text x='{bar_x - 10}' y='{y + 16}' text-anchor='end' fill='#0f172a' font-size='11.5' font-weight='600'>{html.escape(kw_short)}</text>"
            f"<rect x='{bar_x}' y='{y + 4}' width='{bar_max_w}' height='16' rx='8' fill='#fef2f2'/>"
            f"<rect x='{bar_x}' y='{y + 4}' width='{w:.1f}' height='16' rx='8' fill='url(#grad-waste)'/>"
            f"<text x='{bar_x + bar_max_w + 10}' y='{y + 16}' fill='#b91c1c' font-size='11.5' font-weight='800'>${cost:.1f}</text>"
            f"<text x='{bar_x + bar_max_w + 68}' y='{y + 16}' fill='#64748b' font-size='11'>{clicks} 点击 · 0转化</text>"
            f"</g>"
        )
    return (
        f"<svg viewBox='0 0 {svg_w} {chart_h}' class='svg-chart' role='img' aria-label='烧钱0转化词排行'>"
        f"<defs><linearGradient id='grad-waste' x1='0' y1='0' x2='1' y2='0'>"
        f"<stop offset='0%' stop-color='#dc2626'/><stop offset='100%' stop-color='#f87171'/></linearGradient></defs>"
        f"{''.join(bars)}</svg>"
    )
