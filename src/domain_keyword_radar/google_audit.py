"""Google Ads Account Health Auditor, Business Context Binding & Linked Decision Engine."""

from __future__ import annotations

import dataclasses
import datetime
from collections import defaultdict
from typing import Any, Callable

from .google_ads import GoogleAdsConfig, GoogleAdsKeywordClient
from .pools import DomainPool


def _safe_div(num: float, den: float) -> float:
    return round(num / den, 2) if den > 0 else 0.0


def get_default_business_context(product_name: str) -> dict[str, Any]:
    """Infer sensible default business context & Google Ads account binding for known products."""
    low = (product_name or "").lower()
    if "f200" in low and "max" in low:
        return {
            "account_id": "5681622427",
            "account_label": "FJ-Click-Sveaverken-四代 (农机主力)",
            "launch_stage": "cold_start",
            "launch_stage_label": "新品上线 · 高配旗舰定位",
            "conversion_mode": "b2b_lead",
            "conversion_mode_label": "B2B 官网表单留资 (Lead_Form_Submit_GTM)",
            "traffic_strategy": "strict_isolation",
            "traffic_strategy_label": "大屏/ISOBUS 高端词专攻（与 F200 通用大词硬隔离）",
            "monthly_google_budget": "$1,500 / 月（约 $50/天 · Google Search 独立盘）",
            "target_cpl": "$15–$28",
            "hard_cap_cpl": "$50",
            "cross_model_negs": ["f100", "f100c", "rts", "blix", "thor", "s100", "fms", "poultry", "used", "for sale", "john deere for sale"],
            "brand_tokens": ["sveaverken", "svea"],
            "note": "F200 Max 专攻 12.1 寸大屏/ISOBUS/高配改装词，严禁与 F200 抢同一批通用大词，严禁开 BROAD 防 $35 天价词。",
        }
    if "f200" in low:
        return {
            "account_id": "5681622427",
            "account_label": "FJ-Click-Sveaverken-四代 (农机主力)",
            "launch_stage": "scaling",
            "launch_stage_label": "主力走量款 · Q4 精准 Search 放量",
            "conversion_mode": "b2b_lead",
            "conversion_mode_label": "B2B 官网表单留资 (Lead_Form_Submit_GTM)",
            "traffic_strategy": "strict_isolation",
            "traffic_strategy_label": "主力通用自动转向大词唯一承接系列（严禁 BROAD）",
            "monthly_google_budget": "$2,400 / 月（约 $80/天 · Google Search 主力盘）",
            "target_cpl": "$12–$22",
            "hard_cap_cpl": "$45",
            "cross_model_negs": ["f200 max", "f100c", "rts", "blix", "thor", "s100", "fms", "poultry", "farm vehicles", "used"],
            "brand_tokens": ["sveaverken", "svea"],
            "note": "F200 唯一承接「拖拉机自动转向/GPS 导航」核心大词，单国单系列严格隔离 Brand 与 Product，杜绝前期 42 词互抢。",
        }
    if "f100c" in low or "rts" in low:
        return {
            "account_id": "5681622427",
            "account_label": "FJ-Click-Sveaverken-四代 (农机主力)",
            "launch_stage": "cold_start",
            "launch_stage_label": "新品上线 · 无网/无基站蓝海痛点",
            "conversion_mode": "b2b_lead",
            "conversion_mode_label": "B2B 官网表单留资 (Lead_Form_Submit_GTM)",
            "traffic_strategy": "strict_isolation",
            "traffic_strategy_label": "无网络/无基站/一体机痛点词专攻（与 F200 硬隔离）",
            "monthly_google_budget": "$1,200 / 月（约 $40/天 · 蓝海痛点测试盘）",
            "target_cpl": "$15–$28",
            "hard_cap_cpl": "$50",
            "cross_model_negs": ["f200", "f200 max", "blix", "thor", "s100", "fms", "poultry", "used", "for sale"],
            "brand_tokens": ["sveaverken", "svea"],
            "note": "F100C RTS 专打「无网络/无基站/偏远农田/免订阅星基差分/一体机快装」差异化痛点词，避免与 F200 内部抬价。",
        }
    if "c1" in low:
        return {
            "account_id": "3699224299",
            "account_label": "store.fjdtrion (测绘独立站)",
            "launch_stage": "cold_start",
            "launch_stage_label": "新品冷启动期",
            "conversion_mode": "dual_channel",
            "conversion_mode_label": "Shopify 直购 + B2B 留资双通道",
            "traffic_strategy": "strict_isolation",
            "traffic_strategy_label": "精准场景拉新（与兄弟型号隔离）",
            "monthly_google_budget": "$1,500 / 月（约 $50/天）",
            "target_cpl": "$45–$75",
            "hard_cap_cpl": "$120",
            "cross_model_negs": ["v4e", "v4e go", "p1", "p2", "s1", "s2", "t1", "x1", "eg10"],
            "brand_tokens": ["fjd", "trion"],
            "note": "新品冷启动阶段允许使用单次前置微转化（Begin Checkout · ONE_PER_CLICK）辅助起量，但须同步开启 Purchase 与 B2B 报价表单主转化。",
        }
    if "v4e" in low or "go" in low:
        return {
            "account_id": "3699224299",
            "account_label": "store.fjdtrion (测绘独立站)",
            "launch_stage": "scaling",
            "launch_stage_label": "新品放量优化期 (Q4 主力)",
            "conversion_mode": "shopify_dtc",
            "conversion_mode_label": "Shopify 商城直购（建议补 B2B 表单）",
            "traffic_strategy": "new_product_diversion",
            "traffic_strategy_label": "新品引流期（允许 Brand 系列承接全系引流）",
            "monthly_google_budget": "$2,000 / 月（约 $65/天）",
            "target_cpl": "$55–$80",
            "hard_cap_cpl": "$110",
            "cross_model_negs": ["p1", "p2", "c1", "s1", "s2", "t1", "x1", "eg10"],
            "brand_tokens": ["fjd", "trion"],
            "note": "V4e Go 新品期允许通过 Brand 系列承接部分泛品牌/兄弟词引流，但须关停 Product 系列残留品牌组并设 CPC 上限。",
        }
    if "s100" in low or "sveabot" in low or "clean" in low:
        return {
            "account_id": "3689881019",
            "account_label": "SVEAVERKEN-SVEABOT (商用清洁)",
            "launch_stage": "paused_relaunch",
            "launch_stage_label": "Q4 已暂停 · 待按 Search 重启",
            "conversion_mode": "b2b_lead",
            "conversion_mode_label": "B2B 官网表单留资",
            "traffic_strategy": "strict_isolation",
            "traffic_strategy_label": "精准 Search 优先（暂缓裸跑 PMax）",
            "monthly_google_budget": "$1,200 / 月（约 $40/天）",
            "target_cpl": "$30–$45",
            "hard_cap_cpl": "$80",
            "cross_model_negs": ["auto steer", "tractor", "gps", "rtk", "roomba", "dyson", "roborock"],
            "brand_tokens": ["svea", "sveabot", "sveaverken"],
            "note": "历史实测美国 Search CPL $33 远优于 PMax $330（10 倍差距），重启时必须聚焦精准搜索并账号级否掉农机词与家用扫地机词。",
        }
    if "creative" in low or "portal" in low:
        return {
            "account_id": "",
            "account_label": "暂未绑定 Google Ads 账号（待开户/指定）",
            "launch_stage": "cold_start",
            "launch_stage_label": "新品冷启动（待绑定账号）",
            "conversion_mode": "b2b_lead",
            "conversion_mode_label": "SaaS 注册激活 / B2B 询盘",
            "traffic_strategy": "strict_isolation",
            "traffic_strategy_label": "纯精准场景词验证（屏蔽免费/3D打印）",
            "monthly_google_budget": "$1,000 / 月（约 $35/天）",
            "target_cpl": "$30–$55",
            "hard_cap_cpl": "$90",
            "cross_model_negs": ["free", "crack", "stl", "3d printing", "blender", "download"],
            "brand_tokens": ["fjd", "trion"],
            "note": "SaaS 产品首月以真实注册/导出或 B2B 询盘（ONE_PER_CLICK）为唯一主转化，严禁 Broad 匹配烧免费词。",
        }
    return {
        "account_id": "",
        "account_label": "待绑定 Google Ads 账号",
        "launch_stage": "cold_start",
        "launch_stage_label": "冷启动验证期",
        "conversion_mode": "b2b_lead",
        "conversion_mode_label": "B2B 官网表单留资",
        "traffic_strategy": "strict_isolation",
        "traffic_strategy_label": "精准场景词拉新 + 品牌隔离",
        "monthly_google_budget": "$1,200 / 月（约 $40/天）",
        "target_cpl": "$35–$60",
        "hard_cap_cpl": "$100",
        "cross_model_negs": ["free", "app", "used", "rental", "job"],
        "brand_tokens": ["fjd", "svea"],
        "note": "开投前请通过 set-context 绑定本产品归属的 Google Ads 账号 ID、转化模式与冷启动目标。",
    }


def resolve_business_context(pool: DomainPool, product_name: str) -> dict[str, Any]:
    """Merge pool-stored business_context over product defaults."""
    base = get_default_business_context(product_name)
    stored = pool.get_meta("business_context", {}) or {}
    if isinstance(stored, dict):
        for k, v in stored.items():
            if v is not None and v != "":
                base[k] = v
    return base


def audit_google_ads_account(
    customer_id: str,
    label: str = "",
    gaql_fn: Callable[[str], list[dict[str, Any]]] | None = None,
    client: GoogleAdsKeywordClient | None = None,
    q4_start: str = "2026-10-01",
    end_date: str | None = None,
    lookback_days: int = 365,
) -> dict[str, Any]:
    """Audit a single Google Ads account with focus on current-quarter (Q4) health."""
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
        f"WHERE {between_q4} AND metrics.all_conversions > 0"
    )
    if not ca_perf:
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
        mt_clicks: dict[str, int] = defaultdict(int)
        mt_cost: dict[str, float] = defaultdict(float)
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
            if mt:
                mt_clicks[mt] += cl
                mt_cost[mt] += cs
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
        exact_cpc = _safe_div(mt_cost["EXACT"], mt_clicks["EXACT"]) if mt_clicks["EXACT"] else 0.0
        phrase_cpc = _safe_div(mt_cost["PHRASE"], mt_clicks["PHRASE"]) if mt_clicks["PHRASE"] else 0.0
        return {
            "overlap_count": len(overlaps),
            "top_overlaps": overlaps[:5],
            "high_cpc_count": len(high_cpc_terms),
            "max_cpc": high_cpc_terms[0]["cpc"] if high_cpc_terms else 0.0,
            "top_high_cpc": high_cpc_terms[:5],
            "exact_cpc": exact_cpc,
            "phrase_cpc": phrase_cpc,
            "ai_max_cost": round(ai_max_cost, 2),
            "broad_cost": round(broad_cost, 2),
        }

    st_full = _audit_search_terms(between_full)
    st_q4 = (
        _audit_search_terms(between_q4)
        if q4_stats["cost"] > 0
        else {
            "overlap_count": 0,
            "top_overlaps": [],
            "high_cpc_count": 0,
            "max_cpc": 0.0,
            "top_high_cpc": [],
            "exact_cpc": 0.0,
            "phrase_cpc": 0.0,
            "ai_max_cost": 0.0,
            "broad_cost": 0.0,
        }
    )

    findings: list[str] = []
    actions: list[str] = []
    if shallow_primary_conv > 0:
        note = f"当前季度前置微转化（加购/结账）贡献 {shallow_primary_conv:.0f} 次主转化"
        if many_per_click_primary:
            note += "，且开启了 MANY_PER_CLICK 重复计数"
        if purchase_secondary:
            note += "，真实成交 Purchase 尚未设为 Primary"
        findings.append(note)
        actions.append("冷启动过渡期仅保留单一前置事件且改 ONE_PER_CLICK，同步将 Purchase 与 B2B 表单设为 Primary")

    if st_q4["overlap_count"] > 0:
        findings.append(f"当前季度（Q4）存在 {st_q4['overlap_count']} 个搜索词多系列重叠触发")
        actions.append("在 Brand / Product / 兄弟型号系列间做好否定词隔离，避免高出价拉新系列抢低价品牌词")
    elif st_full["overlap_count"] > 0 and q4_stats["cost"] > 0:
        findings.append(f"Q4 内部抢词已由前期 {st_full['overlap_count']} 词清零")

    if st_q4["high_cpc_count"] > 0:
        findings.append(f"当前季度（Q4）出现 {st_q4['high_cpc_count']} 个 ≥$8 高价点击（最高 ${st_q4['max_cpc']:.2f}）")
        actions.append("为智能出价系列增加 Max CPC 上限，控制单次点击波动")
    elif st_full["high_cpc_count"] > 0 and q4_stats["cost"] > 0:
        findings.append(f"Q4 已清零 ≥$8 天价点击（前期 {st_full['high_cpc_count']} 个）")

    if st_full["ai_max_cost"] > 0 and st_q4["ai_max_cost"] == 0 and q4_stats["cost"] > 0:
        findings.append(f"Q4 已停用 AI_MAX 扩词（前期消耗 ${st_full['ai_max_cost']:.0f}）")

    if q4_stats["cost"] == 0:
        status = "PAUSED"
        findings.append("当前季度（Q4）已暂停投放，无新增消耗")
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
    """Audit active child accounts under the MCC and return structured Q4-focused summary."""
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
    """Persist MCC/account audit report into pool metadata."""
    pool.set_meta("google_audit", audit_report)


def extract_product_account_health(
    google_audit: dict[str, Any] | None,
    business_context: dict[str, Any],
) -> dict[str, Any]:
    """Select ONLY the Google Ads account bound to this product and interpret its Q4 health with business context."""
    target_cid = str(business_context.get("account_id") or "").strip()
    if not target_cid:
        return {
            "bound": False,
            "customer_id": "",
            "label": business_context.get("account_label", "待绑定 Google Ads 账号"),
            "status": "UNBOUND",
            "status_label": "待绑定 Google Ads 账号",
            "audited_at": (google_audit or {}).get("audited_at", ""),
            "q4_start": (google_audit or {}).get("q4_start", "2026-10-01"),
            "q4": {"cost": 0.0, "clicks": 0, "conv": 0.0, "cpc": 0.0, "cpl": None},
            "st_q4": {"overlap_count": 0, "high_cpc_count": 0, "max_cpc": 0.0, "exact_cpc": 0.0, "phrase_cpc": 0.0},
            "context_checks": [
                {
                    "level": "info",
                    "title": "新产品尚未绑定线上 Google Ads 账号",
                    "detail": "可直接按照「Tab 1 最优投放决策」的三层架构与前置否词开户上线，上线后运行 set-context 绑定账号 ID 即可自动监控本季度健康度。",
                }
            ],
        }

    accounts = (google_audit or {}).get("accounts", []) or []
    matched = next((a for a in accounts if str(a.get("customer_id", "")) == target_cid), None)
    if not matched:
        return {
            "bound": True,
            "customer_id": target_cid,
            "label": business_context.get("account_label", target_cid),
            "status": "NO_DATA",
            "status_label": "待拉取本季度体检数据",
            "audited_at": (google_audit or {}).get("audited_at", ""),
            "q4_start": (google_audit or {}).get("q4_start", "2026-10-01"),
            "q4": {"cost": 0.0, "clicks": 0, "conv": 0.0, "cpc": 0.0, "cpl": None},
            "st_q4": {"overlap_count": 0, "high_cpc_count": 0, "max_cpc": 0.0, "exact_cpc": 0.0, "phrase_cpc": 0.0},
            "context_checks": [
                {
                    "level": "info",
                    "title": f"已绑定账号 {target_cid}，尚未同步本季度审计",
                    "detail": "运行 `audit-accounts` 后这里将仅展示本账号当季（Q4）的健康状态。",
                }
            ],
        }

    q4 = matched.get("q4", {})
    st_q4 = matched.get("st_q4", {})
    cflags = matched.get("conversion_flags", {})
    stage = business_context.get("launch_stage", "cold_start")
    traffic_strat = business_context.get("traffic_strategy", "strict_isolation")

    context_checks: list[dict[str, str]] = []
    if q4.get("cost", 0) <= 0:
        status_label = "⏸️ 本季度（Q4）已暂停"
        context_checks.append(
            {
                "level": "info",
                "title": "本季度无新增消耗，历史避坑规则已自动沉淀进重启方案",
                "detail": business_context.get("note", "重启投放前按 Tab 1 最优方案核对匹配方式与否词防线即可。"),
            }
        )
    else:
        # 1. Conversion check interpreted WITH cold-start business context
        if cflags.get("shallow_primary_conv", 0) > 0:
            if stage == "cold_start":
                context_checks.append(
                    {
                        "level": "warn",
                        "title": "冷启动前置转化方向合理，但需修正重复计数并补齐真实成交",
                        "detail": (
                            f"本账号本季度前置微转化（加购/结账）占 {cflags['shallow_primary_conv']:.0f} 次，"
                            "冷启动期用前置信号跑量本身可接受；但需关闭 MANY_PER_CLICK 重复计数（改为 ONE_PER_CLICK），"
                            "并把 Purchase 成交与 B2B 表单设为 Primary。"
                        ),
                    }
                )
            else:
                context_checks.append(
                    {
                        "level": "warn",
                        "title": "已进入 Q4 放量期，建议逐步把考核权重切回真实成交与留资",
                        "detail": (
                            f"本季度已消耗 ${q4['cost']:,.0f}（{q4['clicks']} 点击），前置微转化 {cflags['shallow_primary_conv']:.0f} 次；"
                            "建议停用 Add To Cart 重复计数、仅保留单一 ONE_PER_CLICK 过渡信号并开启 Purchase 主转化。"
                        ),
                    }
                )
        else:
            context_checks.append(
                {
                    "level": "ok",
                    "title": "本季度转化目标配置健康",
                    "detail": f"本季度以真实线索/成交为核心考核（主转化 {q4.get('conv', 0):.1f}，均价 CPL ${q4['cpl']:.1f}）。"
                    if q4.get("cpl")
                    else "本季度转化目标配置干净，无浅层微转化注水。",
                }
            )

        # 2. Overlap check interpreted WITH traffic_strategy
        ov = int(st_q4.get("overlap_count", 0))
        if ov > 0:
            if traffic_strat == "new_product_diversion":
                context_checks.append(
                    {
                        "level": "info",
                        "title": f"Q4 存在 {ov} 个品牌/型号重叠词（新品引流期可接受，建议归口低价 Brand 组）",
                        "detail": "新品起量期借泛品牌词引流属合理取舍，但建议关停 Product 系列内残留的 BRAND 组，统一由 Brand 系列低价承接以降低均价。",
                    }
                )
            else:
                context_checks.append(
                    {
                        "level": "warn",
                        "title": f"Q4 存在 {ov} 个搜索词跨系列互抢（需加互否隔离）",
                        "detail": "当前策略为「严格隔离」，新产品上线时务必在拉新系列中将品牌词及兄弟型号设为否定词，防止高价拉新系列抢低价品牌流量。",
                    }
                )
        else:
            context_checks.append(
                {
                    "level": "ok",
                    "title": "本季度无跨系列内部抢词",
                    "detail": "各广告系列边界清晰，无内部竞价内耗。",
                }
            )

        # 3. High CPC check
        hi = int(st_q4.get("high_cpc_count", 0))
        if hi > 0:
            context_checks.append(
                {
                    "level": "warn",
                    "title": f"Q4 出现 {hi} 个 ≥$8 高价点击（最高 ${st_q4.get('max_cpc', 0):.2f}）",
                    "detail": (
                        f"本季度精确匹配均价仅 ${st_q4.get('exact_cpc', 0):.2f}，建议为智能出价加设 Max CPC 上限，"
                        "避免单次点击失控抬高获客成本。"
                    ),
                }
            )
        else:
            context_checks.append(
                {
                    "level": "ok",
                    "title": "本季度出价控制健康（0 个 ≥$8 异常高价点击）",
                    "detail": f"Q4 平均点击单价 ${q4.get('cpc', 0):.2f}，未出现失控高价点击。",
                }
            )

        warn_cnt = sum(1 for c in context_checks if c["level"] == "warn")
        status_label = "🟢 本季度健康" if warn_cnt == 0 else (f"🟡 本季度运行中（{warn_cnt} 项待调优）")

    return {
        "bound": True,
        "customer_id": target_cid,
        "label": matched.get("label") or business_context.get("account_label", target_cid),
        "status": matched.get("status", "HEALTHY"),
        "status_label": status_label,
        "audited_at": (google_audit or {}).get("audited_at", ""),
        "q4_start": (google_audit or {}).get("q4_start", "2026-10-01"),
        "q4": q4,
        "st_q4": st_q4,
        "conversion_flags": cflags,
        "context_checks": context_checks,
    }


def build_launch_blueprint(
    product_name: str,
    countries: list[dict[str, Any]],
    keywords: list[dict[str, Any]],
    rules: list[dict[str, Any]],
    history_source: dict[str, Any] | None = None,
    hist_total_cost: float = 0.0,
    hist_total_conv: float = 0.0,
    business_context: dict[str, Any] | None = None,
    account_health: dict[str, Any] | None = None,
    hist_waste_terms: list[dict[str, Any]] | None = None,
    hist_win_terms: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build a truly linked Google Ads Launch Blueprint combining Business Context + Q4 Account CPC + Historical Win/Waste + Keyword Pool."""
    ctx = business_context or get_default_business_context(product_name)
    tier1 = [c["gl"].upper() for c in countries if "Tier 1" in str(c.get("tier", ""))] or ["US"]
    tier2 = [c["gl"].upper() for c in countries if "Tier 2" in str(c.get("tier", ""))] or ["CA", "GB", "DE"]

    # Derive Max CPC Cap directly from bound account's Q4 exact/phrase CPC first, falling back to Keyword Planner median
    q4_exact = float(((account_health or {}).get("st_q4") or {}).get("exact_cpc") or 0.0)
    q4_phrase = float(((account_health or {}).get("st_q4") or {}).get("phrase_cpc") or 0.0)
    cpcs = [
        (k.get("cpc_micros") or 0) / 1_000_000.0
        for k in keywords
        if k.get("state") in {"HIGH_FIT", "MEDIUM_FIT"} and (k.get("cpc_micros") or 0) > 0
    ]
    kp_median = sorted(cpcs)[len(cpcs) // 2] if cpcs else 3.2
    if q4_exact > 0:
        max_cpc_cap = round(max(2.0, min(7.5, max(q4_exact * 1.45, q4_phrase * 1.25))), 1)
        cpc_basis = f"基于本账号 Q4 实测 Exact 均价 ${q4_exact:.2f} / Phrase ${q4_phrase:.2f} 推导"
    else:
        max_cpc_cap = round(max(2.0, min(7.5, kp_median * 1.35)), 1)
        cpc_basis = f"基于 Keyword Planner 可投词中位 CPC ${kp_median:.2f} 推导"

    # Cross-link historical waste & winning terms directly into launch decisions
    waste_lookup = {
        str(w["keyword"]).lower(): w
        for w in (hist_waste_terms or [])
        if float(w.get("cost") or 0.0) >= 15.0
    }
    win_lookup = {str(w["keyword"]).lower(): w for w in (hist_win_terms or [])}

    high_fit_kws = [k["keyword_display"] for k in keywords if k.get("state") == "HIGH_FIT"]
    med_fit_kws = [k["keyword_display"] for k in keywords if k.get("state") == "MEDIUM_FIT"]
    flagged_waste_in_pool = [
        f"{kw}（历史烧 ${waste_lookup[kw.lower()]['cost']:.1f} · 0转化）"
        for kw in (high_fit_kws + med_fit_kws)
        if kw.lower() in waste_lookup
    ][:6]
    validated_wins = [
        f"{w['keyword']}（{w['conv']:.0f} 转化 · CPL ${w['cpl']:.1f}）"
        for w in (hist_win_terms or [])[:4]
        if w.get("cpl") is not None
    ]

    cross_model_negs = list(ctx.get("cross_model_negs") or [])
    brand_tokens = list(ctx.get("brand_tokens") or ["fjd", "trion"])
    stage = ctx.get("launch_stage", "cold_start")
    conv_mode = ctx.get("conversion_mode", "b2b_lead")

    if conv_mode == "dual_channel":
        landing_req = "Shopify 商品页保留「加入购物车/立即购买」，首屏并列新增「Book a Demo / Get Quote」B2B 留资按钮，接住未当场刷卡的高意向采购客。"
        conv_req = "冷启动若保留 Begin Checkout 过渡信号，须改为 ONE_PER_CLICK（关 Add To Cart 重复计数），并同步开启 Purchase 成交 + Demo/Quote 表单为 Primary。"
    elif conv_mode == "shopify_dtc":
        landing_req = "商城商品页突出核心交付样例与套餐对比，建议在购买按钮旁补充 B2B 询盘兜底入口以提升整体留资率。"
        conv_req = "将 Purchase（真实付款）设为 Primary，Begin Checkout 改 ONE_PER_CLICK（停用 Add To Cart 重复计数），避免单次点击被重复计为 2–3 个转化。"
    else:
        landing_req = "直接导流至 B2B 官网产品/场景留资页（禁用 YouTube 跳转链接），首屏放置高转化询盘表单与核心参数对比。"
        conv_req = "仅保留唯一去重表单提交（ONE_PER_CLICK）为 Primary 主转化，移除页面浏览/YouTube 互动等干扰事件。"

    bidding_mode = (
        f"冷启动前 14–30 天：Maximize Clicks + Max CPC 封顶 ${max_cpc_cap:.1f}（{cpc_basis}），累积 30+ 真实转化后再切 Maximize Conversions"
        if stage in {"cold_start", "paused_relaunch"}
        else f"放量期：Product 保留 Maximize Conversions + Max CPC 封顶 ${max_cpc_cap:.1f}；Brand 用 Target Spend 封顶 $3.0（{cpc_basis}）"
    )

    # Auto-merge negative keywords from rules + cross-model + historical high-waste non-brand traps
    auto_negatives: list[str] = []
    seen_neg: set[str] = set()
    for item in cross_model_negs + [r["pattern"] for r in rules]:
        s = str(item).strip().lower()
        if s and s not in seen_neg:
            seen_neg.add(s)
            auto_negatives.append(s)
    for w in (hist_waste_terms or [])[:15]:
        kw = str(w.get("keyword") or "").strip().lower()
        cost = float(w.get("cost") or 0.0)
        if kw and cost >= 15.0 and not any(bt in kw for bt in brand_tokens) and kw not in seen_neg:
            seen_neg.add(kw)
            auto_negatives.append(kw)

    return {
        "business_context": ctx,
        "daily_budget": ctx.get("monthly_google_budget", "$1,500 / 月"),
        "budget_split": [
            {"bucket": f"Tier 1 非品牌精准场景拉新 ({', '.join(tier1[:3])})", "share": "75%", "goal": "主攻高意图长尾场景词，避开历史烧钱泛大词"},
            {"bucket": "Brand 本品品牌词低价防守", "share": "15%", "goal": "低 CPC 独立承接品牌搜索（附 Sitelinks 分流型号）"},
            {"bucket": f"Tier 2 本土母语测试 ({', '.join(tier2[:3])})", "share": "10%", "goal": "单国单组小预算验证母语转化率"},
        ],
        "target_cpl": ctx.get("target_cpl", "$45–$75"),
        "hard_cap_cpl": ctx.get("hard_cap_cpl", "$120"),
        "max_cpc_cap": max_cpc_cap,
        "cpc_basis": cpc_basis,
        "bidding_mode": bidding_mode,
        "landing_req": landing_req,
        "conv_req": conv_req,
        "flagged_waste_in_pool": flagged_waste_in_pool,
        "validated_wins": validated_wins,
        "waste_lookup": waste_lookup,
        "win_lookup": win_lookup,
        "auto_negatives": auto_negatives,
        "campaigns": [
            {
                "name": f"Search-NonBrand · {', '.join(tier1[:2])}",
                "role": "主力拉新（75% 预算）",
                "match": "[Exact] 精确 + 严格控制的 \"Phrase\"",
                "bidding": bidding_mode,
                "negatives": f"必否品牌词 ({', '.join(brand_tokens)}) + 兄弟/跨线词 ({', '.join(cross_model_negs[:5])}) + 历史烧钱泛词",
                "seed_count": f"主投 {len(high_fit_kws)} 词 · 测试 {len(med_fit_kws)} 词",
            },
            {
                "name": f"Search-Brand · {', '.join(tier1[:2])}",
                "role": "品牌防守（15% 预算）",
                "match": "仅 [Exact] 精确匹配（严禁 Broad / AI_MAX）",
                "bidding": "Manual CPC 或 Target Spend（封顶 $1.5–$3.0）",
                "negatives": "仅排除 free / crack / job / pdf / login 等售后与求职词",
                "seed_count": "独立承接品牌搜索，按需挂 Sitelinks 导流各型号",
            },
            {
                "name": f"Search-Tier2-Local · {', '.join(tier2[:3])}",
                "role": "次优市场验证（10% 预算）",
                "match": "[Exact] 母语核心词（禁用自动扩词）",
                "bidding": f"Maximize Clicks + 封顶 ${max(1.8, round(max_cpc_cap * 0.8, 1)):.1f}",
                "negatives": "同步全局否词 + 品牌词 + 非本国语言词",
                "seed_count": "单国独立核算，达标后切入主力预算",
            },
        ],
        "checklist": [
            {"item": "转化目标与阶段对齐", "detail": conv_req},
            {"item": "着陆页与留资承接", "detail": landing_req},
            {"item": "系列隔离与防内耗", "detail": ctx.get("note", "")},
            {"item": "历史避坑与全局否词联动", "detail": f"已自动合并 {len(auto_negatives)} 条开投否定词（含规则库 + 兄弟型号 + 同线历史 0 转化高危词）。"},
        ],
        "cross_model_negs": cross_model_negs,
    }
