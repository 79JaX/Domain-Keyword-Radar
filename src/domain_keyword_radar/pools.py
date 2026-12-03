"""Three-layer SQLite WAL store for Domain Keyword Radar.

Separates:
  1. Source Layer: raw SERP JSON snapshots with SHA-256 hashes.
  2. Domain Layer: scenarios, keyword state machine, competitor evidence,
     fail-closed negative rules (with reason codes), and lineage records.
  3. Reporting Layer: iteration runs and queryable summaries.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from datetime import datetime, timezone
from typing import Any


VALID_STATES = frozenset(
    {"DISCOVERED", "HIGH_FIT", "MEDIUM_FIT", "DRIFT_RISK", "REJECTED"}
)


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_keyword(text: str) -> str:
    """Normalize keyword for case-insensitive deduplication."""
    return " ".join(text.strip().lower().split())


SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS domain_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scenarios (
    scenario_id TEXT PRIMARY KEY,
    description TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS iteration_runs (
    run_id TEXT PRIMARY KEY,
    gl TEXT NOT NULL,
    hl TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT DEFAULT '',
    api_calls INTEGER NOT NULL DEFAULT 0,
    discovered_count INTEGER NOT NULL DEFAULT 0,
    high_fit_count INTEGER NOT NULL DEFAULT 0,
    drift_count INTEGER NOT NULL DEFAULT 0,
    rejected_count INTEGER NOT NULL DEFAULT 0,
    gate_verdict TEXT NOT NULL DEFAULT 'PENDING'
);

CREATE TABLE IF NOT EXISTS raw_serp_snapshots (
    snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    query TEXT NOT NULL,
    gl TEXT NOT NULL,
    hl TEXT NOT NULL,
    snapshot_hash TEXT NOT NULL,
    collected_at TEXT NOT NULL,
    raw_json TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES iteration_runs(run_id)
);

CREATE TABLE IF NOT EXISTS keywords (
    keyword_id INTEGER PRIMARY KEY AUTOINCREMENT,
    keyword_norm TEXT NOT NULL,
    keyword_display TEXT NOT NULL,
    scenario_id TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('DISCOVERED', 'HIGH_FIT', 'MEDIUM_FIT', 'DRIFT_RISK', 'REJECTED')),
    source_type TEXT NOT NULL,
    parent_keyword TEXT NOT NULL DEFAULT '',
    round_num INTEGER NOT NULL DEFAULT 0,
    gl TEXT NOT NULL DEFAULT 'us',
    hl TEXT NOT NULL DEFAULT 'en',
    search_volume INTEGER DEFAULT NULL,
    cpc_micros INTEGER DEFAULT NULL,
    rule_code TEXT NOT NULL DEFAULT '',
    last_snapshot_id INTEGER DEFAULT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (keyword_norm, gl),
    FOREIGN KEY (scenario_id) REFERENCES scenarios(scenario_id)
);

CREATE TABLE IF NOT EXISTS serp_evidences (
    evidence_id INTEGER PRIMARY KEY AUTOINCREMENT,
    snapshot_id INTEGER NOT NULL,
    keyword_id INTEGER NOT NULL,
    result_type TEXT NOT NULL,
    position INTEGER DEFAULT NULL,
    domain TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    snippet TEXT NOT NULL DEFAULT '',
    is_competitor INTEGER NOT NULL DEFAULT 0,
    is_noise INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (snapshot_id) REFERENCES raw_serp_snapshots(snapshot_id),
    FOREIGN KEY (keyword_id) REFERENCES keywords(keyword_id)
);

CREATE TABLE IF NOT EXISTS negative_rules (
    rule_id INTEGER PRIMARY KEY AUTOINCREMENT,
    pattern TEXT NOT NULL UNIQUE,
    rule_code TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    hit_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS lineage_records (
    lineage_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    stage TEXT NOT NULL,
    keyword_id INTEGER NOT NULL,
    from_state TEXT NOT NULL,
    to_state TEXT NOT NULL,
    evidence_ref TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    FOREIGN KEY (keyword_id) REFERENCES keywords(keyword_id)
);

CREATE TABLE IF NOT EXISTS country_profiles (
    gl TEXT PRIMARY KEY,
    hl TEXT NOT NULL,
    country_name TEXT NOT NULL,
    tier TEXT NOT NULL,
    market_score REAL NOT NULL DEFAULT 0,
    autocomplete_count INTEGER NOT NULL DEFAULT 0,
    competitor_hits INTEGER NOT NULL DEFAULT 0,
    ads_detected INTEGER NOT NULL DEFAULT 0,
    localized_seeds TEXT NOT NULL DEFAULT '[]',
    rationale TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS episodes (
    episode_id TEXT PRIMARY KEY,
    goal TEXT NOT NULL,
    keyword_id INTEGER DEFAULT NULL,
    keyword_text TEXT NOT NULL DEFAULT '',
    observations TEXT NOT NULL DEFAULT '',
    action TEXT NOT NULL,
    human_response TEXT NOT NULL,
    failure_category TEXT NOT NULL DEFAULT '',
    outcome TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_keywords_state ON keywords(state);
CREATE INDEX IF NOT EXISTS idx_keywords_scenario ON keywords(scenario_id);
CREATE INDEX IF NOT EXISTS idx_evidences_kw ON serp_evidences(keyword_id);
"""


class DomainPool:
    """SQLite WAL-backed Product Domain Model store."""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        parent = os.path.dirname(db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        self.conn = sqlite3.connect(db_path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA_SQL)
        # Lightweight migration for existing DBs without round_num
        cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(keywords)").fetchall()}
        migrations = (
            ("round_num", "INTEGER NOT NULL DEFAULT 0"),
            ("low_cpc_micros", "INTEGER DEFAULT NULL"),
            ("competition", "TEXT NOT NULL DEFAULT ''"),
            ("competition_index", "INTEGER DEFAULT NULL"),
            ("hist_impressions", "INTEGER DEFAULT NULL"),
            ("hist_clicks", "INTEGER DEFAULT NULL"),
            ("hist_cost_micros", "INTEGER DEFAULT NULL"),
            ("hist_conversions", "REAL DEFAULT NULL"),
        )
        for col_name, col_def in migrations:
            if col_name not in cols:
                self.conn.execute(f"ALTER TABLE keywords ADD COLUMN {col_name} {col_def}")
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def set_meta(self, key: str, value: Any) -> None:
        raw = json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value
        self.conn.execute(
            "INSERT INTO domain_meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, raw),
        )
        self.conn.commit()

    def get_meta(self, key: str, default: Any = None) -> Any:
        row = self.conn.execute(
            "SELECT value FROM domain_meta WHERE key = ?", (key,)
        ).fetchone()
        if not row:
            return default
        val = row["value"]
        try:
            return json.loads(val)
        except json.JSONDecodeError:
            return val

    def ensure_scenario(self, scenario_id: str, description: str = "") -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO scenarios(scenario_id, description, created_at) "
            "VALUES(?, ?, ?)",
            (scenario_id, description, utc_now_iso()),
        )
        self.conn.commit()

    def add_negative_rule(self, pattern: str, rule_code: str, reason: str = "") -> None:
        norm = pattern.strip().lower()
        if not norm:
            return
        self.conn.execute(
            "INSERT INTO negative_rules(pattern, rule_code, reason, created_at) "
            "VALUES(?, ?, ?, ?) "
            "ON CONFLICT(pattern) DO UPDATE SET rule_code=excluded.rule_code, reason=excluded.reason",
            (norm, rule_code.strip() or "NEG_CUSTOM", reason, utc_now_iso()),
        )
        self.conn.commit()

    def list_negative_rules(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT pattern, rule_code, reason, hit_count FROM negative_rules ORDER BY rule_id"
        ).fetchall()
        return [dict(r) for r in rows]

    def increment_rule_hit(self, pattern: str) -> None:
        self.conn.execute(
            "UPDATE negative_rules SET hit_count = hit_count + 1 WHERE pattern = ?",
            (pattern.strip().lower(),),
        )

    def start_run(self, run_id: str, gl: str, hl: str) -> None:
        self.conn.execute(
            "INSERT INTO iteration_runs(run_id, gl, hl, started_at) VALUES(?, ?, ?, ?)",
            (run_id, gl, hl, utc_now_iso()),
        )
        self.conn.commit()

    def finish_run(
        self,
        run_id: str,
        api_calls: int,
        discovered_count: int,
        high_fit_count: int,
        drift_count: int,
        rejected_count: int,
        gate_verdict: str,
    ) -> None:
        self.conn.execute(
            """
            UPDATE iteration_runs
            SET finished_at = ?, api_calls = ?, discovered_count = ?,
                high_fit_count = ?, drift_count = ?, rejected_count = ?, gate_verdict = ?
            WHERE run_id = ?
            """,
            (
                utc_now_iso(),
                api_calls,
                discovered_count,
                high_fit_count,
                drift_count,
                rejected_count,
                gate_verdict,
                run_id,
            ),
        )
        self.conn.commit()

    def save_raw_snapshot(
        self, run_id: str, query: str, gl: str, hl: str, payload: dict[str, Any]
    ) -> int:
        raw_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        snap_hash = hashlib.sha256(raw_json.encode("utf-8")).hexdigest()[:16]
        cur = self.conn.execute(
            """
            INSERT INTO raw_serp_snapshots(run_id, query, gl, hl, snapshot_hash, collected_at, raw_json)
            VALUES(?, ?, ?, ?, ?, ?, ?)
            """,
            (run_id, query, gl, hl, snap_hash, utc_now_iso(), raw_json),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def upsert_keyword(
        self,
        keyword: str,
        scenario_id: str,
        source_type: str,
        run_id: str,
        parent_keyword: str = "",
        round_num: int = 0,
        gl: str = "us",
        hl: str = "en",
        initial_state: str = "DISCOVERED",
        rule_code: str = "",
        note: str = "",
    ) -> tuple[int, bool]:
        """Insert a keyword if new; return (keyword_id, is_new)."""
        if initial_state not in VALID_STATES:
            raise ValueError(f"Invalid state: {initial_state}")
        norm = normalize_keyword(keyword)
        existing = self.conn.execute(
            "SELECT keyword_id FROM keywords WHERE keyword_norm = ? AND gl = ?", (norm, gl)
        ).fetchone()
        if existing:
            return int(existing["keyword_id"]), False

        now = utc_now_iso()
        cur = self.conn.execute(
            """
            INSERT INTO keywords(
                keyword_norm, keyword_display, scenario_id, state, source_type,
                parent_keyword, round_num, gl, hl, rule_code, created_at, updated_at
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                norm,
                keyword.strip(),
                scenario_id,
                initial_state,
                source_type,
                parent_keyword,
                round_num,
                gl,
                hl,
                rule_code,
                now,
                now,
            ),
        )
        kw_id = int(cur.lastrowid)
        self.conn.execute(
            """
            INSERT INTO lineage_records(
                run_id, stage, keyword_id, from_state, to_state, evidence_ref, note, created_at
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (run_id, source_type, kw_id, "NEW", initial_state, parent_keyword, note, now),
        )
        self.conn.commit()
        return kw_id, True

    def transition_keyword(
        self,
        keyword_id: int,
        to_state: str,
        run_id: str,
        stage: str,
        snapshot_id: int | None = None,
        rule_code: str = "",
        evidence_ref: str = "",
        note: str = "",
    ) -> None:
        if to_state not in VALID_STATES:
            raise ValueError(f"Invalid state: {to_state}")
        row = self.conn.execute(
            "SELECT state FROM keywords WHERE keyword_id = ?", (keyword_id,)
        ).fetchone()
        if not row:
            raise KeyError(f"Keyword ID {keyword_id} not found")
        from_state = row["state"]
        now = utc_now_iso()
        effective_rule_code = rule_code if to_state == "REJECTED" else ""
        self.conn.execute(
            """
            UPDATE keywords
            SET state = ?,
                rule_code = CASE WHEN ? = 'REJECTED' THEN COALESCE(NULLIF(?, ''), rule_code) ELSE '' END,
                last_snapshot_id = COALESCE(?, last_snapshot_id), updated_at = ?
            WHERE keyword_id = ?
            """,
            (to_state, to_state, effective_rule_code, snapshot_id, now, keyword_id),
        )
        self.conn.execute(
            """
            INSERT INTO lineage_records(
                run_id, stage, keyword_id, from_state, to_state, evidence_ref, note, created_at
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (run_id, stage, keyword_id, from_state, to_state, evidence_ref, note, now),
        )
        self.conn.commit()

    def add_serp_evidence(
        self,
        snapshot_id: int,
        keyword_id: int,
        result_type: str,
        position: int | None,
        domain: str,
        url: str,
        title: str,
        snippet: str,
        is_competitor: bool,
        is_noise: bool,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO serp_evidences(
                snapshot_id, keyword_id, result_type, position, domain, url,
                title, snippet, is_competitor, is_noise
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                snapshot_id,
                keyword_id,
                result_type,
                position,
                domain,
                url,
                title,
                snippet,
                1 if is_competitor else 0,
                1 if is_noise else 0,
            ),
        )

    def fetch_frontier(self, limit: int = 100, gl: str = "") -> list[dict[str, Any]]:
        """Return DISCOVERED keywords interleaved round-robin across scenarios."""
        gl_clause = "AND gl = ?" if gl else ""
        params: tuple[Any, ...] = (gl, max(limit * 4, 200)) if gl else (max(limit * 4, 200),)
        rows = self.conn.execute(
            f"""
            SELECT keyword_id, keyword_display, scenario_id, source_type, gl, hl
            FROM keywords
            WHERE state = 'DISCOVERED' {gl_clause}
            ORDER BY
                CASE WHEN search_volume IS NOT NULL THEN 0 ELSE 1 END,
                COALESCE(search_volume, 0) DESC,
                CASE WHEN keyword_display LIKE '%?' THEN 1 ELSE 0 END,
                LENGTH(keyword_display) ASC,
                keyword_id ASC
            LIMIT ?
            """,
            params,
        ).fetchall()
        buckets: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            d = dict(r)
            buckets.setdefault(d["scenario_id"], []).append(d)
        interleaved: list[dict[str, Any]] = []
        keys = list(buckets.keys())
        idx = 0
        while len(interleaved) < limit and keys:
            next_keys: list[str] = []
            for k in keys:
                if idx < len(buckets[k]):
                    interleaved.append(buckets[k][idx])
                    if len(interleaved) >= limit:
                        break
                    if idx + 1 < len(buckets[k]):
                        next_keys.append(k)
            keys = next_keys
            idx += 1
        return interleaved

    def update_metrics_if_present(
        self,
        keyword: str,
        search_volume: int | None,
        cpc_micros: int | None,
        gl: str = "",
        low_cpc_micros: int | None = None,
        competition: str = "",
        competition_index: int | None = None,
    ) -> bool:
        """Update volume/CPC/competition scoped by gl when provided (never coerce None to 0)."""
        norm = normalize_keyword(keyword)
        norm_gl = gl.strip().lower()
        where_clause = "WHERE keyword_norm = ? AND gl = ?" if norm_gl else "WHERE keyword_norm = ?"
        params: tuple[Any, ...] = (
            search_volume,
            cpc_micros,
            low_cpc_micros,
            competition or None,
            competition_index,
            utc_now_iso(),
            norm,
            norm_gl,
        ) if norm_gl else (
            search_volume,
            cpc_micros,
            low_cpc_micros,
            competition or None,
            competition_index,
            utc_now_iso(),
            norm,
        )
        cur = self.conn.execute(
            f"""
            UPDATE keywords
            SET search_volume = COALESCE(?, search_volume),
                cpc_micros = COALESCE(?, cpc_micros),
                low_cpc_micros = COALESCE(?, low_cpc_micros),
                competition = COALESCE(NULLIF(?, ''), competition),
                competition_index = COALESCE(?, competition_index),
                updated_at = ?
            {where_clause}
            """,
            params,
        )
        self.conn.commit()
        return cur.rowcount > 0

    def update_historical_ad_perf(
        self,
        keyword: str,
        gl: str,
        impressions: int,
        clicks: int,
        cost_micros: int,
        conversions: float,
    ) -> bool:
        """Attach live Google Ads historical impressions/clicks/cost/conversions to a keyword."""
        norm = normalize_keyword(keyword)
        norm_gl = gl.strip().lower() or "us"
        cur = self.conn.execute(
            """
            UPDATE keywords
            SET hist_impressions = COALESCE(hist_impressions, 0) + ?,
                hist_clicks = COALESCE(hist_clicks, 0) + ?,
                hist_cost_micros = COALESCE(hist_cost_micros, 0) + ?,
                hist_conversions = COALESCE(hist_conversions, 0.0) + ?,
                updated_at = ?
            WHERE keyword_norm = ? AND gl = ?
            """,
            (impressions, clicks, cost_micros, conversions, utc_now_iso(), norm, norm_gl),
        )
        self.conn.commit()
        return cur.rowcount > 0

    def list_keywords(self, state: str | None = None) -> list[dict[str, Any]]:
        if state:
            rows = self.conn.execute(
                "SELECT * FROM keywords WHERE state = ? ORDER BY keyword_id", (state,)
            ).fetchall()
        else:
            rows = self.conn.execute("SELECT * FROM keywords ORDER BY keyword_id").fetchall()
        return [dict(r) for r in rows]

    def list_runs(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM iteration_runs ORDER BY rowid DESC"
        ).fetchall()
        return [dict(r) for r in rows]

    def upsert_country_profile(
        self,
        gl: str,
        hl: str,
        country_name: str,
        tier: str,
        market_score: float,
        autocomplete_count: int,
        competitor_hits: int,
        ads_detected: int,
        localized_seeds: list[str],
        rationale: str,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO country_profiles(
                gl, hl, country_name, tier, market_score, autocomplete_count,
                competitor_hits, ads_detected, localized_seeds, rationale, updated_at
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(gl) DO UPDATE SET
                hl=excluded.hl,
                country_name=excluded.country_name,
                tier=excluded.tier,
                market_score=excluded.market_score,
                autocomplete_count=excluded.autocomplete_count,
                competitor_hits=excluded.competitor_hits,
                ads_detected=excluded.ads_detected,
                localized_seeds=excluded.localized_seeds,
                rationale=excluded.rationale,
                updated_at=excluded.updated_at
            """,
            (
                gl,
                hl,
                country_name,
                tier,
                market_score,
                autocomplete_count,
                competitor_hits,
                ads_detected,
                json.dumps(localized_seeds, ensure_ascii=False),
                rationale,
                utc_now_iso(),
            ),
        )
        self.conn.commit()

    def list_country_profiles(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM country_profiles ORDER BY market_score DESC, gl ASC"
        ).fetchall()
        return [dict(r) for r in rows]

    def record_episode(
        self,
        episode_id: str,
        goal: str,
        action: str,
        human_response: str,
        keyword_id: int | None = None,
        keyword_text: str = "",
        observations: str = "",
        failure_category: str = "",
        outcome: str = "",
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO episodes(
                episode_id, goal, keyword_id, keyword_text, observations,
                action, human_response, failure_category, outcome, created_at
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                episode_id,
                goal,
                keyword_id,
                keyword_text,
                observations,
                action,
                human_response,
                failure_category,
                outcome,
                utc_now_iso(),
            ),
        )
        self.conn.commit()

    def list_episodes(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM episodes ORDER BY rowid DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    def get_domain_d(self) -> dict[str, Any]:
        """Return the compact Domain Model D = A (private rules) U R (residuals)."""
        d = self.get_meta("domain_model_d", None)
        if isinstance(d, dict):
            return d
        return {
            "version": 0,
            "A_private_boundaries": {
                "product_boundaries": [],
                "exclude_terms": [r["pattern"] for r in self.list_negative_rules()],
                "competitor_anchors": self.get_meta("competitor_domains", []) or [],
            },
            "R_market_residuals": {
                "verified_winning_terms": [],
                "discovered_competitors": [],
                "drift_traps": [],
            },
        }

    def save_domain_d(self, d_model: dict[str, Any]) -> None:
        """Persist updated Domain Model D."""
        self.set_meta("domain_model_d", d_model)

    def get_competitor_summary(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT domain, COUNT(DISTINCT keyword_id) AS kw_count, COUNT(*) AS hit_count
            FROM serp_evidences
            WHERE is_competitor = 1 AND domain != ''
            GROUP BY domain
            ORDER BY kw_count DESC, hit_count DESC
            """
        ).fetchall()
        return [dict(r) for r in rows]
