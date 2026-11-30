---
name: domain-keyword-radar
description: Product-to-SERP domain modeling and self-iterating real-search keyword engine. Use when decomposing product docs into scenario hypotheses, running Google Autocomplete + Serper SERP validation, enforcing fail-closed negative rules, or auditing domain iteration rounds.
---

# Domain Keyword Radar Operational Discipline

1. **Three-Layer Separation**: Never conflate raw SERP/CSV data (`raw_serp_snapshots`) with domain entities (`keywords`, `scenarios`, `negative_rules`) or reporting outputs.
2. **Zero Hallucinated Keywords**: Every keyword in the domain pool must originate from `seed`, `autocomplete`, `relatedSearches`, `peopleAlsoAsk`, `ad_title`, or an explicit `csv_import` (`google_ads` / `spyfu` / `semrush`).
3. **Strict State Machine**:
   - `DISCOVERED` → `SERP_VERIFIED` → `HIGH_FIT` | `MEDIUM_FIT` | `DRIFT_RISK` | `REJECTED`
   - Never expand children of a `DRIFT_RISK` or `REJECTED` keyword.
4. **Fail-Closed Negative Rules**: Every negative rule carries a `rule_code` (e.g. `NEG_3D_PRINT`, `NEG_CAD_BIM`, `NEG_FREE_NO_LOGIN`). Matching a negative rule immediately transitions a candidate to `REJECTED` with lineage.
5. **Unknown != 0**: Never coerce unchecked `search_volume` or `cpc` to `0`; keep `None` (`UNKNOWN`) until verified by Google Ads Keyword Planner or Search Terms data.
6. **Gate Before Scaling**: Run a small-batch trial (`--max-calls 20..30`) per new scenario or country (`gl`/`hl`) and inspect the `iteration_ledger` (`HIGH_FIT` rate and `DRIFT_RISK` rate) before scaling.
