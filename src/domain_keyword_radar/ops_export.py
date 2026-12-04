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
    "agricision",
    "ontrak",
    "myacuc",
    "glandnav",
    "reichardt",
    "reichhardt",
    "ez steer",
    "hd408",
    "pro 700",
    "agopengps",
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
    "diy",
    "homemade",
    "open source",
    "svea agri",
    "svea verken",
    " ab",
    " global",
    "logo",
    "cheap ",
    "cheapest",
)

TOO_BROAD_EXACT = {
    "ag gps",
    "gps guidance",
    "gps guidance system",
    "gps guidance systems",
    "auto steer",
    "auto steer system",
    "auto steer systems",
    "auto steering",
    "auto steering system",
    "guidance system",
    "guidance systems",
    "tractor gps",
}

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
    "agricola",
    "precio",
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


def _canonical_variant_stem(norm: str) -> str:
    """Collapse plural/hyphen/spacing close variants so one ad group never bloats with duplicates."""
    s = norm.replace("-", " ")
    s = re.sub(r"\bauto\s+steering\b", "autosteer", s)
    s = re.sub(r"\bauto\s+steer\b", "autosteer", s)
    s = re.sub(r"\btractors\b", "tractor", s)
    s = re.sub(r"\bsystems\b", "system", s)
    s = re.sub(r"\bkits\b", "kit", s)
    s = re.sub(r"\bfor\s+farm\s+tractor\b", "for tractor", s)
    tokens = [t for t in s.split() if t not in ("for", "on", "a", "the", "of")]
    return " ".join(sorted(tokens))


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
        if norm in TOO_BROAD_EXACT:
            continue
        if any(p in norm for p in cross_model_negs) or any(p in norm for p in neg_patterns):
            continue
        if not _passes_geo_language_gate(norm, norm_gl):
            continue
        is_brand_term = _is_brand_keyword(norm, brand_tokens)
        if not is_brand_term and not _contains_any(norm, HARDWARE_RELEVANCE_TOKENS):
            continue
        if not is_brand_term and not _contains_any(norm, ("tractor", "farm", "agricultur", "rtk", "isobus", "spraying", "traktor", "tracteur", "ciągnik")):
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
    # Deduplicate close variants (e.g., auto steer for tractor vs autosteer for tractors)
    deduped: list[dict[str, Any]] = []
    seen_stems: set[tuple[str, str]] = set()
    for r in rec_rows:
        stem_key = (r["ad_group"], _canonical_variant_stem(_norm_kw(r["keyword"])))
        if stem_key in seen_stems:
            continue
        seen_stems.add(stem_key)
        deduped.append(r)

    brand_cap = max(8, min(10, max_keywords // 3))
    prod_cap = max(1, max_keywords - brand_cap)
    brand_rows = [r for r in deduped if r["ad_group"] == "Brand"][:brand_cap]
    prod_rows = [r for r in deduped if r["ad_group"] == "Product"][:prod_cap]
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


def _parse_float(val: Any) -> float:
    if val is None:
        return 0.0
    s = str(val).strip().replace(",", "").replace("%", "").replace("$", "").replace("US", "")
    if not s or s in ("--", "-", "N/A"):
        return 0.0
    try:
        return float(s)
    except Exception:
        return 0.0


def _parse_int(val: Any) -> int:
    return int(round(_parse_float(val)))


def _read_gads_tsv(path: Path) -> list[dict[str, str]]:
    """Read Google Ads UTF-16 TSV export (skipping 2 title rows)."""
    if not path.exists():
        return []
    for enc in ("utf-16", "utf-8-sig", "utf-8", "gb18030"):
        try:
            with path.open("r", encoding=enc, newline="") as f:
                lines = f.readlines()
            if len(lines) < 4:
                return []
            header_idx = 0
            for idx, line in enumerate(lines[:5]):
                if "\t" in line and ("广告系列" in line or "搜索字词" in line or "搜索广告关键字" in line):
                    header_idx = idx
                    break
            reader = csv.DictReader(lines[header_idx:], delimiter="\t")
            return [dict(r) for r in reader if r]
        except Exception:
            continue
    return []


def _read_semrush_dir(semrush_dir: Path) -> dict[str, Any]:
    """Ingest colleague's Semrush CA xlsx files, competitor CSVs, and Google Ads CA exports."""
    import openpyxl

    data: dict[str, Any] = {
        "ca_search_terms": [],
        "ca_keywords": [],
        "ca_campaigns": [],
        "semrush_ca": [],
        "competitor_organic": [],
    }
    if not semrush_dir.exists():
        return data

    # 1. Google Ads CA Search Terms
    st_file = semrush_dir / "加拿大搜索字词报告.csv"
    st_agg: dict[str, dict[str, Any]] = {}
    for r in _read_gads_tsv(st_file):
        term = (r.get("搜索字词") or "").strip()
        if not term or term.startswith("总计"):
            continue
        norm = _norm_kw(term)
        cur = st_agg.setdefault(
            norm,
            {"norm": norm, "term": term, "clicks": 0, "impr": 0, "cost": 0.0, "conv": 0.0, "camps": set(), "ags": set()},
        )
        cur["clicks"] += _parse_int(r.get("点击次数"))
        cur["impr"] += _parse_int(r.get("展示次数"))
        cur["cost"] += _parse_float(r.get("费用"))
        cur["conv"] += _parse_float(r.get("转化次数"))
        if r.get("广告系列"):
            cur["camps"].add(r["广告系列"].strip())
        if r.get("广告组"):
            cur["ags"].add(r["广告组"].strip())
    data["ca_search_terms"] = sorted(
        [
            {
                "norm": v["norm"],
                "term": v["term"],
                "clicks": v["clicks"],
                "impr": v["impr"],
                "cost": round(v["cost"], 2),
                "conv": round(v["conv"], 2),
                "camps": "; ".join(sorted(v["camps"])),
                "ags": "; ".join(sorted(v["ags"])),
            }
            for v in st_agg.values()
        ],
        key=lambda x: (-x["conv"], -x["clicks"], -x["cost"]),
    )

    # 2. Google Ads CA Keywords
    kw_file = semrush_dir / "加拿大搜索广告关键字.csv"
    kw_agg: dict[tuple[str, str], dict[str, Any]] = {}
    for r in _read_gads_tsv(kw_file):
        kw = (r.get("搜索广告关键字") or "").strip()
        if not kw or kw.startswith("总计"):
            continue
        norm = _norm_kw(kw)
        mt = (r.get("搜索关键字匹配类型") or "未知").strip()
        key = (norm, mt)
        cur = kw_agg.setdefault(
            key,
            {"norm": norm, "mt": mt, "clicks": 0, "impr": 0, "cost": 0.0, "conv": 0.0, "statuses": set(), "camps": set()},
        )
        cur["clicks"] += _parse_int(r.get("点击次数"))
        cur["impr"] += _parse_int(r.get("展示次数"))
        cur["cost"] += _parse_float(r.get("费用"))
        cur["conv"] += _parse_float(r.get("转化次数"))
        if r.get("搜索广告关键字状态"):
            cur["statuses"].add(r["搜索广告关键字状态"].strip())
        if r.get("广告系列"):
            cur["camps"].add(r["广告系列"].strip())
    data["ca_keywords"] = sorted(
        [
            {
                "norm": v["norm"],
                "mt": v["mt"],
                "clicks": v["clicks"],
                "impr": v["impr"],
                "cost": round(v["cost"], 2),
                "conv": round(v["conv"], 2),
                "status": "; ".join(sorted(v["statuses"])),
                "camps": "; ".join(sorted(v["camps"])),
            }
            for v in kw_agg.values()
        ],
        key=lambda x: (-x["conv"], -x["clicks"], -x["cost"]),
    )

    # 3. Google Ads CA Campaign Performance
    camp_file = semrush_dir / "加拿大广告系列效果.csv"
    camp_agg: dict[tuple[str, str], dict[str, Any]] = {}
    for r in _read_gads_tsv(camp_file):
        c_name = (r.get("广告系列") or "").strip()
        ag_name = (r.get("广告组") or "").strip()
        if not c_name or c_name.startswith("总计"):
            continue
        key = (c_name, ag_name)
        cur = camp_agg.setdefault(
            key,
            {"campaign": c_name, "ad_group": ag_name, "clicks": 0, "impr": 0, "cost": 0.0, "conv": 0.0},
        )
        cur["clicks"] += _parse_int(r.get("点击次数"))
        cur["impr"] += _parse_int(r.get("展示次数"))
        cur["cost"] += _parse_float(r.get("费用"))
        cur["conv"] += _parse_float(r.get("转化次数"))
    data["ca_campaigns"] = sorted(
        [
            {
                "campaign": v["campaign"],
                "ad_group": v["ad_group"],
                "clicks": v["clicks"],
                "impr": v["impr"],
                "cost": round(v["cost"], 2),
                "conv": round(v["conv"], 2),
                "cpl": round(v["cost"] / v["conv"], 2) if v["conv"] > 0 else None,
            }
            for v in camp_agg.values()
            if v["cost"] > 0 or v["clicks"] > 0 or v["conv"] > 0
        ],
        key=lambda x: (-x["cost"], -x["conv"]),
    )

    # 4. Semrush CA .xlsx files
    for xlsx_path in sorted(semrush_dir.glob("*_ca_*.xlsx")):
        source_tag = xlsx_path.name.split("_all-keywords")[0]
        wb = openpyxl.load_workbook(xlsx_path, read_only=True, data_only=True)
        ws = wb.active
        rows_iter = ws.iter_rows(values_only=True)
        hdrs = [str(c or "").strip() for c in next(rows_iter, ())]
        cpc_col = next((i for i, h in enumerate(hdrs) if h.startswith("CPC")), -1)
        cpc_ccy = "CAD" if (cpc_col >= 0 and "CAD" in hdrs[cpc_col]) else "USD"
        idx_kw = hdrs.index("Keyword") if "Keyword" in hdrs else 0
        idx_intent = hdrs.index("Intent") if "Intent" in hdrs else -1
        idx_vol = hdrs.index("Volume") if "Volume" in hdrs else -1
        idx_kd = hdrs.index("Keyword Difficulty") if "Keyword Difficulty" in hdrs else -1
        idx_cd = hdrs.index("Competitive Density") if "Competitive Density" in hdrs else -1
        for row in rows_iter:
            kw = str(row[idx_kw] or "").strip() if idx_kw < len(row) else ""
            if not kw:
                continue
            data["semrush_ca"].append(
                {
                    "keyword": kw,
                    "norm": _norm_kw(kw),
                    "intent": str(row[idx_intent] or "").strip() if idx_intent >= 0 and idx_intent < len(row) else "",
                    "volume": _parse_int(row[idx_vol]) if idx_vol >= 0 and idx_vol < len(row) else 0,
                    "cpc": round(_parse_float(row[cpc_col]), 2) if cpc_col >= 0 and cpc_col < len(row) else 0.0,
                    "currency": cpc_ccy,
                    "kd": _parse_int(row[idx_kd]) if idx_kd >= 0 and idx_kd < len(row) and row[idx_kd] is not None else "",
                    "comp_density": round(_parse_float(row[idx_cd]), 2) if idx_cd >= 0 and idx_cd < len(row) else 0.0,
                    "source": source_tag,
                }
            )
        wb.close()

    # 5. Competitor Organic CSVs (Ag Leader / CHCNAV)
    for csv_path in sorted(semrush_dir.glob("自然搜索关键词_*.csv")):
        comp_name = "Ag Leader" if "agleader" in csv_path.name.lower() else ("CHCNAV" if "chcnav" in csv_path.name.lower() else csv_path.stem)
        with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                kw = (r.get("关键词") or "").strip()
                norm = _norm_kw(kw)
                if not norm:
                    continue
                if not _contains_any(norm, ("steer", "autosteer", "guidance", "tractor", "rtk", "gps")):
                    continue
                if _contains_any(norm, ("marine", "hydrographic", "lidar", "drone", "survey")):
                    continue
                data["competitor_organic"].append(
                    {
                        "keyword": kw,
                        "competitor": comp_name,
                        "intent": (r.get("关键词意图") or "").strip(),
                        "rank": _parse_int(r.get("排名")),
                        "traffic": _parse_int(r.get("流量")),
                        "us_volume": _parse_int(r.get("搜索量")),
                        "url": (r.get("URL") or "").strip(),
                    }
                )
    data["competitor_organic"].sort(key=lambda x: (-x["us_volume"], -x["traffic"], x["rank"]))
    return data


def _display_width(text: str) -> float:
    """Estimate Excel column width in characters (CJK counts ~2.0, ASCII ~1.1)."""
    w = 0.0
    for ch in str(text or ""):
        w += 2.05 if ord(ch) > 127 else 1.08
    return w


def _style_sheet(ws: Any, headers: list[str], rows: list[list[Any]], col_widths: dict[int, int] | None = None) -> None:
    """Apply executive styling with accurate CJK widths and dynamic wrapped row heights."""
    import math
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    navy_fill = PatternFill("solid", fgColor="1E3A5F")
    zebra_fill = PatternFill("solid", fgColor="F8FAFC")
    p1_fill = PatternFill("solid", fgColor="DCFCE7")
    brand_fill = PatternFill("solid", fgColor="DBEAFE")
    prod_fill = PatternFill("solid", fgColor="FEF3C7")
    warn_fill = PatternFill("solid", fgColor="FEE2E2")
    thin_side = Side(style="thin", color="CBD5E1")
    border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

    header_font = Font(name="Microsoft YaHei", size=10, bold=True, color="FFFFFF")
    body_font = Font(name="Microsoft YaHei", size=10, color="0F172A")
    bold_font = Font(name="Microsoft YaHei", size=10, bold=True, color="0F172A")

    ws.append(headers)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = navy_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = border
    ws.row_dimensions[1].height = 34

    # First pass: compute final column widths so we can calculate exact wrapped line counts
    computed_widths: dict[int, float] = {}
    for c_idx in range(1, len(headers) + 1):
        if col_widths and c_idx in col_widths:
            computed_widths[c_idx] = float(col_widths[c_idx])
        else:
            max_w = _display_width(str(headers[c_idx - 1])) + 4.0
            for row in rows[:120]:
                if c_idx - 1 < len(row):
                    v = str(row[c_idx - 1] or "")
                    max_w = max(max_w, min(_display_width(v) + 4.0, 48.0))
            computed_widths[c_idx] = max(13.0, min(max_w, 56.0))
        ws.column_dimensions[get_column_letter(c_idx)].width = computed_widths[c_idx]

    # Second pass: write rows with dynamic row height so text NEVER gets squished
    for r_idx, row in enumerate(rows, start=2):
        ws.append(row)
        is_zebra = (r_idx % 2 == 1)
        max_lines = 1
        for c_idx, val in enumerate(row, start=1):
            cell = ws.cell(row=r_idx, column=c_idx)
            cell.font = body_font
            cell.border = border
            sval = str(val if val is not None else "")
            col_w = max(8.0, computed_widths[c_idx] - 3.0)
            lines = 0
            for para in sval.split("\n"):
                lines += max(1, math.ceil(_display_width(para) / col_w)) if para else 1
            max_lines = max(max_lines, min(lines, 8))

            is_num = isinstance(val, (int, float))
            cell.alignment = Alignment(
                horizontal="right" if is_num else "left",
                vertical="center",
                wrap_text=True,
            )
            if is_zebra:
                cell.fill = zebra_fill
            if sval == "P1":
                cell.fill = p1_fill
                cell.font = bold_font
                cell.alignment = Alignment(horizontal="center", vertical="center")
            elif sval == "Brand":
                cell.fill = brand_fill
                cell.font = bold_font
                cell.alignment = Alignment(horizontal="center", vertical="center")
            elif sval == "Product":
                cell.fill = prod_fill
                cell.font = bold_font
                cell.alignment = Alignment(horizontal="center", vertical="center")
            elif sval in ("完全匹配", "词组匹配", "保留", "新增", "观察", "P2"):
                cell.alignment = Alignment(horizontal="center", vertical="center")
            elif sval.startswith("禁用") or "必加" in sval or "严禁" in sval:
                cell.fill = warn_fill
                cell.font = bold_font
        ws.row_dimensions[r_idx].height = max(24, max_lines * 17 + 8)

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{max(1, len(rows) + 1)}"


def export_ops_workbook_xlsx(
    pool: DomainPool,
    out_xlsx: str | Path,
    gl: str = "ca",
    daily_budget_usd: float = 20.0,
    semrush_dir: str | Path | None = None,
    custom_exec_rows: list[list[Any]] | None = None,
) -> dict[str, Any]:
    """Export a polished 8-sheet senior-SEM Excel launch workbook (.xlsx)."""
    import openpyxl

    norm_gl = gl.strip().lower() or "ca"
    product_name = str(pool.get_meta("product_name") or "Product")
    product_url = str(pool.get_meta("product_url") or "")
    ctx = _as_dict(pool.get_meta("business_context"))
    dual_hist = _as_dict(pool.get_meta("ops_dual_history"))
    odoo = _as_dict(pool.get_meta("odoo_crm_summary"))
    audit = _as_dict(pool.get_meta("google_account_audit"))
    acct_id = str(ctx.get("account_id") or "")
    acct_audit = next((a for a in (audit.get("accounts") or []) if str(a.get("customer_id")) == acct_id), {})

    ext = _read_semrush_dir(Path(semrush_dir)) if semrush_dir else {
        "ca_search_terms": [],
        "ca_keywords": [],
        "ca_campaigns": [],
        "semrush_ca": [],
        "competitor_organic": [],
    }

    # Index Planner metrics from pool
    planner_idx: dict[str, dict[str, Any]] = {}
    for k in pool.list_keywords():
        if (k.get("gl") or "").lower() == norm_gl:
            n = _norm_kw(k.get("keyword_raw") or k.get("keyword_norm") or "")
            if n:
                planner_idx[n] = k

    wb = openpyxl.Workbook()
    # Remove default sheet
    wb.remove(wb.active)

    # Sheet 1: 01_策略总览与风控说明
    brand_budget = round(daily_budget_usd * 0.35, 2)
    prod_budget = round(daily_budget_usd - brand_budget, 2)
    q4_info = acct_audit.get("q4") or {}
    acct_q4_str = (
        f"状态 {acct_audit.get('status', 'N/A')} | Q4花费 ${q4_info.get('cost', 0):.2f} / {q4_info.get('clicks', 0)}点击 / {q4_info.get('conv', 0)}转化 / CPC ${q4_info.get('cpc', 0):.2f}"
        if q4_info
        else "未拉取 Q4 账号审计"
    )
    odoo_str = (
        f"Q4 非FB有效线索 {odoo.get('google_leads', 0) + odoo.get('website_leads', 0) + odoo.get('ai_assistant_leads', 0)} 条"
        f"（Google {odoo.get('google_leads', 0)} / 官网 {odoo.get('website_leads', 0)} / AI {odoo.get('ai_assistant_leads', 0)}），"
        f"商机 {odoo.get('opps_total', 0)} 个，跟进率 {odoo.get('follow_up_rate', 0)}%"
        if odoo
        else "未同步 Odoo CRM"
    )
    s1_rows = [
        ["目标市场", COUNTRY_LABELS.get(norm_gl, norm_gl.upper())],
        ["覆盖新品线", "Sveaverken F200（主力走量）/ F200 Max（12.1寸+ISOBUS高配）/ F100C RTS（无网蓝海）"],
        ["绑定投放账号", f"{acct_id} ({ctx.get('account_label', '')})"],
        ["账号本季度(Q4)健康度", acct_q4_str],
        ["Odoo CRM Q4 线索闭环", odoo_str],
        ["账户历史数据时间范围", "2024-11-27 至 2026-12-03（同事导出CA单国报表）+ 2024-11-27 至 2026-12-04（API 全账号双轨同步）"],
        ["外部需求双数据源", "Semrush Canada（2026-12-04 导出）+ Google Ads Keyword Planner API（CA 实时库）交叉验证"],
        ["日预算假设与结构", f"按 USD {daily_budget_usd:g}/天 制定；分为 Brand（品牌词）+ Product（产品词）两大广告组"],
        ["建议初始预算拆分", f"Brand USD {brand_budget:g}/天（35%）；Product USD {prod_budget:g}/天（65%）；上线7-14天后按搜索量与CPL动态调整"],
        ["组间防串线必做动作", "严禁放任内部竞价：必须在 Product 广告组添加【词组否定 sveaverken】，强制所有品牌词流量锁死在 Brand 组！"],
        ["三型号落地页分流规则", "Brand 组内给 sveaverken f200 / f200 max / f100c rts 设置关键词级 Final URL，分别直达对应产品页，严禁全部跳转同一页面"],
        ["出价策略与 CPC 护栏", "Google Planner 实测 auto steer for tractor 在 CA 高位 CPC 可达 $11.76！冷启动前 14 天务必使用 Maximize Clicks + Max CPC 上限 $4.00-$4.50，防止 2 次点击打穿全天预算"],
        ["匹配方式纪律", "历史已验证转化词保留原词组/完全匹配；具体型号词与新增词默认完全匹配控流；USD 20/天预算下严禁新开广泛匹配（BROAD）"],
        ["F100C RTS 特殊打法", "Search 端仅做品牌词精准兜底（完全匹配），不拿 $13/天 Search 预算硬砸无网超长尾词；建议另配 YouTube/Demand Gen 短视频种草"],
        ["数据口径诚实声明", "① 历史搜索字词含多地区/多系列数据，不直接作为单一国家转化结论；② Ag Leader / CHCNAV 竞品词为美国桌面自然词，仅用于词形/主题参考，不推断加拿大付费量级"],
        ["下一波扩国优先级", "加拿大跑通后，按 7 国 Google Planner + Odoo Q4 询盘综合排序：波兰 PL（1,600/月, CPC $0.01-$0.41）> 美国 US > 德国/奥地利 DACH > 法国/比利时"],
    ]
    ws1 = wb.create_sheet("01_策略总览与风控说明")
    _style_sheet(ws1, ["项目", "融合终版说明与落地指令"], s1_rows, col_widths={1: 26, 2: 96})

    # Sheet 2: 02_融合上线执行词表
    ws2 = wb.create_sheet("02_融合上线执行词表")
    if custom_exec_rows:
        s2_headers = [
            "广告组", "关键词", "推荐匹配类型", "优先级", "来源与决策", "建议落地页/URL导向",
            "CA搜索词点击", "CA搜索词转化", "CA关键词点击", "CA关键词转化",
            "全账号点击(5681622427)", "全账号转化(5681622427)",
            "Semrush CA月搜", "Semrush CPC", "Google CA月搜", "Google CA高位CPC(USD)",
            "融合入选逻辑与执行备注",
        ]
        _style_sheet(ws2, s2_headers, custom_exec_rows, col_widths={1: 11, 2: 32, 3: 13, 4: 9, 5: 22, 6: 36, 17: 56})
    else:
        # Generic fallback from pool
        tmp_pack = export_ops_csv_pack(pool, Path(out_xlsx).parent / "_tmp_pack_meta", gl=norm_gl, daily_budget_usd=daily_budget_usd)
        exec_csv = Path(tmp_pack["files"][1])
        with exec_csv.open("r", encoding="utf-8-sig") as f:
            r_list = list(csv.reader(f))
        _style_sheet(ws2, r_list[0], r_list[1:])

    # Sheet 3: 03_排除项与否词防线
    s3_headers = ["否词层级", "排除项 / 关键词", "建议匹配", "作用域", "拦截原因与历史佐证"]
    s3_rows = [
        ["① 组间防串线（必加）", "sveaverken", "词组否定", "Product 广告组", "历史搜索词证实 Brand_Core 与 Product_AutoSteering 互抢品牌词，必须强制锁死在 Brand 组"],
        ["② 账号365天实测陷阱", "blix", "词组否定", "全系列共享", "5681622427 账号 365 天实测割草机串线消耗 $26.93"],
        ["② 账号365天实测陷阱", "farm vehicles", "词组否定", "全系列共享", "5681622427 账号 365 天实测宽泛车辆词消耗 $13.25，0 转化"],
        ["② 账号365天实测陷阱", "smart poultry / poultry", "词组否定", "全系列共享", "5681622427 账号 365 天实测畜牧/家禽自动化串线消耗 $8.79，0 转化"],
        ["② 账号365天实测陷阱", "nimbo / alva / thor / s100 / fms", "词组否定", "全系列共享", "Sveaverken 其他产品线（割草机/扫地机/牧场软件），防止非农机自动转向流量混入"],
        ["③ 通用弱意图排除", "tracker / tracking / gps tracker", "词组否定", "全系列共享", "资产定位/防盗追踪意图，不等同于拖拉机自动转向控制"],
        ["③ 通用弱意图排除", "drone / sprayer / agras", "词组否定", "全系列共享", "农业无人机/植保喷洒设备意图，与拖拉机自动转向无关"],
        ["③ 通用弱意图排除", "tractor for sale / used tractor / for sale near me", "词组否定", "全系列共享", "整机买卖或二手拖拉机采购意图，不是导航改装套件"],
        ["③ 通用弱意图排除", "free / app / iphone / android / manual / pdf / jobs", "词组否定", "全系列共享", "免费手机 App（历史展示11次0转化）、售后说明书或求职流量"],
        ["④ 竞品品牌排除", "trimble / john deere / ag leader / raven / teejet / topcon / chcnav / fieldbee / outback / wheelman", "词组否定", "全系列共享", "USD 20/天 小预算先聚焦自有品牌与通用产品词，不做高价竞品词消耗"],
        ["⑤ 投放规则禁止", "broad match（广泛匹配）", "规则禁止", "所有新开广告组", "严禁新开广泛匹配，避免触发 $10-$35 天价垃圾点击与非目标语种串线"],
    ]
    ws3 = wb.create_sheet("03_排除项与否词防线")
    _style_sheet(ws3, s3_headers, s3_rows, col_widths={1: 22, 2: 46, 3: 13, 4: 18, 5: 56})

    # Sheet 4: 04_历史搜索字词明细
    ws4 = wb.create_sheet("04_历史搜索字词明细")
    st_src = ext["ca_search_terms"] if ext["ca_search_terms"] else [
        {
            "norm": r.get("norm", ""),
            "term": r.get("search_term", ""),
            "clicks": r.get("clicks", 0),
            "impr": r.get("impressions", 0),
            "cost": r.get("cost_usd", 0.0),
            "conv": r.get("conversions", 0.0),
            "camps": "; ".join(r.get("campaigns") or []),
            "ags": "; ".join(r.get("ad_groups") or []),
        }
        for r in (dual_hist.get("search_terms") or [])
    ]
    s4_rows = [[r["norm"], r["term"], r["clicks"], r["impr"], r["cost"], r["conv"], r["camps"], r["ags"]] for r in st_src[:500]]
    _style_sheet(ws4, ["norm", "搜索字词", "点击", "展示", "花费USD", "转化", "涉及广告系列", "涉及广告组"], s4_rows, col_widths={1: 28, 2: 30, 7: 44, 8: 36})

    # Sheet 5: 05_历史关键词明细
    ws5 = wb.create_sheet("05_历史关键词明细")
    kw_src = ext["ca_keywords"] if ext["ca_keywords"] else [
        {
            "norm": r.get("norm", ""),
            "mt": _fmt_match_types(r.get("match_types") or []),
            "clicks": r.get("clicks", 0),
            "impr": r.get("impressions", 0),
            "cost": r.get("cost_usd", 0.0),
            "conv": r.get("conversions", 0.0),
            "status": _fmt_statuses(r.get("statuses") or []),
            "camps": "; ".join(r.get("campaigns") or []),
        }
        for r in (dual_hist.get("keywords") or [])
    ]
    s5_rows = [[r["norm"], r["mt"], r["clicks"], r["impr"], r["cost"], r["conv"], r["status"], r["camps"]] for r in kw_src[:500]]
    _style_sheet(ws5, ["标准化关键词", "历史匹配类型", "点击", "展示", "花费USD", "转化", "关键词状态", "涉及广告系列"], s5_rows, col_widths={1: 30, 2: 18, 7: 16, 8: 44})

    # Sheet 6: 06_Semrush与Planner词库
    ws6 = wb.create_sheet("06_Semrush与Planner词库")
    s6_rows = []
    for r in ext["semrush_ca"]:
        pk = planner_idx.get(r["norm"], {})
        g_vol = pk.get("search_volume") if pk.get("search_volume") is not None else ""
        g_low = round(pk["low_cpc_micros"] / 1e6, 2) if pk.get("low_cpc_micros") else ""
        g_high = round(pk["cpc_micros"] / 1e6, 2) if pk.get("cpc_micros") else ""
        s6_rows.append([r["keyword"], r["intent"], r["volume"], r["cpc"], r["currency"], r["kd"], r["comp_density"], r["source"], g_vol, g_low, g_high])
    if not s6_rows:
        for n, pk in planner_idx.items():
            s6_rows.append([
                pk.get("keyword_raw") or n, "", "", "", "", "", "", "Google Planner",
                pk.get("search_volume") or "",
                round(pk["low_cpc_micros"] / 1e6, 2) if pk.get("low_cpc_micros") else "",
                round(pk["cpc_micros"] / 1e6, 2) if pk.get("cpc_micros") else "",
            ])
    _style_sheet(
        ws6,
        ["关键词", "Semrush意图", "Semrush CA月搜", "Semrush CPC", "币种", "KD", "竞争密度", "Semrush来源词表", f"Google({norm_gl.upper()})月搜", "Google低位CPC(USD)", "Google高位CPC(USD)"],
        s6_rows,
        col_widths={1: 34, 2: 20, 8: 22},
    )

    # Sheet 7: 07_竞品自然词参考
    ws7 = wb.create_sheet("07_竞品自然词参考")
    s7_rows = [[r["keyword"], r["competitor"], r["intent"], r["rank"], r["traffic"], r["us_volume"], r["url"]] for r in ext["competitor_organic"][:300]]
    _style_sheet(ws7, ["关键词", "竞品", "意图", "美国自然排名", "美国自然流量估算", "美国月搜索量", "排名URL"], s7_rows, col_widths={1: 34, 2: 14, 3: 16, 7: 56})

    # Sheet 8: 08_系列效果与Odoo闭环
    ws8 = wb.create_sheet("08_系列效果与Odoo闭环")
    s8_rows = [
        [r["campaign"], r["ad_group"], r["clicks"], r["impr"], r["cost"], r["conv"], r["cpl"] if r["cpl"] is not None else "—"]
        for r in ext["ca_campaigns"]
    ]
    s8_rows.append(["", "", "", "", "", "", ""])
    s8_rows.append(["【Odoo CRM Q4 农机线线索分布（剔除Facebook）】", "国家", "非FB线索数", "说明", "", "", ""])
    for tc in (odoo.get("top_countries") or []):
        s8_rows.append(["Odoo CRM Q4 (2026-10-01~12-04)", tc.get("country", ""), tc.get("count", 0), "官网/Google/AI 真实留资，建议纳入下一波扩国观察", "", "", ""])
    _style_sheet(ws8, ["广告系列 / 模块", "广告组 / 国家", "点击 / 线索数", "展示 / 备注", "花费USD", "转化", "CPL(USD)"], s8_rows, col_widths={1: 48, 2: 28, 4: 34})

    out_path = Path(out_xlsx)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(str(out_path))
    return {
        "xlsx": str(out_path),
        "sheets": wb.sheetnames,
        "sheet_count": len(wb.sheetnames),
        "ca_search_terms": len(s4_rows),
        "ca_keywords": len(s5_rows),
        "semrush_rows": len(s6_rows),
        "competitor_rows": len(s7_rows),
    }
