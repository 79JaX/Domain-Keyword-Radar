"""Additive SOP bridge: Google Ads Search Terms triage & layered exclusion export.

Keeps core Domain Keyword Radar expansion untouched while aligning outputs with
the team's Google Ads Launch SOP (account-level vs. campaign-level negatives and
daily Search Terms action list).
"""

from __future__ import annotations

import csv
import datetime as dt
import os
import re
import uuid
from typing import Any

from .evaluator import BUILTIN_AD_SAFETY_RULES, match_negative_rule, matches_include_terms
from .pools import DomainPool, normalize_keyword
from .providers import load_search_terms_csv

ACCOUNT_LEVEL_CODES = frozenset({"NEG_LOW_INTENT", "NEG_JOBS_REPAIR"})
ACCOUNT_LEVEL_PATTERNS = frozenset(p for p, _, _ in BUILTIN_AD_SAFETY_RULES)


def export_sop_negative_layers(pool: DomainPool, out_dir: str) -> dict[str, Any]:
    """Export negative rules split into Account Shared Exclusion List & Campaign Negatives."""
    os.makedirs(out_dir, exist_ok=True)
    rules = pool.list_negative_rules()
    account_rows: list[dict[str, Any]] = []
    campaign_rows: list[dict[str, Any]] = []

    for r in rules:
        pat = str(r.get("pattern", "")).strip()
        code = str(r.get("rule_code", "")).strip()
        if code in ACCOUNT_LEVEL_CODES or pat.lower() in ACCOUNT_LEVEL_PATTERNS:
            account_rows.append(r)
        else:
            campaign_rows.append(r)

    acc_path = os.path.join(out_dir, "sop_account_shared_negatives.csv")
    camp_path = os.path.join(out_dir, "sop_campaign_negatives.csv")
    for path, rows in ((acc_path, account_rows), (camp_path, campaign_rows)):
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=["pattern", "rule_code", "hit_count", "reason"])
            writer.writeheader()
            for r in rows:
                writer.writerow(
                    {
                        "pattern": r.get("pattern", ""),
                        "rule_code": r.get("rule_code", ""),
                        "hit_count": r.get("hit_count", 0),
                        "reason": r.get("reason", ""),
                    }
                )
    return {
        "account_shared_csv": acc_path,
        "account_shared_count": len(account_rows),
        "campaign_negatives_csv": camp_path,
        "campaign_negatives_count": len(campaign_rows),
    }


def analyze_search_terms_for_sop(
    pool: DomainPool,
    csv_path: str,
    gl: str = "us",
    hl: str = "en",
) -> dict[str, Any]:
    """Classify Google Ads Search Terms Report into SOP daily actions & feedback loop."""
    terms = load_search_terms_csv(csv_path)
    rules = pool.list_negative_rules()
    include_terms: list[str] = pool.get_meta("include_terms", []) or []
    run_id = f"sop-st-{uuid.uuid4().hex[:8]}"
    pool.ensure_scenario("sop_search_terms", "Google Ads Search Terms Report")
    pool.start_run(run_id, gl, hl)

    actions: list[dict[str, Any]] = []
    neg_candidates = 0
    promote_candidates = 0

    for item in terms:
        term = item["search_term"]
        norm = normalize_keyword(term)
        neg = match_negative_rule(term, rules)
        if neg is not None:
            pattern, rule_code = neg
            layer = "ACCOUNT_SHARED" if rule_code in ACCOUNT_LEVEL_CODES else "CAMPAIGN"
            pool.increment_rule_hit(pattern)
            pool.upsert_keyword(
                keyword=term,
                scenario_id="sop_search_terms",
                source_type="google_ads_search_term",
                run_id=run_id,
                gl=gl,
                hl=hl,
                initial_state="REJECTED",
                rule_code=rule_code,
                note=f"Search Term matched negative '{pattern}'",
            )
            neg_candidates += 1
            actions.append(
                {
                    "search_term": term,
                    "action": f"ADD_NEGATIVE_{layer}",
                    "reason": f"Matched rule {rule_code} ('{pattern}')",
                    "clicks": item["clicks"],
                    "cost_usd": round(item["cost_micros"] / 1_000_000, 2),
                    "conversions": item["conversions"],
                }
            )
            continue

        if not matches_include_terms(term, include_terms):
            neg_candidates += 1
            actions.append(
                {
                    "search_term": term,
                    "action": "ADD_NEGATIVE_CAMPAIGN",
                    "reason": "Off-domain search term (missing KS include_terms)",
                    "clicks": item["clicks"],
                    "cost_usd": round(item["cost_micros"] / 1_000_000, 2),
                    "conversions": item["conversions"],
                }
            )
            continue

        existing = pool.conn.execute(
            "SELECT state FROM keywords WHERE keyword_norm = ? AND gl = ?", (norm, gl)
        ).fetchone()
        if item["conversions"] > 0 or (item["clicks"] >= 3 and existing is None):
            pool.upsert_keyword(
                keyword=term,
                scenario_id="sop_search_terms",
                source_type="google_ads_search_term",
                run_id=run_id,
                gl=gl,
                hl=hl,
                initial_state="HIGH_FIT" if item["conversions"] > 0 else "DISCOVERED",
                note=f"clicks={item['clicks']}, conv={item['conversions']}",
            )
            promote_candidates += 1
            actions.append(
                {
                    "search_term": term,
                    "action": "PROMOTE_TO_EXACT_PHRASE",
                    "reason": f"High-intent search term (clicks={item['clicks']}, conv={item['conversions']})",
                    "clicks": item["clicks"],
                    "cost_usd": round(item["cost_micros"] / 1_000_000, 2),
                    "conversions": item["conversions"],
                }
            )

    pool.finish_run(
        run_id=run_id,
        api_calls=0,
        discovered_count=promote_candidates,
        high_fit_count=0,
        drift_count=0,
        rejected_count=neg_candidates,
        gate_verdict="SOP_SEARCH_TERMS_TRIAGED",
    )
    return {
        "run_id": run_id,
        "rows_parsed": len(terms),
        "negative_actions": neg_candidates,
        "promote_actions": promote_candidates,
        "actions": actions,
    }


def _fit_char_limit(text: str, limit: int) -> str:
    cleaned = " ".join(text.strip().split())
    if len(cleaned) <= limit:
        return cleaned
    cut = cleaned[:limit].rsplit(" ", 1)[0].strip()
    return cut if cut else cleaned[:limit]


def _pascal_label(raw: str) -> str:
    parts = [p for p in re.split(r"[^a-zA-Z0-9]+", raw) if p]
    return "".join(p[:1].upper() + p[1:] for p in parts) or "Core"


def _suggest_daily_budget(cpc_micros: int | None, fallback: str = "$10/day") -> str:
    """Compute cold-start daily budget (~5 clicks/day, rounded to $5, min $10/day)."""
    if cpc_micros is None or cpc_micros <= 0:
        return f"{fallback} (待定)"
    cpc = cpc_micros / 1_000_000
    suggested = max(10, int(round((cpc * 5.0) / 5.0) * 5))
    return f"${suggested}/day"


def export_ads_build_pack(
    pool: DomainPool,
    out_dir: str,
    gl: str = "us",
    bu: str = "FJD BU",
    daily_budget: str = "$10/day",
) -> dict[str, Any]:
    """Export Google Ads Launch-ready Keyword Build Sheet & RSA Assets Draft (30/90 char limits)."""
    os.makedirs(out_dir, exist_ok=True)
    norm_gl = gl.strip().lower() or "us"
    product_name = str(pool.get_meta("product_name", "Product") or "Product")
    hl = str(pool.get_meta("hl", "en") or "en")
    date_tag = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d")
    campaign_name = f"Search_Product_FJD_{product_name}_{bu}_{hl}_{norm_gl.upper()}_Leads_{date_tag}"

    rows = pool.conn.execute(
        """
        SELECT keyword_display, scenario_id, state, source_type, search_volume, cpc_micros, rule_code
        FROM keywords
        WHERE gl = ? AND state IN ('HIGH_FIT', 'MEDIUM_FIT')
        ORDER BY CASE state WHEN 'HIGH_FIT' THEN 1 ELSE 2 END, keyword_id ASC
        """,
        (norm_gl,),
    ).fetchall()

    kw_path = os.path.join(out_dir, f"sop_{norm_gl}_keywords_build.csv")
    ad_groups_seen: dict[str, str] = {}
    kw_count = 0
    with open(kw_path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=[
                "Campaign",
                "Ad Group",
                "State",
                "Daily Budget",
                "Keyword",
                "Match Type",
                "Search Volume",
                "Est. CPC",
            ],
        )
        writer.writeheader()
        for r in rows:
            rule_code = str(r["rule_code"] or "")
            if rule_code.startswith("INFO_QUESTION") or rule_code.startswith("COMP_BRAND:"):
                continue
            scen = str(r["scenario_id"] or "core")
            suffix = "_PriceIntent" if r["source_type"] == "intent_matrix" else ""
            ag_name = f"Product_{_pascal_label(scen)}{suffix}"
            ad_groups_seen.setdefault(ag_name, r["keyword_display"])
            vol = r["search_volume"] if r["search_volume"] is not None else "UNKNOWN"
            cpc = f"${r['cpc_micros'] / 1_000_000:.2f}" if r["cpc_micros"] is not None else "UNKNOWN"
            writer.writerow(
                {
                    "Campaign": campaign_name,
                    "Ad Group": ag_name,
                    "State": r["state"],
                    "Daily Budget": _suggest_daily_budget(r["cpc_micros"], daily_budget),
                    "Keyword": r["keyword_display"],
                    "Match Type": "Exact" if r["state"] == "HIGH_FIT" else "Phrase",
                    "Search Volume": vol,
                    "Est. CPC": cpc,
                }
            )
            kw_count += 1

    d_model = pool.get_domain_d()
    boundaries = (d_model.get("A_private_boundaries") or {}).get("product_boundaries") or []
    rsa_path = os.path.join(out_dir, f"sop_{norm_gl}_rsa_assets_draft.csv")
    with open(rsa_path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=[
                "Campaign",
                "Ad Group",
                "Headline 1 (<=30)",
                "Headline 2 (<=30)",
                "Headline 3 (<=30)",
                "Description 1 (<=90)",
                "Description 2 (<=90)",
            ],
        )
        writer.writeheader()
        desc1 = _fit_char_limit(
            boundaries[0] if boundaries else f"Official {product_name} B2B Solution. Request a Demo Today.",
            90,
        )
        desc2 = _fit_char_limit(
            boundaries[1] if len(boundaries) > 1 else f"Built for Commercial Teams. Fast Setup & Reliable Output with {product_name}.",
            90,
        )
        for ag_name, sample_kw in ad_groups_seen.items():
            h1 = _fit_char_limit(product_name, 30)
            h2 = _fit_char_limit(sample_kw.title(), 30)
            h3 = _fit_char_limit("Request A Live Demo", 30)
            writer.writerow(
                {
                    "Campaign": campaign_name,
                    "Ad Group": ag_name,
                    "Headline 1 (<=30)": h1,
                    "Headline 2 (<=30)": h2,
                    "Headline 3 (<=30)": h3,
                    "Description 1 (<=90)": desc1,
                    "Description 2 (<=90)": desc2,
                }
            )

    return {
        "campaign": campaign_name,
        "keywords_build_csv": kw_path,
        "keywords_count": kw_count,
        "rsa_assets_csv": rsa_path,
        "ad_groups_count": len(ad_groups_seen),
    }


def _safe_sheet_title(raw: str, suffix: str, used: set[str]) -> str:
    clean = re.sub(r"[\\/*?:\[\]]", "", raw).strip() or "Product"
    max_base = max(1, 31 - len(suffix))
    base = clean[:max_base]
    title = f"{base}{suffix}"
    idx = 2
    while title in used:
        tag = f"{idx}"
        title = f"{clean[:max(1, max_base - len(tag))]}{tag}{suffix}"
        idx += 1
    used.add(title)
    return title


def export_portfolio_build_workbook(
    db_paths: list[str],
    out_xlsx: str,
    daily_budget: str = "$10/day",
) -> dict[str, Any]:
    """Export a multi-product SOP-standard Google Ads Build Workbook (.xlsx) for any N products."""
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill

    os.makedirs(os.path.dirname(os.path.abspath(out_xlsx)), exist_ok=True)
    wb = openpyxl.Workbook()
    header_fill = PatternFill("solid", fgColor="D9F3FD")
    header_font = Font(bold=True, size=10)
    body_font = Font(size=10)

    ws_rule = wb.active
    ws_rule.title = "规则&字段说明"
    rules_rows = [
        ["广告系列命名规则", "Search_Product_FJD_{产品}_{销售大区}_{语种}_{国家}_Leads_{创建日期}"],
        ["广告组命名规则", "Product_{场景主题} / Product_{场景主题}_PriceIntent（按搜索意图严格隔离）"],
        ["标题规范", "最多15个，字符限制 <= 30"],
        ["广告内容描述规范", "最多4个，字符限制 <= 90"],
        ["匹配类型说明", "HIGH_FIT 主力精准词建议 Exact；MEDIUM_FIT 场景测试词建议 Phrase"],
        ["数据来源说明", "Google Ads v26 API 免费扩词+量价初筛，Serper 仅做 Gate 1 首页排异验真"],
    ]
    for r_idx, row in enumerate(rules_rows, 1):
        for c_idx, val in enumerate(row, 1):
            cell = ws_rule.cell(r_idx, c_idx, val)
            cell.font = header_font if c_idx == 1 else body_font
            if c_idx == 1:
                cell.fill = header_fill
    ws_rule.column_dimensions["A"].width = 24
    ws_rule.column_dimensions["B"].width = 92

    headers = [
        "广告系列",
        "广告组",
        "搜索意图",
        "日预算",
        "关键词",
        "建议匹配类型（Exact / Phrase / Broad）",
        "月均搜索量",
        "CPC",
        "页首出价（低）",
        "页首出价（高）",
        "Competitive Density",
    ]
    date_tag = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d")
    used_titles = {"规则&字段说明", "否定词排除列表"}
    neg_rows: list[list[Any]] = []
    total_keywords = 0

    for db_path in db_paths:
        pool = DomainPool(db_path)
        try:
            pname = str(pool.get_meta("product_name", os.path.basename(db_path)) or "Product")
            short_prod = re.sub(r"[^A-Za-z0-9]+", "", pname)[:18] or "Product"
            tab_name = _safe_sheet_title(pname, "-关键词", used_titles)
            ws = wb.create_sheet(tab_name)
            for c_idx, h in enumerate(headers, 1):
                cell = ws.cell(1, c_idx, h)
                cell.font = header_font
                cell.fill = header_fill
                cell.alignment = Alignment(vertical="center")

            rows = pool.conn.execute(
                """
                SELECT keyword_display, scenario_id, state, source_type, gl, hl, search_volume, cpc_micros, rule_code
                FROM keywords
                WHERE state IN ('HIGH_FIT', 'MEDIUM_FIT')
                ORDER BY CASE gl WHEN 'us' THEN 0 ELSE 1 END, gl, COALESCE(search_volume, -1) DESC,
                         CASE state WHEN 'HIGH_FIT' THEN 1 ELSE 2 END, keyword_id ASC
                """
            ).fetchall()

            r_idx = 2
            for r in rows:
                rc = str(r["rule_code"] or "")
                if rc.startswith("INFO_QUESTION") or rc.startswith("COMP_BRAND:"):
                    continue
                gl_u = r["gl"].upper()
                hl = r["hl"]
                camp = f"Search_Product_FJD_{short_prod}_Global_{hl}_{gl_u}_Leads_{date_tag}"
                suffix = "_PriceIntent" if r["source_type"] == "intent_matrix" else ""
                ag = f"Product_{_pascal_label(r['scenario_id'])}{suffix}"
                intent_desc = f"{pname}（{r['scenario_id']} | {gl_u}）"
                match_type = "Exact" if r["state"] == "HIGH_FIT" else "Phrase"
                vol = r["search_volume"] if r["search_volume"] is not None else ""
                cpc_str = f"${r['cpc_micros'] / 1_000_000:.2f}" if r["cpc_micros"] is not None else ""

                row_vals = [
                    camp,
                    ag,
                    intent_desc,
                    _suggest_daily_budget(r["cpc_micros"], daily_budget),
                    r["keyword_display"],
                    match_type,
                    vol,
                    cpc_str,
                    "",
                    cpc_str,
                    r["state"],
                ]
                for c_idx, v in enumerate(row_vals, 1):
                    cell = ws.cell(r_idx, c_idx, v)
                    cell.font = body_font
                r_idx += 1
                total_keywords += 1

            for nr in pool.list_negative_rules():
                pat = str(nr.get("pattern", "")).strip()
                code = str(nr.get("rule_code", "")).strip()
                layer = (
                    "账户级共享排除"
                    if (code in ACCOUNT_LEVEL_CODES or pat.lower() in ACCOUNT_LEVEL_PATTERNS)
                    else "产品/系列级否定"
                )
                neg_rows.append([pname, layer, pat, code, nr.get("hit_count", 0), nr.get("reason", "")])

            for idx, w in enumerate([42, 28, 38, 10, 34, 24, 12, 10, 14, 14, 18], 1):
                ws.column_dimensions[openpyxl.utils.get_column_letter(idx)].width = w
        finally:
            pool.close()

    ws_neg = wb.create_sheet("否定词排除列表")
    neg_headers = ["产品", "排除层级", "否定词", "规则分类", "拦截命中次数", "原因说明"]
    for c_idx, h in enumerate(neg_headers, 1):
        cell = ws_neg.cell(1, c_idx, h)
        cell.font = header_font
        cell.fill = header_fill
    for r_idx, row in enumerate(neg_rows, 2):
        for c_idx, v in enumerate(row, 1):
            cell = ws_neg.cell(r_idx, c_idx, v)
            cell.font = body_font
    for idx, w in enumerate([34, 18, 28, 20, 14, 42], 1):
        ws_neg.column_dimensions[openpyxl.utils.get_column_letter(idx)].width = w

    wb.save(out_xlsx)
    return {
        "out_xlsx": out_xlsx,
        "products_count": len(db_paths),
        "total_keywords": total_keywords,
        "negative_rules_count": len(neg_rows),
    }
