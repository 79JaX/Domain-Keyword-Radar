# Domain Keyword Radar

> **Product-to-SERP Domain Modeling & Self-Iterating Real-Search Keyword Engine.**
>
> Build a rigorous, evidence-backed **Product Domain Model** from your product docs—not hallucinated AI keyword lists or noisy scraper dumps.

---

## Why Domain Keyword Radar?

Most keyword tools fall into one of two traps:
1. **Pure scrapers** dump thousands of unfiltered suggestions (`free`, `crack`, `3d print`, off-topic tutorials).
2. **Pure LLM generators** hallucinate keywords that real buyers never type into Google.
3. **Third-party historical databases** (SpyFu / Semrush / Ahrefs) look backwards at competitor domains, miss brand-new product features, and lack your product's domain boundaries.

**Domain Keyword Radar** is an open-source **domain-modeling & iteration engine** with:
- **Zero Hallucinated Keywords**: Every keyword comes from real Google Autocomplete, Serper SERP (`relatedSearches`, `peopleAlsoAsk`, `ads`), or your imported Google Ads / SpyFu / Semrush CSVs.
- **Three-Layer Architecture**:
  1. **Source Layer**: Raw SERP JSON snapshots (`snapshot_hash`, `collected_at`) & raw CSV imports.
  2. **Domain Layer**: `ScenarioHypothesis`, `KeywordEntity` (strict state machine), `CompetitorEvidence`, `NegativeRule` (reason codes), and `LineageRecord`.
  3. **Reporting Layer**: High-fit domain model reports, Planner-ready keyword lists, and iteration ledgers.
- **Strict Modeling Invariants**:
  - `UNKNOWN != 0`: Unchecked search volume / CPC stays `UNKNOWN`, never `0`.
  - **Fail-Closed Negative Rules**: Every rejected term is bound to a reason code (e.g., `NEG_CAD_BIM`, `NEG_3D_PRINT`, `NEG_FREE_NO_LOGIN`).
  - **ROI Gate & Drift Pruning**: Small-batch trial checks competitor alignment before scaling a scenario or market.
- **Zero External Dependencies**: Runs on Python 3.10+ standard library + SQLite WAL.

---

## Quick Start

```bash
# 1. Initialize a Product Domain Model database from a Playbook JSON
python -m domain_keyword_radar.cli init --db runs/creative_portal.db --config domain_models/creative_portal_3d.json

# 2. Run a controlled expansion round (Google Autocomplete + Serper SERP + ROI Gate)
python -m domain_keyword_radar.cli expand --db runs/creative_portal.db --env-file serperkey.env --rounds 2 --max-calls 25 --use-autocomplete

# 3. Inspect iteration ledger & export Domain Model report + CSVs
python -m domain_keyword_radar.cli report --db runs/creative_portal.db --out-dir outputs/creative_portal
```

To run without installing, set `PYTHONPATH=src` (or run `pip install -e .`).

---

## Project Structure

```text
domain-keyword-radar/
├── domain_models/          # Product Domain Playbooks (scenarios, competitors, negative rules)
├── src/domain_keyword_radar/
│   ├── pools.py            # 3-layer SQLite WAL store, state machine, lineage & rules
│   ├── providers.py        # Google Autocomplete, Serper.dev, and CSV ingestion adapters
│   ├── evaluator.py        # Competitor alignment, fail-closed negative filter & ROI gate
│   └── cli.py              # CLI: init, expand, ingest-csv, add-rule, report, ledger
├── tests/                  # Unit & fail-closed negative boundary tests
├── SKILL.md                # Agent skill instructions for Claude Code / Codex / Antigravity
└── pyproject.toml
```
