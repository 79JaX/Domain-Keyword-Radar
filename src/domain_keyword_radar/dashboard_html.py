"""Executive-grade interactive HTML frontend for Domain Keyword Radar."""

from __future__ import annotations

import html
from collections import Counter, defaultdict
from typing import Any

from .dashboard_visuals import (
    country_flag,
    get_product_visual,
    render_country_bar_svg,
    render_hist_waste_svg,
    render_hist_win_svg,
    render_pool_donut_svg,
)
from .evaluator import compute_keyword_priority, extract_competitor_stems, matches_competitor_brand
from .google_audit import (
    build_launch_blueprint,
    extract_product_account_health,
    resolve_business_context,
)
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
        f"<div class='comp-row'>"
        f"<div class='comp-name'>"
        f"<img class='fav' src='https://www.google.com/s2/favicons?domain={_esc(c['domain'])}&sz=32' alt='' onerror=\"this.style.display='none'\">"
        f"<code>{_esc(c['domain'])}</code></div>"
        f"<div class='bar-bg'><div class='bar-fill emerald' style='width:{round(c['kw_count']/max_comp_hits*100,1)}%'></div></div>"
        f"<div class='comp-stat'>{c['kw_count']} 词 / {c['hit_count']} 次</div></div>"
        for c in competitors[:12]
    )

    # 3. Keyword & Evidence Rows (ranked by P0 -> P1 -> P2 -> DROP, separating Ads vs Organic)
    enriched_rows = []
    ad_total_hits = 0
    organic_total_hits = 0
    expansion_tree: dict[str, list[tuple[str, int, str]]] = defaultdict(list)

    for k in keywords:
        kw_id = int(k["keyword_id"])
        round_num = int(k.get("round_num", 0) or 0)
        if k["parent_keyword"] and k["state"] != "REJECTED":
            expansion_tree[k["parent_keyword"]].append(
                (k["keyword_display"], round_num, k["state"])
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
        flag = country_flag(g_code)
        rec_kws = best_kws_by_gl.get(g_code, [])
        rec_html = (
            "<div class='rec-box'><div class='rec-label'>推荐切入词（点击复制）</div><div class='rec-tags'>"
            + "".join(
                f"<span class='rec-pill' title='点击复制' onclick='copyPill(this)' data-copy='{_esc(rk.split('] ', 1)[-1])}'>{_esc(rk)}</span>"
                for rk in rec_kws
            )
            + "</div></div>"
            if rec_kws
            else ""
        )
        country_cards.append(
            f"<div class='mkt-card mkt-{tier_cls}'>"
            f"<div class='mkt-head'><div class='mkt-title'><span class='flag-icon'>{flag}</span><strong>{_esc(c['country_name'])}</strong> "
            f"<span class='pill'>{_esc(g_code)}/{_esc(c['hl'])}</span></div>"
            f"<span class='tier {tier_cls}'>{_esc(c['tier'])}</span></div>"
            f"<div class='score-row'><div class='bar-bg'><div class='bar-fill {tier_cls}' style='width:{min(100, score)}%'></div></div>"
            f"<span class='score-num'>{score:.1f}</span></div>"
            f"<div class='mkt-stat-grid'>"
            f"<div class='mkt-stat-box'><span>竞品命中</span><b>{c['competitor_hits']}</b></div>"
            f"<div class='mkt-stat-box'><span>本土词深度</span><b>{c['autocomplete_count']}</b></div>"
            f"<div class='mkt-stat-box'><span>实时广告位</span><b>{c['ads_detected']}</b></div>"
            f"</div>"
            f"<div class='muted mkt-rationale'>{_esc(c['rationale'])}</div>"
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

    def _render_chips(items: list[str], cls: str = "chip-slate", limit: int = 6, empty: str = "暂无") -> str:
        clean = [str(x).strip() for x in items if str(x).strip()]
        if not clean:
            return f"<span class='muted'>{_esc(empty)}</span>"
        shown = clean[:limit]
        html_parts = [f"<span class='chip {cls}'>{_esc(x)}</span>" for x in shown]
        if len(clean) > limit:
            html_parts.append(f"<span class='chip chip-more'>+{len(clean) - limit} 更多</span>")
        return "".join(html_parts)

    _state_rank = {"HIGH_FIT": 0, "MEDIUM_FIT": 1, "DISCOVERED": 2, "DRIFT_RISK": 3}
    tree_card_items = []
    for parent, children in list(expansion_tree.items())[:9]:
        sorted_ch = sorted(children, key=lambda t: (_state_rank.get(t[2], 9), t[1]))
        high_c = sum(1 for _, _, st in sorted_ch if st == "HIGH_FIT")
        med_c = sum(1 for _, _, st in sorted_ch if st == "MEDIUM_FIT")
        ch_chips = []
        for kw_disp, rd_n, st in sorted_ch[:6]:
            dot_cls = (
                "dot-green"
                if st == "HIGH_FIT"
                else ("dot-sky" if st == "MEDIUM_FIT" else ("dot-amber" if st == "DRIFT_RISK" else "dot-slate"))
            )
            st_title = STATE_LABELS.get(st, st)
            ch_chips.append(
                f"<span class='seed-chip' title='{_esc(st_title)} · Round {rd_n}'>"
                f"<i class='seed-dot {dot_cls}'></i>{_esc(kw_disp)}"
                f"<em class='seed-rd'>R{rd_n}</em></span>"
            )
        if len(sorted_ch) > 6:
            ch_chips.append(f"<span class='chip chip-more'>+{len(sorted_ch) - 6} 词</span>")
        summary_pill = (
            f"<span class='pill pill-green'>主投 {high_c}</span>"
            if high_c
            else (f"<span class='pill pill-sky'>测试 {med_c}</span>" if med_c else "")
        )
        tree_card_items.append(
            f"<div class='seed-card'>"
            f"<div class='seed-head'><div class='seed-title'>🌱 {_esc(parent)}</div>"
            f"<div class='seed-badges'>{summary_pill}<span class='pill'>共 {len(sorted_ch)} 词</span></div></div>"
            f"<div class='chip-group'>{''.join(ch_chips)}</div>"
            f"</div>"
        )
    tree_cards = "".join(tree_card_items)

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
    high_fit_residuals = [
        k["keyword_display"] for k in keywords if k["state"] == "HIGH_FIT"
    ][:8]
    drift_residuals_raw = [
        (k["keyword_display"], k["rule_code"] or k["state"])
        for k in keywords
        if k["state"] in {"DRIFT_RISK", "REJECTED"}
    ][:8]
    d_ver = domain_d.get("version", 0)
    d_a = domain_d.get("A_private_boundaries", {})
    d_r = domain_d.get("R_market_residuals", {})
    d_what_is = d_a.get("what_it_is", "") or arch.get("positioning", product_name)

    comp_chips_html = (
        "".join(
            f"<span class='chip chip-slate'>"
            f"<img class='chip-fav' src='https://www.google.com/s2/favicons?domain={_esc(c['domain'])}&sz=32' alt='' onerror=\"this.style.display='none'\">"
            f"{_esc(c['domain'])}</span>"
            for c in competitors[:6]
        )
        or "<span class='muted'>暂未命中</span>"
    )
    not_chips_html = _render_chips(d_a.get("what_it_is_not", []), "chip-red", limit=6, empty="暂无显式排异项")
    win_list = list(d_r.get("verified_winning_terms", [])[:8]) or high_fit_residuals
    win_chips_html = _render_chips(win_list, "chip-green", limit=6, empty="暂无")

    raw_traps = list(d_r.get("drift_traps", [])[:6])
    trap_chip_parts = []
    if raw_traps:
        for t in raw_traps[:5]:
            t_str = str(t)
            base_kw = t_str.split(" (", 1)[0].strip()
            reason_tip = t_str.split(" (", 1)[1].rstrip(")") if " (" in t_str else "已拦截跑偏词"
            trap_chip_parts.append(
                f"<span class='chip chip-red' title='{_esc(reason_tip)}'>✕ {_esc(base_kw)}</span>"
            )
        if len(raw_traps) > 5:
            trap_chip_parts.append(f"<span class='chip chip-more'>+{len(raw_traps) - 5} 更多</span>")
    else:
        for kw_d, r_code in drift_residuals_raw[:5]:
            trap_chip_parts.append(
                f"<span class='chip chip-red' title='{_esc(r_code)}'>✕ {_esc(kw_d)}</span>"
            )
        if len(drift_residuals_raw) > 5:
            trap_chip_parts.append(f"<span class='chip chip-more'>+{len(drift_residuals_raw) - 5} 更多</span>")
    trap_chips_html = "".join(trap_chip_parts) or "<span class='muted'>暂无</span>"

    device_chips_html = _render_chips(
        ks_meta.get("core_device_terms", []), "chip-indigo", limit=6, empty="由产品页 + D 自动生成"
    )
    persona_chips_html = _render_chips(
        ks_meta.get("buyer_personas", []), "chip-sky", limit=5, empty="B2B 商用买家"
    )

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

    vis = get_product_visual(product_name)
    history_source = pool.get_meta("history_source", {}) or {}
    country_bar_svg = render_country_bar_svg(countries)
    pool_donut_svg = render_pool_donut_svg(state_counts, prio_counts, total_kw)

    # Build Historical Performance datasets (Winning vs Wasted Spend + Brand vs Non-Brand Split)
    _brand_tokens = ("fjd", "trion", "svea", "sveabot", "fj dynamics", "fjdynamics")
    hist_win_rows: list[dict[str, Any]] = []
    hist_waste_rows: list[dict[str, Any]] = []
    hist_total_clicks = 0
    b_cnt = nb_cnt = 0
    b_cost = nb_cost = 0.0
    b_conv = nb_conv = 0.0
    for _score, _prio, _rd, k, _ads, _orgs in enriched_rows:
        hc = int(k.get("hist_clicks") or 0)
        hcost = float(k.get("hist_cost_micros") or 0) / 1_000_000.0
        hconv = float(k.get("hist_conversions") or 0.0)
        if hc <= 0 and hcost <= 0 and hconv <= 0:
            continue
        hist_total_clicks += hc
        kw_low = k["keyword_display"].lower()
        is_brand = any(bt in kw_low for bt in _brand_tokens)
        if is_brand:
            b_cnt += 1
            b_cost += hcost
            b_conv += hconv
        else:
            nb_cnt += 1
            nb_cost += hcost
            nb_conv += hconv
        is_overlap = str(k.get("source_type") or "") not in {"google_ads_search_term", "peer_line_history"}
        item = {
            "keyword": k["keyword_display"],
            "clicks": hc,
            "cost": hcost,
            "conv": hconv,
            "cpl": (hcost / hconv) if hconv > 0 else None,
            "state": k["state"],
            "source_type": k["source_type"],
            "is_overlap": is_overlap,
            "is_brand": is_brand,
        }
        if hconv > 0:
            hist_win_rows.append(item)
        elif hcost > 0:
            hist_waste_rows.append(item)

    hist_win_rows.sort(key=lambda r: (-r["conv"], r["cost"]))
    hist_waste_rows.sort(key=lambda r: (-r["cost"], -r["clicks"]))
    hist_waste_cost = sum(r["cost"] for r in hist_waste_rows)
    hist_waste_pct = round(hist_waste_cost / hist_total_cost * 100) if hist_total_cost > 0 else 0
    hist_avg_cpl = (hist_total_cost / hist_total_conv) if hist_total_conv > 0 else 0.0
    hist_kw_total = len(hist_win_rows) + len(hist_waste_rows)
    b_cost_pct = round(b_cost / hist_total_cost * 100) if hist_total_cost > 0 else 0
    nb_cost_pct = max(0, 100 - b_cost_pct) if hist_total_cost > 0 else 0
    b_conv_pct = round(b_conv / hist_total_conv * 100) if hist_total_conv > 0 else 0
    nb_conv_pct = max(0, 100 - b_conv_pct) if hist_total_conv > 0 else 0
    b_cpl_str = f"${b_cost / b_conv:,.1f}" if b_conv > 0 else "—"
    nb_cpl_str = f"${nb_cost / nb_conv:,.1f}" if nb_conv > 0 else "—"
    nb_alert_html = (
        "<span class='badge noise'>⚠️ 拉新 0 转化，谨防泛大词烧钱</span>"
        if (nb_cost > 0 and nb_conv == 0)
        else (
            "<span class='badge comp'>✅ 非品牌拉新已跑出转化</span>"
            if nb_conv > 0
            else "<span class='pill'>暂无拉新花费</span>"
        )
    )
    hist_win_svg = render_hist_win_svg(hist_win_rows)
    hist_waste_svg = render_hist_waste_svg(hist_waste_rows)

    hist_mode = str(history_source.get("mode") or ("direct" if hist_kw_total > 0 else "none"))
    hist_banner_label = str(
        history_source.get("label")
        or ("本品 Google Ads 历史实战搜索词复盘" if hist_kw_total > 0 else "当前产品库尚未同步 Google Ads 历史投放数据")
    )
    if hist_mode == "peer_line":
        hist_notice_html = (
            f"<div class='hist-banner hist-banner-peer'>"
            f"<div><strong>🧭 {_esc(hist_banner_label)}</strong>"
            f"<div class='muted' style='margin-top:4px;color:#4338ca'>说明：本品为新品，自身尚未产生广告花费；以下数据取自同业务线 Trion 测绘账号近 365 天 LiDAR/扫描相关真实搜索词，作为冷启动定价、选词与避坑基准。</div></div>"
            f"<span class='pill pill-sky'>同业务线历史参考</span></div>"
        )
    elif hist_kw_total > 0:
        hist_notice_html = (
            f"<div class='hist-banner hist-banner-direct'>"
            f"<div><strong>📊 {_esc(hist_banner_label)}</strong>"
            f"<div class='muted' style='margin-top:4px;color:#065f46'>数据来源：Google Ads <code>search_term_view</code> 真实花费与转化记录，直接用于验证调研词包并拦截烧钱泛词。</div></div>"
            f"<span class='pill pill-green'>真实投放回流</span></div>"
        )
    else:
        hist_notice_html = (
            f"<div class='hist-banner hist-banner-empty'>"
            f"<div><strong>📭 {_esc(hist_banner_label)}</strong>"
            f"<div class='muted' style='margin-top:4px'>该产品暂未关联已投放的 Google Ads 历史账号数据；完成首轮测试投放或导入 Search Terms CSV 后，这里将自动呈现红黑榜与烧钱避坑复盘。</div></div>"
            f"<span class='pill'>待接入历史</span></div>"
        )

    win_table_rows = "".join(
        f"<tr class='hist-row' data-brand='{'brand' if r['is_brand'] else 'nonbrand'}'>"
        f"<td><strong>{_esc(r['keyword'])}</strong> "
        f"<span class='pill {'pill-indigo' if r['is_brand'] else 'pill-sky'}'>{'品牌词' if r['is_brand'] else '非品牌'}</span>"
        f"{' <span class=\"badge comp\">调研×历史双命中</span>' if r['is_overlap'] else ''}</td>"
        f"<td class='num'>{r['clicks']}</td>"
        f"<td class='num'>${r['cost']:.2f}</td>"
        f"<td class='num'><b style='color:#059669'>{r['conv']:.1f}</b></td>"
        f"<td class='num'><b>${r['cpl']:.1f}</b></td>"
        f"</tr>"
        for r in hist_win_rows[:30]
    )
    waste_table_rows = "".join(
        f"<tr class='hist-row' data-brand='{'brand' if r['is_brand'] else 'nonbrand'}'>"
        f"<td><strong>{_esc(r['keyword'])}</strong> "
        f"<span class='pill {'pill-indigo' if r['is_brand'] else 'pill-sky'}'>{'品牌词' if r['is_brand'] else '非品牌'}</span>"
        f"{' <span class=\"badge noise\">⚠️ 调研词历史烧钱</span>' if r['is_overlap'] else ''}</td>"
        f"<td class='num'>{r['clicks']}</td>"
        f"<td class='num'><b style='color:#dc2626'>${r['cost']:.2f}</b></td>"
        f"<td class='num'><span class='badge noise'>0 转化</span></td>"
        f"</tr>"
        for r in hist_waste_rows[:30]
    )
    copy_win_kws = "\n".join(f"[{r['keyword']}]" for r in hist_win_rows[:30])
    copy_waste_kws = "\n".join(r["keyword"] for r in hist_waste_rows[:30])
    hist_tab_badge = (
        f" · {hist_total_conv:.0f}转化"
        if hist_total_conv > 0
        else (" · 同线参考" if hist_mode == "peer_line" else "")
    )
    google_audit = pool.get_meta("google_audit", {}) or {}
    biz_ctx = resolve_business_context(pool, product_name)
    acct_health = extract_product_account_health(google_audit, biz_ctx)
    bp = build_launch_blueprint(
        product_name=product_name,
        countries=countries,
        keywords=keywords,
        rules=rules,
        history_source=history_source,
        hist_total_cost=hist_total_cost,
        hist_total_conv=hist_total_conv,
        business_context=biz_ctx,
        account_health=acct_health,
        hist_waste_terms=hist_waste_rows,
        hist_win_terms=hist_win_rows,
    )

    # Re-build Ad Group cards with live historical cross-validation badges (win / waste caution)
    waste_lookup = bp.get("waste_lookup", {})
    win_lookup = bp.get("win_lookup", {})
    ad_group_cards = []
    for (gl_code, scenario_id), items in sorted(ad_groups.items()):
        plain_lines = "\n".join(
            f"[{i['keyword']}]" if i["match_type"].startswith("[") else f"\"{i['keyword']}\""
            for i in items[:15]
        )
        li_parts = []
        for i in items[:12]:
            kw_low = i["keyword"].lower()
            if kw_low in win_lookup:
                w = win_lookup[kw_low]
                link_badge = f" <span class='badge comp'>🏆 历史 {w['conv']:.0f} 转化</span>"
            elif kw_low in waste_lookup:
                w = waste_lookup[kw_low]
                link_badge = f" <span class='badge noise'>⚠️ 历史烧 ${w['cost']:.0f} · 0转化，建议限价观察</span>"
            else:
                link_badge = ""
            li_parts.append(
                f"<li><span class='pill'>{_esc(i['match_type'])}</span> <strong>{_esc(i['keyword'])}</strong>{link_badge}</li>"
            )
        ad_group_cards.append(
            f"<div class='ad-card'><div class='ad-head'><h4>[{_esc(gl_code)}] {_esc(scenario_id)} "
            f"<span class='muted'>({len(items)} 词)</span></h4>"
            f"<button class='copy-btn' onclick='copyText(this)' data-copy='{_esc(plain_lines)}'>复制词包</button></div>"
            f"<ul>{''.join(li_parts)}</ul></div>"
        )
    merged_negatives = bp.get("auto_negatives") or negatives

    bp_split_html = "".join(
        f"<div class='arch-item' style='border-left:4px solid var(--indigo)'>"
        f"<div class='ad-head'><div class='arch-title'>{_esc(s['bucket'])}</div><span class='prio prio-P0'>{_esc(s['share'])}</span></div>"
        f"<div class='muted'>{_esc(s['goal'])}</div></div>"
        for s in bp["budget_split"]
    )
    bp_camp_rows = "".join(
        f"<tr>"
        f"<td><strong>{_esc(c['name'])}</strong><div class='muted'>{_esc(c['role'])}</div></td>"
        f"<td><code>{_esc(c['match'])}</code></td>"
        f"<td class='muted'>{_esc(c['bidding'])}</td>"
        f"<td class='muted'>{_esc(c['negatives'])}</td>"
        f"<td><span class='pill'>{_esc(c['seed_count'])}</span></td>"
        f"</tr>"
        for c in bp["campaigns"]
    )
    bp_check_html = "".join(
        f"<div class='arch-item'><div class='arch-title'>✅ {_esc(ch['item'])}</div>"
        f"<div class='muted'>{_esc(ch['detail'])}</div></div>"
        for ch in bp["checklist"]
    )

    # Historical linkage summary banner on Tab 1
    linkage_parts = []
    if bp.get("validated_wins"):
        linkage_parts.append(
            "<div><b style='color:#047857'>🏆 同线历史已验证出单词：</b>"
            + " ".join(f"<span class='chip chip-green'>{_esc(x)}</span>" for x in bp["validated_wins"])
            + "</div>"
        )
    if bp.get("flagged_waste_in_pool"):
        linkage_parts.append(
            "<div style='margin-top:8px'><b style='color:#b91c1c'>⚠️ 历史 0 转化泛词避坑联动（已自动标警/合入否词防线）：</b>"
            + " ".join(f"<span class='chip chip-red'>{_esc(x)}</span>" for x in bp["flagged_waste_in_pool"])
            + "</div>"
        )
    linkage_box_html = (
        f"<div class='hist-banner hist-banner-peer' style='display:block;margin-bottom:18px'>"
        f"<div style='font-size:13px;font-weight:700;margin-bottom:8px'>🔗 历史实测 × 调研词库自动联动结论</div>"
        f"{''.join(linkage_parts)}</div>"
        if linkage_parts
        else ""
    )

    # Single bound account Q4 health cards
    q4_m = acct_health.get("q4", {})
    st_q4_m = acct_health.get("st_q4", {})
    q4_cpl_disp = f"${q4_m['cpl']:.1f}" if q4_m.get("cpl") else "—"
    acct_checks_html = "".join(
        f"<div class='arch-item' style='border-left:4px solid {'#10b981' if ch['level']=='ok' else ('#f59e0b' if ch['level']=='warn' else '#0ea5e9')}'>"
        f"<div class='arch-title'>{'🟢' if ch['level']=='ok' else ('🟡' if ch['level']=='warn' else 'ℹ️')} {_esc(ch['title'])}</div>"
        f"<div class='muted'>{_esc(ch['detail'])}</div></div>"
        for ch in acct_health.get("context_checks", [])
    )

    # Odoo CRM attribution card (Google + Website + AI Assistant, excluding Facebook)
    odoo_crm = pool.get_meta("odoo_crm", {}) or {}
    if odoo_crm:
        crm_countries_str = " · ".join(
            f"{c['country']}({c['count']})" for c in odoo_crm.get("top_countries", [])[:5]
        ) or "暂无地域分布"
        crm_opp_rows = "".join(
            f"<tr><td><strong>{_esc(o['product'])}</strong><div class='muted'>{_esc(o['date'])}</div></td>"
            f"<td>{_esc(o['country'])}</td>"
            f"<td><span class='pill'>{_esc(o['channel'])}</span></td>"
            f"<td><span class='badge comp'>{_esc(o['stage'])}</span></td>"
            f"<td class='muted'>{_esc(o['salesperson'])}</td></tr>"
            for o in odoo_crm.get("recent_opps", [])[:6]
        )
        crm_lead_rows = "".join(
            f"<tr><td><strong>{_esc(l['product'])}</strong><div class='muted'>{_esc(l['date'])}</div></td>"
            f"<td>{_esc(l['country'])}</td>"
            f"<td><span class='pill'>{_esc(l['channel'])}</span></td>"
            f"<td><span class='badge org'>{_esc(l['status'])}</span></td>"
            f"<td class='muted'>{_esc(l['salesperson'])}</td></tr>"
            for l in odoo_crm.get("recent_leads", [])[:6]
        )
        crm_section_html = (
            f"<div class='card'>"
            f"<div class='card-head'>"
            f"<h2>🤝 Odoo CRM 真实线索与商机闭环（已排除 Facebook · 仅看 Google / 官网 / AI 询盘）</h2>"
            f"<span class='pill pill-green'>同步周期: {_esc(odoo_crm.get('date_range', ''))}</span>"
            f"</div>"
            f"<div class='kpis' style='grid-template-columns:repeat(auto-fit,minmax(195px,1fr));margin-bottom:16px'>"
            f"<div class='kpi'><div class='kpi-top'><span class='label'>本线非 FB 线索总数</span><span class='kpi-ico ico-sky'>📥</span></div>"
            f"<div class='val'>{odoo_crm.get('non_fb_leads_total', 0)}</div>"
            f"<div class='sub'>Google {odoo_crm.get('google_leads', 0)} · 官网 {odoo_crm.get('website_leads', 0)} · AI助手 {odoo_crm.get('ai_assistant_leads', 0)}</div></div>"
            f"<div class='kpi'><div class='kpi-top'><span class='label'>销售跟进率</span><span class='kpi-ico ico-indigo'>📞</span></div>"
            f"<div class='val'>{odoo_crm.get('follow_up_rate', 0):.0f}%</div>"
            f"<div class='sub'>已跟进 {odoo_crm.get('followed_up', 0)} · 待跟进 {odoo_crm.get('to_follow_up', 0)}</div></div>"
            f"<div class='kpi'><div class='kpi-top'><span class='label'>转化真实商机 (Opps)</span><span class='kpi-ico ico-emerald'>💼</span></div>"
            f"<div class='val' style='color:var(--emerald)'>{odoo_crm.get('opps_total', 0)}</div>"
            f"<div class='sub'>赢单 {odoo_crm.get('won_count', 0)} · 转经销商 {odoo_crm.get('transfer_dealer_count', 0)}</div></div>"
            f"<div class='kpi'><div class='kpi-top'><span class='label'>CRM 热门询盘国家</span><span class='kpi-ico ico-amber'>🌍</span></div>"
            f"<div class='val' style='font-size:14px;line-height:1.45'>{_esc(crm_countries_str)}</div>"
            f"<div class='sub'>已过滤 {odoo_crm.get('facebook_excluded_count', 0)} 条 Facebook 线索</div></div>"
            f"</div>"
            f"<div class='grid-2'>"
            f"<div><h3 style='margin:0 0 10px'>💼 最新真实商机 (Opportunities)</h3>"
            f"<table><thead><tr><th>意向产品</th><th>国家</th><th>来源</th><th>阶段</th><th>负责销售</th></tr></thead>"
            f"<tbody>{crm_opp_rows or '<tr><td colspan=\"5\" class=\"muted\">当前周期暂无非 FB 商机记录</td></tr>'}</tbody></table></div>"
            f"<div><h3 style='margin:0 0 10px'>📥 最新 Google / 官网 / AI 线索</h3>"
            f"<table><thead><tr><th>意向产品</th><th>国家</th><th>来源</th><th>跟进状态</th><th>负责销售</th></tr></thead>"
            f"<tbody>{crm_lead_rows or '<tr><td colspan=\"5\" class=\"muted\">当前周期暂无非 FB 线索记录</td></tr>'}</tbody></table></div>"
            f"</div></div>"
        )
        if odoo_crm.get("opps_total", 0) > 0 or odoo_crm.get("non_fb_leads_total", 0) > 0:
            linkage_parts.append(
                f"<div style='margin-top:8px'><b style='color:#0369a1'>🤝 Odoo CRM 真实商机交叉印证（{odoo_crm.get('date_range', '')}）：</b>"
                f"<span class='chip chip-sky'>非 FB 线索 {odoo_crm.get('non_fb_leads_total', 0)} 条（Google {odoo_crm.get('google_leads', 0)} · 官网 {odoo_crm.get('website_leads', 0)} · AI {odoo_crm.get('ai_assistant_leads', 0)}）</span> "
                f"<span class='chip chip-green'>转化商机 {odoo_crm.get('opps_total', 0)} 个</span> "
                f"<span class='chip chip-slate'>热门国家: {_esc(crm_countries_str)}</span></div>"
            )
            linkage_box_html = (
                f"<div class='hist-banner hist-banner-peer' style='display:block;margin-bottom:18px'>"
                f"<div style='font-size:13px;font-weight:700;margin-bottom:8px'>🔗 历史实测 × 调研词库 × Odoo CRM 自动联动结论</div>"
                f"{''.join(linkage_parts)}</div>"
            )
    else:
        crm_section_html = (
            "<div class='card'><div class='card-head'><h2>🤝 Odoo CRM 线索与商机闭环</h2><span class='pill'>待同步</span></div>"
            "<p class='muted'>运行 <code>python -m domain_keyword_radar.cli sync-odoo --dbs ...</code> 后，这里将自动拉取 Odoo 中本产品线的 Google/官网线索跟进率与真实商机转化。</p></div>"
        )
    if vis["image_uri"]:
        if vis["scene_uri"]:
            hero_media_html = (
                f"<div class='hero-media hero-layered' style='background-image:url(\"{vis['scene_uri']}\")'>"
                f"<div class='hero-media-scrim'></div>"
                f"<img class='hero-product-cutout' src='{vis['image_uri']}' alt='{_esc(product_name)}'>"
                f"</div>"
            )
        else:
            fit_cls = "hero-img-contain" if vis["image_fit"] == "contain" else "hero-img-cover"
            hero_media_html = (
                f"<div class='hero-media'>"
                f"<img class='{fit_cls}' src='{vis['image_uri']}' alt='{_esc(product_name)}'>"
                f"</div>"
            )
    else:
        hero_media_html = (
            f"<div class='hero-media hero-fallback' style='background:linear-gradient(135deg,{vis['accent_from']},{vis['accent_to']})'>"
            f"<div class='hero-fallback-title'>{_esc(product_name)}</div>"
            f"</div>"
        )

    hero_hist_chip = (
        f"<span class='hero-chip chip-emerald'>🏆 历史实测 {hist_total_conv:.0f} 转化 · ${hist_total_cost:,.0f}</span>"
        if hist_total_cost > 0
        else f"<span class='hero-chip chip-indigo'>⚡ 门控状态: {_esc(latest_verdict)}</span>"
    )

    html_doc = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(product_name)} — Domain Keyword Radar</title>
<style>
  :root {{ --bg:#f4f6fb; --card:#ffffff; --border:#e5eaf2; --text:#0f172a; --muted:#64748b; --indigo:#4f46e5; --sky:#0ea5e9; --emerald:#10b981; --amber:#f59e0b; --rose:#ef4444; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"PingFang SC","Microsoft YaHei",sans-serif; background:var(--bg); color:var(--text); line-height:1.55; -webkit-font-smoothing:antialiased; }}
  header {{ background:rgba(255,255,255,.88); backdrop-filter:blur(12px); border-bottom:1px solid var(--border); padding:14px 28px; position:sticky; top:0; z-index:20; }}
  .head-wrap {{ max-width:1360px; margin:0 auto; display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:12px; }}
  .head-brand {{ display:flex; align-items:center; gap:10px; }}
  .head-dot {{ width:10px; height:10px; border-radius:999px; background:linear-gradient(135deg,{vis['accent_from']},{vis['accent_to']}); box-shadow:0 0 0 4px rgba(79,70,229,.12); }}
  header h1 {{ margin:0; font-size:17px; font-weight:800; letter-spacing:-0.02em; }}
  .nav-tabs {{ display:flex; gap:6px; flex-wrap:wrap; background:#f1f5f9; padding:4px; border-radius:11px; }}
  .tab {{ background:transparent; color:#475569; border:none; border-radius:8px; padding:7px 14px; cursor:pointer; font-size:13px; font-weight:600; transition:all .15s; }}
  .tab:hover {{ color:#0f172a; }}
  .tab.active {{ background:#ffffff; color:var(--indigo); box-shadow:0 1px 3px rgba(15,23,42,.10); }}
  main {{ max-width:1360px; margin:22px auto; padding:0 24px 64px; }}

  /* Product Hero Showcase */
  .hero-banner {{ display:grid; grid-template-columns:1.35fr 1fr; gap:24px; align-items:center; background:linear-gradient(135deg,#0f172a 0%,#1e293b 55%,#1e1b4b 100%); color:#f8fafc; border-radius:20px; padding:26px 30px; margin-bottom:20px; box-shadow:0 14px 32px rgba(15,23,42,.12); position:relative; overflow:hidden; }}
  .hero-banner::before {{ content:""; position:absolute; top:-80px; right:-60px; width:280px; height:280px; border-radius:50%; background:radial-gradient(circle, rgba(99,102,241,.28), transparent 70%); pointer-events:none; }}
  .hero-cat {{ display:inline-flex; align-items:center; gap:6px; background:rgba(255,255,255,.10); border:1px solid rgba(255,255,255,.16); color:#e0e7ff; padding:4px 12px; border-radius:999px; font-size:12px; font-weight:600; margin-bottom:10px; }}
  .hero-title {{ margin:0 0 8px; font-size:28px; font-weight:800; letter-spacing:-0.02em; color:#ffffff; }}
  .hero-desc {{ margin:0 0 16px; color:#cbd5e1; font-size:13.5px; max-width:600px; line-height:1.6; }}
  .hero-chips {{ display:flex; flex-wrap:wrap; gap:8px; }}
  .hero-chip {{ display:inline-flex; align-items:center; gap:6px; padding:5px 12px; border-radius:999px; font-size:12px; font-weight:600; }}
  .chip-emerald {{ background:rgba(16,185,129,.18); color:#6ee7b7; border:1px solid rgba(16,185,129,.35); }}
  .chip-sky {{ background:rgba(14,165,233,.18); color:#7dd3fc; border:1px solid rgba(14,165,233,.35); }}
  .chip-indigo {{ background:rgba(99,102,241,.22); color:#c7d2fe; border:1px solid rgba(129,140,248,.35); }}
  .hero-media {{ position:relative; height:195px; border-radius:16px; overflow:hidden; background:#0b1120; border:1px solid rgba(255,255,255,.14); box-shadow:0 10px 24px rgba(0,0,0,.28); display:flex; align-items:center; justify-content:center; }}
  .hero-layered {{ background-size:cover; background-position:center; }}
  .hero-media-scrim {{ position:absolute; inset:0; background:linear-gradient(90deg,rgba(15,23,42,.55),rgba(15,23,42,.18)); }}
  .hero-product-cutout {{ position:relative; z-index:2; height:86%; width:auto; object-fit:contain; filter:drop-shadow(0 12px 18px rgba(0,0,0,.45)); background:rgba(255,255,255,.92); padding:8px 16px; border-radius:14px; }}
  .hero-img-cover {{ width:100%; height:100%; object-fit:cover; }}
  .hero-img-contain {{ width:100%; height:100%; object-fit:contain; padding:12px; background:#ffffff; }}
  .hero-fallback {{ display:flex; align-items:center; justify-content:center; }}
  .hero-fallback-title {{ font-size:22px; font-weight:800; color:#fff; letter-spacing:-0.01em; }}
  @media (max-width:860px) {{ .hero-banner {{ grid-template-columns:1fr; }} }}

  /* KPI Cards */
  .kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(200px,1fr)); gap:14px; margin-bottom:20px; }}
  .kpi {{ background:var(--card); border:1px solid var(--border); border-radius:16px; padding:16px 18px; box-shadow:0 2px 6px rgba(15,23,42,.03); transition:transform .14s, box-shadow .14s; }}
  .kpi:hover {{ transform:translateY(-2px); box-shadow:0 8px 20px rgba(15,23,42,.06); }}
  .kpi-top {{ display:flex; align-items:center; justify-content:space-between; margin-bottom:8px; }}
  .kpi .label {{ color:var(--muted); font-size:12px; font-weight:600; }}
  .kpi-ico {{ width:30px; height:30px; border-radius:9px; display:flex; align-items:center; justify-content:center; font-size:14px; }}
  .ico-indigo {{ background:#eef2ff; color:#4f46e5; }}
  .ico-sky {{ background:#e0f2fe; color:#0284c7; }}
  .ico-emerald {{ background:#dcfce7; color:#059669; }}
  .ico-rose {{ background:#fee2e2; color:#dc2626; }}
  .ico-amber {{ background:#fef3c7; color:#d97706; }}
  .kpi .val {{ font-size:26px; font-weight:800; color:var(--text); font-variant-numeric:tabular-nums; letter-spacing:-0.02em; }}
  .kpi .sub {{ font-size:12px; color:var(--muted); margin-top:4px; }}

  /* Visual Charts */
  .panel {{ display:none; }}
  .panel.active {{ display:block; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:16px; padding:22px 24px; margin-bottom:18px; box-shadow:0 2px 8px rgba(15,23,42,.03); }}
  .card-head {{ display:flex; justify-content:space-between; align-items:center; gap:10px; margin-bottom:14px; flex-wrap:wrap; }}
  .card h2,.card h3 {{ margin:0 0 14px; font-size:16px; font-weight:700; letter-spacing:-0.01em; }}
  .card-head h2,.card-head h3 {{ margin:0; }}
  .grid-2 {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(420px,1fr)); gap:18px; margin-bottom:18px; }}
  .grid-2 > .card {{ margin-bottom:0; }}
  .grid-3 {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(320px,1fr)); gap:16px; }}
  .svg-chart {{ width:100%; height:auto; display:block; }}
  .empty-chart {{ padding:28px; text-align:center; color:var(--muted); background:#f8fafc; border-radius:12px; font-size:13px; }}
  .donut-wrap {{ display:flex; align-items:center; gap:22px; flex-wrap:wrap; }}
  .donut-left {{ flex:0 0 auto; }}
  .donut-right {{ flex:1; min-width:190px; display:flex; flex-direction:column; gap:8px; }}
  .donut-leg-row {{ display:flex; align-items:center; gap:8px; font-size:13px; }}
  .leg-dot {{ width:10px; height:10px; border-radius:3px; flex-shrink:0; }}
  .leg-name {{ flex:1; color:#334155; font-weight:500; }}
  .leg-val {{ font-variant-numeric:tabular-nums; color:#0f172a; }}
  .prio-stack-wrap {{ margin-top:16px; padding-top:14px; border-top:1px dashed #e2e8f0; }}
  .prio-stack-title {{ display:flex; justify-content:space-between; font-size:12px; font-weight:600; color:#475569; margin-bottom:8px; }}
  .prio-stack-bar {{ display:flex; height:10px; border-radius:999px; overflow:hidden; background:#f1f5f9; gap:2px; }}
  .prio-stack-tags {{ display:flex; flex-wrap:wrap; gap:12px; margin-top:8px; font-size:12px; color:#475569; }}
  .prio-mini {{ display:inline-flex; align-items:center; gap:5px; }}
  .prio-mini i {{ display:inline-block; width:8px; height:8px; border-radius:999px; }}

  /* Country & Ad Cards */
  .mkt-card,.ad-card,.arch-item {{ border:1px solid var(--border); border-radius:14px; padding:16px 18px; background:#ffffff; box-shadow:0 1px 3px rgba(15,23,42,.03); transition:transform .14s, box-shadow .14s; }}
  .mkt-card:hover,.ad-card:hover {{ transform:translateY(-2px); box-shadow:0 8px 20px rgba(15,23,42,.07); }}
  .mkt-tier1 {{ border-left:4px solid var(--emerald); background:linear-gradient(180deg,#f0fdf4 0%,#ffffff 38%); }}
  .mkt-tier2 {{ border-left:4px solid var(--sky); background:linear-gradient(180deg,#f0f9ff 0%,#ffffff 38%); }}
  .mkt-tier3 {{ border-left:4px solid #cbd5e1; }}
  .mkt-head,.ad-head {{ display:flex; justify-content:space-between; align-items:center; gap:8px; margin-bottom:10px; }}
  .mkt-title {{ display:flex; align-items:center; gap:6px; flex-wrap:wrap; font-size:15px; }}
  .flag-icon {{ font-size:18px; line-height:1; }}
  .score-row {{ display:flex; align-items:center; gap:10px; margin:6px 0 12px; }}
  .bar-bg {{ flex:1; height:8px; background:#e2e8f0; border-radius:999px; overflow:hidden; }}
  .bar-fill {{ height:100%; background:linear-gradient(90deg,var(--indigo),var(--sky)); border-radius:999px; }}
  .bar-fill.tier1 {{ background:linear-gradient(90deg,#059669,#34d399); }}
  .bar-fill.tier2 {{ background:linear-gradient(90deg,#0284c7,#38bdf8); }}
  .bar-fill.tier3 {{ background:#94a3b8; }}
  .bar-fill.emerald {{ background:linear-gradient(90deg,#059669,#34d399); }}
  .score-num {{ font-weight:800; font-size:15px; color:var(--text); width:38px; text-align:right; font-variant-numeric:tabular-nums; }}
  .mkt-stat-grid {{ display:grid; grid-template-columns:repeat(3,1fr); gap:8px; margin-bottom:10px; }}
  .mkt-stat-box {{ background:#f8fafc; border:1px solid #edf2f7; border-radius:9px; padding:6px 8px; text-align:center; }}
  .mkt-stat-box span {{ display:block; font-size:11px; color:var(--muted); }}
  .mkt-stat-box b {{ font-size:14px; color:#0f172a; font-variant-numeric:tabular-nums; }}
  .mkt-rationale {{ font-size:12px; line-height:1.5; }}
  .tier {{ white-space:nowrap; flex-shrink:0; padding:3px 10px; border-radius:999px; font-size:11px; font-weight:700; }}
  .tier1 {{ background:#dcfce7; color:#15803d; }}
  .tier2 {{ background:#e0f2fe; color:#0369a1; }}
  .tier3 {{ background:#f1f5f9; color:#475569; }}
  .rec-box {{ margin-top:10px; padding-top:10px; border-top:1px dashed #e2e8f0; }}
  .rec-label {{ font-size:11px; font-weight:700; color:var(--muted); margin-bottom:6px; letter-spacing:.02em; }}
  .rec-tags {{ display:flex; flex-wrap:wrap; gap:6px; }}
  .rec-pill {{ display:inline-block; background:#f8fafc; border:1px solid #e2e8f0; color:#1e293b; padding:3px 9px; border-radius:7px; font-size:12px; font-weight:500; cursor:pointer; transition:all .12s; }}
  .rec-pill:hover {{ background:#eef2ff; border-color:#a5b4fc; color:#3730a3; }}
  .arch-title {{ font-weight:700; font-size:14px; margin-bottom:4px; color:var(--text); }}
  .arch-out {{ font-size:12px; color:var(--indigo); font-weight:600; margin-top:4px; }}
  .comp-row {{ display:grid; grid-template-columns:175px 1fr 110px; align-items:center; gap:12px; margin-bottom:10px; font-size:13px; }}
  .comp-name {{ display:flex; align-items:center; gap:7px; overflow:hidden; }}
  .fav {{ width:16px; height:16px; border-radius:4px; flex-shrink:0; }}
  .comp-stat {{ text-align:right; color:var(--muted); font-size:12px; font-variant-numeric:tabular-nums; }}
  table {{ width:100%; border-collapse:collapse; font-size:13px; }}
  th,td {{ text-align:left; padding:11px 9px; border-bottom:1px solid var(--border); vertical-align:top; }}
  th {{ color:var(--muted); font-weight:700; font-size:12px; background:#f8fafc; position:sticky; top:60px; z-index:5; }}
  tbody tr:hover {{ background:#f8fafc; }}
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
  input,select {{ background:#fff; color:var(--text); border:1px solid var(--border); border-radius:9px; padding:8px 12px; font-size:13px; }}
  textarea {{ width:100%; min-height:95px; border:1px solid var(--border); border-radius:10px; padding:12px; font-family:monospace; font-size:12px; background:#f8fafc; }}
  .copy-btn {{ background:#eef2ff; color:var(--indigo); border:1px solid #c7d2fe; border-radius:8px; padding:5px 12px; font-size:12px; font-weight:600; cursor:pointer; transition:all .12s; }}
  .copy-btn:hover {{ background:#e0e7ff; }}
  .ad-card ul {{ margin:10px 0 0; padding-left:18px; display:flex; flex-direction:column; gap:6px; }}
  /* Flywheel Step Cards & Chips */
  .step-card {{ border:1px solid var(--border); border-radius:16px; padding:18px 20px; background:#ffffff; box-shadow:0 2px 6px rgba(15,23,42,.03); display:flex; flex-direction:column; gap:14px; }}
  .step-card.step-1 {{ border-top:4px solid #6366f1; }}
  .step-card.step-2 {{ border-top:4px solid #10b981; }}
  .step-card.step-3 {{ border-top:4px solid #0ea5e9; }}
  .step-head {{ display:flex; align-items:center; gap:10px; }}
  .step-num {{ width:26px; height:26px; border-radius:8px; display:flex; align-items:center; justify-content:center; font-size:12px; font-weight:800; color:#fff; flex-shrink:0; }}
  .step-1 .step-num {{ background:linear-gradient(135deg,#4f46e5,#818cf8); }}
  .step-2 .step-num {{ background:linear-gradient(135deg,#059669,#34d399); }}
  .step-3 .step-num {{ background:linear-gradient(135deg,#0284c7,#38bdf8); }}
  .step-title {{ font-weight:700; font-size:14.5px; color:var(--text); line-height:1.3; }}
  .kv-block {{ display:flex; flex-direction:column; gap:6px; }}
  .kv-lbl {{ font-size:11.5px; font-weight:700; color:#64748b; letter-spacing:.01em; }}
  .kv-val {{ font-size:13.5px; font-weight:600; color:#0f172a; }}
  .chip-group {{ display:flex; flex-wrap:wrap; gap:6px; }}
  .chip {{ display:inline-flex; align-items:center; gap:5px; padding:4px 10px; border-radius:8px; font-size:12px; font-weight:500; line-height:1.3; border:1px solid transparent; }}
  .chip-green {{ background:#ecfdf5; color:#047857; border-color:#a7f3d0; }}
  .chip-red {{ background:#fef2f2; color:#b91c1c; border-color:#fecaca; }}
  .chip-indigo {{ background:#eef2ff; color:#3730a3; border-color:#c7d2fe; }}
  .chip-sky {{ background:#f0f9ff; color:#0369a1; border-color:#bae6fd; }}
  .chip-slate {{ background:#f8fafc; color:#334155; border-color:#e2e8f0; }}
  .chip-more {{ background:#f1f5f9; color:#64748b; border-color:#e2e8f0; font-weight:600; }}
  .chip-fav {{ width:13px; height:13px; border-radius:3px; }}
  .pill-green {{ background:#dcfce7; color:#15803d; }}
  .pill-sky {{ background:#e0f2fe; color:#0369a1; }}
  /* Seed Expansion Cards */
  .seed-card {{ border:1px solid var(--border); border-radius:14px; padding:16px 18px; background:#ffffff; box-shadow:0 1px 3px rgba(15,23,42,.03); transition:transform .14s, box-shadow .14s; }}
  .seed-card:hover {{ transform:translateY(-2px); box-shadow:0 8px 18px rgba(15,23,42,.06); }}
  .seed-head {{ display:flex; justify-content:space-between; align-items:center; gap:8px; margin-bottom:12px; padding-bottom:10px; border-bottom:1px solid #f1f5f9; flex-wrap:wrap; }}
  .seed-title {{ font-weight:700; font-size:14px; color:#0f172a; }}
  .seed-badges {{ display:flex; gap:6px; align-items:center; }}
  .seed-chip {{ display:inline-flex; align-items:center; gap:6px; background:#f8fafc; border:1px solid #e2e8f0; color:#1e293b; padding:4px 10px; border-radius:8px; font-size:12px; font-weight:500; }}
  .seed-dot {{ width:7px; height:7px; border-radius:999px; flex-shrink:0; }}
  .dot-green {{ background:#10b981; }}
  .dot-sky {{ background:#0ea5e9; }}
  .dot-amber {{ background:#f59e0b; }}
  .dot-slate {{ background:#94a3b8; }}
  .seed-rd {{ font-style:normal; font-size:10px; font-weight:700; color:#94a3b8; margin-left:2px; }}
  .seed-legend {{ display:flex; gap:12px; align-items:center; font-size:12px; color:#64748b; flex-wrap:wrap; }}
  .seed-legend span {{ display:inline-flex; align-items:center; gap:5px; }}
  /* History Review Banner & Cards */
  .hist-banner {{ display:flex; justify-content:space-between; align-items:center; gap:14px; flex-wrap:wrap; border-radius:14px; padding:16px 20px; margin-bottom:18px; border:1px solid var(--border); }}
  .hist-banner-direct {{ background:linear-gradient(90deg,#ecfdf5,#f0fdf4); border-color:#a7f3d0; color:#065f46; }}
  .hist-banner-peer {{ background:linear-gradient(90deg,#eef2ff,#f0f9ff); border-color:#c7d2fe; color:#312e81; }}
  .hist-banner-empty {{ background:#f8fafc; border-color:#e2e8f0; color:#334155; }}
  .pill-indigo {{ background:#eef2ff; color:#4338ca; }}
  .brand-split-card {{ background:#ffffff; border:1px solid var(--border); border-radius:16px; padding:18px 20px; box-shadow:0 2px 6px rgba(15,23,42,.03); }}
  .split-brand {{ border-left:4px solid #6366f1; }}
  .split-nonbrand {{ border-left:4px solid #0ea5e9; }}
  .split-metrics {{ display:grid; grid-template-columns:repeat(3,1fr); gap:10px; margin:12px 0 10px; }}
  .split-box {{ background:#f8fafc; border:1px solid #edf2f7; border-radius:10px; padding:10px 12px; }}
  .split-box span {{ display:block; font-size:11px; color:var(--muted); }}
  .split-box b {{ font-size:17px; color:#0f172a; font-variant-numeric:tabular-nums; }}
  .hist-filter-bar {{ display:flex; align-items:center; justify-content:space-between; gap:12px; flex-wrap:wrap; background:#ffffff; border:1px solid var(--border); border-radius:12px; padding:10px 16px; margin-bottom:18px; }}
  .hf-group {{ display:flex; gap:6px; flex-wrap:wrap; }}
  .hf-btn {{ background:#f1f5f9; color:#475569; border:1px solid transparent; border-radius:8px; padding:6px 14px; font-size:12.5px; font-weight:600; cursor:pointer; transition:all .14s; }}
  .hf-btn:hover {{ background:#e2e8f0; color:#0f172a; }}
  .hf-btn.active {{ background:var(--indigo); color:#ffffff; box-shadow:0 2px 6px rgba(79,70,229,.28); }}
</style>
</head>
<body>
<header>
  <div class="head-wrap">
    <div class="head-brand">
      <span class="head-dot"></span>
      <h1>{_esc(product_name)}</h1>
    </div>
    <div class="nav-tabs">
      <button class="tab active" onclick="showTab('plan', this)">1. 最优投放决策</button>
      <button class="tab" onclick="showTab('health', this)">2. 本账号当季健康 (Q4){_esc(hist_tab_badge)}</button>
      <button class="tab" onclick="showTab('ads', this)">3. 上线词包与否词防线</button>
      <button class="tab" onclick="showTab('kw', this)">4. 完整词库与底层溯源</button>
    </div>
  </div>
</header>

<main>
  <section class="hero-banner">
    <div>
      <div class="hero-cat">{_esc(vis['category'])} · {_esc(biz_ctx.get('launch_stage_label', ''))}</div>
      <h2 class="hero-title">{_esc(product_name)}</h2>
      <p class="hero-desc">{_esc(vis['tagline'])}</p>
      <div class="hero-chips">
        <span class="hero-chip chip-sky">🏷️ 绑定账号: {_esc(acct_health.get('label', '待绑定'))}</span>
        <span class="hero-chip chip-indigo">🎯 转化模式: {_esc(biz_ctx.get('conversion_mode_label', ''))}</span>
        <span class="hero-chip chip-emerald">{_esc(acct_health.get('status_label', ''))}</span>
      </div>
    </div>
    {hero_media_html}
  </section>

  <!-- TAB 1: ONE-PAGE OPTIMAL LAUNCH DECISION -->
  <section id="tab-plan" class="panel active">
    <div class="card">
      <div class="card-head">
        <h2>🚀 Google Ads 最优投放执行方案（结合业务背景 × Q4 账号实测 × 历史词库）</h2>
        <span class="pill pill-indigo">{_esc(biz_ctx.get('traffic_strategy_label', ''))}</span>
      </div>
      {linkage_box_html}
      <div class="kpis" style="grid-template-columns:repeat(auto-fit,minmax(210px,1fr));margin-bottom:18px">
        <div class="kpi">
          <div class="kpi-top"><span class="label">Google 建议测试预算</span><span class="kpi-ico ico-indigo">💵</span></div>
          <div class="val" style="font-size:18px">{_esc(bp['daily_budget'])}</div>
          <div class="sub">仅 Google Search 独立核算</div>
        </div>
        <div class="kpi">
          <div class="kpi-top"><span class="label">目标线索成本 (Target CPL)</span><span class="kpi-ico ico-emerald">🎯</span></div>
          <div class="val" style="color:var(--emerald)">{_esc(bp['target_cpl'])}</div>
          <div class="sub">停损红线 Hard Cap: {_esc(bp['hard_cap_cpl'])}</div>
        </div>
        <div class="kpi">
          <div class="kpi-top"><span class="label">拉新 Max CPC 封顶</span><span class="kpi-ico ico-amber">🛡️</span></div>
          <div class="val" style="color:var(--amber)">${bp['max_cpc_cap']:.1f}</div>
          <div class="sub">{_esc(bp['cpc_basis'])}</div>
        </div>
        <div class="kpi">
          <div class="kpi-top"><span class="label">优先主投国家</span><span class="kpi-ico ico-sky">🌍</span></div>
          <div class="val" style="font-size:18px">{_esc(tier1_list)}</div>
          <div class="sub">可投主词 {state_counts.get('HIGH_FIT', 0)} · 测试 {state_counts.get('MEDIUM_FIT', 0)} · 已拦废词 {state_counts.get('REJECTED', 0)}</div>
        </div>
      </div>

      <h3 style="margin:4px 0 12px">1. 预算结构分配（75% 拉新 / 15% 品牌防守 / 10% 次优国验证）</h3>
      <div class="grid-3" style="margin-bottom:18px">{bp_split_html}</div>

      <h3 style="margin:4px 0 12px">2. 三层隔离 Campaign 上线架构</h3>
      <table style="margin-bottom:18px">
        <thead><tr><th>系列名称与定位</th><th>匹配模式</th><th>出价策略与上限</th><th>必须配置的否定词隔离</th><th>词量准备</th></tr></thead>
        <tbody>{bp_camp_rows}</tbody>
      </table>

      <h3 style="margin:4px 0 12px">3. 上线前业务背景核对清单（转化埋点 × 落地页 × 避坑）</h3>
      <div class="grid-2">{bp_check_html}</div>
    </div>

    <div class="grid-2">
      <div class="card">
        <div class="card-head">
          <h2>国家投放潜力评分对比</h2>
          <span class="pill">满分 100 · 动态加权</span>
        </div>
        {country_bar_svg}
      </div>
      <div class="card">
        <div class="card-head">
          <h2>词池健康度与优先级结构</h2>
          <span class="pill">共 {total_kw} 词</span>
        </div>
        {pool_donut_svg}
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <h2>分国家推荐切入词矩阵</h2>
        <span class="muted">按综合潜力分降序排列 · 点击词标签可复制</span>
      </div>
      <div class="grid-3">{''.join(country_cards) or '<p class="muted">尚未运行多国家探测，请运行 probe-markets。</p>'}</div>
    </div>
  </section>

  <!-- TAB 2: BOUND ACCOUNT Q4 HEALTH & LINKED HISTORICAL BENCHMARK -->
  <section id="tab-health" class="panel">
    <div class="card">
      <div class="card-head">
        <h2>🩺 本产品归属账号 · 当前季度（Q4）健康体检</h2>
        <span class="pill pill-indigo">{_esc(acct_health.get('label', ''))} {f"({acct_health['customer_id']})" if acct_health.get('customer_id') else ''} · Q4 自 {_esc(acct_health.get('q4_start', '2026-10-01'))}</span>
      </div>
      <div class="kpis" style="grid-template-columns:repeat(auto-fit,minmax(200px,1fr));margin-bottom:16px">
        <div class="kpi">
          <div class="kpi-top"><span class="label">本账号 Q4 花费</span><span class="kpi-ico ico-indigo">💰</span></div>
          <div class="val">${q4_m.get('cost', 0):,.2f}</div>
          <div class="sub">Q4 点击 {q4_m.get('clicks', 0):,} · 均价 ${q4_m.get('cpc', 0):.2f}</div>
        </div>
        <div class="kpi">
          <div class="kpi-top"><span class="label">本账号 Q4 主转化 / CPL</span><span class="kpi-ico ico-emerald">🏆</span></div>
          <div class="val" style="color:var(--emerald)">{q4_m.get('conv', 0):.1f}</div>
          <div class="sub">Q4 均值 CPL {q4_cpl_disp}</div>
        </div>
        <div class="kpi">
          <div class="kpi-top"><span class="label">Q4 跨系列重叠词</span><span class="kpi-ico ico-amber">🔀</span></div>
          <div class="val">{st_q4_m.get('overlap_count', 0)}</div>
          <div class="sub">Exact 均价 ${st_q4_m.get('exact_cpc', 0):.2f} · Phrase ${st_q4_m.get('phrase_cpc', 0):.2f}</div>
        </div>
        <div class="kpi">
          <div class="kpi-top"><span class="label">Q4 ≥$8 高价点击</span><span class="kpi-ico ico-rose">🚨</span></div>
          <div class="val" style="color:{'var(--rose)' if st_q4_m.get('high_cpc_count', 0) > 0 else 'var(--emerald)'}">{st_q4_m.get('high_cpc_count', 0)}</div>
          <div class="sub">{f"最高单次点击 ${st_q4_m.get('max_cpc', 0):.2f}" if st_q4_m.get('high_cpc_count', 0) > 0 else '出价控制健康'}</div>
        </div>
      </div>
      <div class="grid-3">{acct_checks_html}</div>
    </div>

    {crm_section_html}

    {hist_notice_html}
    <div class="grid-2">
      <div class="brand-split-card split-brand">
        <div class="card-head">
          <h3>🏷️ 品牌词收割 (Brand)</h3>
          <span class="pill pill-indigo">{b_cnt} 词 · 占花费 {b_cost_pct}%</span>
        </div>
        <div class="split-metrics">
          <div class="split-box"><span>品牌花费</span><b>${b_cost:,.2f}</b></div>
          <div class="split-box"><span>品牌转化</span><b style="color:var(--emerald)">{b_conv:.1f} <small class="muted">({b_conv_pct}%)</small></b></div>
          <div class="split-box"><span>品牌 CPL</span><b>{b_cpl_str}</b></div>
        </div>
        <div class="bar-bg"><div class="bar-fill" style="width:{b_cost_pct}%"></div></div>
      </div>
      <div class="brand-split-card split-nonbrand">
        <div class="card-head">
          <h3>🚀 非品牌拉新 (Non-Brand)</h3>
          {nb_alert_html}
        </div>
        <div class="split-metrics">
          <div class="split-box"><span>拉新花费</span><b>${nb_cost:,.2f}</b></div>
          <div class="split-box"><span>拉新转化</span><b style="color:{'var(--emerald)' if nb_conv > 0 else 'var(--rose)'}">{nb_conv:.1f} <small class="muted">({nb_conv_pct}%)</small></b></div>
          <div class="split-box"><span>拉新 CPL</span><b>{nb_cpl_str}</b></div>
        </div>
        <div class="bar-bg"><div class="bar-fill tier2" style="width:{nb_cost_pct}%"></div></div>
      </div>
    </div>

    <div class="hist-filter-bar">
      <div style="font-size:13px;font-weight:700;color:#0f172a">🔎 同线历史红黑榜筛选（仅看对选词/出价有指导意义的数据）</div>
      <div class="hf-group">
        <button class="hf-btn active" onclick="filterHistBrand('all', this)">全部 ({hist_kw_total})</button>
        <button class="hf-btn" onclick="filterHistBrand('nonbrand', this)">🚀 仅看非品牌拉新 ({nb_cnt})</button>
        <button class="hf-btn" onclick="filterHistBrand('brand', this)">🏷️ 仅看品牌词 ({b_cnt})</button>
      </div>
    </div>

    <div class="grid-2">
      <div class="card">
        <div class="card-head">
          <h3>🏆 历史出单红榜（可直接精准主投）</h3>
          {f'<button class="copy-btn" onclick="copyText(this)" data-copy="{_esc(copy_win_kws)}">复制全部出单词</button>' if copy_win_kws else ''}
        </div>
        <table>
          <thead><tr><th>搜索词 / 调研交叉标记</th><th>点击</th><th>花费</th><th>转化</th><th>CPL</th></tr></thead>
          <tbody>{win_table_rows or '<tr><td colspan="5" class="muted">暂无历史出单记录。</td></tr>'}</tbody>
        </table>
      </div>
      <div class="card">
        <div class="card-head">
          <h3>🔥 烧钱 0 转化黑榜（已自动联动 Tab 3 否词防线）</h3>
          {f'<button class="copy-btn" onclick="copyText(this)" data-copy="{_esc(copy_waste_kws)}">复制高危词加否</button>' if copy_waste_kws else ''}
        </div>
        <table>
          <thead><tr><th>搜索词 / 调研交叉标记</th><th>点击</th><th>浪费花费</th><th>结果</th></tr></thead>
          <tbody>{waste_table_rows or '<tr><td colspan="4" class="muted">暂无烧钱 0 转化记录。</td></tr>'}</tbody>
        </table>
      </div>
    </div>
  </section>

  <!-- TAB 3: LAUNCH-READY AD GROUPS & LINKED NEGATIVES -->
  <section id="tab-ads" class="panel">
    <div class="card">
      <div class="card-head">
        <h2>📦 按国家 × 场景拆分的 Ad Group 推荐词包（已联动历史出单与烧钱警示）</h2>
        <span class="pill pill-sky">{'已过 Gate 2 真实查量' if has_volume_data else '待补 Keyword Planner 搜索量'}</span>
      </div>
      <div class="grid-2">{''.join(ad_group_cards) or '<p class="muted">暂无推荐词包。</p>'}</div>
    </div>
    <div class="card">
      <div class="ad-head">
        <h3>🛡️ 开投必挂否定关键词防线（全局规则 + 兄弟型号隔离 + 同线历史烧钱泛词 · 共 {len(merged_negatives)} 条）</h3>
        <button class="copy-btn" onclick="copyText(this)" data-copy="{_esc(chr(10).join(merged_negatives))}">一键复制全部否词</button>
      </div>
      <textarea readonly>{_esc(chr(10).join(merged_negatives))}</textarea>
    </div>
  </section>

  <!-- TAB 4: FULL KEYWORD POOL + COLLAPSIBLE AUDIT TRAIL -->
  <section id="tab-kw" class="panel">
    <div class="card">
      <h2>🔍 全量关键词池：投放优先级 × 广告位 × 实际自然检索证据</h2>
      <p class="muted">优先级分布：<b>P0 主投 {prio_counts.get('P0', 0)}</b> · <b>P1 蓝海测试 {prio_counts.get('P1', 0)}</b> · <b>P2 备选 {prio_counts.get('P2', 0)}</b> · <b>DROP 淘汰 {prio_counts.get('DROP', 0)}</b> ｜ 广告位 <b>{ad_total_hits}</b> 条 · 自然检索 <b>{organic_total_hits}</b> 条</p>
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
    </div>

    <details class="card" style="cursor:pointer">
      <summary style="font-size:15px;font-weight:700;color:#334155">⚙️ 展开底层领域模型 <code>D v{d_ver}</code> · 竞品占领分布 · 人工纠正 Episode 与否定规则审计（高级）</summary>
      <div style="margin-top:18px;cursor:default">
        <p class="muted" style="margin:0 0 14px">领域模型 <code>D (A ∪ R)</code> 结合先验边界与 Google 实测残差驱动知识体系 <code>KS</code>（{_esc(maturity_stage)}）。</p>
        <div class="grid-3" style="margin-bottom:18px">
          <div class="step-card step-1">
            <div class="step-head"><span class="step-num">01</span><div class="step-title">知识底座与排异边界 (A)</div></div>
            <div class="kv-block"><span class="kv-lbl">本体定义</span><div class="kv-val">{_esc(d_what_is)}</div></div>
            <div class="kv-block"><span class="kv-lbl">真竞品锚点</span><div class="chip-group">{comp_chips_html}</div></div>
          </div>
          <div class="step-card step-2">
            <div class="step-head"><span class="step-num">02</span><div class="step-title">实测残差 (R)</div></div>
            <div class="kv-block"><span class="kv-lbl">高意图词</span><div class="chip-group">{win_chips_html}</div></div>
            <div class="kv-block"><span class="kv-lbl">跑偏陷阱</span><div class="chip-group">{trap_chips_html}</div></div>
          </div>
          <div class="step-card step-3">
            <div class="step-head"><span class="step-num">03</span><div class="step-title">知识体系 KS</div></div>
            <div class="kv-block"><span class="kv-lbl">核心设备词根</span><div class="chip-group">{device_chips_html}</div></div>
            <div class="kv-block"><span class="kv-lbl">买单角色</span><div class="chip-group">{persona_chips_html}</div></div>
          </div>
        </div>
        <div class="grid-2" style="margin-bottom:18px">
          <div><h3>同赛道竞品 SERP 占领分布</h3>{comp_bars or '<p class="muted">暂无竞品数据</p>'}</div>
          <div><h3>人类纠正 Episode 记录</h3>
            <table><thead><tr><th>ID</th><th>关键词</th><th>决策</th><th>归因</th><th>备注</th></tr></thead>
            <tbody>{episode_rows or '<tr><td colspan="5" class="muted">暂无人工纠正记录</td></tr>'}</tbody></table>
          </div>
        </div>
        <h3>Fail-Closed 否定边界规则池（{len(rules)} 条）</h3>
        <table><thead><tr><th>词根模式</th><th>规则代码</th><th>命中数</th><th>拦截原因</th></tr></thead>
        <tbody>{rule_rows}</tbody></table>
      </div>
    </details>
  </section>
</main>

<script>
function showTab(id, btn) {{
  document.querySelectorAll('.panel').forEach(p => p.classList.remove('active'));
  document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
  document.getElementById('tab-' + id).classList.add('active');
  btn.classList.add('active');
}}
function filterHistBrand(mode, btn) {{
  document.querySelectorAll('.hf-btn').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  document.querySelectorAll('#tab-health tr.hist-row').forEach(tr => {{
    const b = tr.getAttribute('data-brand');
    tr.style.display = (mode === 'all' || b === mode) ? '' : 'none';
  }});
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
    btn.innerText = '已复制 ✓';
    setTimeout(() => btn.innerText = old, 1200);
  }});
}}
function copyPill(el) {{
  const text = el.getAttribute('data-copy') || el.innerText;
  navigator.clipboard.writeText(text).then(() => {{
    const old = el.innerText;
    el.innerText = '✓ 已复制';
    el.style.background = '#dcfce7';
    el.style.borderColor = '#86efac';
    el.style.color = '#15803d';
    setTimeout(() => {{
      el.innerText = old;
      el.style.background = '';
      el.style.borderColor = '';
      el.style.color = '';
    }}, 1000);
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

    sections: list[tuple[str, str, int, int, int, str]] = []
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
                vis = get_product_visual(name)
                single_html = os.path.join(tmp, f"p_{idx}.html")
                generate_html_dashboard(pool, single_html)
                with open(single_html, "r", encoding="utf-8") as f:
                    raw = f.read()
                sections.append((name, raw, len(kws), high_cnt, mkt_cnt, vis.get("image_uri", "")))
            finally:
                pool.close()

    if not sections:
        raise SystemExit("No valid databases provided for portfolio dashboard.")

    cards = []
    frames = []
    for idx, (name, raw_html, total_kw, high_cnt, mkt_cnt, thumb_uri) in enumerate(sections):
        active = "active" if idx == 0 else ""
        thumb_html = (
            f"<img class='p-thumb' src='{thumb_uri}' alt='{_esc(name)}'>"
            if thumb_uri
            else "<div class='p-thumb p-thumb-fallback'>📊</div>"
        )
        cards.append(
            f"<button class='p-card {active}' onclick='switchProduct({idx}, this)'>"
            f"{thumb_html}"
            f"<div class='p-info'>"
            f"<div class='p-name'>{_esc(name)}</div>"
            f"<div class='p-meta'><span>主投 <b>{high_cnt}</b></span> · <span>总词 {total_kw}</span> · <span>{mkt_cnt} 国</span></div>"
            f"</div></button>"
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
<title>Domain Keyword Radar — 多产品增长总控台</title>
<style>
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"PingFang SC","Microsoft YaHei",sans-serif; background:#0b1120; color:#e2e8f0; display:flex; flex-direction:column; height:100vh; }}
  .topbar {{ background:linear-gradient(90deg,#0f172a 0%,#1e1b4b 50%,#0f172a 100%); border-bottom:1px solid rgba(148,163,184,.18); padding:10px 20px; display:flex; align-items:center; justify-content:space-between; gap:16px; flex-wrap:wrap; }}
  .brand-wrap {{ display:flex; align-items:center; gap:10px; flex-shrink:0; }}
  .brand-logo {{ width:32px; height:32px; border-radius:9px; background:linear-gradient(135deg,#6366f1,#06b6d4); display:flex; align-items:center; justify-content:center; font-size:16px; box-shadow:0 4px 12px rgba(99,102,241,.4); }}
  .brand {{ font-weight:800; font-size:15px; color:#f8fafc; letter-spacing:-0.01em; }}
  .brand-sub {{ font-size:11px; color:#94a3b8; }}
  .p-switcher {{ display:flex; gap:10px; flex-wrap:wrap; flex:1; justify-content:flex-end; }}
  .p-card {{ display:flex; align-items:center; gap:10px; background:rgba(30,41,59,.78); color:#cbd5e1; border:1px solid rgba(148,163,184,.2); border-radius:12px; padding:6px 12px 6px 7px; cursor:pointer; text-align:left; transition:all .15s; }}
  .p-card:hover {{ background:rgba(51,65,85,.85); border-color:rgba(148,163,184,.4); transform:translateY(-1px); }}
  .p-card.active {{ background:linear-gradient(135deg,rgba(79,70,229,.95),rgba(14,165,233,.88)); color:#ffffff; border-color:rgba(165,180,252,.7); box-shadow:0 4px 14px rgba(79,70,229,.42); }}
  .p-thumb {{ width:38px; height:38px; border-radius:8px; object-fit:cover; background:#ffffff; flex-shrink:0; border:1px solid rgba(255,255,255,.2); }}
  .p-thumb-fallback {{ display:flex; align-items:center; justify-content:center; font-size:18px; background:#1e293b; }}
  .p-name {{ font-size:12.5px; font-weight:700; line-height:1.25; white-space:nowrap; }}
  .p-meta {{ font-size:11px; opacity:.82; margin-top:2px; white-space:nowrap; }}
  .p-card.active .p-meta {{ color:#e0f2fe; opacity:1; }}
  .p-frame {{ flex:1; width:100%; border:none; background:#f4f6fb; }}
</style>
</head>
<body>
  <div class="topbar">
    <div class="brand-wrap">
      <div class="brand-logo">📡</div>
      <div>
        <div class="brand">Domain Keyword Radar</div>
        <div class="brand-sub">Google Ads 选词与增长总控台</div>
      </div>
    </div>
    <div class="p-switcher">{''.join(cards)}</div>
  </div>
  {''.join(frames)}
<script>
function switchProduct(idx, btn) {{
  document.querySelectorAll('.p-frame').forEach(f => f.style.display = 'none');
  document.querySelectorAll('.p-card').forEach(b => b.classList.remove('active'));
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
