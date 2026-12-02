"""Additive SOP bridge: Google Ads Search Terms triage & layered exclusion export.

Keeps core Domain Keyword Radar expansion untouched while aligning outputs with
the team's Google Ads Launch SOP (account-level vs. campaign-level negatives and
daily Search Terms action list).
"""

from __future__ import annotations

import csv
import os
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
