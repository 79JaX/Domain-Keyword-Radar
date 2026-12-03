"""Executive-grade interactive HTML frontend for Domain Keyword Radar."""

from __future__ import annotations

import html
from collections import Counter, defaultdict
from typing import Any

from .evaluator import compute_keyword_priority, extract_competitor_stems, matches_competitor_brand
from .market_probe import refresh_country_profiles_from_pool
from .pools import DomainPool


def _esc(val: Any) -> str:
    return html.escape(str(val if val is not None else ""))


def _fetch_keyword_evidences(pool: DomainPool) -> dict[int, list[dict[str, Any]]]:
    rows = pool.conn.execute(
        """
        SELECT keyword_id, result_type, position, domain, url, title, is_competitor, is_noise
        FROM serp_evidences
        ORDER BY is_competitor DESC, COALESCE(position, 999) ASC, evidence_id ASC
        """
    ).fetchall()
    grouped: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        grouped[int(r["keyword_id"])].append(dict(r))
    return grouped


def _close_variant_key(text: str) -> str:
    """Normalize case and simple English plurals so Google Ads close variants deduplicate cleanly."""
    tokens = []
    for tok in text.lower().strip().split():
        if len(tok) > 4 and tok.endswith("s") and not tok.endswith("ss"):
            tok = tok[:-1]
        tokens.append(tok)
    return " ".join(tokens)


def _build_ad_recommendations(
    keywords: list[dict[str, Any]],
    rules: list[dict[str, Any]],
    competitor_domains: list[str] | None = None,
) -> tuple[dict[tuple[str, str], list[dict[str, str]]], list[str]]:
    """Group commercial keywords by (gl, scenario) and compile negative keyword list."""
    ad_groups: dict[tuple[str, str], list[dict[str, str]]] = defaultdict(list)
    seen_variants: dict[tuple[str, str], set[str]] = defaultdict(set)
    soft_c_noise = ("free", "no sign up", "reddit", "open source", "local", "gratis", "kostenlos", "無料", "market")
    question_prefixes = ("what ", "how ", "why ", "can ", "is ", "are ", "which ")
    geo_markers = {
        "us": ("usa", "united states", "america"),
        "uk": ("uk", "united kingdom", "britain"),
        "gb": ("uk", "united kingdom", "britain"),
        "sg": ("singapore",),
        "my": ("malaysia",),
        "ae": ("uae", "dubai", "emirates"),
        "de": ("germany", "deutschland"),
        "fr": ("france",),
        "es": ("spain", "espana"),
        "pl": ("poland", "polska"),
        "ca": ("canada",),
        "au": ("australia",),
        "jp": ("japan",),
        "cn": ("china",),
        "in": ("india",),
    }

    for kw in keywords:
        if kw["state"] not in {"HIGH_FIT", "MEDIUM_FIT"}:
            continue
        text = kw["keyword_display"].strip()
        lower = text.lower()
        if any(tok in lower for tok in soft_c_noise):
            continue
        if text.endswith("?") or lower.startswith(question_prefixes):
            continue
        word_count = len(text.split())
        if word_count > 5 and kw["source_type"] == "seed":
            continue

        gl_lower = kw["gl"].lower()
        foreign_geo = any(
            g_code != gl_lower and any(f" {m}" in f" {lower} " or lower.endswith(m) for m in markers)
            for g_code, markers in geo_markers.items()
        )
        if foreign_geo:
            continue

        if matches_competitor_brand(text, competitor_domains or []):
            continue

        group_key = (kw["gl"].upper(), kw["scenario_id"])
        variant_key = _close_variant_key(text)
        if variant_key in seen_variants[group_key]:
            continue
        seen_variants[group_key].add(variant_key)

        match_type = "[Exact]" if kw["state"] == "HIGH_FIT" and word_count <= 4 else '"Phrase"'
        ad_groups[group_key].append(
            {
                "keyword": lower,
                "state": kw["state"],
                "match_type": match_type,
                "volume": "UNKNOWN" if kw["search_volume"] is None else str(kw["search_volume"]),
            }
        )

    negatives = [r["pattern"] for r in rules]
    for extra in ("free", "no sign up", "reddit", "crack", "tutorial", "kostenlos", "無料"):
        if extra not in negatives:
            negatives.append(extra)
    for stem in extract_competitor_stems(competitor_domains or []):
        if stem not in negatives:
            negatives.append(stem)
    return dict(ad_groups), negatives


def generate_html_dashboard(pool: DomainPool, out_path: str) -> str:
    """Render a modern, executive-grade standalone HTML dashboard."""
    refresh_country_profiles_from_pool(pool)
    product_name = pool.get_meta("product_name", "Product Domain Model")
    arch = pool.get_meta("domain_architecture", {}) or {}
    domain_d = pool.get_domain_d()
    ks_meta = pool.get_meta("knowledge_system", {}) or {}
    keywords = pool.list_keywords()
    runs = pool.list_runs()
    competitors = pool.get_competitor_summary()
    competitor_domains: list[str] = pool.get_meta("competitor_domains", []) or []
    rules = pool.list_negative_rules()
    countries = pool.list_country_profiles()
    episodes = pool.list_episodes(limit=30)
    evidences_by_kw = _fetch_keyword_evidences(pool)

    total_kw = len(keywords)
    with_ev = sum(
        1
        for k in keywords
        if k["source_type"] == "seed"
        or str(k["source_type"]).startswith("csv_")
        or bool(k["parent_keyword"])
        or k["last_snapshot_id"] is not None
    )
    state_counts = Counter(k["state"] for k in keywords)
    reject_reasons = Counter(
        (k["rule_code"] or "UNKNOWN_RULE") for k in keywords if k["state"] == "REJECTED"
    )
    reject_summary_html = " · ".join(
        f"<code>{_esc(code)}</code>: {cnt}" for code, cnt in reject_reasons.most_common(6)
    )
    country_codes = sorted({k["gl"].upper() for k in keywords})
    ad_groups, negatives = _build_ad_recommendations(keywords, rules, competitor_domains)
    latest_verdict = runs[0]["gate_verdict"] if runs else "PENDING"
    has_volume_data = any(k["search_volume"] is not None for k in keywords)

    # 1. Country Opportunity Cards + Per-Country Optimal Keywords
    # (rendered after enriched_rows so each country shows its top P0/P1/P2 keywords)

    # 2. Domain Architecture HTML
    cap_cards = "".join(
        f"<div class='arch-item'><div class='arch-title'>{_esc(c.get('name',''))}</div>"
        f"<div class='muted'>痛点: {_esc(c.get('pain_point',''))}</div>"
        f"<div class='arch-out'>交付: {_esc(c.get('deliverable',''))}</div></div>"
        for c in arch.get("capabilities", [])
    )
    persona_cards = "".join(
        f"<div class='arch-item'><div class='arch-title'>{_esc(p.get('role',''))}</div>"
        f"<div class='muted'>{_esc(p.get('focus',''))}</div></div>"
        for p in arch.get("personas", [])
    )
    intent_cards = "".join(
        f"<div class='arch-item'><div class='arch-title'>{_esc(i.get('layer',''))}</div>"
        f"<div class='muted'><code>{_esc(i.get('examples',''))}</code></div></div>"
        for i in arch.get("intent_layers", [])
    )

    max_comp_hits = max((c["kw_count"] for c in competitors), default=1)
    comp_bars = "".join(
        f"<div class='comp-row'><div class='comp-name'><code>{_esc(c['domain'])}</code></div>"
        f"<div class='bar-bg'><div class='bar-fill emerald' style='width:{round(c['kw_count']/max_comp_hits*100,1)}%'></div></div>"
        f"<div class='comp-stat'>{c['kw_count']} 词 / {c['hit_count']} 次</div></div>"
        for c in competitors[:12]
    )

    # 3. Keyword & Evidence Rows (ranked by P0 -> P1 -> P2 -> DROP, separating Ads vs Organic)
    enriched_rows = []
    ad_total_hits = 0
    organic_total_hits = 0
    expansion_tree: dict[str, list[str]] = defaultdict(list)

    for k in keywords:
        kw_id = int(k["keyword_id"])
        round_num = int(k.get("round_num", 0) or 0)
        if k["parent_keyword"] and k["state"] != "REJECTED":
            expansion_tree[k["parent_keyword"]].append(
                f"{k['keyword_display']} (R{round_num} · {k['state']})"
            )

        evs = evidences_by_kw.get(kw_id, [])
        ad_evs = [e for e in evs if e["result_type"] == "ad"]
        org_evs = [e for e in evs if e["result_type"] != "ad"][:3]
        comp_cnt = len({e["domain"] for e in evs if e["is_competitor"] and e["domain"]})
        ad_total_hits += len(ad_evs)
        organic_total_hits += len(org_evs)

        prio, prio_score = compute_keyword_priority(
            keyword=k["keyword_display"],
            state=k["state"],
            source_type=k["source_type"],
            ad_count=len(ad_evs),
            comp_count=comp_cnt,
            search_volume=k["search_volume"],
            competitor_domains=competitor_domains,
        )
        enriched_rows.append((prio_score, prio, round_num, k, ad_evs, org_evs))

    enriched_rows.sort(key=lambda item: item[0], reverse=True)
    prio_counts = Counter(item[1] for item in enriched_rows)

    _freebie_tokens = {"free", "kostenlos", "gratuit", "gratis", "無料", "app", "apk", "crack", "download"}
    best_kws_by_gl: dict[str, list[str]] = defaultdict(list)
    seen_gl_var: dict[str, set[str]] = defaultdict(set)
    for _score, prio, _rd, k, _ads, _orgs in enriched_rows:
        if k["state"] not in {"HIGH_FIT", "MEDIUM_FIT"}:
            continue
        kw_low = k["keyword_display"].lower()
        if any(tok in kw_low.split() for tok in _freebie_tokens) or "無料" in kw_low:
            continue
        if prio in {"P0", "P1", "P2"} and not kw_low.endswith("?"):
            g = k["gl"].upper()
            vk = _close_variant_key(k["keyword_display"])
            if vk not in seen_gl_var[g] and len(best_kws_by_gl[g]) < 5:
                seen_gl_var[g].add(vk)
                best_kws_by_gl[g].append(f"[{prio}] {kw_low}")

    country_cards = []
    for c in countries:
        tier_cls = "tier1" if "Tier 1" in c["tier"] else ("tier2" if "Tier 2" in c["tier"] else "tier3")
        score = float(c["market_score"])
        g_code = c["gl"].upper()
        rec_kws = best_kws_by_gl.get(g_code, [])
        rec_html = (
            "<div class='rec-box'><div class='rec-title'>推荐切入词</div><div class='rec-list'>"
            + "".join(f"<span class='rec-pill'>{_esc(rk)}</span>" for rk in rec_kws)
            + "</div></div>"
            if rec_kws
            else ""
        )
        country_cards.append(
            f"<div class='mkt-card mkt-{tier_cls}'>"
            f"<div class='mkt-head'><div><strong>{_esc(c['country_name'])}</strong> "
            f"<span class='pill'>{_esc(g_code)}/{_esc(c['hl'])}</span></div>"
            f"<span class='tier {tier_cls}'>{_esc(c['tier'])}</span></div>"
            f"<div class='score-row'><div class='bar-bg'><div class='bar-fill {tier_cls}' style='width:{min(100, score)}%'></div></div>"
            f"<span class='score-num'>{score:.1f}</span></div>"
            f"<div class='mkt-metrics'>竞品命中: <b>{c['competitor_hits']}</b> · 本土下拉词: <b>{c['autocomplete_count']}</b> · 实时广告: <b>{c['ads_detected']}</b></div>"
            f"<div class='muted'>{_esc(c['rationale'])}</div>"
            f"{rec_html}"
            f"</div>"
        )

    STATE_LABELS = {
        "HIGH_FIT": "推荐主投",
        "MEDIUM_FIT": "建议测试",
        "DISCOVERED": "待筛选",
        "DRIFT_RISK": "高危跑偏",
        "REJECTED": "已拦截止损",
    }

    kw_table_rows = []
    hist_total_cost = 0.0
    hist_total_conv = 0.0
    hist_conv_kws = 0
    for _score, prio, round_num, k, ad_evs, org_evs in enriched_rows:
        ad_html = (
            "".join(
                f"<div class='ev-link'><span class='badge ad'>广告 #{e.get('position') or '-'}</span> "
                f"<a href='{_esc(e['url'])}' target='_blank' rel='noopener'>{_esc((e['title'] or e['url'])[:46])}</a></div>"
                for e in ad_evs[:3]
            )
            if ad_evs
            else "<span class='muted'>暂无广告</span>"
        )

        org_parts = [f"<span class='pill'>{_esc(k['source_type'])}</span>"]
        if k["parent_keyword"]:
            org_parts.append(f"<span class='muted'> ← {_esc(k['parent_keyword'])}</span>")
        for ev in org_evs:
            badge = "comp" if ev["is_competitor"] else ("noise" if ev["is_noise"] else "org")
            label = ev["domain"] or ev["url"][:28]
            org_parts.append(
                f"<div class='ev-link'><span class='badge {badge}'>{_esc(label)}</span> "
                f"<a href='{_esc(ev['url'])}' target='_blank' rel='noopener'>{_esc((ev['title'] or ev['url'])[:48])}</a></div>"
            )

        vol_num = k["search_volume"]
        vol_str = "<10 / 待定" if vol_num is None else f"{vol_num:,}"
        low_cpc = k.get("low_cpc_micros")
        high_cpc = k["cpc_micros"]
        if low_cpc is not None and high_cpc is not None and low_cpc != high_cpc:
            cpc_str = f"${low_cpc/1_000_000:.2f} ~ ${high_cpc/1_000_000:.2f}"
        elif high_cpc is not None:
            cpc_str = f"${high_cpc/1_000_000:.2f}"
        else:
            cpc_str = "待定"

        comp_idx = k.get("competition_index")
        comp_str = f"<div class='muted'>竞争指数: {comp_idx}/100</div>" if comp_idx is not None else ""

        h_clicks = k.get("hist_clicks") or 0
        h_cost = (k.get("hist_cost_micros") or 0) / 1_000_000
        h_conv = float(k.get("hist_conversions") or 0.0)
        hist_total_cost += h_cost
        hist_total_conv += h_conv
        if h_conv > 0:
            hist_conv_kws += 1
        hist_html = ""
        if h_clicks > 0 or h_cost > 0:
            cpl_str = f" · CPL ${h_cost/h_conv:.1f}" if h_conv > 0 else " · 0转化"
            hist_cls = "comp" if h_conv > 0 else "noise"
            hist_html = (
                f"<div style='margin-top:4px'><span class='badge {hist_cls}'>"
                f"历史: {h_clicks}点击 · ${h_cost:.1f} · {h_conv:.0f}转化{cpl_str}</span></div>"
            )

        state_label = "🏆 历史已出单" if h_conv > 0 else STATE_LABELS.get(k["state"], k["state"])
        rule_html = f"<div class='muted'>{_esc(k['rule_code'])}</div>" if k["rule_code"] else ""
        has_ad_flag = "1" if ad_evs else "0"
        is_actionable = "1" if (k["state"] in ("HIGH_FIT", "MEDIUM_FIT") or h_clicks > 0) else "0"
        kw_table_rows.append(
            f"<tr data-state='{_esc(k['state'])}' data-gl='{_esc(k['gl'].upper())}' "
            f"data-round='{round_num}' data-has-ad='{has_ad_flag}' data-prio='{_esc(prio)}' "
            f"data-actionable='{is_actionable}'>"
            f"<td><span class='prio prio-{_esc(prio)}'>{_esc(prio)}</span></td>"
            f"<td><strong>{_esc(k['keyword_display'])}</strong>{hist_html}</td>"
            f"<td><span class='pill'>R{round_num}</span> <span class='pill'>{_esc(k['gl'].upper())}</span></td>"
            f"<td><span class='state state-{_esc(k['state'])}'>{_esc(state_label)}</span>{rule_html}</td>"
            f"<td>{ad_html}</td>"
            f"<td>{''.join(org_parts)}</td>"
            f"<td class='num'><b>{vol_str}</b> / {cpc_str}{comp_str}</td>"
            f"</tr>"
        )

    tree_cards = "".join(
        f"<div class='arch-item'><div class='arch-title'>种子/父词：{_esc(parent)}</div>"
        f"<div class='muted'>扩出 {len(children)} 个词：{'、'.join(_esc(c) for c in children[:6])}"
        f"{' ...' if len(children) > 6 else ''}</div></div>"
        for parent, children in list(expansion_tree.items())[:9]
    )

    gl_options = "".join(f"<option value='{_esc(g)}'>{_esc(g)}</option>" for g in country_codes)

    # 4. Ad Groups
    ad_group_cards = []
    for (gl_code, scenario_id), items in sorted(ad_groups.items()):
        plain_lines = "\n".join(
            f"[{i['keyword']}]" if i["match_type"].startswith("[") else f"\"{i['keyword']}\""
            for i in items[:15]
        )
        li_items = "".join(
            f"<li><span class='pill'>{_esc(i['match_type'])}</span> <strong>{_esc(i['keyword'])}</strong> "
            f"<span class='muted'>({_esc(i['state'])})</span></li>"
            for i in items[:12]
        )
        ad_group_cards.append(
            f"<div class='ad-card'><div class='ad-head'><h4>[{_esc(gl_code)}] {_esc(scenario_id)} "
            f"<span class='muted'>({len(items)} 词)</span></h4>"
            f"<button class='copy-btn' onclick='copyText(this)' data-copy='{_esc(plain_lines)}'>复制词包</button></div>"
            f"<ul>{li_items}</ul></div>"
        )

    run_rows = "".join(
        f"<tr><td><code>{_esc(r['run_id'])}</code></td><td>{_esc(r['gl'].upper())}/{_esc(r['hl'])}</td>"
        f"<td class='num'>{r['api_calls']}</td><td class='num'>{r['discovered_count']}</td>"
        f"<td class='num'>{r['high_fit_count']}</td><td class='num'>{r['drift_count']}</td>"
        f"<td class='num'>{r['rejected_count']}</td><td><span class='pill'>{_esc(r['gate_verdict'])}</span></td></tr>"
        for r in runs
    )

    rule_rows = "".join(
        f"<tr><td><code>{_esc(r['pattern'])}</code></td><td><code>{_esc(r['rule_code'])}</code></td>"
        f"<td class='num'>{r['hit_count']}</td><td class='muted'>{_esc(r['reason'])}</td></tr>"
        for r in rules
    )

    maturity_stage = (
        "L2 · 结果关联决策模型（已接入真实搜索量/投放数据）"
        if has_volume_data
        else "L1 · 选词与意图校验决策模型（待接入 Google Ads 转化/Search Terms 数据升至 L2）"
    )
    comp_list_str = ", ".join(c["domain"] for c in competitors[:6]) or "暂未命中"
    high_fit_residuals = [
        k["keyword_display"] for k in keywords if k["state"] == "HIGH_FIT"
    ][:8]
    drift_residuals = [
        f"{k['keyword_display']} ({k['rule_code'] or k['state']})"
        for k in keywords
        if k["state"] in {"DRIFT_RISK", "REJECTED"}
    ][:8]
    d_ver = domain_d.get("version", 0)
    d_a = domain_d.get("A_private_boundaries", {})
    d_r = domain_d.get("R_market_residuals", {})
    d_bounds = ", ".join(d_a.get("product_boundaries", [])) or "从文档与否词池自动沉淀"
    d_what_is = d_a.get("what_it_is", "") or arch.get("positioning", product_name)
    d_what_not = ", ".join(d_a.get("what_it_is_not", [])) or "暂无"
    d_win = ", ".join(d_r.get("verified_winning_terms", [])[:8]) or ", ".join(high_fit_residuals) or "暂无"
    d_traps = ", ".join(d_r.get("drift_traps", [])[:6]) or ", ".join(drift_residuals) or "暂无"
    ks_devices = ", ".join(ks_meta.get("core_device_terms", [])) or "由产品页 + D 自动生成"
    ks_personas = ", ".join(ks_meta.get("buyer_personas", [])) or "B2B 商用买家"

    episode_rows = "".join(
        f"<tr><td><code>{_esc(e['episode_id'])}</code></td><td>{_esc(e['keyword_text'])}</td>"
        f"<td><span class='pill'>{_esc(e['human_response'])}</span></td>"
        f"<td><code>{_esc(e['failure_category'] or '-')}</code></td>"
        f"<td class='muted'>{_esc(e['observations'] or e['outcome'])}</td></tr>"
        for e in episodes
    )

    tier1_list = ", ".join(c["gl"].upper() for c in countries if "Tier 1" in c["tier"]) or "US"
    tier2_list = ", ".join(c["gl"].upper() for c in countries if "Tier 2" in c["tier"]) or "DE, JP, GB"
    strategy_note = (
        "已导入真实 Ads 搜索量数据，可按高搜索量 + HIGH_FIT 词放量。"
        if has_volume_data
        else "当前库内尚未导入 Google Ads 搜索量（所有词均为 UNKNOWN），建议优先在 Tier 1 国家用小预算跑出第一批 Search Terms。"
    )

    html_doc = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(product_name)} — Domain Keyword Radar</title>
<style>
  :root {{ --bg:#f8fafc; --card:#ffffff; --border:#e2e8f0; --text:#0f172a; --muted:#64748b; --indigo:#4f46e5; --sky:#0ea5e9; --emerald:#10b981; --amber:#f59e0b; --rose:#ef4444; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"PingFang SC","Microsoft YaHei",sans-serif; background:var(--bg); color:var(--text); line-height:1.55; }}
  header {{ background:#ffffff; border-bottom:1px solid var(--border); padding:20px 32px; position:sticky; top:0; z-index:20; }}
  .head-wrap {{ max-width:1320px; margin:0 auto; display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:12px; }}
  header h1 {{ margin:0; font-size:20px; font-weight:700; letter-spacing:-0.01em; }}
  header p {{ margin:2px 0 0; color:var(--muted); font-size:13px; }}
  .nav-tabs {{ display:flex; gap:6px; flex-wrap:wrap; }}
  .tab {{ background:#f1f5f9; color:#334155; border:1px solid transparent; border-radius:8px; padding:8px 14px; cursor:pointer; font-size:13px; font-weight:600; transition:all .15s; }}
  .tab:hover {{ background:#e2e8f0; }}
  .tab.active {{ background:var(--indigo); color:#ffffff; }}
  main {{ max-width:1320px; margin:24px auto; padding:0 24px 64px; }}
  .kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(190px,1fr)); gap:14px; margin-bottom:22px; }}
  .kpi {{ background:var(--card); border:1px solid var(--border); border-radius:12px; padding:16px 18px; box-shadow:0 1px 2px rgba(15,23,42,.04); }}
  .kpi .label {{ color:var(--muted); font-size:12px; font-weight:600; }}
  .kpi .val {{ font-size:26px; font-weight:700; margin-top:6px; color:var(--text); font-variant-numeric:tabular-nums; }}
  .kpi .sub {{ font-size:12px; color:var(--muted); margin-top:2px; }}
  .panel {{ display:none; }}
  .panel.active {{ display:block; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:14px; padding:22px; margin-bottom:18px; box-shadow:0 1px 3px rgba(15,23,42,.04); }}
  .card h2,.card h3 {{ margin:0 0 14px; font-size:16px; }}
  .grid-2 {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(380px,1fr)); gap:18px; }}
  .grid-3 {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(320px,1fr)); gap:16px; }}
  .mkt-card,.ad-card,.arch-item {{ border:1px solid var(--border); border-radius:12px; padding:16px 18px; background:#ffffff; box-shadow:0 1px 2px rgba(15,23,42,.03); transition:transform .12s, box-shadow .12s; }}
  .mkt-card:hover {{ transform:translateY(-2px); box-shadow:0 6px 16px rgba(15,23,42,.06); }}
  .mkt-tier1 {{ border-left:4px solid var(--emerald); background:linear-gradient(180deg,#f0fdf4 0%,#ffffff 42%); }}
  .mkt-tier2 {{ border-left:4px solid var(--sky); background:linear-gradient(180deg,#f0f9ff 0%,#ffffff 42%); }}
  .mkt-tier3 {{ border-left:4px solid #cbd5e1; }}
  .mkt-head,.ad-head {{ display:flex; justify-content:space-between; align-items:center; gap:8px; margin-bottom:10px; }}
  .mkt-title {{ display:flex; align-items:center; gap:6px; flex-wrap:wrap; font-size:15px; }}
  .score-row {{ display:flex; align-items:center; gap:10px; margin:8px 0 10px; }}
  .bar-bg {{ flex:1; height:8px; background:#e2e8f0; border-radius:999px; overflow:hidden; }}
  .bar-fill {{ height:100%; background:linear-gradient(90deg,var(--indigo),var(--sky)); border-radius:999px; }}
  .bar-fill.tier1 {{ background:linear-gradient(90deg,#059669,#34d399); }}
  .bar-fill.tier2 {{ background:linear-gradient(90deg,#0284c7,#38bdf8); }}
  .bar-fill.tier3 {{ background:#94a3b8; }}
  .bar-fill.emerald {{ background:linear-gradient(90deg,#059669,#34d399); }}
  .score-num {{ font-weight:700; font-size:14px; color:var(--text); width:38px; text-align:right; }}
  .mkt-metrics {{ font-size:12px; color:#475569; margin-bottom:10px; line-height:1.5; }}
  .tier {{ white-space:nowrap; flex-shrink:0; padding:3px 10px; border-radius:999px; font-size:11px; font-weight:700; }}
  .tier1 {{ background:#dcfce7; color:#15803d; }}
  .tier2 {{ background:#e0f2fe; color:#0369a1; }}
  .tier3 {{ background:#f1f5f9; color:#475569; }}
  .rec-box {{ margin-top:8px; padding-top:10px; border-top:1px dashed #e2e8f0; }}
  .rec-label {{ font-size:11px; font-weight:700; color:var(--muted); margin-bottom:6px; text-transform:uppercase; letter-spacing:.03em; }}
  .rec-tags {{ display:flex; flex-wrap:wrap; gap:6px; }}
  .rec-pill {{ display:inline-block; background:#f8fafc; border:1px solid #e2e8f0; color:#1e293b; padding:3px 9px; border-radius:7px; font-size:12px; font-weight:500; }}
  .arch-title {{ font-weight:700; font-size:14px; margin-bottom:4px; color:var(--text); }}
  .arch-out {{ font-size:12px; color:var(--indigo); font-weight:600; margin-top:4px; }}
  .comp-row {{ display:grid; grid-template-columns:150px 1fr 110px; align-items:center; gap:12px; margin-bottom:10px; font-size:13px; }}
  .comp-stat {{ text-align:right; color:var(--muted); font-size:12px; }}
  table {{ width:100%; border-collapse:collapse; font-size:13px; }}
  th,td {{ text-align:left; padding:10px 8px; border-bottom:1px solid var(--border); vertical-align:top; }}
  th {{ color:var(--muted); font-weight:600; font-size:12px; background:#f8fafc; }}
  td.num {{ font-variant-numeric:tabular-nums; white-space:nowrap; }}
  code {{ background:#f1f5f9; color:#3730a3; padding:2px 6px; border-radius:5px; font-size:12px; }}
  a {{ color:var(--indigo); text-decoration:none; }}
  a:hover {{ text-decoration:underline; }}
  .muted {{ color:var(--muted); font-size:12px; }}
  .pill {{ display:inline-block; background:#f1f5f9; color:#334155; padding:2px 8px; border-radius:999px; font-size:11px; font-weight:600; }}
  .badge,.state {{ display:inline-block; padding:2px 7px; border-radius:6px; font-size:11px; font-weight:600; }}
  .badge.comp {{ background:#dcfce7; color:#15803d; }}
  .badge.ad {{ background:#fef3c7; color:#b45309; }}
  .badge.noise {{ background:#fee2e2; color:#b91c1c; }}
  .badge.org {{ background:#f1f5f9; color:#475569; }}
  .ev-link {{ margin-top:3px; font-size:12px; }}
  .state-HIGH_FIT {{ background:#dcfce7; color:#15803d; }}
  .state-MEDIUM_FIT {{ background:#e0f2fe; color:#0369a1; }}
  .state-DISCOVERED {{ background:#f1f5f9; color:#475569; }}
  .state-DRIFT_RISK {{ background:#fef3c7; color:#b45309; }}
  .state-REJECTED {{ background:#fee2e2; color:#b91c1c; }}
  .prio {{ display:inline-block; padding:2px 8px; border-radius:6px; font-size:11px; font-weight:800; }}
  .prio-P0 {{ background:#4f46e5; color:#ffffff; }}
  .prio-P1 {{ background:#0ea5e9; color:#ffffff; }}
  .prio-P2 {{ background:#e2e8f0; color:#334155; }}
  .prio-DROP {{ background:#fee2e2; color:#b91c1c; }}
  .filters {{ display:flex; gap:10px; flex-wrap:wrap; margin-bottom:14px; }}
  input,select {{ background:#fff; color:var(--text); border:1px solid var(--border); border-radius:8px; padding:8px 12px; font-size:13px; }}
  textarea {{ width:100%; min-height:95px; border:1px solid var(--border); border-radius:8px; padding:10px; font-family:monospace; font-size:12px; background:#f8fafc; }}
  .copy-btn {{ background:#eef2ff; color:var(--indigo); border:1px solid #c7d2fe; border-radius:6px; padding:4px 10px; font-size:12px; font-weight:600; cursor:pointer; }}
  .copy-btn:hover {{ background:#e0e7ff; }}
</style>
</head>
<body>
<header>
  <div class="head-wrap">
    <div>
      <h1>{_esc(product_name)}</h1>
      <p>Domain Keyword Radar · 国家推荐 · 产品领域模型 · 真实检索证据 · 投放策略</p>
    </div>
    <div class="nav-tabs">
      <button class="tab active" onclick="showTab('markets', this)">1. 推荐投放国家</button>
      <button class="tab" onclick="showTab('model', this)">2. 产品领域模型</button>
      <button class="tab" onclick="showTab('kw', this)">3. 关键词与证据链</button>
      <button class="tab" onclick="showTab('ads', this)">4. 实际投放推荐</button>
      <button class="tab" onclick="showTab('strategy', this)">5. Google 投放策略</button>
    </div>
  </div>
</header>

<main>
  <section class="kpis">
    <div class="kpi"><div class="label">覆盖国家 / 市场</div><div class="val">{len(countries) or len(country_codes)}</div><div class="sub">{_esc(', '.join(country_codes))}</div></div>
    <div class="kpi"><div class="label">真实检索词总数</div><div class="val">{total_kw}</div><div class="sub">证据完整率 {with_ev}/{total_kw}</div></div>
    <div class="kpi"><div class="label">推荐主投词 (已验证)</div><div class="val" style="color:var(--emerald)">{state_counts.get('HIGH_FIT', 0)}</div><div class="sub">历史出单词 {hist_conv_kws} · 建议测试 {state_counts.get('MEDIUM_FIT', 0)}</div></div>
    <div class="kpi"><div class="label">已拦截止损废词</div><div class="val" style="color:var(--rose)">{state_counts.get('REJECTED', 0)}</div><div class="sub">沉淀否定规则 {len(rules)} 条</div></div>
    <div class="kpi"><div class="label">历史实战转化 / 花费</div><div class="val" style="font-size:18px;color:var(--indigo)">{f'{hist_total_conv:.0f} 转化 / ${hist_total_cost:,.0f}' if hist_total_cost > 0 else _esc(latest_verdict)}</div><div class="sub">迭代轮次 {len(runs)} 次</div></div>
  </section>

  <section id="tab-markets" class="panel active">
    <div class="card">
      <h2>推荐投放国家矩阵（基于实时 Google SERP 竞品密度 + 本土 Autocomplete 深度 + 广告竞争度）</h2>
      <div class="grid-3">{''.join(country_cards) or '<p class="muted">尚未运行多国家探测，请运行 probe-markets。</p>'}</div>
    </div>
  </section>

  <section id="tab-model" class="panel">
    <div class="card">
      <h2>飞轮闭环：领域模型 <code>D v{d_ver}</code> → 知识体系 <code>KS</code> → <code>P0/P1</code> 关键词 <span class="pill">{_esc(maturity_stage)}</span></h2>
      <p class="muted"><strong>工作流：</strong>只有大模型未知的 <code>D (A ∪ R)</code> 才会注入先验，生成完整知识体系 <code>KS</code> 并产出种子去 Google 实测；实测残差再自动反哺优化 <code>D</code>。</p>
      <div class="grid-3">
        <div class="arch-item">
          <div class="arch-title">1. Layer 0 · 知识底座与排异边界 (A)</div>
          <div class="muted">• <strong>本体定义</strong>：{_esc(d_what_is)}<br>• <strong>排异边界 (What it is NOT)</strong>：{_esc(d_what_not)}<br>• <strong>否定规则</strong>：{len(rules)} 条（拦截 {state_counts.get('REJECTED', 0)} 词）<br>• <strong>真竞品锚点</strong>：<code>{_esc(comp_list_str)}</code></div>
        </div>
        <div class="arch-item">
          <div class="arch-title">2. 领域模型 D · 实测残差 (R)</div>
          <div class="muted">• <strong>实测高意图词</strong>：<code>{_esc(d_win)}</code><br>• <strong>实测跑偏陷阱</strong>：<code>{_esc(d_traps)}</code></div>
        </div>
        <div class="arch-item">
          <div class="arch-title">3. 知识体系 KS → P0/P1 收敛</div>
          <div class="muted">• <strong>核心设备词根</strong>：<code>{_esc(ks_devices)}</code><br>• <strong>目标买单角色</strong>：{_esc(ks_personas)}<br>• <strong>当前收敛</strong>：<b>P0 {prio_counts.get('P0', 0)} 个</b> / <b>P1 {prio_counts.get('P1', 0)} 个</b></div>
        </div>
      </div>
      <div style="margin-top:16px"><h3>种子裂变路径示例（KS 种子 → Google 实测扩词）</h3><div class="grid-3">{tree_cards or '<p class="muted">运行 expand 后这里会展示扩词树</p>'}</div></div>
    </div>
    <div class="card">
      <h3>人类纠正 Episode 记录（最便宜的 P0 监督信号）</h3>
      <table><thead><tr><th>Episode ID</th><th>关键词 / 模式</th><th>人工决策</th><th>结构归因</th><th>备注 / 结果</th></tr></thead>
      <tbody>{episode_rows or '<tr><td colspan="5" class="muted">暂无人工纠正记录；可使用 <code>review-kw</code> 或 <code>add-rule</code> 沉淀每次人工审批与否决。</td></tr>'}</tbody></table>
    </div>
    <div class="grid-2">
      <div class="card"><h3>同赛道竞品 SERP 占领分布</h3>{comp_bars or '<p class="muted">暂无竞品数据</p>'}</div>
      <div class="card"><h3>迭代台账 (Iteration Ledger)</h3>
        <table><thead><tr><th>Run ID</th><th>市场</th><th>Calls</th><th>新词</th><th>HIGH</th><th>跑偏</th><th>拦截</th><th>门控</th></tr></thead>
        <tbody>{run_rows}</tbody></table>
      </div>
    </div>
    <div class="card"><h3>Fail-Closed 否定边界规则池</h3>
      <p class="muted"><strong>拦截原因分布：</strong>{reject_summary_html or '暂无拦截记录'}</p>
      <table><thead><tr><th>词根模式</th><th>规则代码</th><th>命中数</th><th>拦截原因</th></tr></thead>
      <tbody>{rule_rows}</tbody></table>
    </div>
  </section>

  <section id="tab-kw" class="panel card">
    <h2>全量关键词池：投放优先级 × 广告位 × 实际自然检索结果</h2>
    <p class="muted">优先级分布：<b>P0 主投 {prio_counts.get('P0', 0)}</b> · <b>P1 蓝海测试 {prio_counts.get('P1', 0)}</b> · <b>P2 备选 {prio_counts.get('P2', 0)}</b> · <b>DROP 淘汰 {prio_counts.get('DROP', 0)}</b> ｜ 广告位结果 <b>{ad_total_hits}</b> 条 · 自然检索结果 <b>{organic_total_hits}</b> 条</p>
    <div class="filters">
      <input id="qFilter" placeholder="搜索关键词 / 竞品域名..." oninput="filterRows()">
      <select id="pFilter" onchange="filterRows()">
        <option value="">全部优先级</option>
        <option value="P0">P0 · 立刻主投</option>
        <option value="P1">P1 · 蓝海测试</option>
        <option value="P2">P2 · 备选拓展</option>
        <option value="DROP">DROP · 淘汰/否定</option>
      </select>
      <select id="gFilter" onchange="filterRows()"><option value="">全部国家</option>{gl_options}</select>
      <select id="rFilter" onchange="filterRows()">
        <option value="">全部层级</option>
        <option value="0">Round 0 (初始种子)</option>
        <option value="1">Round 1 (第1层扩词)</option>
        <option value="2">Round 2 (第2层扩词)</option>
      </select>
      <select id="adFilter" onchange="filterRows()">
        <option value="">广告 + 自然全部</option>
        <option value="1">仅看有广告的词</option>
        <option value="0">仅看无广告的词</option>
      </select>
      <select id="sFilter" onchange="filterRows()">
        <option value="">全部状态</option>
        <option value="HIGH_FIT">推荐主投 / 历史出单</option>
        <option value="MEDIUM_FIT">建议测试</option>
        <option value="DISCOVERED">待筛选</option>
        <option value="DRIFT_RISK">高危跑偏</option>
        <option value="REJECTED">已拦截止损</option>
      </select>
      <select id="vFilter" onchange="filterRows()">
        <option value="1" selected>仅看有效可投词 (默认)</option>
        <option value="">查看全量词库 (含已拦截)</option>
      </select>
    </div>
    <table id="kwTable">
      <thead><tr><th>优先级</th><th>关键词</th><th>层级 / 国家</th><th>状态</th><th>赞助商广告 (Ads)</th><th>实际自然检索 (Organic &amp; 来源)</th><th>月搜索量 / CPC</th></tr></thead>
      <tbody>{''.join(kw_table_rows)}</tbody>
    </table>
  </section>

  <section id="tab-ads" class="panel">
    <div class="card">
      <h2>按国家 × 场景拆分的 Ad Group 推荐词包</h2>
      <p class="muted"><strong>Gate 2 商业数据门禁：</strong>{ '已接入真实搜索量与 CPC，可直接按组投放。' if has_volume_data else '当前词包尚未接入 Keyword Planner 搜索量（Volume=UNKNOWN），请先将下方词包粘进 Google Ads 规划师查量并通过 <code>ingest-csv</code> 过 Gate 2 后再正式放量。' }</p>
      <div class="grid-2">{''.join(ad_group_cards) or '<p class="muted">暂无推荐词包。</p>'}</div>
    </div>
    <div class="card">
      <div class="ad-head"><h3>Google Ads 首批否定关键词（全系列通用）</h3>
      <button class="copy-btn" onclick="copyText(this)" data-copy="{_esc(chr(10).join(negatives))}">复制全部否定词</button></div>
      <textarea readonly>{_esc(chr(10).join(negatives))}</textarea>
    </div>
  </section>

  <section id="tab-strategy" class="panel card">
    <h2>Google Ads 分阶段投放策略</h2>
    <p><strong>数据状态：</strong>{_esc(strategy_note)}</p>
    <div class="grid-3">
      <div class="arch-item">
        <div class="arch-title">Phase 1 · Tier 1 国家冷启动（第 1–14 天）</div>
        <div class="muted">优先国家：<code>{_esc(tier1_list)}</code><br>只开 <code>[Exact]</code> 和 <code>"Phrase"</code>，严禁 Broad Match；出价用 <em>Maximize Clicks + CPC 上限</em>，先拿真实 Search Terms。</div>
      </div>
      <div class="arch-item">
        <div class="arch-title">Phase 2 · Search Terms 回流自迭代（第 14 天）</div>
        <div class="muted">导出 Search Terms 与 Keyword Planner CSV，通过 <code>ingest-csv</code> 替换 <code>UNKNOWN</code>，跑偏词用 <code>add-rule</code> 永久沉淀进否定规则池。</div>
      </div>
      <div class="arch-item">
        <div class="arch-title">Phase 3 · Tier 2 本土化复制与扩量</div>
        <div class="muted">次优国家：<code>{_esc(tier2_list)}</code><br>用本土母语关键词独立建组并匹配对应语言落地页，达标组切换至 <em>Maximize Conversions</em>。</div>
      </div>
    </div>
  </section>
</main>

<script>
function showTab(id, btn) {{
  document.querySelectorAll('.panel').forEach(p => p.classList.remove('active'));
  document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
  document.getElementById('tab-' + id).classList.add('active');
  btn.classList.add('active');
}}
function filterRows() {{
  const q = document.getElementById('qFilter').value.toLowerCase();
  const p = document.getElementById('pFilter').value;
  const g = document.getElementById('gFilter').value;
  const r = document.getElementById('rFilter').value;
  const ad = document.getElementById('adFilter').value;
  const s = document.getElementById('sFilter').value;
  const v = document.getElementById('vFilter').value;
  document.querySelectorAll('#kwTable tbody tr').forEach(tr => {{
    const text = tr.innerText.toLowerCase();
    const pr = tr.getAttribute('data-prio');
    const gl = tr.getAttribute('data-gl');
    const rd = tr.getAttribute('data-round');
    const hasAd = tr.getAttribute('data-has-ad');
    const st = tr.getAttribute('data-state');
    const act = tr.getAttribute('data-actionable');
    tr.style.display = ((!q || text.includes(q)) && (!p || pr === p) && (!g || gl === g) && (!r || rd === r) && (!ad || hasAd === ad) && (!s || st === s) && (!v || act === v)) ? '' : 'none';
  }});
}}
filterRows();
function copyText(btn) {{
  navigator.clipboard.writeText(btn.getAttribute('data-copy')).then(() => {{
    const old = btn.innerText;
    btn.innerText = '已复制';
    setTimeout(() => btn.innerText = old, 1200);
  }});
}}
</script>
</body>
</html>
"""
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html_doc)
    return out_path


def generate_portfolio_dashboard(db_paths: list[str], out_path: str) -> str:
    """Combine multiple product SQLite DBs into one unified multi-product HTML dashboard."""
    import os
    import tempfile

    sections: list[tuple[str, str, int, int, int]] = []
    with tempfile.TemporaryDirectory() as tmp:
        for idx, db_path in enumerate(db_paths):
            if not os.path.exists(db_path):
                continue
            pool = DomainPool(db_path)
            try:
                name = pool.get_meta("product_name", os.path.basename(db_path))
                kws = pool.list_keywords()
                high_cnt = sum(1 for k in kws if k["state"] == "HIGH_FIT")
                mkt_cnt = len(pool.list_country_profiles())
                single_html = os.path.join(tmp, f"p_{idx}.html")
                generate_html_dashboard(pool, single_html)
                with open(single_html, "r", encoding="utf-8") as f:
                    raw = f.read()
                sections.append((name, raw, len(kws), high_cnt, mkt_cnt))
            finally:
                pool.close()

    if not sections:
        raise SystemExit("No valid databases provided for portfolio dashboard.")

    buttons = []
    cards = []
    frames = []
    for idx, (name, raw_html, total_kw, high_cnt, mkt_cnt) in enumerate(sections):
        active = "active" if idx == 0 else ""
        buttons.append(
            f"<button class='p-btn {active}' onclick='switchProduct({idx}, this)'>{_esc(name)}</button>"
        )
        cards.append(
            f"<div class='p-stat'><strong>{_esc(name)}</strong>"
            f"<div class='muted'>词数 {total_kw} · HIGH_FIT {high_cnt} · 探测国家 {mkt_cnt}</div></div>"
        )
        srcdoc = html.escape(raw_html, quote=True)
        disp = "block" if idx == 0 else "none"
        frames.append(
            f"<iframe id='pframe-{idx}' class='p-frame' style='display:{disp}' srcdoc=\"{srcdoc}\"></iframe>"
        )

    portfolio_html = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Domain Keyword Radar — 多产品统一看板</title>
<style>
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"PingFang SC","Microsoft YaHei",sans-serif; background:#0f172a; color:#e2e8f0; display:flex; flex-direction:column; height:100vh; }}
  .topbar {{ background:#0f172a; border-bottom:1px solid #334155; padding:12px 20px; display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:10px; }}
  .brand {{ font-weight:700; font-size:16px; color:#f8fafc; }}
  .p-tabs {{ display:flex; gap:8px; flex-wrap:wrap; }}
  .p-btn {{ background:#1e293b; color:#cbd5e1; border:1px solid #334155; border-radius:8px; padding:7px 14px; font-size:13px; font-weight:600; cursor:pointer; }}
  .p-btn.active {{ background:#4f46e5; color:#fff; border-color:#4f46e5; }}
  .summary-bar {{ background:#111827; border-bottom:1px solid #1f2937; padding:8px 20px; display:flex; gap:18px; flex-wrap:wrap; font-size:12px; }}
  .p-stat .muted {{ color:#94a3b8; }}
  .p-frame {{ flex:1; width:100%; border:none; background:#f8fafc; }}
</style>
</head>
<body>
  <div class="topbar">
    <div class="brand">Domain Keyword Radar · 多产品总控台</div>
    <div class="p-tabs">{''.join(buttons)}</div>
  </div>
  <div class="summary-bar">{''.join(cards)}</div>
  {''.join(frames)}
<script>
function switchProduct(idx, btn) {{
  document.querySelectorAll('.p-frame').forEach(f => f.style.display = 'none');
  document.querySelectorAll('.p-btn').forEach(b => b.classList.remove('active'));
  document.getElementById('pframe-' + idx).style.display = 'block';
  btn.classList.add('active');
}}
</script>
</body>
</html>
"""
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(portfolio_html)
    return out_path
