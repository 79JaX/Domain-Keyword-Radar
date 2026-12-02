"""External search, autocomplete, and CSV fuel adapters for Domain Keyword Radar."""

from __future__ import annotations

import csv
import http.client
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


SERPER_SEARCH_URL = "https://google.serper.dev/search"
SERPAPI_SEARCH_URL = "https://serpapi.com/search.json"
GOOGLE_SUGGEST_URL = "https://suggestqueries.google.com/complete/search"


def load_env_dict(path: str) -> dict[str, str]:
    """Load KEY=VALUE pairs from a .env file."""
    result: dict[str, str] = {}
    if not os.path.exists(path):
        return result
    with open(path, "r", encoding="utf-8") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            result[key.strip()] = val.strip().strip('"').strip("'")
    return result


def load_api_key_from_env_file(path: str) -> str:
    """Load SERPER_API_KEY from a .env file (supports KEY=VALUE or raw key)."""
    if not os.path.exists(path):
        raise FileNotFoundError(f"Env file not found: {path}")
    with open(path, "r", encoding="utf-8") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" in line:
                key, val = line.split("=", 1)
                if key.strip() in {"SERPER_API_KEY", "API_KEY", "SERPER_KEY"}:
                    return val.strip().strip('"').strip("'")
            else:
                return line.strip('"').strip("'")
    return ""


def normalize_gl(gl: str) -> str:
    """Normalize country code for Google/Serper (e.g. uk -> gb)."""
    code = gl.strip().lower()
    return "gb" if code == "uk" else code


def call_serper(
    query: str,
    api_key: str,
    gl: str = "us",
    hl: str = "en",
    num: int = 10,
    timeout: int = 20,
) -> dict[str, Any]:
    """Call Serper /search endpoint and return parsed JSON."""
    payload = json.dumps(
        {"q": query, "gl": normalize_gl(gl), "hl": hl, "num": num}
    ).encode("utf-8")
    req = urllib.request.Request(
        SERPER_SEARCH_URL,
        data=payload,
        headers={
            "X-API-KEY": api_key.strip(),
            "Content-Type": "application/json",
        },
        method="POST",
    )
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Serper HTTP {exc.code} for '{query}': {body}") from exc
        except (urllib.error.URLError, TimeoutError, http.client.HTTPException) as exc:
            if attempt < 2:
                time.sleep(1.0 * (attempt + 1))
                continue
            raise RuntimeError(f"Network error for '{query}': {exc}") from exc
    raise RuntimeError(f"Serper failed for '{query}'")


DEFAULT_AD_LOCATIONS = {
    "us": "Austin, Texas, United States",
    "gb": "London, England, United Kingdom",
    "ca": "Toronto, Ontario, Canada",
    "au": "Sydney, New South Wales, Australia",
    "de": "Berlin, Germany",
    "fr": "Paris, France",
    "jp": "Tokyo, Japan",
    "sg": "Singapore",
    "es": "Madrid, Spain",
    "it": "Rome, Italy",
    "nl": "Amsterdam, Netherlands",
}


def call_serpapi_google(
    query: str,
    api_key: str,
    gl: str = "us",
    hl: str = "en",
    engine: str = "google_ads",
    location: str = "",
    timeout: int = 25,
) -> dict[str, Any]:
    """Call SerpApi Google Ads / Search endpoint to capture Sponsored Ads."""
    norm_gl = normalize_gl(gl)
    query_params: dict[str, str] = {
        "engine": engine,
        "q": query,
        "gl": norm_gl,
        "hl": hl,
        "api_key": api_key.strip(),
    }
    loc = location.strip() or DEFAULT_AD_LOCATIONS.get(norm_gl, "")
    if loc:
        query_params["location"] = loc
    params = urllib.parse.urlencode(query_params)
    req = urllib.request.Request(
        f"{SERPAPI_SEARCH_URL}?{params}",
        headers={"User-Agent": "DomainKeywordRadar/0.1"},
    )
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"SerpApi HTTP {exc.code} for '{query}': {body}") from exc
        except (urllib.error.URLError, TimeoutError, http.client.HTTPException) as exc:
            if attempt < 2:
                time.sleep(1.0 * (attempt + 1))
                continue
            raise RuntimeError(f"SerpApi network error for '{query}': {exc}") from exc
    raise RuntimeError(f"SerpApi failed for '{query}'")


def fetch_google_autocomplete(
    query: str,
    gl: str = "us",
    hl: str = "en",
    timeout: int = 8,
) -> list[str]:
    """Fetch real Google search-box autocomplete suggestions (0 Serper quota)."""
    params = urllib.parse.urlencode(
        {"client": "firefox", "hl": hl, "gl": normalize_gl(gl), "q": query}
    )
    req = urllib.request.Request(
        f"{GOOGLE_SUGGEST_URL}?{params}",
        headers={"User-Agent": "Mozilla/5.0"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if isinstance(data, list) and len(data) > 1 and isinstance(data[1], list):
                return [str(item).strip() for item in data[1] if str(item).strip()]
    except (urllib.error.URLError, json.JSONDecodeError, TimeoutError):
        return []
    return []


def _parse_optional_int(raw: str | None) -> int | None:
    if raw is None:
        return None
    cleaned = raw.strip().replace(",", "")
    if not cleaned or cleaned in {"-", "--", "N/A", "UNKNOWN"}:
        return None
    try:
        return int(float(cleaned))
    except ValueError:
        return None


def _parse_optional_cpc_micros(raw: str | None) -> int | None:
    if raw is None:
        return None
    cleaned = raw.strip().lstrip("$€£¥").replace(",", "")
    if not cleaned or cleaned in {"-", "--", "N/A", "UNKNOWN"}:
        return None
    try:
        return int(round(float(cleaned) * 1_000_000))
    except ValueError:
        return None


def load_external_csv(path: str) -> list[dict[str, Any]]:
    """Parse Google Ads (EN/CN) / SpyFu / Semrush CSV exports without coercing UNKNOWN to 0."""
    rows: list[dict[str, Any]] = []
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for raw in reader:
            lowered = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items()}
            kw = (
                lowered.get("keyword")
                or lowered.get("search term")
                or lowered.get("query")
                or lowered.get("关键字")
                or lowered.get("关键词")
                or lowered.get("搜索字词")
                or lowered.get("搜索词")
                or ""
            )
            if not kw:
                continue
            vol_raw = (
                lowered.get("search volume")
                or lowered.get("avg. monthly searches")
                or lowered.get("volume")
                or lowered.get("平均每月搜索量")
                or lowered.get("月均搜索量")
            )
            cpc_raw = (
                lowered.get("cpc")
                or lowered.get("avg. cpc")
                or lowered.get("top of page bid (high range)")
                or lowered.get("平均每次点击费用")
                or lowered.get("平均 cpc")
                or lowered.get("页首出价（高价位）")
            )
            rows.append(
                {
                    "keyword": kw,
                    "search_volume": _parse_optional_int(vol_raw),
                    "cpc_micros": _parse_optional_cpc_micros(cpc_raw),
                }
            )
    return rows


def load_search_terms_csv(path: str) -> list[dict[str, Any]]:
    """Parse Google Ads Search Terms Report (EN/CN) exported per team SOP."""
    rows: list[dict[str, Any]] = []
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for raw in reader:
            lowered = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items()}
            term = (
                lowered.get("search term")
                or lowered.get("搜索字词")
                or lowered.get("搜索词")
                or lowered.get("query")
                or ""
            )
            if not term:
                continue
            clicks = _parse_optional_int(lowered.get("clicks") or lowered.get("点击次数")) or 0
            impr = _parse_optional_int(lowered.get("impressions") or lowered.get("展示次数")) or 0
            cost_micros = _parse_optional_cpc_micros(lowered.get("cost") or lowered.get("费用")) or 0
            conv_raw = (lowered.get("conversions") or lowered.get("转化次数") or "0").replace(",", "")
            try:
                conversions = float(conv_raw) if conv_raw and conv_raw not in {"--", "N/A"} else 0.0
            except ValueError:
                conversions = 0.0
            rows.append(
                {
                    "search_term": term,
                    "match_type": lowered.get("match type") or lowered.get("匹配类型") or "",
                    "added_excluded": lowered.get("added/excluded") or lowered.get("已添加/已排除") or "",
                    "clicks": clicks,
                    "impressions": impr,
                    "cost_micros": cost_micros,
                    "conversions": conversions,
                }
            )
    return rows
