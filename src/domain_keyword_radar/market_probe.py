"""Multi-country market opportunity probe & localization engine."""

from __future__ import annotations

import concurrent.futures
import json
import uuid
from typing import Any, Callable

from .evaluator import evaluate_serp_payload, match_negative_rule
from .pools import DomainPool
from .providers import call_serper, fetch_google_autocomplete, normalize_gl


DEFAULT_MARKETS: list[dict[str, Any]] = [
    {
        "gl": "us",
        "hl": "en",
        "country_name": "United States (美国)",
        "seeds": ["image to 3d model ai", "text to 3d model generator"],
        "purchasing_power": 1.0,
    },
    {
        "gl": "gb",
        "hl": "en",
        "country_name": "United Kingdom (英国)",
        "seeds": ["image to 3d model ai", "ai 3d model generator pbr"],
        "purchasing_power": 0.9,
    },
    {
        "gl": "de",
        "hl": "de",
        "country_name": "Germany (德国)",
        "seeds": ["bild zu 3d modell ki", "text zu 3d modell ki"],
        "purchasing_power": 0.9,
    },
    {
        "gl": "jp",
        "hl": "ja",
        "country_name": "Japan (日本)",
        "seeds": ["画像から3dモデル ai", "テキストから3dモデル 生成"],
        "purchasing_power": 0.88,
    },
    {
        "gl": "ca",
        "hl": "en",
        "country_name": "Canada (加拿大)",
        "seeds": ["image to 3d model ai", "ai 3d game asset generator"],
        "purchasing_power": 0.85,
    },
    {
        "gl": "au",
        "hl": "en",
        "country_name": "Australia (澳大利亚)",
        "seeds": ["image to 3d model ai", "product photo to 3d model"],
        "purchasing_power": 0.85,
    },
    {
        "gl": "fr",
        "hl": "fr",
        "country_name": "France (法国)",
        "seeds": ["image en modele 3d ia", "generateur 3d ia"],
        "purchasing_power": 0.82,
    },
]


DEFAULT_HL_BY_GL: dict[str, str] = {
    "us": "en",
    "gb": "en",
    "uk": "en",
    "ca": "en",
    "au": "en",
    "sg": "en",
    "de": "de",
    "fr": "fr",
    "jp": "ja",
    "es": "es",
    "it": "it",
    "nl": "nl",
    "kr": "ko",
}


def _normalize_market_list(raw_markets: Any) -> list[dict[str, Any]]:
    """Normalize target_markets from list[dict] or dict[gl, seeds|dict] into list[dict]."""
    if isinstance(raw_markets, list):
        out: list[dict[str, Any]] = []
        for item in raw_markets:
            if isinstance(item, dict):
                out.append(item)
            elif isinstance(item, str) and item.strip():
                gl = normalize_gl(item)
                out.append({"gl": gl, "hl": DEFAULT_HL_BY_GL.get(gl, "en"), "seeds": []})
        return out
    if isinstance(raw_markets, dict):
        out = []
        for k, v in raw_markets.items():
            gl = normalize_gl(str(k))
            hl = DEFAULT_HL_BY_GL.get(gl, "en")
            if isinstance(v, list):
                out.append({"gl": gl, "hl": hl, "country_name": gl.upper(), "seeds": v})
            elif isinstance(v, dict):
                entry = dict(v)
                entry.setdefault("gl", gl)
                entry.setdefault("hl", hl)
                out.append(entry)
        return out
    return list(DEFAULT_MARKETS)


def probe_markets(
    pool: DomainPool,
    api_key: str,
    markets: list[dict[str, Any]] | None = None,
    serper_fn: Callable[..., dict[str, Any]] = call_serper,
    autocomplete_fn: Callable[..., list[str]] = fetch_google_autocomplete,
) -> list[dict[str, Any]]:
    """Probe multiple countries with localized Autocomplete + 1 Serper SERP check each."""
    raw_markets = markets or pool.get_meta("target_markets", None) or DEFAULT_MARKETS
    market_list = _normalize_market_list(raw_markets)
    competitor_domains: list[str] = pool.get_meta("competitor_domains", []) or []
    noise_domains: list[str] = pool.get_meta("noise_domains", []) or []
    veto_titles: list[str] = pool.get_meta("gate1_veto_titles", []) or []
    relevance_terms: list[str] = pool.get_meta("competitor_relevance_terms", []) or []
    rules = pool.list_negative_rules()

    valid_markets: list[tuple[dict[str, Any], str, str, str, list[str]]] = []
    for m in market_list:
        gl = normalize_gl(m.get("gl", "us"))
        hl = m.get("hl", "en")
        name = m.get("country_name") or m.get("country") or m.get("name") or gl.upper()
        seeds: list[str] = m.get("seeds", [])
        if seeds:
            valid_markets.append((m, gl, hl, name, seeds))

    def _fetch_market(
        entry: tuple[dict[str, Any], str, str, str, list[str]],
    ) -> tuple[dict[str, Any], str, str, str, list[str], list[tuple[str, list[str]]], dict[str, Any]]:
        m, gl, hl, name, seeds = entry
        ac_by_seed = [(seed, autocomplete_fn(query=seed, gl=gl, hl=hl)) for seed in seeds]
        payload = serper_fn(query=seeds[0], api_key=api_key, gl=gl, hl=hl)
        return m, gl, hl, name, seeds, ac_by_seed, payload

    fetched_markets = []
    if valid_markets:
        max_workers = min(6, len(valid_markets))
        if max_workers > 1:
            with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
                fetched_markets = list(executor.map(_fetch_market, valid_markets))
        else:
            fetched_markets = [_fetch_market(valid_markets[0])]

    results: list[dict[str, Any]] = []
    for m, gl, hl, name, seeds, ac_by_seed, payload in fetched_markets:
        run_id = f"mkt-{gl}-{uuid.uuid4().hex[:6]}"
        pool.start_run(run_id, gl, hl)
        pool.ensure_scenario(f"market_{gl}", f"Localized market probe for {name}")

        ac_total = 0
        discovered = 0
        rejected = 0
        for seed, ac_list in ac_by_seed:
            ac_total += len(ac_list)
            for cand in [seed] + ac_list:
                neg = match_negative_rule(cand, rules)
                if neg is not None:
                    pool.increment_rule_hit(neg[0])
                    _, is_new = pool.upsert_keyword(
                        keyword=cand,
                        scenario_id=f"market_{gl}",
                        source_type="market_probe_ac",
                        run_id=run_id,
                        parent_keyword=seed if cand != seed else "",
                        gl=gl,
                        hl=hl,
                        initial_state="REJECTED",
                        rule_code=neg[1],
                    )
                    if is_new:
                        rejected += 1
                else:
                    _, is_new = pool.upsert_keyword(
                        keyword=cand,
                        scenario_id=f"market_{gl}",
                        source_type="seed" if cand == seed else "autocomplete",
                        run_id=run_id,
                        parent_keyword=seed if cand != seed else "",
                        gl=gl,
                        hl=hl,
                        initial_state="DISCOVERED",
                    )
                    if is_new:
                        discovered += 1

        primary_seed = seeds[0]
        snap_id = pool.save_raw_snapshot(run_id, primary_seed, gl, hl, payload)
        kw_id, is_new_kw = pool.upsert_keyword(
            keyword=primary_seed,
            scenario_id=f"market_{gl}",
            source_type="seed",
            run_id=run_id,
            gl=gl,
            hl=hl,
            initial_state="DISCOVERED",
        )
        state, comp_hits, noise_hits = evaluate_serp_payload(
            pool=pool,
            snapshot_id=snap_id,
            keyword_id=kw_id,
            payload=payload,
            competitor_domains=competitor_domains,
            noise_domains=noise_domains,
            veto_titles=veto_titles,
            relevance_terms=relevance_terms,
        )
        cur_row = pool.conn.execute(
            "SELECT state FROM keywords WHERE keyword_id = ?", (kw_id,)
        ).fetchone()
        if cur_row is None or cur_row["state"] != "REJECTED" or state == "REJECTED":
            pool.transition_keyword(
                keyword_id=kw_id,
                to_state=state,
                run_id=run_id,
                stage="market_probe_serp",
                snapshot_id=snap_id,
                rule_code="GATE1_OFF_CATEGORY_SERP" if state == "REJECTED" else "",
                evidence_ref=",".join(comp_hits or noise_hits),
            )

        ads_count = len(payload.get("ads", []))
        comp_count = len(comp_hits)
        pp = float(m.get("purchasing_power", 0.8))

        # Transparent 0-100 market score: competitor validation + autocomplete demand + ads + purchasing power
        score = round(
            min(40.0, comp_count * 12.0)
            + min(25.0, ac_total * 1.4)
            + min(15.0, ads_count * 5.0)
            + (pp * 20.0),
            1,
        )
        if score >= 68 and comp_count >= 1:
            tier = "Tier 1 · 优先主投"
        elif score >= 48:
            tier = "Tier 2 · 次优测试"
        else:
            tier = "Tier 3 · 观察储备"

        rationale = (
            f"SERP命中 {comp_count} 个同赛道竞品 ({', '.join(comp_hits) or '无'})；"
            f"本土搜索下拉词深度 {ac_total} 条；实时广告位 {ads_count} 个。"
        )
        pool.upsert_country_profile(
            gl=gl,
            hl=hl,
            country_name=name,
            tier=tier,
            market_score=score,
            autocomplete_count=ac_total,
            competitor_hits=comp_count,
            ads_detected=ads_count,
            localized_seeds=seeds,
            rationale=rationale,
        )
        pool.finish_run(
            run_id=run_id,
            api_calls=1,
            discovered_count=discovered,
            high_fit_count=1 if state == "HIGH_FIT" else 0,
            drift_count=1 if state == "DRIFT_RISK" else 0,
            rejected_count=rejected,
            gate_verdict="MARKET_PROBED",
        )
        results.append(
            {
                "gl": gl,
                "hl": hl,
                "country_name": name,
                "tier": tier,
                "market_score": score,
                "competitor_hits": comp_count,
                "autocomplete_count": ac_total,
                "ads_detected": ads_count,
            }
        )

    results.sort(key=lambda r: r["market_score"], reverse=True)
    return results


def refresh_country_profiles_from_pool(pool: DomainPool) -> None:
    """Recompute country scores and Tiers from actual verified keywords, search volume, ads, and history."""
    profiles = {r["gl"]: r for r in pool.list_country_profiles()}
    if not profiles:
        return

    for gl, prof in profiles.items():
        kw_stats = pool.conn.execute(
            """
            SELECT
                SUM(CASE WHEN state='HIGH_FIT' THEN 1 ELSE 0 END) AS high_cnt,
                SUM(CASE WHEN state='MEDIUM_FIT' THEN 1 ELSE 0 END) AS med_cnt,
                SUM(CASE WHEN state IN ('HIGH_FIT','MEDIUM_FIT') THEN COALESCE(search_volume, 0) ELSE 0 END) AS vol_sum,
                SUM(COALESCE(hist_conversions, 0)) AS hist_conv
            FROM keywords WHERE gl = ?
            """,
            (gl,),
        ).fetchone()
        ev_stats = pool.conn.execute(
            """
            SELECT
                COUNT(DISTINCT CASE WHEN e.is_competitor = 1 THEN e.domain END) AS comp_cnt,
                SUM(CASE WHEN e.result_type = 'ad' THEN 1 ELSE 0 END) AS ads_cnt
            FROM serp_evidences e
            JOIN keywords k ON e.keyword_id = k.keyword_id
            WHERE k.gl = ?
            """,
            (gl,),
        ).fetchone()

        high_cnt = int((kw_stats["high_cnt"] if kw_stats else 0) or 0)
        med_cnt = int((kw_stats["med_cnt"] if kw_stats else 0) or 0)
        vol_sum = int((kw_stats["vol_sum"] if kw_stats else 0) or 0)
        hist_conv = float((kw_stats["hist_conv"] if kw_stats else 0) or 0.0)
        comp_cnt = max(int(prof.get("competitor_hits") or 0), int((ev_stats["comp_cnt"] if ev_stats else 0) or 0))
        ads_cnt = max(int(prof.get("ads_detected") or 0), int((ev_stats["ads_cnt"] if ev_stats else 0) or 0))
        ac_total = int(prof.get("autocomplete_count") or 0)

        vol_pts = min(25.0, (vol_sum / 25.0) if vol_sum < 625 else 25.0)
        kw_pts = min(25.0, high_cnt * 4.5 + med_cnt * 1.5)
        comp_pts = min(25.0, comp_cnt * 8.0 + (10.0 if hist_conv > 0 else 0.0))
        ads_pts = min(15.0, ads_cnt * 3.0)
        ac_pts = min(10.0, ac_total * 0.4)
        score = round(min(99.0, vol_pts + kw_pts + comp_pts + ads_pts + ac_pts), 1)

        if score >= 55 or hist_conv > 0 or (high_cnt >= 2 and vol_sum >= 50):
            tier = "Tier 1 · 优先主投"
        elif score >= 32 or vol_sum >= 20 or high_cnt >= 1 or med_cnt >= 3:
            tier = "Tier 2 · 放量测试"
        else:
            tier = "Tier 3 · 观察储备"

        rationale = (
            f"有效词 {high_cnt + med_cnt} 个（主投 {high_cnt}）· 总月搜 {vol_sum:,} · "
            f"竞品命中 {comp_cnt} 家 · 实测广告 {ads_cnt} 条"
            + (f" · 历史转化 {hist_conv:.0f}" if hist_conv > 0 else "")
        )
        seeds = json.loads(prof["localized_seeds"]) if isinstance(prof.get("localized_seeds"), str) else prof.get("localized_seeds", [])
        pool.upsert_country_profile(
            gl=gl,
            hl=prof["hl"],
            country_name=prof["country_name"],
            tier=tier,
            market_score=score,
            autocomplete_count=ac_total,
            competitor_hits=comp_cnt,
            ads_detected=ads_cnt,
            localized_seeds=seeds,
            rationale=rationale,
        )
