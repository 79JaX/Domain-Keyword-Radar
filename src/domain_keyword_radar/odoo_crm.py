"""Read-only Odoo CRM integration for Google Ads & Website lead/opportunity attribution."""

from __future__ import annotations

import datetime
import json
import os
import urllib.request
from collections import Counter
from typing import Any, Callable

from .pools import DomainPool
from .providers import load_env_dict

ODOO_URL = "https://odoo-se.fjdac.com/agent/call"

FOLLOW_UP_ZH: dict[str, str] = {
    "To be followed up": "待销售跟进",
    "Followed up": "销售已跟进",
    "Transfer to dealer": "已转交经销商",
    "Won": "已赢单",
    "Lost": "已流失",
    "New": "新建商机",
}


def load_odoo_api_key(env_file: str = "") -> str:
    """Resolve ODOO_API_KEY from explicit env_file, environment, or default local locations."""
    candidates = [
        env_file,
        os.path.join(os.path.expanduser("~"), "Downloads", "odoo.env"),
        "odoo.env",
        ".env",
    ]
    if os.environ.get("ODOO_API_KEY", "").strip():
        return os.environ["ODOO_API_KEY"].strip()
    for p in candidates:
        if p and os.path.exists(p):
            val = load_env_dict(p).get("ODOO_API_KEY", "").strip()
            if val and not val.startswith("<YOUR_"):
                return val
    return ""


def _default_odoo_call(capability: str, params: dict[str, Any], api_key: str) -> dict[str, Any]:
    req = urllib.request.Request(
        ODOO_URL,
        data=json.dumps({"capability": capability, **params}).encode("utf-8"),
        headers={"Content-Type": "text/plain", "Authorization": f"Bearer {api_key}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=25) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _extract_items(resp: Any) -> list[dict[str, Any]]:
    d = resp.get("data") if isinstance(resp, dict) else resp
    if isinstance(d, dict):
        for k in ("items", "leads", "opportunities", "records", "list", "rows"):
            if isinstance(d.get(k), list):
                return d[k]
    return d if isinstance(d, list) else []


def fetch_odoo_window_data(
    api_key: str,
    q4_start: str = "2026-10-01",
    end_date: str | None = None,
    max_pages_per_chunk: int = 4,
    call_fn: Callable[[str, dict[str, Any], str], dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
    """Fetch Odoo leads and opportunities across 31-day chunks covering Q4."""
    caller = call_fn or _default_odoo_call
    end_dt = datetime.date.fromisoformat(end_date) if end_date else datetime.date.today()
    start_dt = datetime.date.fromisoformat(q4_start)

    chunks: list[tuple[datetime.date, datetime.date]] = []
    cur_end = end_dt
    while cur_end >= start_dt and len(chunks) < 3:
        cur_start = max(start_dt, cur_end - datetime.timedelta(days=30))
        chunks.append((cur_start, cur_end))
        cur_end = cur_start - datetime.timedelta(days=1)

    leads_by_id: dict[str, dict[str, Any]] = {}
    opps_by_id: dict[str, dict[str, Any]] = {}
    for c_start, c_end in chunks:
        base_params = {"start_date": c_start.isoformat(), "end_date": c_end.isoformat(), "limit": 200}
        for page in range(max_pages_per_chunk):
            batch = _extract_items(caller("lead.list", {**base_params, "offset": page * 200}, api_key))
            for item in batch:
                key = str(item.get("id") or item.get("clues_id") or len(leads_by_id))
                leads_by_id[key] = item
            if len(batch) < 200:
                break
        for page in range(2):
            batch = _extract_items(caller("opportunity.list", {**base_params, "offset": page * 200}, api_key))
            for item in batch:
                key = str(item.get("id") or item.get("clues_id") or len(opps_by_id))
                opps_by_id[key] = item
            if len(batch) < 200:
                break

    date_range = f"{chunks[-1][0].isoformat()} ~ {chunks[0][1].isoformat()}" if chunks else ""
    return list(leads_by_id.values()), list(opps_by_id.values()), date_range


def _classify_channel(item: dict[str, Any]) -> str:
    cs = str(item.get("channel_source") or "").lower()
    src = str(item.get("source") or "").lower()
    med = str(item.get("medium") or "").lower()
    if "google" in cs or "google" in src or med == "cpc":
        return "google"
    if "facebook" in cs or "facebook" in src or "脸书" in src or med in {"facebook", "socialad"} or src == "ig":
        return "facebook"
    if any(ai in src for ai in ("chatgpt", "openai", "perplexity", "claude", "gemini")):
        return "ai_assistant"
    if "website" in cs or "官网" in cs or "询盘" in cs or med == "website":
        return "website"
    return "other"


def _product_tokens(product_name: str) -> tuple[str, ...]:
    low = (product_name or "").lower()
    if "f200" in low or "f100" in low or "rts" in low or "auto steer" in low:
        return ("f200", "f100", "rts", "auto steer", "autosteer", "precision agriculture", "guidance", "sveaverken")
    if "c1" in low or "v4e" in low or "trion" in low:
        return ("trion", "lidar", "v4e", "c1", "p1", "p2", "s1", "s2", "t1", "scanner")
    if "creative" in low or "portal" in low:
        return ("creative", "portal", "trion", "3d", "model", "lidar")
    if "s100" in low or "sveabot" in low or "clean" in low:
        return ("s100", "sveabot", "clean", "scrubber", "sweeper", "清洁")
    return tuple(tok for tok in low.split() if len(tok) >= 2)


def _matches_product(item: dict[str, Any], tokens: tuple[str, ...]) -> bool:
    blob = " ".join(
        str(item.get(f) or "")
        for f in ("products_of_interest", "interested_product", "campaign", "channel_source", "name")
    ).lower()
    return any(tok in blob for tok in tokens)


def summarize_product_crm(
    product_name: str,
    leads: list[dict[str, Any]],
    opps: list[dict[str, Any]],
    date_range: str = "",
) -> dict[str, Any]:
    """Summarize Odoo CRM leads & opportunities for a product line, isolating Google & Website from Facebook."""
    tokens = _product_tokens(product_name)
    matched_leads = [x for x in leads if _matches_product(x, tokens)]
    matched_opps = [x for x in opps if _matches_product(x, tokens)]

    # Exclude Facebook when computing Google & Website organic/AI funnel
    non_fb_leads = [x for x in matched_leads if _classify_channel(x) != "facebook"]
    non_fb_opps = [x for x in matched_opps if _classify_channel(x) != "facebook"]

    google_leads = [x for x in non_fb_leads if _classify_channel(x) == "google"]
    website_leads = [x for x in non_fb_leads if _classify_channel(x) == "website"]
    ai_leads = [x for x in non_fb_leads if _classify_channel(x) == "ai_assistant"]

    followed = sum(
        1
        for x in non_fb_leads
        if str(x.get("follow_up_status_label") or "") in {"Followed up", "Transfer to dealer"}
        or int(x.get("follow_up_quantity") or 0) > 0
    )
    to_follow = sum(1 for x in non_fb_leads if str(x.get("follow_up_status_label") or "") == "To be followed up")
    follow_rate = round(followed / len(non_fb_leads) * 100, 1) if non_fb_leads else 0.0

    won_cnt = sum(1 for x in non_fb_opps if str(x.get("stage") or "").lower() == "won")
    dealer_cnt = sum(1 for x in non_fb_opps if "dealer" in str(x.get("stage") or "").lower())
    total_rev = round(sum(float(x.get("dealer_revenue") or 0.0) for x in non_fb_opps), 2)

    country_counter = Counter(
        str(x.get("country") or "未知").strip()
        for x in (non_fb_leads + non_fb_opps)
        if str(x.get("country") or "").strip()
    )
    top_countries = [{"country": c, "count": n} for c, n in country_counter.most_common(6)]

    # Global Google leads across all lines (for context when product-specific Google leads are still ramping)
    all_google_leads = [x for x in leads if _classify_channel(x) == "google"]

    recent_opps = [
        {
            "product": str(x.get("products_of_interest") or x.get("interested_product") or "-"),
            "country": str(x.get("country") or "-"),
            "channel": str(x.get("channel_source") or x.get("source") or "-"),
            "stage": FOLLOW_UP_ZH.get(str(x.get("stage") or ""), str(x.get("stage") or "-")),
            "salesperson": str(x.get("salesperson") or "-"),
            "revenue": float(x.get("dealer_revenue") or 0.0),
            "date": str(x.get("create_date") or "")[:10],
        }
        for x in non_fb_opps[:8]
    ]
    recent_leads = [
        {
            "product": str(x.get("products_of_interest") or x.get("interested_product") or "-"),
            "country": str(x.get("country") or "-"),
            "channel": str(x.get("channel_source") or x.get("source") or "-"),
            "status": FOLLOW_UP_ZH.get(str(x.get("follow_up_status_label") or ""), str(x.get("follow_up_status_label") or "待跟进")),
            "salesperson": str(x.get("salesperson") or "-"),
            "date": str(x.get("create_date") or "")[:10],
        }
        for x in (google_leads + ai_leads + website_leads)[:8]
    ]

    return {
        "synced_at": datetime.date.today().isoformat(),
        "date_range": date_range,
        "google_leads": len(google_leads),
        "website_leads": len(website_leads),
        "ai_assistant_leads": len(ai_leads),
        "non_fb_leads_total": len(non_fb_leads),
        "facebook_excluded_count": len(matched_leads) - len(non_fb_leads),
        "followed_up": followed,
        "to_follow_up": to_follow,
        "follow_up_rate": follow_rate,
        "opps_total": len(non_fb_opps),
        "won_count": won_cnt,
        "transfer_dealer_count": dealer_cnt,
        "dealer_revenue": total_rev,
        "top_countries": top_countries,
        "all_google_leads_total": len(all_google_leads),
        "recent_opps": recent_opps,
        "recent_leads": recent_leads,
    }


def save_crm_to_pool(pool: DomainPool, summary: dict[str, Any]) -> None:
    """Persist Odoo CRM attribution summary into pool metadata."""
    pool.set_meta("odoo_crm", summary)
