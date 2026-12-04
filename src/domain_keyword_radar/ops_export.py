"""Operational Google Ads Launch CSV Pack Exporter.

Produces Excel-friendly (UTF-8-SIG) operational CSV packs modeled on senior SEM
launch workflows:
  1. 01_策略总览.csv         — Market, budget split (Brand 35% / Product 65%), caveats & Odoo context
  2. 02_上线执行词表.csv     — Ad Group (Brand/Product), Match Type, P1/P2, Keep/Add/Watch,
                               dual-track history (Search Terms + Keywords), Google Planner vol/CPC, Rationale
  3. 03_排除项与否词表.csv   — Stratified exclusions (Tracker/Drone/Used/Competitors/Cross-Model/Broad)
  4. 04_历史搜索字词明细.csv — Account search_term_view with campaign & ad group attribution
  5. 05_历史关键词明细.csv   — Account keyword_view with historical match type & status
"""

from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from typing import Any

from .pools import DomainPool

COUNTRY_LABELS: dict[str, str] = {
    "us": "美国 (United States)",
    "ca": "加拿大 (Canada)",
    "au": "澳大利亚 (Australia)",
    "de": "德国 (Germany)",
    "fr": "法国 (France)",
    "pl": "波兰 (Poland)",
    "es": "西班牙 (Spain)",
    "gb": "英国 (United Kingdom)",
    "at": "奥地利 (Austria)",
    "be": "比利时 (Belgium)",
    "jp": "日本 (Japan)",
}

MATCH_TYPE_CN: dict[str, str] = {
    "EXACT": "完全匹配",
    "PHRASE": "词组匹配",
    "BROAD": "广泛匹配",
}

STATUS_CN: dict[str, str] = {
    "ENABLED": "有效",
    "PAUSED": "已暂停",
    "REMOVED": "已移除",
}

COMPETITOR_BRAND_TOKENS = (
    "trimble",
    "john deere",
    "jd ",
    "ag leader",
    "agleader",
    "raven",
    "teejet",
    "topcon",
    "chcnav",
    "fieldbee",
    "field bee",
    "outback",
    "wheelman",
    "new holland",
    "case ih",
    "kubota",
    "massey ferguson",
    "fendt",
    "xag",
    "moba",
    "fjd",
    "fjdynamics",
    "fj dynamics",
    "agras",
)

BAD_INTENT_TOKENS = (
    "tracker",
    "tracking",
    "drone",
    "sprayer",
    "for sale near me",
    "used tractor",
    "tractor for sale",
    "app",
    "iphone",
    "android",
    "manual",
    "pdf",
    "jobs",
    "salary",
    "poultry",
    "farm vehicles",
    "lawn mower",
    "robotic mower",
    "blix",
    "nimbo",
    "alva",
    "thor",
    "how does",
    "what is",
    "free ",
    "software",
    "farm management",
    "record keeping",
    "fms",
    "agworks",
    " ltd",
    "agriculture technology",
    "farming technology",
)

HARDWARE_RELEVANCE_TOKENS = (
    "steer",
    "autosteer",
    "guidance",
    "gps",
    "rtk",
    "autopilot",
    "lenksystem",
    "autoguidage",
    "nawigacja",
    "prowadzenia",
    "autoguiado",
)

GEO_TOKEN_BY_GL: dict[str, tuple[str, ...]] = {
    "us": ("usa", "united states", "america"),
    "ca": ("canada", "canadian", "alberta", "saskatchewan", "ontario"),
    "au": ("australia", "australian"),
    "de": ("germany", "deutschland", "lenksystem", "traktor", "nachrüsten", "preis"),
    "fr": ("france", "autoguidage", "tracteur", "agricole", "prix", "avis"),
    "pl": ("poland", "polska", "nawigacja", "ciągnika", "rolnicza"),
    "es": ("spain", "mexico", "autoguiado", "tractores", "agricola", "precio", "para"),
    "gb": ("uk", "ireland", "britain"),
}

FOREIGN_ONLY_TOKENS_FOR_EN = (
    "lenksystem",
    "nawigacja",
    "autoguiado",
    "autoguidage",
    "guidage",
    "tractores",
    "traktora",
    "rolniczy",
    "polska",
    "uydu",
    "para ",
    "preis",
    "prezzo",
    "fiyat",
    "suomi",
    "avis",
    "erfahrungen",
    "india",
    "ireland",
    "mexico",
)


def _passes_geo_language_gate(norm: str, target_gl: str) -> bool:
    """Block obvious foreign-country or foreign-language terms from leaking into target_gl."""
    gl = target_gl.lower()
    if gl in ("us", "ca", "au", "gb"):
        if not re.match(r"^[a-z0-9\s\-&\.]+$", norm):
            return False
        if any(tok in norm for tok in FOREIGN_ONLY_TOKENS_FOR_EN):
            return False
    # Exclude explicit mentions of OTHER countries
    for other_gl, toks in GEO_TOKEN_BY_GL.items():
        if other_gl == gl:
            continue
        # Only check explicit country names (first 2-3 tokens)
        country_names = [t for t in toks if t in ("usa", "canada", "australia", "germany", "france", "poland", "spain", "mexico", "ireland", "india", "uk")]
        if any(re.search(rf"\b{re.escape(cn)}\b", norm) for cn in country_names):
            return False
    return True


def _as_dict(val: Any) -> dict[str, Any]:
    if isinstance(val, dict):
        return val
    if isinstance(val, str) and val.strip():
        try:
            parsed = json.loads(val)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}
    return {}


def _norm_kw(text: str) -> str:
    return " ".join((text or "").strip().lower().split())


def _safe_slug(text: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", (text or "product").strip()).strip("_").lower()
    return slug or "product"


def _write_csv(path: Path, headers: list[str], rows: list[list[Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(headers)
        writer.writerows(rows)


def _fmt_match_types(types: list[str]) -> str:
    if not types:
        return "无直接关键词记录"
    mapped = [MATCH_TYPE_CN.get(t.upper(), t) for t in types if t and t != "UNSPECIFIED"]
    return "; ".join(dict.fromkeys(mapped)) or "无直接关键词记录"


def _fmt_statuses(statuses: list[str]) -> str:
    if not statuses:
        return "未知"
    mapped = [STATUS_CN.get(s.upper(), s) for s in statuses if s and s != "UNSPECIFIED"]
    return "; ".join(dict.fromkeys(mapped)) or "未知"


def _is_brand_keyword(norm: str, brand_tokens: list[str]) -> bool:
    return any(tok in norm for tok in brand_tokens if tok)


def _is_model_keyword(norm: str) -> bool:
    return bool(re.search(r"\b(f100|f100c|f200|rts|max|at2|s100)\b", norm))


def _contains_any(norm: str, tokens: tuple[str, ...]) -> bool:
    for t in tokens:
        if t in norm:
            return True
    return False


def _recommend_row(
    kw_text: str,
    gl: str,
    brand_tokens: list[str],
    st_rec: dict[str, Any] | None,
    kw_rec: dict[str, Any] | None,
    planner_vol: int | None,
    low_cpc_usd: float | None,
    high_cpc_usd: float | None,
    comp_idx: int | None,
    source_label: str,
) -> dict[str, Any]:
    norm = _norm_kw(kw_text)
    is_brand = _is_brand_keyword(norm, brand_tokens)
    is_model = _is_model_keyword(norm)
    ad_group = "Brand" if is_brand else "Product"

    st_clicks = int(st_rec.get("clicks", 0)) if st_rec else 0
    st_impr = int(st_rec.get("impressions", 0)) if st_rec else 0
    st_cost = float(st_rec.get("cost_usd", 0.0)) if st_rec else 0.0
    st_conv = float(st_rec.get("conversions", 0.0)) if st_rec else 0.0

    kw_clicks = int(kw_rec.get("clicks", 0)) if kw_rec else 0
    kw_impr = int(kw_rec.get("impressions", 0)) if kw_rec else 0
    kw_cost = float(kw_rec.get("cost_usd", 0.0)) if kw_rec else 0.0
    kw_conv = float(kw_rec.get("conversions", 0.0)) if kw_rec else 0.0
    hist_mt_raw = list(kw_rec.get("match_types", [])) if kw_rec else []
    hist_mt_str = _fmt_match_types(hist_mt_raw)

    total_conv = st_conv + kw_conv
    total_clicks = st_clicks + kw_clicks
    vol = int(planner_vol) if planner_vol is not None else 0

    # Action: 保留 / 新增 / 观察
    if total_conv > 0 or kw_clicks >= 5 or (is_brand and total_clicks >= 2):
        action = "保留"
    elif total_clicks > 0 and total_conv == 0 and (st_cost + kw_cost) >= 8.0:
        action = "观察"
    else:
        action = "新增"

    # Match Type: never recommend BROAD
    if is_model or "price" in norm or "preis" in norm or "prix" in norm or "precio" in norm:
        rec_match = "完全匹配"
    elif action == "保留" and "PHRASE" in hist_mt_raw:
        rec_match = "词组匹配"
    elif action == "保留" and "EXACT" in hist_mt_raw:
        rec_match = "完全匹配"
    elif is_brand and len(norm.split()) <= 2:
        rec_match = "词组匹配"
    elif action == "新增":
        rec_match = "完全匹配" if (vol < 50 or len(norm.split()) >= 4) else "词组匹配"
    else:
        rec_match = "完全匹配"

    # Priority: P1 vs P2
    if total_conv >= 1.0 or (is_brand and (is_model or total_clicks >= 5)) or vol >= 40:
        priority = "P1"
    else:
        priority = "P2"

    # Rationale (clear, auditable one-liner)
    parts: list[str] = []
    if is_brand and is_model:
        parts.append("具体型号品牌词，意图明确，完全匹配低成本精准拦截")
    elif is_brand:
        parts.append("核心品牌词")
    else:
        parts.append("高相关农机自动转向产品词")

    if kw_clicks > 0 or kw_conv > 0:
        parts.append(f"历史关键词 {kw_clicks}点击/{kw_impr}展示/{kw_conv:g}转化")
    if st_clicks > 0 or st_conv > 0:
        parts.append(f"历史搜索词 {st_clicks}点击/{st_impr}展示/{st_conv:g}转化")
    if vol > 0:
        cpc_str = f"，高位CPC ${high_cpc_usd:.2f}" if high_cpc_usd else ""
        parts.append(f"Google Planner({gl.upper()}) 月搜 {vol}{cpc_str}")
    else:
        parts.append(f"Google Planner({gl.upper()}) 当前未录得独立月搜量，小预算精准观察")

    return {
        "ad_group": ad_group,
        "keyword": kw_text,
        "rec_match": rec_match,
        "priority": priority,
        "action": action,
        "st_clicks": st_clicks,
        "st_impr": st_impr,
        "st_cost": round(st_cost, 2),
        "st_conv": round(st_conv, 2),
        "kw_clicks": kw_clicks,
        "kw_impr": kw_impr,
        "kw_cost": round(kw_cost, 2),
        "kw_conv": round(kw_conv, 2),
        "hist_mt": hist_mt_str,
        "planner_vol": planner_vol if planner_vol is not None else "",
        "low_cpc": f"{low_cpc_usd:.2f}" if low_cpc_usd is not None else "",
        "high_cpc": f"{high_cpc_usd:.2f}" if high_cpc_usd is not None else "",
        "comp_idx": comp_idx if comp_idx is not None else "",
        "source": source_label,
        "rationale": "；".join(parts) + "。",
        "_sort_key": (
            0 if ad_group == "Brand" else 1,
            0 if priority == "P1" else 1,
            -total_conv,
            -vol,
            -total_clicks,
        ),
    }


def export_ops_csv_pack(
    pool: DomainPool,
    out_dir: str | Path,
    gl: str = "ca",
    daily_budget_usd: float = 20.0,
    max_keywords: int = 40,
) -> dict[str, Any]:
    """Export a 5-file colleague-style operational CSV launch pack for a product + country."""
    norm_gl = gl.strip().lower() or "us"
    product_name = str(pool.get_meta("product_name") or "Product")
    product_url = str(pool.get_meta("product_url") or "")
    ctx = _as_dict(pool.get_meta("business_context"))
    dual_hist = _as_dict(pool.get_meta("ops_dual_history"))
    odoo = _as_dict(pool.get_meta("odoo_crm_summary"))

    brand_tokens = [str(t).lower() for t in (ctx.get("brand_tokens") or ["sveaverken", "svea"])]
    cross_model_negs = [str(t).lower() for t in (ctx.get("cross_model_negs") or [])]

    # Index dual-track history by normalized text
    st_index: dict[str, dict[str, Any]] = {}
    for row in dual_hist.get("search_terms") or []:
        n = _norm_kw(row.get("norm") or row.get("search_term") or "")
        if n:
            st_index[n] = row

    kw_index: dict[str, dict[str, Any]] = {}
    for row in dual_hist.get("keywords") or []:
        n = _norm_kw(row.get("norm") or row.get("keyword") or "")
        if n:
            kw_index[n] = row

    # Gather candidate keywords for target gl (seeds + planner + converting historical terms)
    pool_kws = pool.list_keywords()
    neg_rules = pool.list_negative_rules()
    neg_patterns = [r["pattern"].lower() for r in neg_rules if r.get("pattern")]

    candidates: dict[str, dict[str, Any]] = {}
    for k in pool_kws:
        k_gl = (k.get("gl") or "").lower()
        if k_gl != norm_gl:
            continue
        if k.get("state") == "REJECTED":
            continue
        kw_text = str(k.get("keyword_raw") or k.get("keyword_norm") or "").strip()
        norm = _norm_kw(kw_text)
        if not norm:
            continue
        if _contains_any(norm, BAD_INTENT_TOKENS) or _contains_any(norm, COMPETITOR_BRAND_TOKENS):
            continue
        if any(p in norm for p in cross_model_negs):
            continue
        vol = k.get("search_volume")
        low_cpc = (k["low_cpc_micros"] / 1_000_000.0) if k.get("low_cpc_micros") else None
        high_cpc = (k["cpc_micros"] / 1_000_000.0) if k.get("cpc_micros") else None
        comp_idx = k.get("competition_index")
        src = "Google Ads Planner" if vol is not None else (k.get("source_type") or "Launch Seed")
        candidates[norm] = {
            "text": kw_text,
            "vol": vol,
            "low_cpc": low_cpc,
            "high_cpc": high_cpc,
            "comp_idx": comp_idx,
            "source": src,
        }

    # Also pull proven converting / high-intent brand & product terms from dual_hist if clean
    for norm, rec in list(kw_index.items()) + list(st_index.items()):
        if norm in candidates:
            continue
        clicks = int(rec.get("clicks", 0))
        conv = float(rec.get("conversions", 0.0))
        if conv <= 0 and clicks < 3:
            continue
        if _contains_any(norm, BAD_INTENT_TOKENS) or _contains_any(norm, COMPETITOR_BRAND_TOKENS):
            continue
        if any(p in norm for p in cross_model_negs) or any(p in norm for p in neg_patterns):
            continue
        if not _passes_geo_language_gate(norm, norm_gl):
            continue
        is_brand_term = _is_brand_keyword(norm, brand_tokens)
        if not is_brand_term and not _contains_any(norm, HARDWARE_RELEVANCE_TOKENS):
            continue
        candidates[norm] = {
            "text": rec.get("keyword") or rec.get("search_term") or norm,
            "vol": None,
            "low_cpc": None,
            "high_cpc": None,
            "comp_idx": None,
            "source": "历史账户实测词",
        }

    rec_rows = [
        _recommend_row(
            kw_text=c["text"],
            gl=norm_gl,
            brand_tokens=brand_tokens,
            st_rec=st_index.get(norm),
            kw_rec=kw_index.get(norm),
            planner_vol=c["vol"],
            low_cpc_usd=c["low_cpc"],
            high_cpc_usd=c["high_cpc"],
            comp_idx=c["comp_idx"],
            source_label=c["source"],
        )
        for norm, c in candidates.items()
    ]
    rec_rows.sort(key=lambda r: r["_sort_key"])
    brand_cap = max(8, min(12, max_keywords // 3))
    prod_cap = max(1, max_keywords - brand_cap)
    brand_rows = [r for r in rec_rows if r["ad_group"] == "Brand"][:brand_cap]
    prod_rows = [r for r in rec_rows if r["ad_group"] == "Product"][:prod_cap]
    rec_rows = brand_rows + prod_rows

    # Output directory
    pack_dir = Path(out_dir) / f"{_safe_slug(product_name)}_{norm_gl}"
    pack_dir.mkdir(parents=True, exist_ok=True)

    # 1. 策略总览 CSV
    brand_budget = round(daily_budget_usd * 0.35, 2)
    prod_budget = round(daily_budget_usd - brand_budget, 2)
    odoo_note = (
        f"Q4 非FB线索 {odoo.get('google_leads', 0) + odoo.get('website_leads', 0) + odoo.get('ai_assistant_leads', 0)} 条"
        f"（Google {odoo.get('google_leads', 0)} / 官网 {odoo.get('website_leads', 0)}），"
        f"商机 {odoo.get('opps_total', 0)} 个，跟进率 {odoo.get('follow_up_rate', 0)}%"
        if odoo
        else "未同步 Odoo 数据"
    )
    strategy_rows = [
        ["产品名称", product_name],
        ["产品落地页", product_url],
        ["目标市场", COUNTRY_LABELS.get(norm_gl, norm_gl.upper())],
        ["绑定投放账号", f"{ctx.get('account_id', 'N/A')} ({ctx.get('account_label', '')})"],
        ["账户历史数据时间范围", dual_hist.get("date_range", "过去 365 天（以实时 API 为准）")],
        ["外部需求数据源", f"Google Ads Keyword Planner API（{norm_gl.upper()} 官方实时库）"],
        ["CRM 闭环佐证（Odoo Q4）", odoo_note],
        ["预算假设", f"按 USD {daily_budget_usd:g}/天 制定；如为总预算而非日预算，需重做结构"],
        ["广告组结构", "Brand（品牌词）+ Product（产品词）"],
        ["建议初始预算拆分", f"Brand USD {brand_budget:g}/天（35%）；Product USD {prod_budget:g}/天（65%）"],
        ["预算分配逻辑", "品牌词具备明确历史转化与防御价值，保留约35%；产品词承担新增需求探索，占约65%，上线7天后按实际搜索量与CPL动态微调。"],
        ["关键词与匹配策略", "仅保留高相关农业自动转向/GPS拖拉机导航词；历史已验证转化词保留原精确/词组匹配；新增词与具体型号词采用完全匹配或词组匹配，严禁新开广泛匹配（BROAD）。"],
        ["重要数据口径限制", "Google Ads 历史搜索字词（search_term_view）与历史关键词（keyword_view）按账号维度聚合，含多地区/多系列数据，不直接作为单一国家转化结论；单国需求以 Keyword Planner 分国实时数据为准。"],
        ["跨型号隔离与排除原则", "严禁与其他型号（F200/F200 Max/F100C RTS）互抢大词；排除 GPS tracker/tracking、drone/sprayer、整机购买（for sale/used）、竞品品牌词及广泛匹配。"],
    ]
    f_strategy = pack_dir / f"01_策略总览_{norm_gl.upper()}.csv"
    _write_csv(f_strategy, ["项目", "说明"], strategy_rows)

    # 2. 上线执行词表 CSV (20 columns matching senior SEM template)
    exec_headers = [
        "广告组",
        "关键词",
        "推荐匹配类型",
        "优先级",
        "处理",
        "历史搜索字词点击",
        "历史搜索字词展示",
        "历史搜索字词花费USD",
        "历史搜索字词转化",
        "历史关键词点击",
        "历史关键词展示",
        "历史关键词花费USD",
        "历史关键词转化",
        "历史匹配类型",
        f"Google({norm_gl.upper()})月搜索量",
        "低位CPC(USD)",
        "高位CPC(USD)",
        "竞争指数(0-100)",
        "数据来源",
        "入选逻辑",
    ]
    exec_rows = [
        [
            r["ad_group"],
            r["keyword"],
            r["rec_match"],
            r["priority"],
            r["action"],
            r["st_clicks"],
            r["st_impr"],
            r["st_cost"],
            r["st_conv"],
            r["kw_clicks"],
            r["kw_impr"],
            r["kw_cost"],
            r["kw_conv"],
            r["hist_mt"],
            r["planner_vol"],
            r["low_cpc"],
            r["high_cpc"],
            r["comp_idx"],
            r["source"],
            r["rationale"],
        ]
        for r in rec_rows
    ]
    f_exec = pack_dir / f"02_上线执行词表_{norm_gl.upper()}.csv"
    _write_csv(f_exec, exec_headers, exec_rows)

    # 3. 排除项与否词表 CSV
    excl_rows: list[list[str]] = [
        ["tractor tracker / gps tracker for tractor / farm equipment tracking", "通用否词 (词组)", "资产定位/追踪意图，不等同于自动转向控制；历史曾产生点击但不作为核心产品词"],
        ["agriculture drones / drone sprayer / agras", "通用否词 (词组)", "无人机/喷洒设备意图，与拖拉机自动转向系统不一致"],
        ["tractor for sale / used tractor / tractor price", "通用否词 (词组)", "整机购买或二手农机意图，不是自动转向改装采购"],
        ["Trimble / John Deere / Ag Leader / Raven / TeeJet / CHCNAV / FieldBee / Topcon", "竞品词排除 (词组)", "竞品品牌流量，冷启动阶段先集中自有品牌与通用产品需求，不做竞品词消耗"],
        ["broad match（广泛匹配）", "投放规则禁止", f"当前日预算 USD {daily_budget_usd:g}/天 下严禁新开广泛匹配，避免流量发散与高价垃圾点击"],
        ["free tractor gps app / iphone / android / manual / pdf", "弱意图排除 (词组)", "免费 App 或售后说明书下载意图，无硬件采购转化价值"],
    ]
    for nr in neg_rules:
        excl_rows.append([
            nr.get("pattern", ""),
            nr.get("rule_code", "NEG_RULE"),
            nr.get("reason", "系统规则拦截"),
        ])
    f_neg = pack_dir / f"03_排除项与否词表_{norm_gl.upper()}.csv"
    _write_csv(f_neg, ["排除项", "否词分类", "原因"], excl_rows)

    # 4. 历史搜索字词明细 CSV
    st_headers = ["norm", "搜索字词", "点击", "展示", "花费USD", "转化", "涉及广告系列", "涉及广告组"]
    st_csv_rows = [
        [
            r.get("norm", ""),
            r.get("search_term", ""),
            r.get("clicks", 0),
            r.get("impressions", 0),
            r.get("cost_usd", 0.0),
            r.get("conversions", 0.0),
            "; ".join(r.get("campaigns") or []),
            "; ".join(r.get("ad_groups") or []),
        ]
        for r in (dual_hist.get("search_terms") or [])
    ]
    f_st = pack_dir / f"04_历史搜索字词明细_{norm_gl.upper()}.csv"
    _write_csv(f_st, st_headers, st_csv_rows)

    # 5. 历史关键词明细 CSV
    kw_headers = ["标准化关键词", "历史匹配类型", "点击", "展示", "花费USD", "转化", "关键词状态", "涉及广告系列"]
    kw_csv_rows = [
        [
            r.get("norm", ""),
            _fmt_match_types(r.get("match_types") or []),
            r.get("clicks", 0),
            r.get("impressions", 0),
            r.get("cost_usd", 0.0),
            r.get("conversions", 0.0),
            _fmt_statuses(r.get("statuses") or []),
            "; ".join(r.get("campaigns") or []),
        ]
        for r in (dual_hist.get("keywords") or [])
    ]
    f_kw = pack_dir / f"05_历史关键词明细_{norm_gl.upper()}.csv"
    _write_csv(f_kw, kw_headers, kw_csv_rows)

    return {
        "product": product_name,
        "gl": norm_gl,
        "pack_dir": str(pack_dir),
        "exec_keyword_count": len(exec_rows),
        "brand_count": sum(1 for r in rec_rows if r["ad_group"] == "Brand"),
        "product_count": sum(1 for r in rec_rows if r["ad_group"] == "Product"),
        "history_search_terms": len(st_csv_rows),
        "history_keywords": len(kw_csv_rows),
        "files": [str(f_strategy), str(f_exec), str(f_neg), str(f_st), str(f_kw)],
    }
