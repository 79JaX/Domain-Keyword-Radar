"""CLI entry point for Domain Keyword Radar."""

from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import subprocess
import uuid
from collections import Counter
from typing import Any

from .dashboard_html import generate_html_dashboard, generate_portfolio_dashboard
from .doc_parser import (
    build_heuristic_playbook,
    decompose_doc_with_llm,
    load_product_document,
)
from .evaluator import (
    BUILTIN_AD_SAFETY_RULES,
    match_negative_rule,
    matches_include_terms,
    probe_ads_for_keywords,
    run_expansion,
)
from .google_ads import (
    GoogleAdsKeywordClient,
    load_google_ads_config,
    sync_google_ads_ideas_to_pool,
    sync_historical_keywords_to_pool,
)
from .google_audit import audit_mcc_accounts, save_audit_to_pool
from .market_probe import probe_markets
from .odoo_crm import fetch_odoo_window_data, load_odoo_api_key, save_crm_to_pool, summarize_product_crm
from .ops_export import export_ops_csv_pack, export_ops_workbook_xlsx
from .pools import DomainPool
from .providers import load_api_key_from_env_file, load_env_dict, load_external_csv
from .sop_bridge import (
    analyze_search_terms_for_sop,
    export_ads_build_pack,
    export_portfolio_build_workbook,
    export_sop_negative_layers,
)


def _infer_rule_code(pattern: str) -> str:
    p = pattern.lower()
    if any(t in p for t in ("print", "filament", "cura", "stl")):
        return "NEG_3D_PRINT"
    if any(t in p for t in ("autocad", "revit", "solidworks", "bim", "cad", "floor plan")):
        return "NEG_CAD_BIM"
    if any(t in p for t in ("free", "crack", "keygen", "without login", "no sign up")):
        return "NEG_FREE_OR_PIRACY"
    if any(t in p for t in ("interior", "room design", "wallpaper", "tattoo")):
        return "NEG_OFF_TOPIC_2D"
    return "NEG_DOMAIN_RULE"


def cmd_init(args: argparse.Namespace) -> None:
    with open(args.config, "r", encoding="utf-8") as f:
        cfg = json.load(f)

    pool = DomainPool(args.db)
    try:
        pool.set_meta("product_name", cfg.get("product_name", "Custom Product"))
        pool.set_meta("gl", cfg.get("gl", "us"))
        pool.set_meta("hl", cfg.get("hl", "en"))
        pool.set_meta("include_terms", cfg.get("include_terms", []))
        pool.set_meta("competitor_domains", cfg.get("competitor_domains", []))
        pool.set_meta("noise_domains", cfg.get("noise_domains", []))
        pool.set_meta("gate1_veto_titles", cfg.get("gate1_veto_titles", []))
        pool.set_meta("competitor_relevance_terms", cfg.get("competitor_relevance_terms", []))
        if "domain_architecture" in cfg:
            pool.set_meta("domain_architecture", cfg["domain_architecture"])
        if "target_markets" in cfg:
            pool.set_meta("target_markets", cfg["target_markets"])
        if "domain_d" in cfg and isinstance(cfg["domain_d"], dict):
            cur_d = pool.get_domain_d()
            new_a = cfg["domain_d"].get("A_private_boundaries", {})
            if isinstance(new_a, dict) and new_a.get("product_boundaries"):
                cur_d.setdefault("A_private_boundaries", {})["product_boundaries"] = new_a["product_boundaries"]
            cur_d.setdefault("A_private_boundaries", {})["exclude_terms"] = [
                r["pattern"] for r in pool.list_negative_rules()
            ]
            cur_d["A_private_boundaries"]["competitor_anchors"] = cfg.get("competitor_domains", [])
            pool.save_domain_d(cur_d)
            if "knowledge_system" in cfg["domain_d"]:
                pool.set_meta("knowledge_system", cfg["domain_d"]["knowledge_system"])
        if "knowledge_system" in cfg:
            pool.set_meta("knowledge_system", cfg["knowledge_system"])

        for pat, code, why in BUILTIN_AD_SAFETY_RULES:
            pool.add_negative_rule(pattern=pat, rule_code=code, reason=why)
        for term in cfg.get("exclude_terms", []):
            pool.add_negative_rule(
                pattern=term,
                rule_code=_infer_rule_code(term),
                reason="Loaded from domain playbook exclude_terms",
            )

        run_id = f"init-{uuid.uuid4().hex[:8]}"
        gl = cfg.get("gl", "us")
        hl = cfg.get("hl", "en")
        pool.start_run(run_id, gl, hl)

        raw_scenarios = cfg.get("scenarios", {})
        if isinstance(raw_scenarios, list):
            norm_scenarios: dict[str, list[str]] = {}
            for idx, entry in enumerate(raw_scenarios, start=1):
                if isinstance(entry, dict):
                    sid = str(entry.get("scenario_id") or entry.get("name") or entry.get("id") or f"scenario_{idx}")
                    s_list = entry.get("seeds") or entry.get("keywords") or entry.get("queries") or []
                    norm_scenarios[sid] = [str(s) for s in s_list if str(s).strip()]
            raw_scenarios = norm_scenarios

        seeded = 0
        for scenario_id, seeds in raw_scenarios.items():
            pool.ensure_scenario(scenario_id)
            for seed in seeds:
                _, is_new = pool.upsert_keyword(
                    keyword=seed,
                    scenario_id=scenario_id,
                    source_type="seed",
                    run_id=run_id,
                    gl=gl,
                    hl=hl,
                    initial_state="DISCOVERED",
                )
                if is_new:
                    seeded += 1

        pool.finish_run(
            run_id=run_id,
            api_calls=0,
            discovered_count=seeded,
            high_fit_count=0,
            drift_count=0,
            rejected_count=0,
            gate_verdict="INITIALIZED",
        )
        print(
            json.dumps(
                {
                    "status": "ok",
                    "db": args.db,
                    "product_name": cfg.get("product_name"),
                    "seeded_keywords": seeded,
                    "negative_rules": len(pool.list_negative_rules()),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    finally:
        pool.close()


def cmd_expand(args: argparse.Namespace) -> None:
    api_key = args.api_key.strip() or os.environ.get("SERPER_API_KEY", "").strip()
    if not api_key and args.env_file.strip():
        api_key = load_api_key_from_env_file(args.env_file.strip())
    if not api_key:
        raise SystemExit(
            "Missing Serper API key. Pass --api-key, --env-file, or set SERPER_API_KEY."
        )

    pool = DomainPool(args.db)
    try:
        gl = args.gl or pool.get_meta("gl", "us")
        hl = args.hl or pool.get_meta("hl", "en")
        result = run_expansion(
            pool=pool,
            api_key=api_key,
            gl=gl,
            hl=hl,
            rounds=args.rounds,
            max_calls=args.max_calls,
            use_autocomplete=args.use_autocomplete,
            delay_sec=args.delay,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        pool.close()


def cmd_ingest_csv(args: argparse.Namespace) -> None:
    rows = load_external_csv(args.csv)
    pool = DomainPool(args.db)
    try:
        pool.ensure_scenario(args.scenario)
        rules = pool.list_negative_rules()
        include_terms: list[str] = pool.get_meta("include_terms", []) or []
        gl = pool.get_meta("gl", "us")
        hl = pool.get_meta("hl", "en")
        run_id = f"ingest-{uuid.uuid4().hex[:8]}"
        pool.start_run(run_id, gl, hl)

        discovered = 0
        rejected = 0
        updated = 0
        for row in rows:
            kw = row["keyword"]
            neg = match_negative_rule(kw, rules)
            if neg is not None:
                pattern, code = neg
                pool.increment_rule_hit(pattern)
                _, is_new = pool.upsert_keyword(
                    keyword=kw,
                    scenario_id=args.scenario,
                    source_type=f"csv_{args.source}",
                    run_id=run_id,
                    gl=gl,
                    hl=hl,
                    initial_state="REJECTED",
                    rule_code=code,
                    note=f"Rejected on ingest by '{pattern}'",
                )
                if is_new:
                    rejected += 1
            elif not matches_include_terms(kw, include_terms):
                _, is_new = pool.upsert_keyword(
                    keyword=kw,
                    scenario_id=args.scenario,
                    source_type=f"csv_{args.source}",
                    run_id=run_id,
                    gl=gl,
                    hl=hl,
                    initial_state="REJECTED",
                    rule_code="OUT_OF_DOMAIN",
                    note="Rejected on ingest (missing include_terms)",
                )
                if is_new:
                    rejected += 1
            else:
                _, is_new = pool.upsert_keyword(
                    keyword=kw,
                    scenario_id=args.scenario,
                    source_type=f"csv_{args.source}",
                    run_id=run_id,
                    gl=gl,
                    hl=hl,
                    initial_state="DISCOVERED",
                )
                if is_new:
                    discovered += 1
            if pool.update_metrics_if_present(
                kw, row["search_volume"], row["cpc_micros"]
            ):
                updated += 1

        pool.finish_run(
            run_id=run_id,
            api_calls=0,
            discovered_count=discovered,
            high_fit_count=0,
            drift_count=0,
            rejected_count=rejected,
            gate_verdict="CSV_INGESTED",
        )
        print(
            json.dumps(
                {
                    "run_id": run_id,
                    "source": args.source,
                    "rows_read": len(rows),
                    "new_discovered": discovered,
                    "new_rejected": rejected,
                    "metrics_updated": updated,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    finally:
        pool.close()


def _find_rust_binary() -> str | None:
    """Locate compiled domain-radar-core binary if present."""
    root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    candidates = [
        os.path.join(root, "rust-core", "target", "release", "domain-radar-core.exe"),
        os.path.join(root, "rust-core", "target", "release", "domain-radar-core"),
        shutil.which("domain-radar-core") or "",
    ]
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    return None


def cmd_add_rule(args: argparse.Namespace) -> None:
    pool = DomainPool(args.db)
    try:
        pool.add_negative_rule(args.pattern, args.code, args.reason)
        pool.record_episode(
            episode_id=f"ep-{uuid.uuid4().hex[:8]}",
            goal="Update domain negative boundary",
            action=f"add_rule:{args.pattern}",
            human_response="REJECT_PATTERN",
            keyword_text=args.pattern,
            observations=args.reason or "Human added negative boundary",
            failure_category=args.category,
            outcome=f"rule_code={args.code}",
        )
    finally:
        pool.close()

    rust_bin = _find_rust_binary()
    if rust_bin:
        proc = subprocess.run(
            [rust_bin, "recompute-rules", "--db", args.db],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        if proc.returncode == 0:
            print(proc.stdout.strip())
            return

    pool = DomainPool(args.db)
    try:
        rules = [{"pattern": args.pattern.strip().lower(), "rule_code": args.code}]
        run_id = f"rule-{uuid.uuid4().hex[:8]}"
        retro_rejected = 0
        for kw in pool.list_keywords():
            if kw["state"] in {"DISCOVERED", "MEDIUM_FIT"}:
                if match_negative_rule(kw["keyword_display"], rules) is not None:
                    pool.increment_rule_hit(args.pattern)
                    pool.transition_keyword(
                        keyword_id=int(kw["keyword_id"]),
                        to_state="REJECTED",
                        run_id=run_id,
                        stage="retroactive_rule",
                        rule_code=args.code,
                        note=f"Retroactively rejected by '{args.pattern}'",
                    )
                    retro_rejected += 1
        print(
            json.dumps(
                {
                    "engine": "python-fallback",
                    "pattern": args.pattern,
                    "rule_code": args.code,
                    "retroactively_rejected": retro_rejected,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    finally:
        pool.close()


def cmd_audit_evidence(args: argparse.Namespace) -> None:
    rust_bin = _find_rust_binary()
    if rust_bin:
        proc = subprocess.run(
            [rust_bin, "audit-evidence", "--db", args.db],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        if proc.returncode == 0:
            print(proc.stdout.strip())
            return

    pool = DomainPool(args.db)
    try:
        kws = pool.list_keywords()
        with_ev = sum(
            1
            for k in kws
            if k["source_type"] == "seed"
            or str(k["source_type"]).startswith("csv_")
            or bool(k["parent_keyword"])
            or k["last_snapshot_id"] is not None
        )
        print(
            json.dumps(
                {
                    "engine": "python-fallback",
                    "total_keywords": len(kws),
                    "with_evidence": with_ev,
                    "orphan_keywords": len(kws) - with_ev,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    finally:
        pool.close()


def cmd_serve(args: argparse.Namespace) -> None:
    rust_bin = _find_rust_binary()
    if not rust_bin:
        raise SystemExit(
            "Rust binary not built yet. Run: cd rust-core && cargo build --release"
        )
    subprocess.run([rust_bin, "serve", "--db", args.db, "--port", str(args.port)], check=True)


def cmd_report(args: argparse.Namespace) -> None:
    os.makedirs(args.out_dir, exist_ok=True)
    pool = DomainPool(args.db)
    try:
        product_name = pool.get_meta("product_name", "Product Domain Model")
        keywords = pool.list_keywords()
        runs = pool.list_runs()
        competitors = pool.get_competitor_summary()
        rules = pool.list_negative_rules()

        kw_csv = os.path.join(args.out_dir, "keywords_domain_model.csv")
        with open(kw_csv, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(
                f,
                fieldnames=[
                    "keyword_id",
                    "keyword",
                    "scenario",
                    "state",
                    "source_type",
                    "parent_keyword",
                    "gl",
                    "hl",
                    "search_volume",
                    "cpc_usd",
                    "rule_code",
                ],
            )
            writer.writeheader()
            for r in keywords:
                vol = "UNKNOWN" if r["search_volume"] is None else r["search_volume"]
                cpc = (
                    "UNKNOWN"
                    if r["cpc_micros"] is None
                    else f"{r['cpc_micros'] / 1_000_000:.2f}"
                )
                writer.writerow(
                    {
                        "keyword_id": r["keyword_id"],
                        "keyword": r["keyword_display"],
                        "scenario": r["scenario_id"],
                        "state": r["state"],
                        "source_type": r["source_type"],
                        "parent_keyword": r["parent_keyword"],
                        "gl": r["gl"],
                        "hl": r["hl"],
                        "search_volume": vol,
                        "cpc_usd": cpc,
                        "rule_code": r["rule_code"],
                    }
                )

        rules_csv = os.path.join(args.out_dir, "negative_rules.csv")
        with open(rules_csv, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(
                f, fieldnames=["pattern", "rule_code", "reason", "hit_count"]
            )
            writer.writeheader()
            writer.writerows(rules)

        state_counts = Counter(r["state"] for r in keywords)
        high_fit = [r for r in keywords if r["state"] == "HIGH_FIT"]
        md_path = os.path.join(args.out_dir, "domain_model_report.md")
        lines = [
            f"# {product_name} — Domain Model Report",
            "",
            f"- **Total Keywords**: `{len(keywords)}`",
            f"- **State Distribution**: "
            + ", ".join(f"`{k}={v}`" for k, v in state_counts.most_common()),
            "",
            "## 1. Iteration Ledger",
            "| Run ID | Market | Calls | Discovered | High Fit | Drift | Rejected | Gate Verdict |",
            "|---|---|---:|---:|---:|---:|---:|---|",
        ]
        for run in runs:
            lines.append(
                f"| `{run['run_id']}` | `{run['gl']}/{run['hl']}` | {run['api_calls']} | "
                f"{run['discovered_count']} | {run['high_fit_count']} | {run['drift_count']} | "
                f"{run['rejected_count']} | `{run['gate_verdict']}` |"
            )

        lines.extend(["", "## 2. Verified HIGH_FIT Keywords"])
        if high_fit:
            lines.append("| Scenario | Keyword | Source | Volume |")
            lines.append("|---|---|---|---|")
            for r in high_fit:
                vol = "UNKNOWN" if r["search_volume"] is None else str(r["search_volume"])
                lines.append(
                    f"| `{r['scenario_id']}` | {r['keyword_display']} | `{r['source_type']}` | {vol} |"
                )
        else:
            lines.append("- None yet.")

        lines.extend(["", "## 3. Competitor SERP Footprint"])
        if competitors:
            for c in competitors[:20]:
                lines.append(
                    f"- `{c['domain']}`: {c['kw_count']} keywords ({c['hit_count']} SERP hits)"
                )
        else:
            lines.append("- No competitor hits recorded yet.")

        with open(md_path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")

        html_path = os.path.join(args.out_dir, "domain_model_dashboard.html")
        generate_html_dashboard(pool, html_path)

        print(
            json.dumps(
                {
                    "report": md_path,
                    "html_dashboard": html_path,
                    "keywords_csv": kw_csv,
                    "negative_rules_csv": rules_csv,
                    "total_keywords": len(keywords),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    finally:
        pool.close()


def cmd_ledger(args: argparse.Namespace) -> None:
    pool = DomainPool(args.db)
    try:
        print(json.dumps(pool.list_runs(), ensure_ascii=False, indent=2))
    finally:
        pool.close()


def cmd_show_d(args: argparse.Namespace) -> None:
    pool = DomainPool(args.db)
    try:
        print(json.dumps(pool.get_domain_d(), ensure_ascii=False, indent=2))
    finally:
        pool.close()


def cmd_portfolio_report(args: argparse.Namespace) -> None:
    out = generate_portfolio_dashboard(args.dbs, args.out)
    print(json.dumps({"portfolio_html": out, "databases": args.dbs}, ensure_ascii=False, indent=2))


def cmd_portfolio_build_pack(args: argparse.Namespace) -> None:
    res = export_portfolio_build_workbook(
        db_paths=args.dbs,
        out_xlsx=args.out,
        daily_budget=args.daily_budget,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_review_kw(args: argparse.Namespace) -> None:
    pool = DomainPool(args.db)
    try:
        norm = " ".join(args.keyword.strip().lower().split())
        row = pool.conn.execute(
            "SELECT keyword_id, keyword_display, state FROM keywords WHERE keyword_norm = ?",
            (norm,),
        ).fetchone()
        if not row:
            raise SystemExit(f"Keyword not found in DB: {args.keyword}")
        kw_id = int(row["keyword_id"])
        to_state = "HIGH_FIT" if args.decision == "APPROVE" else "REJECTED"
        run_id = f"qa-{uuid.uuid4().hex[:8]}"
        pool.transition_keyword(
            keyword_id=kw_id,
            to_state=to_state,
            run_id=run_id,
            stage="human_review",
            rule_code="HUMAN_REJECT" if args.decision == "REJECT" else "",
            note=args.note or f"Human {args.decision}",
        )
        ep_id = f"ep-{uuid.uuid4().hex[:8]}"
        pool.record_episode(
            episode_id=ep_id,
            goal="Human keyword QA calibration",
            action=f"transition:{row['state']}->{to_state}",
            human_response=args.decision,
            keyword_id=kw_id,
            keyword_text=row["keyword_display"],
            observations=args.note,
            failure_category=args.category if args.decision == "REJECT" else "",
            outcome=to_state,
        )
        print(
            json.dumps(
                {
                    "episode_id": ep_id,
                    "keyword": row["keyword_display"],
                    "from_state": row["state"],
                    "to_state": to_state,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    finally:
        pool.close()


def cmd_probe_markets(args: argparse.Namespace) -> None:
    api_key = args.api_key.strip() or os.environ.get("SERPER_API_KEY", "").strip()
    if not api_key and args.env_file.strip():
        api_key = load_api_key_from_env_file(args.env_file.strip())
    if not api_key:
        raise SystemExit(
            "Missing Serper API key. Pass --api-key, --env-file, or set SERPER_API_KEY."
        )
    pool = DomainPool(args.db)
    try:
        res = probe_markets(pool=pool, api_key=api_key)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    finally:
        pool.close()


def cmd_ingest_search_terms(args: argparse.Namespace) -> None:
    pool = DomainPool(args.db)
    try:
        res = analyze_search_terms_for_sop(
            pool=pool,
            csv_path=args.csv,
            gl=args.gl,
            hl=args.hl,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
    finally:
        pool.close()


def cmd_export_sop_negatives(args: argparse.Namespace) -> None:
    pool = DomainPool(args.db)
    try:
        res = export_sop_negative_layers(pool=pool, out_dir=args.out_dir)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    finally:
        pool.close()


def cmd_export_build_pack(args: argparse.Namespace) -> None:
    pool = DomainPool(args.db)
    try:
        res = export_ads_build_pack(
            pool=pool,
            out_dir=args.out_dir,
            gl=args.gl,
            bu=args.bu,
            daily_budget=args.daily_budget,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
    finally:
        pool.close()


def cmd_sync_ads_ideas(args: argparse.Namespace) -> None:
    cfg = load_google_ads_config(args.env_file)
    if cfg is None:
        raise SystemExit(
            "Missing Google Ads API credentials. Set GOOGLE_ADS_DEVELOPER_TOKEN, "
            "GOOGLE_ADS_CLIENT_ID, GOOGLE_ADS_CLIENT_SECRET, GOOGLE_ADS_REFRESH_TOKEN, "
            "and GOOGLE_ADS_CUSTOMER_ID in .env or environment."
        )
    client = GoogleAdsKeywordClient(cfg)
    pool = DomainPool(args.db)
    try:
        res = sync_google_ads_ideas_to_pool(
            pool=pool,
            client=client,
            gl=args.gl,
            hl=args.hl,
            page_url=args.page_url,
            min_volume=args.min_volume,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
    finally:
        pool.close()


def cmd_probe_ads(args: argparse.Namespace) -> None:
    env_vars: dict[str, str] = {}
    for candidate in (".env", "serpapi.env", args.env_file):
        if candidate and os.path.exists(candidate):
            env_vars.update(load_env_dict(candidate))
    serpapi_key = (
        args.api_key.strip()
        or os.environ.get("SERPAPI_API_KEY", "").strip()
        or env_vars.get("SERPAPI_API_KEY", "").strip()
    )
    if not serpapi_key:
        raise SystemExit(
            "Missing SERPAPI_API_KEY. Add SERPAPI_API_KEY=... to .env, pass --env-file, or pass --api-key."
        )
    pool = DomainPool(args.db)
    try:
        res = probe_ads_for_keywords(
            pool=pool,
            serpapi_key=serpapi_key,
            limit=args.limit,
            delay_sec=args.delay,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
    finally:
        pool.close()


def _init_pool_from_playbook(db_path: str, cfg: dict[str, Any]) -> dict[str, Any]:
    pool = DomainPool(db_path)
    try:
        pool.set_meta("product_name", cfg.get("product_name", "Custom Product"))
        pool.set_meta("gl", cfg.get("gl", "us"))
        pool.set_meta("hl", cfg.get("hl", "en"))
        pool.set_meta("include_terms", cfg.get("include_terms", []))
        pool.set_meta("competitor_domains", cfg.get("competitor_domains", []))
        pool.set_meta("noise_domains", cfg.get("noise_domains", []))
        pool.set_meta("gate1_veto_titles", cfg.get("gate1_veto_titles", []))
        pool.set_meta("competitor_relevance_terms", cfg.get("competitor_relevance_terms", []))
        if "domain_architecture" in cfg:
            pool.set_meta("domain_architecture", cfg["domain_architecture"])
        if "target_markets" in cfg:
            pool.set_meta("target_markets", cfg["target_markets"])
        if "domain_d" in cfg and isinstance(cfg["domain_d"], dict):
            cur_d = pool.get_domain_d()
            new_a = cfg["domain_d"].get("A_private_boundaries", {})
            if isinstance(new_a, dict) and new_a.get("product_boundaries"):
                cur_d.setdefault("A_private_boundaries", {})["product_boundaries"] = new_a["product_boundaries"]
            cur_d.setdefault("A_private_boundaries", {})["exclude_terms"] = [
                r["pattern"] for r in pool.list_negative_rules()
            ]
            cur_d["A_private_boundaries"]["competitor_anchors"] = cfg.get("competitor_domains", [])
            pool.save_domain_d(cur_d)
            if "knowledge_system" in cfg["domain_d"]:
                pool.set_meta("knowledge_system", cfg["domain_d"]["knowledge_system"])
        if "knowledge_system" in cfg:
            pool.set_meta("knowledge_system", cfg["knowledge_system"])

        for pat, code, why in BUILTIN_AD_SAFETY_RULES:
            pool.add_negative_rule(pattern=pat, rule_code=code, reason=why)
        for term in cfg.get("exclude_terms", []):
            pool.add_negative_rule(
                pattern=term,
                rule_code=_infer_rule_code(term),
                reason="Loaded from domain playbook exclude_terms",
            )

        run_id = f"init-{uuid.uuid4().hex[:8]}"
        gl = cfg.get("gl", "us")
        hl = cfg.get("hl", "en")
        pool.start_run(run_id, gl, hl)

        raw_scenarios = cfg.get("scenarios", {})
        if isinstance(raw_scenarios, list):
            norm_scenarios: dict[str, list[str]] = {}
            for idx, entry in enumerate(raw_scenarios, start=1):
                if isinstance(entry, dict):
                    sid = str(entry.get("scenario_id") or entry.get("name") or entry.get("id") or f"scenario_{idx}")
                    s_list = entry.get("seeds") or entry.get("keywords") or entry.get("queries") or []
                    norm_scenarios[sid] = [str(s) for s in s_list if str(s).strip()]
            raw_scenarios = norm_scenarios

        seeded = 0
        for scenario_id, seeds in raw_scenarios.items():
            pool.ensure_scenario(scenario_id)
            for seed in seeds:
                _, is_new = pool.upsert_keyword(
                    keyword=seed,
                    scenario_id=scenario_id,
                    source_type="seed",
                    run_id=run_id,
                    gl=gl,
                    hl=hl,
                    initial_state="DISCOVERED",
                )
                if is_new:
                    seeded += 1

        pool.finish_run(
            run_id=run_id,
            api_calls=0,
            discovered_count=seeded,
            high_fit_count=0,
            drift_count=0,
            rejected_count=0,
            gate_verdict="INITIALIZED",
        )
        return {
            "status": "ok",
            "db": db_path,
            "product_name": cfg.get("product_name"),
            "seeded_keywords": seeded,
            "negative_rules": len(pool.list_negative_rules()),
        }
    finally:
        pool.close()


def _build_playbook_from_doc(args: argparse.Namespace) -> tuple[dict[str, Any], str]:
    title, doc_text = load_product_document(args.doc)
    prior_d: dict[str, Any] | None = None
    db_path = getattr(args, "db", "")
    if db_path and os.path.exists(db_path):
        p = DomainPool(db_path)
        try:
            prior_d = p.get_domain_d()
        finally:
            p.close()

    env_vars: dict[str, str] = {}
    for candidate in (".env", "deepseek.env", getattr(args, "env_file", "")):
        if candidate and os.path.exists(candidate):
            env_vars.update(load_env_dict(candidate))
    llm_key = (
        args.llm_key
        or os.environ.get("LLM_API_KEY", "")
        or os.environ.get("DEEPSEEK_API_KEY", "")
        or env_vars.get("LLM_API_KEY", "")
        or env_vars.get("DEEPSEEK_API_KEY", "")
    ).strip()
    base_url = (
        env_vars.get("LLM_BASE_URL", "")
        or env_vars.get("DEEPSEEK_BASE_URL", "")
        or env_vars.get("DEEPSEEK_API_BASE", "")
        or args.llm_base_url
    )
    model = (
        env_vars.get("LLM_MODEL", "")
        or env_vars.get("DEEPSEEK_MODEL", "")
        or ("deepseek-v4-flash-openai" if "fjbigmodel" in base_url and args.llm_model == "deepseek-chat" else args.llm_model)
    )
    if llm_key:
        playbook = decompose_doc_with_llm(
            title=title,
            doc_text=doc_text,
            api_key=llm_key,
            base_url=base_url,
            model=model,
            gl=args.gl,
            hl=args.hl,
            prior_d=prior_d,
        )
        mode = "llm"
    else:
        playbook = build_heuristic_playbook(title=title, doc_text=doc_text, gl=args.gl, hl=args.hl)
        mode = "heuristic"

    if args.out_config:
        parent = os.path.dirname(args.out_config)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(args.out_config, "w", encoding="utf-8") as f:
            json.dump(playbook, f, ensure_ascii=False, indent=2)
    if getattr(args, "product_name", "").strip():
        playbook["product_name"] = args.product_name.strip()
    return playbook, mode


def cmd_from_doc(args: argparse.Namespace) -> None:
    playbook, mode = _build_playbook_from_doc(args)
    print(
        json.dumps(
            {
                "mode": mode,
                "product_name": playbook.get("product_name"),
                "out_config": args.out_config or "(stdout only)",
                "scenarios": {k: len(v) for k, v in playbook.get("scenarios", {}).items()},
            },
            ensure_ascii=False,
            indent=2,
        )
    )


def cmd_run_doc(args: argparse.Namespace) -> None:
    playbook, mode = _build_playbook_from_doc(args)
    init_summary = _init_pool_from_playbook(args.db, playbook)

    api_key = args.api_key.strip() or os.environ.get("SERPER_API_KEY", "").strip()
    if not api_key and args.env_file.strip():
        api_key = load_api_key_from_env_file(args.env_file.strip())
    if not api_key:
        raise SystemExit(
            "Missing Serper API key. Pass --api-key, --env-file, or set SERPER_API_KEY."
        )

    pool = DomainPool(args.db)
    try:
        gads_sync: dict[str, Any] = {"skipped": "no GOOGLE_ADS_* credentials"}
        gads_cfg = load_google_ads_config(".env")
        if gads_cfg is not None:
            gads_client = GoogleAdsKeywordClient(gads_cfg)
            primary_gl_cfg = args.gl or pool.get_meta("gl", "us") or "us"
            primary_hl_cfg = args.hl or pool.get_meta("hl", "en") or "en"
            gads_sync = sync_google_ads_ideas_to_pool(
                pool=pool,
                client=gads_client,
                gl=primary_gl_cfg,
                hl=primary_hl_cfg,
                page_url=args.doc if str(args.doc).startswith("http") else "",
            )

        expand_summary = run_expansion(
            pool=pool,
            api_key=api_key,
            gl=args.gl,
            hl=args.hl,
            rounds=args.rounds,
            max_calls=args.max_calls,
            use_autocomplete=args.use_autocomplete,
            delay_sec=args.delay,
        )
        market_summary = []
        top_market_expansions = []
        if not getattr(args, "skip_markets", False):
            market_summary = probe_markets(pool=pool, api_key=api_key)
            top_n = max(0, int(getattr(args, "top_markets", 3)))
            primary_gl = (args.gl or pool.get_meta("gl", "us") or "us").lower()
            ranked_markets = sorted(
                [m for m in market_summary if m.get("gl", "").lower() != primary_gl],
                key=lambda m: float(m.get("market_score", 0.0)),
                reverse=True,
            )[:top_n]
            for m in ranked_markets:
                if gads_cfg is not None:
                    gads_client = GoogleAdsKeywordClient(gads_cfg)
                    sync_google_ads_ideas_to_pool(
                        pool=pool,
                        client=gads_client,
                        gl=m["gl"],
                        hl=m["hl"],
                        page_url=args.doc if str(args.doc).startswith("http") else "",
                    )
                m_exp = run_expansion(
                    pool=pool,
                    api_key=api_key,
                    gl=m["gl"],
                    hl=m["hl"],
                    rounds=1,
                    max_calls=6,
                    use_autocomplete=args.use_autocomplete,
                    delay_sec=args.delay,
                )
                top_market_expansions.append({"gl": m["gl"], "hl": m["hl"], **m_exp})

        ads_summary: dict[str, Any] = {"skipped": "no SERPAPI_API_KEY"}
        env_vars: dict[str, str] = {}
        for candidate in (".env", "serpapi.env", args.env_file):
            if candidate and os.path.exists(candidate):
                env_vars.update(load_env_dict(candidate))
        serpapi_key = (
            os.environ.get("SERPAPI_API_KEY", "").strip()
            or env_vars.get("SERPAPI_API_KEY", "").strip()
        )
        if serpapi_key and not getattr(args, "skip_ads", False):
            ads_summary = probe_ads_for_keywords(pool=pool, serpapi_key=serpapi_key, limit=10)
    finally:
        pool.close()

    cmd_report(argparse.Namespace(db=args.db, out_dir=args.out_dir))
    print(
        json.dumps(
            {
                "doc_mode": mode,
                "init": init_summary,
                "google_ads_sync": gads_sync,
                "expand": expand_summary,
                "markets_probed": len(market_summary),
                "top_market_expansions": top_market_expansions,
                "ads_probe": ads_summary,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


def cmd_audit_accounts(args: argparse.Namespace) -> None:
    cfg = load_google_ads_config(args.env_file)
    if cfg is None:
        raise SystemExit(f"Google Ads config not found in {args.env_file}")
    report = audit_mcc_accounts(cfg, q4_start=args.q4_start)
    for db_path in args.dbs:
        pool = DomainPool(db_path)
        try:
            save_audit_to_pool(pool, report)
        finally:
            pool.close()
    print(json.dumps(report, ensure_ascii=False, indent=2))


def cmd_export_ops_csv(args: argparse.Namespace) -> None:
    from dataclasses import replace

    results = []
    gads_cfg = load_google_ads_config(args.env_file) if args.sync_history else None
    for db_path in args.dbs:
        pool = DomainPool(db_path)
        try:
            if args.sync_history and gads_cfg is not None:
                ctx_raw = pool.get_meta("business_context")
                ctx = ctx_raw if isinstance(ctx_raw, dict) else (json.loads(ctx_raw) if isinstance(ctx_raw, str) and ctx_raw.strip() else {})
                acct_id = str(args.customer_id or ctx.get("account_id") or gads_cfg.customer_id).strip()
                client = GoogleAdsKeywordClient(replace(gads_cfg, customer_id=acct_id))
                sync_historical_keywords_to_pool(
                    pool=pool,
                    client=client,
                    start_date=args.start_date,
                    end_date=args.end_date,
                    campaign_contains=args.campaign_contains,
                )
            for gl in args.gls:
                res = export_ops_csv_pack(
                    pool=pool,
                    out_dir=args.out_dir,
                    gl=gl,
                    daily_budget_usd=float(args.daily_budget),
                    max_keywords=int(args.max_keywords),
                )
                if args.xlsx:
                    xlsx_path = os.path.join(res["pack_dir"], f"投放执行工作簿_{gl.upper()}.xlsx")
                    res["xlsx"] = export_ops_workbook_xlsx(
                        pool=pool,
                        out_xlsx=xlsx_path,
                        gl=gl,
                        daily_budget_usd=float(args.daily_budget),
                        semrush_dir=args.semrush_dir or None,
                    )
                results.append(res)
        finally:
            pool.close()
    print(json.dumps({"exports": results}, ensure_ascii=False, indent=2))


def cmd_sync_odoo(args: argparse.Namespace) -> None:
    api_key = load_odoo_api_key(args.odoo_env)
    if not api_key:
        raise SystemExit("Missing ODOO_API_KEY (pass --odoo-env or set ODOO_API_KEY env var)")
    leads, opps, date_range = fetch_odoo_window_data(api_key=api_key, q4_start=args.q4_start)
    out = {}
    for db_path in args.dbs:
        pool = DomainPool(db_path)
        try:
            pname = pool.get_meta("product_name", os.path.basename(db_path))
            summary = summarize_product_crm(pname, leads, opps, date_range=date_range)
            save_crm_to_pool(pool, summary)
            out[pname] = {
                "google_leads": summary["google_leads"],
                "website_leads": summary["website_leads"],
                "ai_assistant_leads": summary["ai_assistant_leads"],
                "opps_total": summary["opps_total"],
                "follow_up_rate": summary["follow_up_rate"],
                "top_countries": summary["top_countries"],
            }
        finally:
            pool.close()
    print(json.dumps({"date_range": date_range, "total_leads_fetched": len(leads), "total_opps_fetched": len(opps), "products": out}, ensure_ascii=False, indent=2))


def cmd_set_context(args: argparse.Namespace) -> None:
    pool = DomainPool(args.db)
    try:
        cur = pool.get_meta("business_context", {}) or {}
        updates = {
            "account_id": args.account_id,
            "account_label": args.account_label,
            "launch_stage": args.launch_stage,
            "conversion_mode": args.conversion_mode,
            "traffic_strategy": args.traffic_strategy,
            "monthly_google_budget": args.monthly_budget,
            "target_cpl": args.target_cpl,
            "hard_cap_cpl": args.hard_cap_cpl,
            "note": args.note,
        }
        for k, v in updates.items():
            if v:
                cur[k] = v
        if args.cross_model_negs:
            cur["cross_model_negs"] = [x.strip() for x in args.cross_model_negs.split(",") if x.strip()]
        pool.set_meta("business_context", cur)
        print(json.dumps({"db": args.db, "business_context": cur}, ensure_ascii=False, indent=2))
    finally:
        pool.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="domain-radar",
        description="Domain Keyword Radar — Product-to-SERP Domain Modeling Engine",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Initialize domain pool from JSON playbook")
    p_init.add_argument("--db", required=True)
    p_init.add_argument("--config", required=True)
    p_init.set_defaults(func=cmd_init)

    p_exp = sub.add_parser("expand", help="Run bounded SERP + Autocomplete expansion")
    p_exp.add_argument("--db", required=True)
    p_exp.add_argument("--env-file", default="serperkey.env")
    p_exp.add_argument("--api-key", default="")
    p_exp.add_argument("--gl", default="")
    p_exp.add_argument("--hl", default="")
    p_exp.add_argument("--rounds", type=int, default=2)
    p_exp.add_argument("--max-calls", type=int, default=25)
    p_exp.add_argument("--use-autocomplete", action="store_true")
    p_exp.add_argument("--delay", type=float, default=0.2)
    p_exp.set_defaults(func=cmd_expand)

    p_ing = sub.add_parser("ingest-csv", help="Ingest Google Ads / SpyFu / Semrush CSV")
    p_ing.add_argument("--db", required=True)
    p_ing.add_argument("--csv", required=True)
    p_ing.add_argument("--scenario", default="external_import")
    p_ing.add_argument("--source", default="google_ads")
    p_ing.set_defaults(func=cmd_ingest_csv)

    p_rule = sub.add_parser("add-rule", help="Add negative rule & retroactively reject matches")
    p_rule.add_argument("--db", required=True)
    p_rule.add_argument("--pattern", required=True)
    p_rule.add_argument("--code", default="NEG_CUSTOM")
    p_rule.add_argument("--category", default="new_noise_term")
    p_rule.add_argument("--reason", default="")
    p_rule.set_defaults(func=cmd_add_rule)

    p_rev = sub.add_parser("review-kw", help="Record human APPROVE/REJECT Episode on a keyword")
    p_rev.add_argument("--db", required=True)
    p_rev.add_argument("--keyword", required=True)
    p_rev.add_argument("--decision", choices=["APPROVE", "REJECT"], required=True)
    p_rev.add_argument("--category", default="human_qa")
    p_rev.add_argument("--note", default="")
    p_rev.set_defaults(func=cmd_review_kw)

    p_rep = sub.add_parser("report", help="Export Domain Model report & CSVs")
    p_rep.add_argument("--db", required=True)
    p_rep.add_argument("--out-dir", required=True)
    p_rep.set_defaults(func=cmd_report)

    p_led = sub.add_parser("ledger", help="Print iteration run ledger")
    p_led.add_argument("--db", required=True)
    p_led.set_defaults(func=cmd_ledger)

    p_show_d = sub.add_parser("show-d", help="Print current Domain Model D (A U R)")
    p_show_d.add_argument("--db", required=True)
    p_show_d.set_defaults(func=cmd_show_d)

    p_port = sub.add_parser("portfolio-report", help="Generate one unified HTML dashboard across multiple product DBs")
    p_port.add_argument("--dbs", nargs="+", required=True)
    p_port.add_argument("--out", required=True)
    p_port.set_defaults(func=cmd_portfolio_report)

    p_aud = sub.add_parser("audit-evidence", help="Verify every keyword has traceable evidence")
    p_aud.add_argument("--db", required=True)
    p_aud.set_defaults(func=cmd_audit_evidence)

    p_srv = sub.add_parser("serve", help="Start local Rust HTTP dashboard")
    p_srv.add_argument("--db", required=True)
    p_srv.add_argument("--port", type=int, default=8765)
    p_srv.set_defaults(func=cmd_serve)

    p_mkt = sub.add_parser("probe-markets", help="Probe multi-country opportunities via Autocomplete + Serper")
    p_mkt.add_argument("--db", required=True)
    p_mkt.add_argument("--env-file", default="serperkey.env")
    p_mkt.add_argument("--api-key", default="")
    p_mkt.set_defaults(func=cmd_probe_markets)

    p_ads = sub.add_parser("probe-ads", help="Fetch Google Sponsored Ads via SerpApi for top HIGH_FIT keywords")
    p_ads.add_argument("--db", required=True)
    p_ads.add_argument("--env-file", default=".env")
    p_ads.add_argument("--api-key", default="")
    p_ads.add_argument("--limit", type=int, default=10)
    p_ads.add_argument("--delay", type=float, default=0.2)
    p_ads.set_defaults(func=cmd_probe_ads)

    p_gads = sub.add_parser(
        "sync-ads-ideas",
        help="Fetch free keyword ideas + Search Volume + CPC via official Google Ads API",
    )
    p_gads.add_argument("--db", required=True)
    p_gads.add_argument("--env-file", default=".env")
    p_gads.add_argument("--gl", default="us")
    p_gads.add_argument("--hl", default="en")
    p_gads.add_argument("--page-url", default="")
    p_gads.add_argument("--min-volume", type=int, default=10)
    p_gads.set_defaults(func=cmd_sync_ads_ideas)

    p_st = sub.add_parser(
        "ingest-search-terms",
        help="Triage Google Ads Search Terms Report (EN/CN CSV) into SOP daily actions",
    )
    p_st.add_argument("--db", required=True)
    p_st.add_argument("--csv", required=True)
    p_st.add_argument("--gl", default="us")
    p_st.add_argument("--hl", default="en")
    p_st.set_defaults(func=cmd_ingest_search_terms)

    p_sop_neg = sub.add_parser(
        "export-sop-negatives",
        help="Export Account-Shared vs. Campaign-Level negative keyword CSVs per SOP",
    )
    p_sop_neg.add_argument("--db", required=True)
    p_sop_neg.add_argument("--out-dir", required=True)
    p_sop_neg.set_defaults(func=cmd_export_sop_negatives)

    p_pack = sub.add_parser(
        "export-build-pack",
        help="Export Google Ads Launch-ready Keyword Build Sheet & RSA Assets Draft (30/90 char limits)",
    )
    p_pack.add_argument("--db", required=True)
    p_pack.add_argument("--out-dir", required=True)
    p_pack.add_argument("--gl", default="us")
    p_pack.add_argument("--bu", default="FJD BU")
    p_pack.add_argument("--daily-budget", default="$10/day")
    p_pack.set_defaults(func=cmd_export_build_pack)

    p_ppack = sub.add_parser(
        "portfolio-build-pack",
        help="Export a multi-product SOP-standard Google Ads Build Workbook (.xlsx) for any N products",
    )
    p_ppack.add_argument("--dbs", nargs="+", required=True)
    p_ppack.add_argument("--out", required=True)
    p_ppack.add_argument("--daily-budget", default="$10/day")
    p_ppack.set_defaults(func=cmd_portfolio_build_pack)

    p_aud_mcc = sub.add_parser(
        "audit-accounts",
        help="Run Google Ads MCC health & Q4 trend audit and save to product DB(s)",
    )
    p_aud_mcc.add_argument("--dbs", nargs="+", required=True)
    p_aud_mcc.add_argument("--env-file", default=".env")
    p_aud_mcc.add_argument("--q4-start", default="2026-10-01")
    p_aud_mcc.set_defaults(func=cmd_audit_accounts)

    p_odoo = sub.add_parser(
        "sync-odoo",
        help="Sync read-only Odoo CRM Google/Website leads & opportunities (excluding Facebook) into product DB(s)",
    )
    p_odoo.add_argument("--dbs", nargs="+", required=True)
    p_odoo.add_argument("--odoo-env", default="")
    p_odoo.add_argument("--q4-start", default="2026-10-01")
    p_odoo.set_defaults(func=cmd_sync_odoo)

    p_ops = sub.add_parser(
        "export-ops-csv",
        help="Export colleague-style 5-file operational Google Ads CSV launch pack(s) per product and country",
    )
    p_ops.add_argument("--dbs", nargs="+", required=True)
    p_ops.add_argument("--gls", nargs="+", default=["ca"])
    p_ops.add_argument("--out-dir", required=True)
    p_ops.add_argument("--daily-budget", type=float, default=20.0)
    p_ops.add_argument("--max-keywords", type=int, default=40)
    p_ops.add_argument("--sync-history", action="store_true", help="Pull live dual-track keyword_view + search_term_view before exporting")
    p_ops.add_argument("--env-file", default=".env")
    p_ops.add_argument("--customer-id", default="")
    p_ops.add_argument("--start-date", default="2024-11-27")
    p_ops.add_argument("--end-date", default="2026-12-04")
    p_ops.add_argument("--campaign-contains", default="")
    p_ops.add_argument("--xlsx", action="store_true", help="Also generate a formatted 8-sheet Excel workbook (.xlsx)")
    p_ops.add_argument("--semrush-dir", default="", help="Optional folder containing colleague Semrush/Google Ads raw exports to fuse")
    p_ops.set_defaults(func=cmd_export_ops_csv)

    p_ctx = sub.add_parser(
        "set-context",
        help="Bind business context (Google Ads account, launch stage, conversion mode, budget) to a product DB",
    )
    p_ctx.add_argument("--db", required=True)
    p_ctx.add_argument("--account-id", default="")
    p_ctx.add_argument("--account-label", default="")
    p_ctx.add_argument("--launch-stage", choices=["cold_start", "scaling", "paused_relaunch"], default="")
    p_ctx.add_argument("--conversion-mode", choices=["shopify_dtc", "b2b_lead", "dual_channel"], default="")
    p_ctx.add_argument("--traffic-strategy", choices=["strict_isolation", "new_product_diversion"], default="")
    p_ctx.add_argument("--monthly-budget", default="")
    p_ctx.add_argument("--target-cpl", default="")
    p_ctx.add_argument("--hard-cap-cpl", default="")
    p_ctx.add_argument("--cross-model-negs", default="")
    p_ctx.add_argument("--note", default="")
    p_ctx.set_defaults(func=cmd_set_context)

    for name, help_text, fn in (
        ("from-doc", "Generate a Domain Playbook from a Feishu URL or local doc (.md/.txt/.docx)", cmd_from_doc),
        ("run-doc", "End-to-end: Feishu/local doc -> Domain Model -> Real Google keywords -> Report", cmd_run_doc),
    ):
        p_doc = sub.add_parser(name, help=help_text)
        p_doc.add_argument("--doc", required=True, help="Feishu docx URL/token or local .md/.txt/.docx path")
        p_doc.add_argument("--product-name", default="", help="Canonical product name override (e.g. 'FJD Trion C1')")
        p_doc.add_argument("--gl", default="us")
        p_doc.add_argument("--hl", default="en")
        p_doc.add_argument("--out-config", default="", help="Optional path to save generated Playbook JSON")
        p_doc.add_argument("--llm-key", default="", help="Optional DeepSeek/OpenAI API key")
        p_doc.add_argument("--llm-base-url", default="https://api.deepseek.com/v1")
        p_doc.add_argument("--llm-model", default="deepseek-chat")
        if name == "run-doc":
            p_doc.add_argument("--db", required=True)
            p_doc.add_argument("--out-dir", required=True)
            p_doc.add_argument("--env-file", default="serperkey.env")
            p_doc.add_argument("--api-key", default="")
            p_doc.add_argument("--rounds", type=int, default=2)
            p_doc.add_argument("--max-calls", type=int, default=15)
            p_doc.add_argument("--top-markets", type=int, default=2)
            p_doc.add_argument("--use-autocomplete", action="store_true")
            p_doc.add_argument("--skip-markets", action="store_true")
            p_doc.add_argument("--skip-ads", action="store_true")
            p_doc.add_argument("--delay", type=float, default=0.2)
        p_doc.set_defaults(func=fn)

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
