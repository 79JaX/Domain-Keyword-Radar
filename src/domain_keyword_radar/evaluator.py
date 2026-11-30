"""Domain evaluation, fail-closed negative filtering, and iteration ROI gate."""

from __future__ import annotations

import concurrent.futures
import re
import time
import urllib.parse
import uuid
from typing import Any, Callable

from .pools import DomainPool
from .providers import call_serpapi_google, call_serper, fetch_google_autocomplete, normalize_gl


BUILTIN_AD_SAFETY_RULES: list[tuple[str, str, str]] = [
    ("china", "NEG_GEO_SOURCING", "Non-target OEM/sourcing geo"),
    ("india", "NEG_GEO_SOURCING", "Non-target geo"),
    ("alibaba", "NEG_GEO_SOURCING", "Wholesale sourcing noise"),
    ("made in china", "NEG_GEO_SOURCING", "OEM sourcing noise"),
    ("market", "NEG_REPORT_ACADEMIC", "Market research report noise"),
    ("forecast", "NEG_REPORT_ACADEMIC", "Market forecast report noise"),
    ("statistics", "NEG_REPORT_ACADEMIC", "Academic/statistics noise"),
    ("pdf", "NEG_REPORT_ACADEMIC", "Document/PDF noise"),
    ("jobs", "NEG_JOBS_REPAIR", "Recruitment/jobs noise"),
    ("salary", "NEG_JOBS_REPAIR", "Recruitment/salary noise"),
    ("career", "NEG_JOBS_REPAIR", "Recruitment/career noise"),
    ("repair", "NEG_JOBS_REPAIR", "After-sales repair noise"),
    ("spare parts", "NEG_JOBS_REPAIR", "Parts/maintenance noise"),
    ("manual", "NEG_JOBS_REPAIR", "User manual lookup noise"),
    ("free", "NEG_LOW_INTENT", "Freebie seeker noise"),
    ("for home", "NEG_CONSUMER_HOME", "Consumer home use noise"),
]

COMMERCIAL_INTENT_MODIFIERS: dict[str, tuple[str, ...]] = {
    "en": ("price", "cost", "commercial", "for business", "alternative"),
    "de": ("preis", "kaufen", "gewerblich"),
    "fr": ("prix", "professionnel", "achat"),
    "ja": ("価格", "業務用"),
}


def generate_commercial_intent_variants(query: str, hl: str = "en") -> list[str]:
    """Generate B2B commercial-intent variants for a verified HIGH_FIT query."""
    cleaned = " ".join(query.strip().split())
    if not cleaned or len(cleaned.split()) > 4 or is_informational_question(cleaned):
        return []
    lower = cleaned.lower()
    mods = COMMERCIAL_INTENT_MODIFIERS.get(hl.lower(), COMMERCIAL_INTENT_MODIFIERS["en"])
    if any(m in lower for m in mods):
        return []
    return [f"{cleaned} {m}" for m in mods]

GEO_COUNTRY_MARKERS: dict[str, tuple[str, ...]] = {
    "us": ("usa", "united states", "america"),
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
}

QUESTION_PREFIXES = ("what ", "how ", "why ", "can ", "is ", "are ", "which ", "when ", "where ")

# Gate 1 universal B2B boundary: hard-reject hardware retail & mobile app stores,
# and conditional marketplace reject when no B2B competitors appear on the SERP.
GATE1_HARD_REJECT_DOMAINS: frozenset[str] = frozenset(
    {
        "homedepot.com",
        "lowes.com",
        "apps.apple.com",
        "play.google.com",
    }
)
GATE1_MARKETPLACE_DOMAINS: frozenset[str] = frozenset(
    {
        "amazon.com",
        "walmart.com",
        "ebay.com",
        "aliexpress.com",
    }
)
GATE1_REJECT_DOMAINS: frozenset[str] = GATE1_HARD_REJECT_DOMAINS | GATE1_MARKETPLACE_DOMAINS


def is_informational_question(text: str) -> bool:
    """Return True for informational questions unsuitable for direct commercial ad groups."""
    cleaned = text.strip()
    lower = cleaned.lower()
    return cleaned.endswith("?") or lower.startswith(QUESTION_PREFIXES)


def has_foreign_geo(text: str, current_gl: str) -> str | None:
    """Return foreign gl code if text explicitly targets a different country than current_gl."""
    norm_gl = normalize_gl(current_gl)
    padded = f" {text.lower().strip()} "
    for g_code, markers in GEO_COUNTRY_MARKERS.items():
        if g_code == norm_gl:
            continue
        for m in markers:
            if f" {m} " in padded or padded.strip().endswith(f" {m}"):
                return g_code
    return None


def extract_competitor_stems(competitor_domains: list[str]) -> list[str]:
    """Extract brand stems from competitor domains (e.g. tennantco.com -> tennant)."""
    stems: list[str] = []
    for dom in competitor_domains:
        host = dom.lower().strip().split(".")[0]
        if host.endswith("co") and len(host) > 5:
            host = host[:-2]
        if host.endswith("robotics") and len(host) > 10:
            stems.append(host[:-8])
        if len(host) >= 4 and host not in stems:
            stems.append(host)
    return stems


def matches_competitor_brand(text: str, competitor_domains: list[str]) -> str | None:
    """Return matching competitor stem if query explicitly names a competitor brand."""
    lower = text.lower()
    for stem in extract_competitor_stems(competitor_domains):
        if stem in lower:
            return stem
    return None


def extract_domain(url: str) -> str:
    """Extract normalized lowercase hostname without www. prefix."""
    if not url:
        return ""
    host = urllib.parse.urlparse(url).netloc.lower().strip()
    return host[4:] if host.startswith("www.") else host


def domain_matches(host: str, targets: list[str]) -> str:
    """Return matching target domain if host equals or is a subdomain of target."""
    if not host:
        return ""
    for t in targets:
        norm_t = t.strip().lower()
        if norm_t and (host == norm_t or host.endswith("." + norm_t)):
            return norm_t
    return ""


def match_negative_rule(
    text: str, rules: list[dict[str, Any]]
) -> tuple[str, str] | None:
    """Fail-closed check: return (pattern, rule_code) if text hits any negative rule."""
    lower = text.lower()
    for rule in rules:
        pattern = str(rule.get("pattern", "")).strip().lower()
        if not pattern:
            continue
        if len(pattern) <= 5 and " " not in pattern:
            if re.search(rf"\b{re.escape(pattern)}\b", lower):
                return pattern, str(rule.get("rule_code", "NEG_CUSTOM"))
        elif pattern in lower:
            return pattern, str(rule.get("rule_code", "NEG_CUSTOM"))
    return None


def matches_include_terms(text: str, include_terms: list[str]) -> bool:
    """Return True if include_terms is empty or text contains at least one term."""
    if not include_terms:
        return True
    lower = text.lower()
    return any(term.lower() in lower for term in include_terms)


def _phrase_matches(phrase: str, title_lower: str, combined_lower: str) -> bool:
    """Match exact phrase in title/snippet, or all phrase tokens within the focused title."""
    p = phrase.strip().lower()
    if not p:
        return False
    if p in combined_lower:
        return True
    tokens = [tok for tok in p.split() if len(tok) >= 2]
    return len(tokens) >= 2 and all(tok in title_lower for tok in tokens)


def _extract_ad_domain(item: dict[str, Any], fallback_host: str) -> str:
    """Resolve real advertiser domain when Serper/SerpApi returns google.com tracking URLs."""
    if fallback_host and fallback_host != "google.com":
        return fallback_host
    for key in ("displayed_link", "display_link", "tracking_link", "source"):
        raw = str(item.get(key) or "").strip()
        if not raw:
            continue
        cleaned = re.sub(r"^https?://", "", raw, flags=re.I)
        candidate = cleaned.split("/")[0].split("›")[0].split()[0].lower().strip(".")
        if candidate.startswith("www."):
            candidate = candidate[4:]
        if "." in candidate and candidate != "google.com":
            return candidate
    return fallback_host


def evaluate_serp_payload(
    pool: DomainPool,
    snapshot_id: int,
    keyword_id: int,
    payload: dict[str, Any],
    competitor_domains: list[str],
    noise_domains: list[str],
    veto_titles: list[str] | None = None,
    relevance_terms: list[str] | None = None,
) -> tuple[str, list[str], list[str]]:
    """Gate 1 SERP purity check driven dynamically by Layer 0/KS rules (zero product hardcoding)."""
    comp_hits: list[str] = []
    noise_hits: list[str] = []
    rel_domain_hits: set[str] = set()
    top3_noise = 0
    gate1_hard_veto = False
    gate1_marketplace_veto = False
    active_veto_titles = [t.lower().strip() for t in (veto_titles or []) if t.strip()]
    active_rel_terms = [t.lower().strip() for t in (relevance_terms or []) if t.strip()]

    for bucket_name, result_type in (("ads", "ad"), ("organic", "organic")):
        for idx, item in enumerate(payload.get(bucket_name, []), start=1):
            url = (item.get("link") or "").strip()
            if not url:
                continue
            pos = item.get("position", idx)
            host = extract_domain(url)
            if result_type == "ad":
                host = _extract_ad_domain(item, host)
            title_text = (item.get("title") or "").strip()
            snippet_text = (item.get("description") or item.get("snippet") or "").strip()
            title_lower = title_text.lower()
            combined_lower = f"{title_lower} {snippet_text.lower()}"

            # Check Gate 1 hard veto & conditional marketplace veto on Top 5 organic or any ad
            if result_type == "ad" or (isinstance(pos, int) and pos <= 5):
                if domain_matches(host, list(GATE1_HARD_REJECT_DOMAINS)) or any(
                    _phrase_matches(bad, title_lower, combined_lower) for bad in active_veto_titles
                ):
                    gate1_hard_veto = True
                elif domain_matches(host, list(GATE1_MARKETPLACE_DOMAINS)):
                    gate1_marketplace_veto = True
                elif (
                    result_type == "organic"
                    and host
                    and not domain_matches(host, noise_domains)
                    and active_rel_terms
                    and any(_phrase_matches(term, title_lower, combined_lower) for term in active_rel_terms)
                ):
                    rel_domain_hits.add(host)

            matched_comp = domain_matches(host, competitor_domains)
            # Require SERP title/snippet to match the product's KS relevance_terms if configured
            if matched_comp and active_rel_terms:
                if not any(_phrase_matches(term, title_lower, combined_lower) for term in active_rel_terms):
                    matched_comp = ""

            matched_noise = domain_matches(host, noise_domains)
            if matched_comp and matched_comp not in comp_hits:
                comp_hits.append(matched_comp)
            if matched_noise:
                if matched_noise not in noise_hits:
                    noise_hits.append(matched_noise)
                if isinstance(pos, int) and pos <= 3:
                    top3_noise += 1
            pool.add_serp_evidence(
                snapshot_id=snapshot_id,
                keyword_id=keyword_id,
                result_type=result_type,
                position=pos,
                domain=host,
                url=url,
                title=title_text,
                snippet=snippet_text,
                is_competitor=bool(matched_comp),
                is_noise=bool(matched_noise),
            )

    pool.conn.commit()
    if gate1_hard_veto or (gate1_marketplace_veto and not comp_hits and len(rel_domain_hits) < 2):
        return "REJECTED", comp_hits, noise_hits
    if comp_hits:
        return "HIGH_FIT", comp_hits, noise_hits
    if len(noise_hits) >= 3 or top3_noise >= 2:
        return "DRIFT_RISK", comp_hits, noise_hits
    return "MEDIUM_FIT", comp_hits, noise_hits


def compute_gate_verdict(verified_count: int, high_fit_count: int, drift_count: int) -> str:
    """Compute iteration ROI gate verdict to prevent scaling noisy branches."""
    if verified_count < 3:
        return "NEEDS_MORE_DATA"
    high_rate = high_fit_count / verified_count
    drift_rate = drift_count / verified_count
    if drift_rate > 0.15:
        return "HOLD_HIGH_DRIFT"
    if high_rate < 0.15:
        return "HOLD_LOW_FIT"
    return "PROMOTE_AND_SCALE"


def run_expansion(
    pool: DomainPool,
    api_key: str,
    gl: str = "us",
    hl: str = "en",
    rounds: int = 2,
    max_calls: int = 25,
    use_autocomplete: bool = True,
    delay_sec: float = 0.2,
    serper_fn: Callable[..., dict[str, Any]] = call_serper,
    autocomplete_fn: Callable[..., list[str]] = fetch_google_autocomplete,
) -> dict[str, Any]:
    """Execute bounded BFS expansion with fail-closed negative filtering and ROI gate."""
    run_id = f"run-{uuid.uuid4().hex[:10]}"
    norm_gl = normalize_gl(gl)
    pool.start_run(run_id, norm_gl, hl)

    include_terms: list[str] = pool.get_meta("include_terms", []) or []
    competitor_domains: list[str] = pool.get_meta("competitor_domains", []) or []
    noise_domains: list[str] = pool.get_meta("noise_domains", []) or []
    veto_titles: list[str] = pool.get_meta("gate1_veto_titles", []) or []
    relevance_terms: list[str] = pool.get_meta("competitor_relevance_terms", []) or []
    negative_rules = pool.list_negative_rules()

    api_calls = 0
    discovered_count = 0
    high_fit_count = 0
    drift_count = 0
    rejected_count = 0
    verified_count = 0

    def register_candidate(
        cand: str,
        scenario_id: str,
        source_type: str,
        parent_query: str,
        round_num: int,
    ) -> None:
        nonlocal discovered_count, rejected_count
        cleaned = " ".join(cand.strip().split())
        if not cleaned:
            return
        foreign = has_foreign_geo(cleaned, norm_gl)
        if foreign is not None:
            _, is_new = pool.upsert_keyword(
                keyword=cleaned,
                scenario_id=scenario_id,
                source_type=source_type,
                run_id=run_id,
                parent_keyword=parent_query,
                round_num=round_num,
                gl=norm_gl,
                hl=hl,
                initial_state="REJECTED",
                rule_code="NEG_FOREIGN_GEO",
                note=f"Targets foreign market '{foreign}' during '{norm_gl}' run",
            )
            if is_new:
                rejected_count += 1
            return
        neg = match_negative_rule(cleaned, negative_rules)
        if neg is not None:
            pattern, rule_code = neg
            pool.increment_rule_hit(pattern)
            _, is_new = pool.upsert_keyword(
                keyword=cleaned,
                scenario_id=scenario_id,
                source_type=source_type,
                run_id=run_id,
                parent_keyword=parent_query,
                round_num=round_num,
                gl=norm_gl,
                hl=hl,
                initial_state="REJECTED",
                rule_code=rule_code,
                note=f"Matched negative pattern '{pattern}'",
            )
            if is_new:
                rejected_count += 1
            return

        if not matches_include_terms(cleaned, include_terms):
            _, is_new = pool.upsert_keyword(
                keyword=cleaned,
                scenario_id=scenario_id,
                source_type=source_type,
                run_id=run_id,
                parent_keyword=parent_query,
                round_num=round_num,
                gl=norm_gl,
                hl=hl,
                initial_state="REJECTED",
                rule_code="OUT_OF_DOMAIN",
                note="Missing required domain include_terms",
            )
            if is_new:
                rejected_count += 1
            return

        _, is_new = pool.upsert_keyword(
            keyword=cleaned,
            scenario_id=scenario_id,
            source_type=source_type,
            run_id=run_id,
            parent_keyword=parent_query,
            round_num=round_num,
            gl=norm_gl,
            hl=hl,
            initial_state="DISCOVERED",
        )
        if is_new:
            discovered_count += 1

    for round_idx in range(1, rounds + 1):
        if api_calls >= max_calls:
            break
        frontier = pool.fetch_frontier(limit=max_calls - api_calls, gl=norm_gl)
        if not frontier:
            break

        pending_items: list[dict[str, Any]] = []
        for item in frontier:
            if len(pending_items) >= max_calls - api_calls:
                break
            kw_id = int(item["keyword_id"])
            query = item["keyword_display"]

            # Re-check fail-closed negative rules before spending an API call
            neg = match_negative_rule(query, negative_rules)
            if neg is not None:
                pattern, rule_code = neg
                pool.increment_rule_hit(pattern)
                pool.transition_keyword(
                    keyword_id=kw_id,
                    to_state="REJECTED",
                    run_id=run_id,
                    stage="pre_search_gate",
                    rule_code=rule_code,
                    note=f"Matched negative pattern '{pattern}'",
                )
                rejected_count += 1
                continue
            pending_items.append(item)

        if not pending_items:
            continue

        def _fetch_item(it: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
            q = it["keyword_display"]
            serp = serper_fn(query=q, api_key=api_key, gl=norm_gl, hl=hl)
            ac_list = autocomplete_fn(query=q, gl=norm_gl, hl=hl) if use_autocomplete else []
            return it, serp, ac_list

        max_workers = min(6, len(pending_items))
        if max_workers > 1:
            with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
                fetched_results = list(executor.map(_fetch_item, pending_items))
        else:
            fetched_results = [_fetch_item(pending_items[0])]

        for item, payload, ac_list in fetched_results:
            kw_id = int(item["keyword_id"])
            query = item["keyword_display"]
            scenario_id = item["scenario_id"]
            api_calls += 1
            snapshot_id = pool.save_raw_snapshot(run_id, query, norm_gl, hl, payload)

            state, comp_hits, noise_hits = evaluate_serp_payload(
                pool=pool,
                snapshot_id=snapshot_id,
                keyword_id=kw_id,
                payload=payload,
                competitor_domains=competitor_domains,
                noise_domains=noise_domains,
                veto_titles=veto_titles,
                relevance_terms=relevance_terms,
            )
            # Never promote informational questions or competitor-branded queries into generic HIGH_FIT
            comp_brand = matches_competitor_brand(query, competitor_domains)
            rule_tag = ""
            if state == "HIGH_FIT" and is_informational_question(query):
                state = "MEDIUM_FIT"
                rule_tag = "INFO_QUESTION"
            elif state == "HIGH_FIT" and comp_brand:
                state = "MEDIUM_FIT"
                rule_tag = f"COMP_BRAND:{comp_brand}"
            elif state == "REJECTED":
                rule_tag = "GATE1_OFF_CATEGORY_SERP"

            verified_count += 1
            if state == "HIGH_FIT":
                high_fit_count += 1
            elif state == "DRIFT_RISK":
                drift_count += 1
            elif state == "REJECTED":
                rejected_count += 1

            pool.transition_keyword(
                keyword_id=kw_id,
                to_state=state,
                run_id=run_id,
                stage="serp_verify",
                snapshot_id=snapshot_id,
                rule_code=rule_tag,
                evidence_ref=",".join(comp_hits or noise_hits),
                note=f"competitors={len(comp_hits)}, noise={len(noise_hits)}",
            )

            # Never expand children of a DRIFT_RISK or REJECTED parent
            if state in {"DRIFT_RISK", "REJECTED"}:
                continue

            for ac in ac_list:
                register_candidate(ac, scenario_id, "autocomplete", query, round_idx)

            for rel in payload.get("relatedSearches", []):
                register_candidate(
                    (rel.get("query") or ""), scenario_id, "relatedSearches", query, round_idx
                )
            for paa in payload.get("peopleAlsoAsk", []):
                register_candidate(
                    (paa.get("question") or ""), scenario_id, "peopleAlsoAsk", query, round_idx
                )
            for ad in payload.get("ads", []):
                register_candidate(
                    (ad.get("title") or ""), scenario_id, "ad_title", query, round_idx
                )
            if state == "HIGH_FIT" and not comp_brand:
                for variant in generate_commercial_intent_variants(query, hl=hl):
                    register_candidate(variant, scenario_id, "intent_matrix", query, round_idx)

    verdict = compute_gate_verdict(verified_count, high_fit_count, drift_count)
    pool.finish_run(
        run_id=run_id,
        api_calls=api_calls,
        discovered_count=discovered_count,
        high_fit_count=high_fit_count,
        drift_count=drift_count,
        rejected_count=rejected_count,
        gate_verdict=verdict,
    )
    extract_residuals_into_d(pool)
    return {
        "run_id": run_id,
        "api_calls": api_calls,
        "verified_count": verified_count,
        "discovered_count": discovered_count,
        "high_fit_count": high_fit_count,
        "drift_count": drift_count,
        "rejected_count": rejected_count,
        "gate_verdict": verdict,
    }


def probe_ads_for_keywords(
    pool: DomainPool,
    serpapi_key: str,
    limit: int = 10,
    delay_sec: float = 0.2,
    serpapi_fn: Callable[..., dict[str, Any]] = call_serpapi_google,
) -> dict[str, Any]:
    """Fetch Sponsored Ads via SerpApi for top HIGH_FIT keywords and persist evidences."""
    targets = [
        k for k in pool.list_keywords(state="HIGH_FIT")
    ][:limit]
    if not targets:
        targets = pool.list_keywords(state="MEDIUM_FIT")[:limit]

    competitor_domains: list[str] = pool.get_meta("competitor_domains", []) or []
    noise_domains: list[str] = pool.get_meta("noise_domains", []) or []

    run_id = f"ads-{uuid.uuid4().hex[:8]}"
    pool.start_run(run_id, "multi", "multi")

    api_calls = 0
    ads_found = 0

    def _fetch_ads(kw: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        return kw, serpapi_fn(
            query=kw["keyword_display"], api_key=serpapi_key, gl=kw["gl"], hl=kw["hl"]
        )

    fetched_ads: list[tuple[dict[str, Any], dict[str, Any]]] = []
    if targets:
        max_workers = min(6, len(targets))
        if max_workers > 1:
            with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
                fetched_ads = list(executor.map(_fetch_ads, targets))
        else:
            fetched_ads = [_fetch_ads(targets[0])]

    for kw, payload in fetched_ads:
        kw_id = int(kw["keyword_id"])
        query = kw["keyword_display"]
        gl = kw["gl"]
        hl = kw["hl"]
        api_calls += 1
        snap_id = pool.save_raw_snapshot(run_id, query, gl, hl, payload)

        for idx, ad in enumerate(payload.get("ads", []), start=1):
            url = (ad.get("link") or "").strip()
            if not url:
                continue
            host = _extract_ad_domain(ad, extract_domain(url))
            is_comp = bool(domain_matches(host, competitor_domains))
            is_noise = bool(domain_matches(host, noise_domains))
            pool.add_serp_evidence(
                snapshot_id=snap_id,
                keyword_id=kw_id,
                result_type="ad",
                position=ad.get("position", idx),
                domain=host,
                url=url,
                title=(ad.get("title") or "").strip(),
                snippet=(ad.get("description") or ad.get("snippet") or "").strip(),
                is_competitor=is_comp,
                is_noise=is_noise,
            )
            ads_found += 1
        pool.conn.commit()

    pool.finish_run(
        run_id=run_id,
        api_calls=api_calls,
        discovered_count=0,
        high_fit_count=0,
        drift_count=0,
        rejected_count=0,
        gate_verdict="ADS_PROBED",
    )
    extract_residuals_into_d(pool)
    return {
        "run_id": run_id,
        "keywords_probed": api_calls,
        "ads_found": ads_found,
    }


def extract_residuals_into_d(pool: DomainPool) -> dict[str, Any]:
    """Extract market-measured residuals R from verified keywords/SERP and update D."""
    d_model = pool.get_domain_d()
    a_block = d_model.setdefault("A_private_boundaries", {})
    r_block = d_model.setdefault("R_market_residuals", {})

    a_block["exclude_terms"] = [r["pattern"] for r in pool.list_negative_rules()]
    a_block["competitor_anchors"] = pool.get_meta("competitor_domains", []) or []

    high_fit_kws = [
        k["keyword_display"]
        for k in pool.list_keywords(state="HIGH_FIT")
        if len(k["keyword_display"].split()) <= 4 and not is_informational_question(k["keyword_display"])
    ]
    existing_win = list(r_block.get("verified_winning_terms", []))
    for kw in high_fit_kws:
        if kw not in existing_win:
            existing_win.append(kw)
    r_block["verified_winning_terms"] = existing_win[:30]

    comp_summary = pool.get_competitor_summary()
    r_block["discovered_competitors"] = [
        f"{c['domain']} ({c['kw_count']} kws)" for c in comp_summary[:15]
    ]

    drift_kws = [
        k["keyword_display"]
        for k in pool.list_keywords(state="DRIFT_RISK")
    ]
    existing_traps = list(r_block.get("drift_traps", []))
    for dk in drift_kws:
        if dk not in existing_traps:
            existing_traps.append(dk)
    r_block["drift_traps"] = existing_traps[:20]

    d_model["version"] = int(d_model.get("version", 0)) + 1
    pool.save_domain_d(d_model)
    return d_model


def compute_keyword_priority(
    keyword: str,
    state: str,
    source_type: str,
    ad_count: int,
    comp_count: int,
    search_volume: int | None = None,
    competitor_domains: list[str] | None = None,
) -> tuple[str, int]:
    """Compute actionable ad priority tier (P0/P1/P2/DROP) and numeric sort score."""
    word_count = len(keyword.split())
    if (
        state in {"REJECTED", "DRIFT_RISK"}
        or (word_count > 5 and source_type == "seed")
        or is_informational_question(keyword)
    ):
        return "DROP", 0

    if competitor_domains and matches_competitor_brand(keyword, competitor_domains):
        return "DROP", 0

    vol_bonus = min(20, (search_volume or 0) // 50) if search_volume else 0
    short_bonus = 10 if 2 <= word_count <= 4 else 0

    if state == "HIGH_FIT" and word_count <= 4 and (ad_count >= 1 or (search_volume is not None and search_volume >= 100)):
        return "P0", 300 + ad_count * 15 + comp_count * 10 + short_bonus + vol_bonus
    if state == "HIGH_FIT" and word_count <= 4:
        return "P1", 200 + comp_count * 10 + short_bonus + vol_bonus
    if state in {"HIGH_FIT", "MEDIUM_FIT", "DISCOVERED"}:
        return "P2", 100 + comp_count * 5 + short_bonus + vol_bonus
    return "DROP", 0
