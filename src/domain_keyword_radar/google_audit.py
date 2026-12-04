"""Google Ads Account Health Auditor & Launch Execution Blueprint Generator."""

from __future__ import annotations

import dataclasses
import datetime
from collections import defaultdict
from typing import Any, Callable

from .google_ads import GoogleAdsConfig, GoogleAdsKeywordClient
from .pools import DomainPool


def _safe_div(num: float, den: float) -> float:
    return round(num / den, 2) if den > 0 else 0.0


def audit_google_ads_account(
    customer_id: str,
    label: str = "",
    gaql_fn: Callable[[str], list[dict[str, Any]]] | None = None,
    client: GoogleAdsKeywordClient | None = None,
    q4_start: str = "2026-10-01",
    end_date: str | None = None,
    lookback_days: int = 365,
) -> dict[str, Any]:
    """Audit a single Google Ads account across 365d vs Q4, conversions, overlaps, and extreme CPC."""
    if gaql_fn is None:
        if client is None:
            raise ValueError("Either gaql_fn or client must be provided")
        url = f"https://googleads.googleapis.com/{client.config.api_version}/customers/{customer_id}/googleAds:search"
        gaql_fn = lambda q: client._post_json(url, {"query": q}).get("results", [])

    end_dt = datetime.date.fromisoformat(end_date) if end_date else datetime.date.today()
    start_dt = end_dt - datetime.timedelta(days=lookback_days)
    between_full = f"segments.date BETWEEN '{start_dt.isoformat()}' AND '{end_dt.isoformat()}'"
    between_q4 = f"segments.date BETWEEN '{q4_start}' AND '{end_dt.isoformat()}'"

    def _summarize_period(where_clause: str) -> dict[str, Any]:
        rows = gaql_fn(
            f"SELECT metrics.cost_micros, metrics.clicks, metrics.conversions, metrics.all_conversions "
            f"FROM customer WHERE {where_clause}"
        )
        cost = sum(int(r.get("metrics", {}).get("costMicros", 0)) for r in rows) / 1e6
        clicks = sum(int(r.get("metrics", {}).get("clicks", 0)) for r in rows)
        conv = sum(float(r.get("metrics", {}).get("conversions", 0)) for r in rows)
        all_conv = sum(float(r.get("metrics", {}).get("allConversions", 0)) for r in rows)
        return {
            "cost": round(cost, 2),
            "clicks": clicks,
            "conv": round(conv, 1),
            "all_conv": round(all_conv, 1),
            "cpc": _safe_div(cost, clicks),
            "cpl": _safe_div(cost, conv) if conv > 0 else None,
        }

    full_stats = _summarize_period(between_full)
    q4_stats = _summarize_period(between_q4)

    # Conversion actions audit
    ca_cfg = gaql_fn(
        "SELECT conversion_action.name, conversion_action.category, conversion_action.status, "
        "conversion_action.primary_for_goal, conversion_action.counting_type "
        "FROM conversion_action WHERE conversion_action.status = 'ENABLED'"
    )
    ca_cfg_map = {
        r.get("conversionAction", {}).get("name", ""): {
            "primary": bool(r.get("conversionAction", {}).get("primaryForGoal")),
            "category": r.get("conversionAction", {}).get("category", ""),
            "counting": r.get("conversionAction", {}).get("countingType", ""),
        }
        for r in ca_cfg
    }
    ca_perf = gaql_fn(
        f"SELECT segments.conversion_action_name, segments.conversion_action_category, "
        f"metrics.conversions, metrics.all_conversions FROM campaign "
        f"WHERE {between_full} AND metrics.all_conversions > 0"
    )
    ca_agg: dict[str, list[Any]] = defaultdict(lambda: [0.0, 0.0, ""])
    for r in ca_perf:
        nm = r.get("segments", {}).get("conversionActionName", "UNKNOWN")
        ca_agg[nm][0] += float(r.get("metrics", {}).get("conversions", 0))
        ca_agg[nm][1] += float(r.get("metrics", {}).get("allConversions", 0))
        ca_agg[nm][2] = r.get("segments", {}).get("conversionActionCategory", "")

    shallow_primary_conv = 0.0
    many_per_click_primary = False
    purchase_secondary = False
    lead_primary_conv = 0.0
    for nm, (cv, acv, cat) in ca_agg.items():
        ci = ca_cfg_map.get(nm, {})
        is_prim = ci.get("primary", cv > 0)
        if cat in {"ADD_TO_CART", "BEGIN_CHECKOUT"} and is_prim and cv > 0:
            shallow_primary_conv += cv
            if ci.get("counting") == "MANY_PER_CLICK":
                many_per_click_primary = True
        if cat == "PURCHASE" and not is_prim and acv > 0:
            purchase_secondary = True
        if cat in {"SUBMIT_LEAD_FORM", "SUBSCRIBE_PAID"} and is_prim:
            lead_primary_conv += cv

    def _audit_search_terms(where_clause: str) -> dict[str, Any]:
        st_rows = gaql_fn(
            f"SELECT campaign.name, search_term_view.search_term, segments.search_term_match_type, "
            f"metrics.clicks, metrics.cost_micros, metrics.conversions "
            f"FROM search_term_view WHERE {where_clause} AND metrics.cost_micros > 0 "
            f"ORDER BY metrics.cost_micros DESC LIMIT 400"
        )
        tc: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
        high_cpc_terms: list[dict[str, Any]] = []
        ai_max_cost = 0.0
        broad_cost = 0.0
        for r in st_rows:
            cm = r.get("campaign", {}).get("name", "")
            t = r.get("searchTermView", {}).get("searchTerm", "").strip().lower()
            mt = r.get("segments", {}).get("searchTermMatchType", "")
            cl = int(r.get("metrics", {}).get("clicks", 0))
            cs = int(r.get("metrics", {}).get("costMicros", 0)) / 1e6
            cv = float(r.get("metrics", {}).get("conversions", 0))
            if t:
                tc[t][cm] += cs
            if cl > 0 and (cs / cl) >= 8.0:
                high_cpc_terms.append(
                    {"term": t, "cpc": round(cs / cl, 2), "cost": round(cs, 2), "conv": round(cv, 1), "mt": mt, "camp": cm}
                )
            if mt == "AI_MAX":
                ai_max_cost += cs
            elif mt == "BROAD":
                broad_cost += cs
        overlaps = [
            {"term": t, "total_cost": round(sum(cm_map.values()), 2), "campaigns": dict(cm_map)}
            for t, cm_map in tc.items()
            if len(cm_map) > 1
        ]
        overlaps.sort(key=lambda x: -x["total_cost"])
        high_cpc_terms.sort(key=lambda x: -x["cpc"])
        return {
            "overlap_count": len(overlaps),
            "top_overlaps": overlaps[:5],
            "high_cpc_count": len(high_cpc_terms),
            "max_cpc": high_cpc_terms[0]["cpc"] if high_cpc_terms else 0.0,
            "top_high_cpc": high_cpc_terms[:5],
            "ai_max_cost": round(ai_max_cost, 2),
            "broad_cost": round(broad_cost, 2),
        }

    st_full = _audit_search_terms(between_full)
    st_q4 = _audit_search_terms(between_q4) if q4_stats["cost"] > 0 else {
        "overlap_count": 0, "top_overlaps": [], "high_cpc_count": 0, "max_cpc": 0.0, "top_high_cpc": [], "ai_max_cost": 0.0, "broad_cost": 0.0
    }

    findings: list[str] = []
    actions: list[str] = []
    if shallow_primary_conv > 0:
        note = f"前置微转化(加购/结账)占主转化 {shallow_primary_conv:.0f}"
        if many_per_click_primary:
            note += " 且开启 MANY_PER_CLICK 重复计数"
        if purchase_secondary:
            note += "，真实成交 Purchase 仍为 Secondary"
        findings.append(note)
        actions.append("将加购/结账改回 ONE_PER_CLICK 过渡或降为 Secondary，把 Purchase 与表单设为 Primary")

    if st_q4["overlap_count"] > 0:
        findings.append(f"Q4 仍存在 {st_q4['overlap_count']} 个搜索词多系列内部互抢")
        actions.append("在同国 Brand / Product / 兄弟型号系列间建立否定词隔离，关停旧版重复系列")
    elif st_full["overlap_count"] > 0 and q4_stats["cost"] > 0:
        findings.append(f"Q4 内部抢词已由前期 {st_full['overlap_count']} 词降至 0")

    if st_q4["high_cpc_count"] > 0:
        findings.append(f"Q4 仍有 {st_q4['high_cpc_count']} 个 ≥$8 高价点击（最高 ${st_q4['max_cpc']:.2f}）")
        actions.append("为智能出价系列设置 Max CPC 上限并上线全局否定词库")
    elif st_full["high_cpc_count"] > 0 and q4_stats["cost"] > 0:
        findings.append(f"Q4 已清零 ≥$8 天价点击（前期 {st_full['high_cpc_count']} 个）")

    if st_full["ai_max_cost"] > 0 and st_q4["ai_max_cost"] == 0 and q4_stats["cost"] > 0:
        findings.append(f"Q4 已彻底停用 AI_MAX（前期消耗 ${st_full['ai_max_cost']:.0f}）")

    if q4_stats["cost"] == 0:
        status = "PAUSED"
        findings.append("Q4 当前已暂停（花费 $0）")
    elif shallow_primary_conv > lead_primary_conv * 3 or st_q4["high_cpc_count"] >= 5:
        status = "WARN_ACTIVE"
    elif st_q4["overlap_count"] >= 10:
        status = "WARN_OVERLAP"
    else:
        status = "HEALTHY"

    return {
        "customer_id": customer_id,
        "label": label or customer_id,
        "status": status,
        "full": full_stats,
        "q4": q4_stats,
        "st_full": st_full,
        "st_q4": st_q4,
        "conversion_flags": {
            "shallow_primary_conv": round(shallow_primary_conv, 1),
            "many_per_click_primary": many_per_click_primary,
            "purchase_secondary": purchase_secondary,
            "lead_primary_conv": round(lead_primary_conv, 1),
        },
        "findings": findings,
        "actions": actions,
    }


def audit_mcc_accounts(
    config: GoogleAdsConfig,
    customer_ids: list[tuple[str, str]] | None = None,
    q4_start: str = "2026-10-01",
) -> dict[str, Any]:
    """Audit all active child accounts under the MCC (or provided list) and return structured summary."""
    probe = GoogleAdsKeywordClient(config)
    probe._get_access_token()
    mcc_id = probe._dynamic_login_cid or config.login_customer_id or config.customer_id

    if customer_ids is None:
        mcc_cfg = dataclasses.replace(config, customer_id=mcc_id)
        mcc_cli = GoogleAdsKeywordClient(mcc_cfg)
        mcc_url = f"https://googleads.googleapis.com/{mcc_cfg.api_version}/customers/{mcc_id}/googleAds:search"
        rows = mcc_cli._post_json(
            mcc_url,
            {
                "query": (
                    "SELECT customer_client.id, customer_client.descriptive_name, customer_client.manager, "
                    "customer_client.status FROM customer_client "
                    "WHERE customer_client.manager = FALSE AND customer_client.status = 'ENABLED'"
                )
            },
        ).get("results", [])
        customer_ids = [
            (str(r.get("customerClient", {}).get("id", "")), str(r.get("customerClient", {}).get("descriptiveName", "")))
            for r in rows
            if r.get("customerClient", {}).get("id")
        ]

    audited: list[dict[str, Any]] = []
    for cid, label in customer_ids:
        cfg = dataclasses.replace(config, customer_id=cid)
        cli = GoogleAdsKeywordClient(cfg)
        res = audit_google_ads_account(customer_id=cid, label=label, client=cli, q4_start=q4_start)
        if res["full"]["cost"] >= 10:
            audited.append(res)

    audited.sort(key=lambda x: (-x["q4"]["cost"], -x["full"]["cost"]))
    return {
        "mcc_id": mcc_id,
        "q4_start": q4_start,
        "audited_at": datetime.date.today().isoformat(),
        "accounts": audited,
    }


def save_audit_to_pool(pool: DomainPool, audit_report: dict[str, Any]) -> None:
    """Persist MCC/account audit report into pool metadata for dashboard rendering."""
    pool.set_meta("google_audit", audit_report)


def build_launch_blueprint(
    product_name: str,
    countries: list[dict[str, Any]],
    keywords: list[dict[str, Any]],
    rules: list[dict[str, Any]],
    history_source: dict[str, Any] | None = None,
    hist_total_cost: float = 0.0,
    hist_total_conv: float = 0.0,
) -> dict[str, Any]:
    """Build an actionable Google Ads Launch & Optimization Blueprint (Google-specific, separate from Meta)."""
    low = (product_name or "").lower()
    tier1 = [c["gl"].upper() for c in countries if "Tier 1" in str(c.get("tier", ""))] or ["US"]
    tier2 = [c["gl"].upper() for c in countries if "Tier 2" in str(c.get("tier", ""))] or ["CA", "GB", "DE"]

    cpcs = [
        (k.get("cpc_micros") or 0) / 1_000_000.0
        for k in keywords
        if k.get("state") in {"HIGH_FIT", "MEDIUM_FIT"} and (k.get("cpc_micros") or 0) > 0
    ]
    median_cpc = sorted(cpcs)[len(cpcs) // 2] if cpcs else 3.5
    max_cpc_cap = round(max(2.0, min(8.0, median_cpc * 1.35)), 1)

    high_fit_kws = [k["keyword_display"] for k in keywords if k.get("state") == "HIGH_FIT"]
    med_fit_kws = [k["keyword_display"] for k in keywords if k.get("state") == "MEDIUM_FIT"]
    hist_cpl = round(hist_total_cost / hist_total_conv, 1) if hist_total_conv > 0 else None

    if "c1" in low:
        daily_budget = "$45–$60 / 天（约 $1,500 / 月测试盘）"
        target_cpl = "$45–$75"
        hard_cap_cpl = "$120"
        cross_model_negs = ["v4e", "v4e go", "p1", "p2", "s1", "s2", "t1", "x1", "eg10"]
        landing_req = (
            "Shopify 商城页保留直购按钮，并在首屏并列新增「Book a Demo / Get Quote」B2B 表单按钮，"
            "同步展示 C1 室内扫描→CAD/DXF 平面图交付样例；避免把所有非当场刷卡客户白白流失。"
        )
        conv_req = (
            "冷启动前 30 天若用 Begin Checkout 作过渡信号，务必设为 ONE_PER_CLICK（关闭 Add To Cart 重复计数），"
            "同时把「真实成交 Purchase」与「Demo/Quote 表单提交」设为 Primary 主转化。"
        )
        bidding_mode = f"阶段 1（前 14–30 天）：Maximize Clicks + CPC 上限 ${max_cpc_cap:.1f}（严禁裸开 Maximize Conversions 防 $17–$24 溢价）"
    elif "v4e" in low or "go" in low:
        daily_budget = "$60–$80 / 天（约 $2,000 / 月放量盘）"
        target_cpl = f"${hist_cpl:.0f}" if hist_cpl else "$55–$80"
        hard_cap_cpl = "$110"
        cross_model_negs = ["p1", "p2", "c1", "s1", "s2", "t1", "x1", "eg10"]
        landing_req = (
            "V4e Go 商品页增设 B2B 询盘/预约演示表单兜底；若 Brand 系列承接全系引流，Sitelinks 必须按型号分流到对应详情页。"
        )
        conv_req = (
            "清理重复计数：取消 Add To Cart 的 Primary 权重、Begin Checkout 改 ONE_PER_CLICK，并将 Purchase 与联系表单设为 Primary。"
        )
        bidding_mode = f"Product 系列保留 Maximize Conversions 但加设 Max CPC 上限 ${max_cpc_cap:.1f}；Brand 系列用 Target Spend（上限 $3.0）"
    elif "s100" in low or "clean" in low:
        daily_budget = "$40–$55 / 天（仅跑 Search 精准搜索，暂缓裸跑 PMax）"
        target_cpl = "$30–$45"
        hard_cap_cpl = "$80"
        cross_model_negs = ["auto steer", "tractor", "gps", "rtk", "roomba", "dyson", "roborock"]
        landing_req = (
            "直接导流至官网 S100 Pro M/R B2B 留资产品页（禁用 YouTube 跳转链接），首屏突出商超/仓储面积清扫效率与 ROI 测算表单。"
        )
        conv_req = "仅保留唯一去重表单提交（Lead_Form_Submit_GTM · ONE_PER_CLICK）为 Primary，确认与农机账号彻底隔离。"
        bidding_mode = f"Maximize Clicks + CPC 上限 ${min(4.5, max_cpc_cap):.1f}（历史 Search CPL $33 显著优于 PMax $330）"
    else:
        daily_budget = "$30–$50 / 天（冷启动验证盘）"
        target_cpl = "$35–$60"
        hard_cap_cpl = "$100"
        cross_model_negs = ["free", "crack", "stl", "printing", "download", "apk"]
        landing_req = "首屏直接对齐 3D AI 建模/CAD 导出痛点与免费试用/B2B 咨询表单，减少跳转流失。"
        conv_req = "以真实注册激活或 B2B 表单提交（ONE_PER_CLICK）为唯一 Primary 主转化。"
        bidding_mode = f"Maximize Clicks + CPC 上限 ${max_cpc_cap:.1f}，积累 30+ 真实转化后再切 Maximize Conversions"

    return {
        "daily_budget": daily_budget,
        "budget_split": [
            {"bucket": f"Tier 1 非品牌精准场景拉新 ({', '.join(tier1[:3])})", "share": "75%", "goal": "获取高意图增量新客，严禁混入品牌词"},
            {"bucket": "Brand 本品品牌词低价防守", "share": "15%", "goal": "低 CPC 守住官网第一入口，防竞品/经销商截流"},
            {"bucket": f"Tier 2 本土母语测试 ({', '.join(tier2[:3])})", "share": "10%", "goal": "小预算验证 DE/JP/CA/GB 本地化转化率"},
        ],
        "target_cpl": target_cpl,
        "hard_cap_cpl": hard_cap_cpl,
        "max_cpc_cap": max_cpc_cap,
        "bidding_mode": bidding_mode,
        "landing_req": landing_req,
        "conv_req": conv_req,
        "campaigns": [
            {
                "name": f"Search-NonBrand · {', '.join(tier1[:2])}",
                "role": "主力拉新（75% 预算）",
                "match": "[Exact] 精确 + 严格控制的 \"Phrase\"",
                "bidding": bidding_mode,
                "negatives": f"必须排除本品品牌词 + 兄弟型号词 ({', '.join(cross_model_negs[:6])}) + {len(rules)} 条全局否词",
                "seed_count": f"主投 {len(high_fit_kws)} 词 · 测试 {len(med_fit_kws)} 词",
            },
            {
                "name": f"Search-Brand · {', '.join(tier1[:2])}",
                "role": "品牌防守（15% 预算）",
                "match": "仅 [Exact] 精确匹配（严禁 Broad / AI_MAX）",
                "bidding": "Manual CPC 或 Maximize Clicks（上限 $1.5–$3.0）",
                "negatives": "仅排除 free / crack / job / pdf / login 等售后与求职词",
                "seed_count": "独立承接品牌搜索，附带 Sitelinks 分流各型号",
            },
            {
                "name": f"Search-Tier2-Local · {', '.join(tier2[:3])}",
                "role": "次优市场验证（10% 预算）",
                "match": "[Exact] 母语核心词（禁用机器自动翻译扩词）",
                "bidding": f"Maximize Clicks + CPC 上限 ${max(1.8, round(max_cpc_cap * 0.8, 1)):.1f}",
                "negatives": "同步全局否词 + 本品品牌词 + 非本国语言词",
                "seed_count": "单国单系列独立核算，达标后切入主力预算",
            },
        ],
        "checklist": [
            {"item": "转化目标校验", "detail": conv_req},
            {"item": "落地页与留资承接", "detail": landing_req},
            {"item": "系列三层硬隔离", "detail": f"拉新系列必须把品牌词与 {', '.join(cross_model_negs[:5])} 加为否定词，消灭内部互抢与跨型号错位"},
            {"item": "全局否定防线前置", "detail": f"开投第 1 天挂载 {len(rules)} 条否定规则（屏蔽 free/app/kostenlos/無料/二手等），防止 $12+ 废词误点"},
        ],
        "cross_model_negs": cross_model_negs,
    }
