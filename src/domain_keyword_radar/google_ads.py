"""Google Ads Official API (KeywordPlanIdeaService + SearchTermView) adapter.

Provides:
1. Pre-launch Keyword Planner idea generation & real Search Volume / CPC hydration
   with strict 1-QPS throttling per Google Ads planning service limits.
2. Post-launch Search Terms Report ingestion (GAQL on search_term_view) to close
   the big feedback loop once real campaigns are running.
"""

from __future__ import annotations

import http.client
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable

from .evaluator import match_negative_rule, matches_include_terms
from .pools import DomainPool
from .providers import load_env_dict, normalize_gl

OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"
DEFAULT_GOOGLE_ADS_API_VERSION = "v26"

GOOGLE_ADS_GEO_CONSTANTS: dict[str, str] = {
    "us": "geoTargetConstants/2840",
    "gb": "geoTargetConstants/2826",
    "de": "geoTargetConstants/2276",
    "sg": "geoTargetConstants/2702",
    "ca": "geoTargetConstants/2124",
    "au": "geoTargetConstants/2036",
    "fr": "geoTargetConstants/2250",
    "jp": "geoTargetConstants/2392",
    "es": "geoTargetConstants/2724",
    "it": "geoTargetConstants/2380",
    "nl": "geoTargetConstants/2528",
}

GOOGLE_ADS_LANG_CONSTANTS: dict[str, str] = {
    "en": "languageConstants/1000",
    "de": "languageConstants/1001",
    "fr": "languageConstants/1002",
    "es": "languageConstants/1003",
    "it": "languageConstants/1004",
    "ja": "languageConstants/1005",
    "nl": "languageConstants/1010",
    "zh": "languageConstants/1017",
}


@dataclass(frozen=True)
class GoogleAdsConfig:
    customer_id: str
    developer_token: str = ""
    client_id: str = ""
    client_secret: str = ""
    refresh_token: str = ""
    login_customer_id: str = ""
    token_endpoint: str = ""
    api_version: str = DEFAULT_GOOGLE_ADS_API_VERSION


def _strip_cid(cid: str) -> str:
    return "".join(ch for ch in cid.strip() if ch.isdigit())


def load_google_ads_config(env_file: str = ".env") -> GoogleAdsConfig | None:
    """Load Google Ads TokenEndpoint or OAuth+DeveloperToken config from env / .env."""
    env_vars: dict[str, str] = {}
    if env_file and os.path.exists(env_file):
        env_vars.update(load_env_dict(env_file))
    for k, v in os.environ.items():
        if k.startswith("GOOGLE_ADS_") and v.strip():
            env_vars[k] = v.strip()

    customer_id = _strip_cid(env_vars.get("GOOGLE_ADS_CUSTOMER_ID", ""))
    token_endpoint = env_vars.get("GOOGLE_ADS_TOKEN_ENDPOINT", "").strip()
    api_version = (
        env_vars.get("GOOGLE_ADS_API_VERSION", DEFAULT_GOOGLE_ADS_API_VERSION).strip()
        or DEFAULT_GOOGLE_ADS_API_VERSION
    )
    login_cid = _strip_cid(env_vars.get("GOOGLE_ADS_LOGIN_CUSTOMER_ID", ""))

    if token_endpoint and customer_id:
        return GoogleAdsConfig(
            customer_id=customer_id,
            login_customer_id=login_cid,
            token_endpoint=token_endpoint,
            api_version=api_version,
        )

    dev_token = env_vars.get("GOOGLE_ADS_DEVELOPER_TOKEN", "").strip()
    client_id = env_vars.get("GOOGLE_ADS_CLIENT_ID", "").strip()
    client_secret = env_vars.get("GOOGLE_ADS_CLIENT_SECRET", "").strip()
    refresh_token = env_vars.get("GOOGLE_ADS_REFRESH_TOKEN", "").strip()
    if not all([dev_token, client_id, client_secret, refresh_token, customer_id]):
        return None

    return GoogleAdsConfig(
        developer_token=dev_token,
        client_id=client_id,
        client_secret=client_secret,
        refresh_token=refresh_token,
        customer_id=customer_id,
        login_customer_id=login_cid,
        api_version=api_version,
    )


def _parse_int_or_none(val: Any) -> int | None:
    if val is None or val == "":
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


class GoogleAdsKeywordClient:
    """Lightweight REST client for Google Ads KeywordPlanIdeaService & GAQL Search."""

    def __init__(
        self,
        config: GoogleAdsConfig,
        min_qps_interval_sec: float = 1.05,
        http_fn: Callable[..., dict[str, Any]] | None = None,
    ) -> None:
        self.config = config
        self.min_qps_interval_sec = min_qps_interval_sec
        self._http_fn = http_fn
        self._last_planning_call_ts = 0.0
        self._access_token = ""
        self._token_expires_at = 0.0
        self._dynamic_login_cid = self.config.login_customer_id

    def _wait_for_qps(self) -> None:
        if self.min_qps_interval_sec <= 0:
            return
        now = time.monotonic()
        elapsed = now - self._last_planning_call_ts
        if self._last_planning_call_ts > 0 and elapsed < self.min_qps_interval_sec:
            time.sleep(self.min_qps_interval_sec - elapsed)
        self._last_planning_call_ts = time.monotonic()

    def _get_access_token(self) -> str:
        if self._access_token and time.time() < self._token_expires_at - 60:
            return self._access_token

        if self.config.token_endpoint:
            for attempt in range(3):
                try:
                    req = urllib.request.Request(
                        self.config.token_endpoint,
                        headers={"Accept": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=15) as resp:
                        payload = json.loads(resp.read().decode("utf-8"))
                    d = payload.get("data") or {}
                    self._access_token = str(d["accessToken"])
                    self._token_expires_at = time.time() + int(d.get("expiresIn", 3600))
                    if d.get("loginCustomerId"):
                        self._dynamic_login_cid = _strip_cid(str(d["loginCustomerId"]))
                    return self._access_token
                except (urllib.error.URLError, KeyError, TimeoutError):
                    if attempt < 2:
                        time.sleep(1.0)
                        continue
                    raise

        body = urllib.parse.urlencode(
            {
                "client_id": self.config.client_id,
                "client_secret": self.config.client_secret,
                "refresh_token": self.config.refresh_token,
                "grant_type": "refresh_token",
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            OAUTH_TOKEN_URL,
            data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        self._access_token = str(data["access_token"])
        self._token_expires_at = time.time() + int(data.get("expires_in", 3600))
        return self._access_token

    def _post_json(self, url: str, payload: dict[str, Any]) -> dict[str, Any]:
        if self._http_fn is not None:
            return self._http_fn(url=url, payload=payload)
        token = self._get_access_token()
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        if self.config.developer_token:
            headers["developer-token"] = self.config.developer_token
        if self._dynamic_login_cid:
            headers["login-customer-id"] = self._dynamic_login_cid
        for attempt in range(3):
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                err_body = exc.read().decode("utf-8", errors="replace")
                raise RuntimeError(f"Google Ads API HTTP {exc.code}: {err_body}") from exc
            except (urllib.error.URLError, TimeoutError, http.client.HTTPException) as exc:
                if attempt < 2:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise RuntimeError(f"Google Ads API network error: {exc}") from exc
        raise RuntimeError("Google Ads API request failed")

    def generate_keyword_ideas(
        self,
        seeds: list[str],
        gl: str = "us",
        hl: str = "en",
        page_url: str = "",
        page_size: int = 200,
    ) -> list[dict[str, Any]]:
        """Call KeywordPlanIdeaService:generateKeywordIdeas (strictly 1 QPS throttled)."""
        clean_seeds = [s.strip() for s in seeds if s and s.strip()][:20]
        if not clean_seeds and not page_url.strip():
            return []

        self._wait_for_qps()
        norm_gl = normalize_gl(gl)
        geo = GOOGLE_ADS_GEO_CONSTANTS.get(norm_gl)
        lang = GOOGLE_ADS_LANG_CONSTANTS.get(hl.lower(), GOOGLE_ADS_LANG_CONSTANTS["en"])

        body: dict[str, Any] = {
            "language": lang,
            "keywordPlanNetwork": "GOOGLE_SEARCH",
            "pageSize": min(max(1, page_size), 1000),
        }
        if geo:
            body["geoTargetConstants"] = [geo]
        if clean_seeds and page_url.strip():
            body["keywordAndUrlSeed"] = {"keywords": clean_seeds, "url": page_url.strip()}
        elif clean_seeds:
            body["keywordSeed"] = {"keywords": clean_seeds}
        else:
            body["urlSeed"] = {"url": page_url.strip()}

        url = (
            f"https://googleads.googleapis.com/{self.config.api_version}"
            f"/customers/{self.config.customer_id}:generateKeywordIdeas"
        )
        raw = self._post_json(url, body)
        ideas: list[dict[str, Any]] = []
        for item in raw.get("results", []):
            text = (item.get("text") or "").strip()
            if not text:
                continue
            metrics = item.get("keywordIdeaMetrics") or {}
            vol = _parse_int_or_none(metrics.get("avgMonthlySearches"))
            low_cpc = _parse_int_or_none(metrics.get("lowTopOfPageBidMicros"))
            high_cpc = _parse_int_or_none(metrics.get("highTopOfPageBidMicros"))
            cpc_micros = high_cpc if high_cpc is not None else low_cpc
            ideas.append(
                {
                    "keyword": text,
                    "search_volume": vol,
                    "cpc_micros": cpc_micros,
                    "low_cpc_micros": low_cpc,
                    "high_cpc_micros": high_cpc,
                    "competition": str(metrics.get("competition") or "UNSPECIFIED"),
                    "competition_index": _parse_int_or_none(metrics.get("competitionIndex")),
                }
            )
        return ideas

    def fetch_search_terms(self, date_range: str = "LAST_30_DAYS") -> list[dict[str, Any]]:
        """Pull live Search Terms Report via GAQL for post-launch feedback loop."""
        url = (
            f"https://googleads.googleapis.com/{self.config.api_version}"
            f"/customers/{self.config.customer_id}/googleAds:search"
        )
        query = (
            "SELECT search_term_view.search_term, metrics.impressions, metrics.clicks, "
            "metrics.cost_micros, metrics.conversions "
            f"FROM search_term_view WHERE segments.date DURING {date_range} "
            "ORDER BY metrics.cost_micros DESC LIMIT 500"
        )
        raw = self._post_json(url, {"query": query})
        rows: list[dict[str, Any]] = []
        for item in raw.get("results", []):
            stv = item.get("searchTermView") or {}
            m = item.get("metrics") or {}
            term = (stv.get("searchTerm") or "").strip()
            if not term:
                continue
            rows.append(
                {
                    "search_term": term,
                    "impressions": _parse_int_or_none(m.get("impressions")) or 0,
                    "clicks": _parse_int_or_none(m.get("clicks")) or 0,
                    "cost_micros": _parse_int_or_none(m.get("costMicros")) or 0,
                    "conversions": float(m.get("conversions") or 0.0),
                }
            )
        return rows


def sync_google_ads_ideas_to_pool(
    pool: DomainPool,
    client: GoogleAdsKeywordClient,
    gl: str = "us",
    hl: str = "en",
    page_url: str = "",
    min_volume: int = 10,
    max_cpc_micros: int | None = None,
    limit_seeds: int = 15,
) -> dict[str, Any]:
    """Fetch free Keyword Planner ideas, hydrate volume/CPC, and filter via KS rules."""
    norm_gl = normalize_gl(gl)
    seed_rows = pool.conn.execute(
        """
        SELECT keyword_display, scenario_id
        FROM keywords
        WHERE gl = ? AND state IN ('HIGH_FIT', 'MEDIUM_FIT', 'DISCOVERED')
        ORDER BY CASE state WHEN 'HIGH_FIT' THEN 1 WHEN 'MEDIUM_FIT' THEN 2 ELSE 3 END, keyword_id ASC
        LIMIT ?
        """,
        (norm_gl, limit_seeds),
    ).fetchall()
    seeds = [r["keyword_display"] for r in seed_rows]
    default_scenario = seed_rows[0]["scenario_id"] if seed_rows else "google_ads_ideas"
    pool.ensure_scenario(default_scenario)

    ideas = client.generate_keyword_ideas(seeds=seeds, gl=norm_gl, hl=hl, page_url=page_url)
    include_terms: list[str] = pool.get_meta("include_terms", []) or []
    negative_rules = pool.list_negative_rules()
    run_id = f"gads-{int(time.time())}"
    pool.start_run(run_id, norm_gl, hl)

    hydrated = 0
    discovered = 0
    rejected = 0
    for idea in ideas:
        kw = idea["keyword"]
        vol = idea["search_volume"]
        cpc = idea["cpc_micros"]
        if pool.update_metrics_if_present(kw, vol, cpc):
            hydrated += 1

        neg = match_negative_rule(kw, negative_rules)
        if neg is not None:
            pool.increment_rule_hit(neg[0])
            _, is_new = pool.upsert_keyword(
                keyword=kw,
                scenario_id=default_scenario,
                source_type="google_ads_api",
                run_id=run_id,
                gl=norm_gl,
                hl=hl,
                initial_state="REJECTED",
                rule_code=neg[1],
                note=f"Matched negative pattern '{neg[0]}'",
            )
            if is_new:
                rejected += 1
            continue

        if not matches_include_terms(kw, include_terms):
            continue
        if vol is not None and vol < min_volume:
            continue
        if max_cpc_micros is not None and cpc is not None and cpc > max_cpc_micros:
            continue

        _, is_new = pool.upsert_keyword(
            keyword=kw,
            scenario_id=default_scenario,
            source_type="google_ads_api",
            run_id=run_id,
            gl=norm_gl,
            hl=hl,
            initial_state="DISCOVERED",
        )
        if is_new:
            discovered += 1
        pool.update_metrics_if_present(kw, vol, cpc)

    pool.finish_run(
        run_id=run_id,
        api_calls=1,
        discovered_count=discovered,
        high_fit_count=0,
        drift_count=0,
        rejected_count=rejected,
        gate_verdict="GOOGLE_ADS_SYNCED",
    )
    return {
        "run_id": run_id,
        "gl": norm_gl,
        "ideas_fetched": len(ideas),
        "hydrated": hydrated,
        "discovered": discovered,
        "rejected": rejected,
    }
