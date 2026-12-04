"""Unit and fail-closed boundary tests for Domain Keyword Radar."""

from __future__ import annotations

import csv
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from domain_keyword_radar.dashboard_html import generate_html_dashboard  # noqa: E402
from domain_keyword_radar.doc_parser import (  # noqa: E402
    build_heuristic_playbook,
    html_to_text,
    is_feishu_doc_ref,
    is_http_url,
)
from domain_keyword_radar.evaluator import (  # noqa: E402
    BUILTIN_AD_SAFETY_RULES,
    compute_gate_verdict,
    compute_keyword_priority,
    evaluate_serp_payload,
    extract_residuals_into_d,
    has_foreign_geo,
    is_informational_question,
    matches_competitor_brand,
    probe_ads_for_keywords,
    run_expansion,
)
from domain_keyword_radar.pools import DomainPool  # noqa: E402
from domain_keyword_radar.providers import load_external_csv, normalize_gl  # noqa: E402


class DomainRadarTests(unittest.TestCase):
    def test_gl_normalization_uk_to_gb(self) -> None:
        self.assertEqual(normalize_gl("UK"), "gb")
        self.assertEqual(normalize_gl("us"), "us")

    def test_unknown_volume_never_coerced_to_zero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = os.path.join(tmp, "ads.csv")
            with open(csv_path, "w", encoding="utf-8", newline="") as f:
                writer = csv.writer(f)
                writer.writerow(["Keyword", "Avg. monthly searches", "CPC"])
                writer.writerow(["image to 3d model ai", "--", "N/A"])
                writer.writerow(["text to 3d model generator", "1,200", "$1.45"])

            rows = load_external_csv(csv_path)
            self.assertEqual(len(rows), 2)
            self.assertIsNone(rows[0]["search_volume"])
            self.assertIsNone(rows[0]["cpc_micros"])
            self.assertEqual(rows[1]["search_volume"], 1200)
            self.assertEqual(rows[1]["cpc_micros"], 1_450_000)

    def test_fail_closed_negative_rules_and_drift_pruning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "test.db")
            pool = DomainPool(db_path)
            try:
                pool.set_meta("include_terms", ["3d", "glb"])
                pool.set_meta("competitor_domains", ["meshy.ai", "tripo3d.ai"])
                pool.set_meta("noise_domains", ["lovart.ai"])
                pool.add_negative_rule("3d print", "NEG_3D_PRINT", "Hobbyist printing")
                pool.ensure_scenario("general_ai_3d")

                pool.upsert_keyword(
                    "image to 3d model ai",
                    "general_ai_3d",
                    "seed",
                    "run-0",
                )
                pool.upsert_keyword(
                    "interior render 3d",
                    "general_ai_3d",
                    "seed",
                    "run-0",
                )

                def fake_serper(query: str, **_kwargs):
                    if "image to 3d" in query:
                        return {
                            "organic": [{"position": 1, "link": "https://www.meshy.ai/", "title": "Meshy"}],
                            "relatedSearches": [
                                {"query": "image to 3d print"},
                                {"query": "ai 3d glb generator"},
                            ],
                        }
                    return {
                        "organic": [
                            {"position": 1, "link": "https://lovart.ai/tool", "title": "Lovart"},
                            {"position": 2, "link": "https://lovart.ai/other", "title": "Lovart 2"},
                        ],
                        "relatedSearches": [{"query": "should not expand 3d"}],
                    }

                summary = run_expansion(
                    pool=pool,
                    api_key="dummy",
                    rounds=1,
                    max_calls=5,
                    use_autocomplete=True,
                    delay_sec=0.0,
                    serper_fn=fake_serper,
                    autocomplete_fn=lambda query, **_: ["image to 3d model for 3d printing"],
                )

                self.assertEqual(summary["high_fit_count"], 1)
                self.assertEqual(summary["drift_count"], 1)
                self.assertEqual(summary["rejected_count"], 2)

                kws = {r["keyword_norm"]: r for r in pool.list_keywords()}
                self.assertEqual(kws["image to 3d model ai"]["state"], "HIGH_FIT")
                self.assertEqual(kws["interior render 3d"]["state"], "DRIFT_RISK")
                self.assertEqual(kws["image to 3d print"]["state"], "REJECTED")
                self.assertEqual(kws["image to 3d print"]["rule_code"], "NEG_3D_PRINT")
                self.assertEqual(kws["ai 3d glb generator"]["state"], "DISCOVERED")
                # Child of DRIFT_RISK parent must never be added
                self.assertNotIn("should not expand 3d", kws)
            finally:
                pool.close()

    def test_gate_verdict_thresholds(self) -> None:
        self.assertEqual(compute_gate_verdict(2, 2, 0), "NEEDS_MORE_DATA")
        self.assertEqual(compute_gate_verdict(10, 5, 2), "HOLD_HIGH_DRIFT")
        self.assertEqual(compute_gate_verdict(10, 1, 0), "HOLD_LOW_FIT")
        self.assertEqual(compute_gate_verdict(10, 4, 1), "PROMOTE_AND_SCALE")

    def test_serp_evaluation_records_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "ev.db")
            pool = DomainPool(db_path)
            try:
                pool.ensure_scenario("s1")
                pool.start_run("r1", "us", "en")
                kw_id, _ = pool.upsert_keyword("text to 3d glb", "s1", "seed", "r1")
                snap_id = pool.save_raw_snapshot("r1", "text to 3d glb", "us", "en", {})
                state, comps, _ = evaluate_serp_payload(
                    pool,
                    snap_id,
                    kw_id,
                    {"organic": [{"position": 1, "link": "https://app.tripo3d.ai/home"}]},
                    competitor_domains=["tripo3d.ai"],
                    noise_domains=[],
                )
                self.assertEqual(state, "HIGH_FIT")
                self.assertEqual(comps, ["tripo3d.ai"])
                self.assertEqual(pool.get_competitor_summary()[0]["domain"], "app.tripo3d.ai")
            finally:
                pool.close()

    def test_feishu_doc_detection_and_heuristic_playbook(self) -> None:
        self.assertTrue(is_feishu_doc_ref("https://fjdynamics.feishu.cn/docx/UroPdm2vZoGY9DxvWvqcbhCnn9g"))
        self.assertFalse(is_feishu_doc_ref("domain_models/creative_portal_3d.json"))
        self.assertTrue(is_http_url("https://www.example.com/products/3d-creation"))
        self.assertFalse(is_http_url("https://fjdynamics.feishu.cn/docx/UroPdm2vZoGY9DxvWvqcbhCnn9g"))
        plain = html_to_text("<script>var x=1;</script><title>Creative Portal</title><h2>Image to 3D</h2><p>Export GLB and USDZ with PBR.</p>")
        self.assertNotIn("var x=1", plain)
        self.assertIn("Image to 3D", plain)
        pb = build_heuristic_playbook("Creative Portal 3D", plain, gl="us", hl="en")
        self.assertIn("core_ai_3d", pb["scenarios"])
        self.assertIn("meshy.ai", pb["competitor_domains"])

    def test_html_dashboard_generation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "dash.db")
            out_html = os.path.join(tmp, "dash.html")
            pool = DomainPool(db_path)
            try:
                pool.set_meta("product_name", "Test 3D")
                pool.ensure_scenario("core_ai_3d")
                pool.start_run("r1", "us", "en")
                pool.upsert_keyword("image to 3d model ai", "core_ai_3d", "seed", "r1", initial_state="HIGH_FIT")
                pool.finish_run("r1", 1, 1, 1, 0, 0, "PROMOTE_AND_SCALE")
                generate_html_dashboard(pool, out_html)
                with open(out_html, "r", encoding="utf-8") as f:
                    content = f.read()
                self.assertIn("Test 3D", content)
                self.assertIn("image to 3d model ai", content)
                self.assertIn("Google Ads", content)
            finally:
                pool.close()

    def test_probe_ads_stores_ad_evidences(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "ads.db")
            pool = DomainPool(db_path)
            try:
                pool.set_meta("competitor_domains", ["meshy.ai"])
                pool.ensure_scenario("core")
                pool.start_run("r0", "us", "en")
                pool.upsert_keyword("image to 3d model ai", "core", "seed", "r0", initial_state="HIGH_FIT")
                res = probe_ads_for_keywords(
                    pool=pool,
                    serpapi_key="dummy",
                    limit=5,
                    delay_sec=0.0,
                    serpapi_fn=lambda **_: {
                        "ads": [{"position": 1, "title": "Meshy AI 3D", "link": "https://www.meshy.ai/ads"}]
                    },
                )
                self.assertEqual(res["ads_found"], 1)
                ad_rows = pool.conn.execute(
                    "SELECT result_type, domain, is_competitor FROM serp_evidences WHERE result_type='ad'"
                ).fetchall()
                self.assertEqual(len(ad_rows), 1)
                self.assertEqual(ad_rows[0]["domain"], "meshy.ai")
                self.assertEqual(ad_rows[0]["is_competitor"], 1)
            finally:
                pool.close()

    def test_episode_recording_and_d_view(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "ep.db")
            out_html = os.path.join(tmp, "ep.html")
            pool = DomainPool(db_path)
            try:
                pool.record_episode(
                    episode_id="ep-1",
                    goal="QA",
                    action="add_rule:home",
                    human_response="REJECT_PATTERN",
                    keyword_text="home",
                    failure_category="consumer_drift",
                    outcome="REJECTED",
                )
                self.assertEqual(len(pool.list_episodes()), 1)
                generate_html_dashboard(pool, out_html)
                with open(out_html, "r", encoding="utf-8") as f:
                    content = f.read()
                self.assertIn("D (A", content)
                self.assertIn("ep-1", content)
                self.assertIn("consumer_drift", content)
            finally:
                pool.close()

    def test_priority_tier_scoring(self) -> None:
        tier_p0, s0 = compute_keyword_priority("hotel cleaning robot", "HIGH_FIT", "seed", ad_count=5, comp_count=2)
        tier_p1, s1 = compute_keyword_priority("office cleaning robot", "HIGH_FIT", "seed", ad_count=0, comp_count=2)
        tier_p2, s2 = compute_keyword_priority("commercial sweeper", "DISCOVERED", "autocomplete", ad_count=0, comp_count=0)
        tier_drop, s3 = compute_keyword_priority("home roomba", "REJECTED", "autocomplete", ad_count=0, comp_count=0)
        self.assertEqual(tier_p0, "P0")
        self.assertEqual(tier_p1, "P1")
        self.assertEqual(tier_p2, "P2")
        self.assertEqual(tier_drop, "DROP")
        self.assertGreater(s0, s1)
        self.assertGreater(s1, s2)
        self.assertGreater(s2, s3)

    def test_ad_recommendations_dedup_close_variants_and_questions(self) -> None:
        from domain_keyword_radar.dashboard_html import _build_ad_recommendations

        kws = [
            {"keyword_display": "commercial cleaning robot for sale", "state": "HIGH_FIT", "source_type": "relatedSearches", "gl": "us", "scenario_id": "s1", "search_volume": None},
            {"keyword_display": "Commercial cleaning robots for sale", "state": "HIGH_FIT", "source_type": "autocomplete", "gl": "us", "scenario_id": "s1", "search_volume": None},
            {"keyword_display": "What is an autonomous floor scrubber?", "state": "HIGH_FIT", "source_type": "peopleAlsoAsk", "gl": "us", "scenario_id": "s1", "search_volume": None},
        ]
        groups, _ = _build_ad_recommendations(kws, [])
        items = groups[("US", "s1")]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["keyword"], "commercial cleaning robot for sale")

    def test_root_cause_b2b_ad_guards(self) -> None:
        self.assertEqual(has_foreign_geo("commercial cleaning robot singapore", "us"), "sg")
        self.assertIsNone(has_foreign_geo("commercial cleaning robot", "us"))
        self.assertTrue(is_informational_question("What is an autonomous floor scrubber?"))
        self.assertEqual(
            matches_competitor_brand("tennant autonomous floor scrubber", ["tennantco.com"]),
            "tennant",
        )
        self.assertTrue(any(p == "jobs" for p, _, _ in BUILTIN_AD_SAFETY_RULES))
        self.assertFalse(any(p == "china" for p, _, _ in BUILTIN_AD_SAFETY_RULES))
        tier_q, _ = compute_keyword_priority("What is a floor scrubber?", "HIGH_FIT", "peopleAlsoAsk", 0, 1)
        self.assertEqual(tier_q, "DROP")
        tier_cb, _ = compute_keyword_priority(
            "tennant autonomous floor scrubber",
            "MEDIUM_FIT",
            "relatedSearches",
            0,
            1,
            competitor_domains=["tennantco.com"],
        )
        self.assertEqual(tier_cb, "DROP")

    def test_domain_d_residual_feedback_loop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "d_loop.db")
            pool = DomainPool(db_path)
            try:
                pool.set_meta("competitor_domains", ["tennantco.com"])
                pool.ensure_scenario("s1")
                pool.start_run("r1", "us", "en")
                pool.upsert_keyword("warehouse cleaning robot", "s1", "seed", "r1", initial_state="HIGH_FIT")
                pool.upsert_keyword("noisy drift term", "s1", "autocomplete", "r1", initial_state="DRIFT_RISK")
                d_out = extract_residuals_into_d(pool)
                self.assertEqual(d_out["version"], 1)
                self.assertIn("warehouse cleaning robot", d_out["R_market_residuals"]["verified_winning_terms"])
                self.assertIn("noisy drift term", d_out["R_market_residuals"]["drift_traps"])
            finally:
                pool.close()

    def test_single_tail_noise_does_not_false_drift(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "nd.db")
            pool = DomainPool(db_path)
            try:
                pool.ensure_scenario("s1")
                pool.start_run("r1", "us", "en")
                kw_id, _ = pool.upsert_keyword("floor plan scanner", "s1", "seed", "r1")
                snap_id = pool.save_raw_snapshot("r1", "floor plan scanner", "us", "en", {})
                state, _, _ = evaluate_serp_payload(
                    pool,
                    snap_id,
                    kw_id,
                    {
                        "organic": [
                            {"position": 1, "link": "https://cubi.casa/scan"},
                            {"position": 8, "link": "https://www.reddit.com/r/scanning"},
                        ]
                    },
                    competitor_domains=[],
                    noise_domains=["reddit.com"],
                )
                self.assertEqual(state, "MEDIUM_FIT")
            finally:
                pool.close()

    def test_gate1_retail_and_disto_veto(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "g1.db")
            pool = DomainPool(db_path)
            try:
                pool.ensure_scenario("s1")
                pool.start_run("r1", "us", "en")
                kw_id, _ = pool.upsert_keyword("laser room measure", "s1", "seed", "r1")
                snap_id = pool.save_raw_snapshot("r1", "laser room measure", "us", "en", {})
                state, comp_hits, _ = evaluate_serp_payload(
                    pool,
                    snap_id,
                    kw_id,
                    {
                        "organic": [
                            {"position": 1, "link": "https://www.homedepot.com/b/Laser-Distance-Measurer"},
                            {"position": 4, "link": "https://shop.leica-geosystems.com/disto-d2"},
                        ]
                    },
                    competitor_domains=["leica-geosystems.com"],
                    noise_domains=[],
                    veto_titles=["laser distance measurer", "disto"],
                    relevance_terms=["3d", "lidar", "scanner"],
                )
                self.assertEqual(state, "REJECTED")
                self.assertEqual(comp_hits, [])
            finally:
                pool.close()

    def test_commercial_intent_matrix_and_gl_frontier(self) -> None:
        from domain_keyword_radar.evaluator import generate_commercial_intent_variants

        variants = generate_commercial_intent_variants("handheld lidar scanner", hl="en")
        self.assertIn("handheld lidar scanner price", variants)
        self.assertIn("handheld lidar scanner commercial", variants)
        self.assertEqual(generate_commercial_intent_variants("handheld lidar scanner price", hl="en"), [])

        with tempfile.TemporaryDirectory() as tmp:
            pool = DomainPool(os.path.join(tmp, "gl.db"))
            try:
                pool.ensure_scenario("s1")
                pool.start_run("r1", "us", "en")
                pool.upsert_keyword("us term", "s1", "seed", "r1", gl="us", hl="en")
                pool.upsert_keyword("de term", "s1", "seed", "r1", gl="de", hl="de")
                de_only = pool.fetch_frontier(limit=10, gl="de")
                self.assertEqual([r["keyword_display"] for r in de_only], ["de term"])
            finally:
                pool.close()

    def test_google_ads_api_sync_and_search_terms(self) -> None:
        from domain_keyword_radar.google_ads import (
            GoogleAdsConfig,
            GoogleAdsKeywordClient,
            sync_google_ads_ideas_to_pool,
        )

        cfg = GoogleAdsConfig(
            developer_token="dev-tok",
            client_id="cid",
            client_secret="sec",
            refresh_token="ref",
            customer_id="1234567890",
        )

        def fake_http(url: str, payload: dict) -> dict:
            if url.endswith(":generateKeywordIdeas"):
                self.assertEqual(payload["geoTargetConstants"], ["geoTargetConstants/2840"])
                return {
                    "results": [
                        {
                            "text": "handheld lidar scanner",
                            "keywordIdeaMetrics": {
                                "avgMonthlySearches": "1900",
                                "highTopOfPageBidMicros": "3250000",
                                "competition": "HIGH",
                                "competitionIndex": 78,
                            },
                        },
                        {
                            "text": "handheld lidar scanner price",
                            "keywordIdeaMetrics": {
                                "avgMonthlySearches": "480",
                                "highTopOfPageBidMicros": "4100000",
                            },
                        },
                        {
                            "text": "free handheld lidar scanner",
                            "keywordIdeaMetrics": {"avgMonthlySearches": "720"},
                        },
                    ]
                }
            return {
                "results": [
                    {
                        "searchTermView": {"searchTerm": "handheld lidar scanner commercial"},
                        "metrics": {
                            "impressions": "120",
                            "clicks": "14",
                            "costMicros": "42000000",
                            "conversions": 2.0,
                        },
                    }
                ]
            }

        client = GoogleAdsKeywordClient(cfg, min_qps_interval_sec=0.0, http_fn=fake_http)
        st_rows = client.fetch_search_terms()
        self.assertEqual(len(st_rows), 1)
        self.assertEqual(st_rows[0]["clicks"], 14)

        with tempfile.TemporaryDirectory() as tmp:
            pool = DomainPool(os.path.join(tmp, "gads.db"))
            try:
                pool.set_meta("include_terms", ["lidar"])
                pool.add_negative_rule("free", "NEG_LOW_INTENT", "Freebie")
                pool.ensure_scenario("s1")
                pool.start_run("r1", "us", "en")
                pool.upsert_keyword("handheld lidar scanner", "s1", "seed", "r1", gl="us", initial_state="HIGH_FIT")
                pool.upsert_keyword("handheld lidar scanner", "s1", "seed", "r1", gl="gb", initial_state="HIGH_FIT")
                pool.update_metrics_if_present("handheld lidar scanner", 320, 2_100_000, gl="gb")

                summary = sync_google_ads_ideas_to_pool(pool, client, gl="us", hl="en")
                self.assertEqual(summary["ideas_fetched"], 3)
                self.assertEqual(summary["hydrated"], 1)
                self.assertEqual(summary["discovered"], 1)
                self.assertEqual(summary["rejected"], 1)

                kws = {(r["keyword_norm"], r["gl"]): r for r in pool.list_keywords()}
                self.assertEqual(kws[("handheld lidar scanner", "us")]["search_volume"], 1900)
                self.assertEqual(kws[("handheld lidar scanner", "us")]["cpc_micros"], 3250000)
                # Ensure GB metrics were NOT overwritten by US sync
                self.assertEqual(kws[("handheld lidar scanner", "gb")]["search_volume"], 320)
                self.assertEqual(kws[("handheld lidar scanner", "gb")]["cpc_micros"], 2100000)
                self.assertEqual(kws[("handheld lidar scanner price", "us")]["state"], "DISCOVERED")
                self.assertEqual(kws[("free handheld lidar scanner", "us")]["state"], "REJECTED")

                from domain_keyword_radar.google_ads import sync_live_search_terms_to_pool
                hist = sync_live_search_terms_to_pool(pool, client, gl="us", hl="en")
                self.assertEqual(hist["converting_terms"], 1)
            finally:
                pool.close()

    def test_sop_cn_csv_search_terms_and_layered_negatives(self) -> None:
        from domain_keyword_radar.sop_bridge import (
            analyze_search_terms_for_sop,
            export_ads_build_pack,
            export_sop_negative_layers,
        )

        with tempfile.TemporaryDirectory() as tmp:
            cn_kp = os.path.join(tmp, "kp_cn.csv")
            with open(cn_kp, "w", encoding="utf-8-sig", newline="") as f:
                w = csv.writer(f)
                w.writerow(["关键字", "平均每月搜索量", "平均每次点击费用"])
                w.writerow(["handheld lidar scanner", "2,400", "¥12.50"])
            parsed = load_external_csv(cn_kp)
            self.assertEqual(parsed[0]["search_volume"], 2400)
            self.assertEqual(parsed[0]["cpc_micros"], 12_500_000)

            st_csv = os.path.join(tmp, "search_terms_cn.csv")
            with open(st_csv, "w", encoding="utf-8-sig", newline="") as f:
                w = csv.writer(f)
                w.writerow(["搜索字词", "匹配类型", "点击次数", "费用", "转化次数"])
                w.writerow(["free room scanner app", "广泛匹配", "5", "$8.20", "0"])
                w.writerow(["handheld lidar floor plan scanner", "词组匹配", "4", "$14.00", "1"])

            pool = DomainPool(os.path.join(tmp, "sop.db"))
            try:
                pool.set_meta("include_terms", ["lidar"])
                pool.add_negative_rule("free", "NEG_LOW_INTENT", "Freebie")
                pool.add_negative_rule("laser distance meter", "NEG_DOMAIN_RULE", "Off-category")

                res = analyze_search_terms_for_sop(pool, st_csv)
                self.assertEqual(res["rows_parsed"], 2)
                self.assertEqual(res["negative_actions"], 1)
                self.assertEqual(res["promote_actions"], 1)
                self.assertEqual(res["actions"][0]["action"], "ADD_NEGATIVE_ACCOUNT_SHARED")
                self.assertEqual(res["actions"][1]["action"], "PROMOTE_TO_EXACT_PHRASE")

                layers = export_sop_negative_layers(pool, tmp)
                self.assertEqual(layers["account_shared_count"], 1)
                self.assertEqual(layers["campaign_negatives_count"], 1)

                pool.ensure_scenario("indoor_scan")
                pool.start_run("r-pack", "us", "en")
                pool.set_meta("product_name", "FJD Trion C1")
                pool.upsert_keyword("handheld indoor lidar", "indoor_scan", "seed", "r-pack", initial_state="HIGH_FIT")
                pack = export_ads_build_pack(pool, tmp, gl="us")
                self.assertEqual(pack["keywords_count"], 2)
                self.assertEqual(pack["ad_groups_count"], 2)
                self.assertTrue(os.path.exists(pack["keywords_build_csv"]))
                self.assertTrue(os.path.exists(pack["rsa_assets_csv"]))

                from domain_keyword_radar.sop_bridge import export_portfolio_build_workbook
                xlsx_out = os.path.join(tmp, "portfolio_build.xlsx")
                wb_res = export_portfolio_build_workbook([os.path.join(tmp, "sop.db")], xlsx_out)
                self.assertEqual(wb_res["products_count"], 1)
                self.assertEqual(wb_res["total_keywords"], 2)
                self.assertTrue(os.path.exists(xlsx_out))

                # Volume-verified keywords must be prioritized in fetch_frontier
                pool.upsert_keyword("low no vol", "indoor_scan", "seed", "r-pack", gl="us")
                pool.upsert_keyword("high vol kw", "indoor_scan", "seed", "r-pack", gl="us")
                pool.update_metrics_if_present("high vol kw", 1200, 2_500_000)
                top_f = pool.fetch_frontier(limit=2, gl="us")
                self.assertEqual(top_f[0]["keyword_display"], "high vol kw")
            finally:
                pool.close()

    def test_google_audit_and_launch_blueprint(self) -> None:
        from domain_keyword_radar.google_audit import (
            audit_google_ads_account,
            build_launch_blueprint,
            extract_product_account_health,
            get_default_business_context,
        )

        def fake_gaql(q: str) -> list[dict]:
            if "FROM customer WHERE" in q:
                return [{"metrics": {"costMicros": "2377000000", "clicks": "546", "conversions": "32.0", "allConversions": "100.0"}}]
            if "FROM conversion_action" in q:
                return [
                    {"conversionAction": {"name": "Begin Checkout", "category": "BEGIN_CHECKOUT", "primaryForGoal": True, "countingType": "MANY_PER_CLICK"}},
                    {"conversionAction": {"name": "Purchase", "category": "PURCHASE", "primaryForGoal": False, "countingType": "MANY_PER_CLICK"}},
                ]
            if "segments.conversion_action_name" in q:
                return [
                    {"segments": {"conversionActionName": "Begin Checkout", "conversionActionCategory": "BEGIN_CHECKOUT"}, "metrics": {"conversions": "21.0", "allConversions": "43.0"}},
                    {"segments": {"conversionActionName": "Purchase", "conversionActionCategory": "PURCHASE"}, "metrics": {"conversions": "0.0", "allConversions": "2.0"}},
                ]
            if "FROM search_term_view" in q:
                return [
                    {"campaign": {"name": "Brand-R3"}, "searchTermView": {"searchTerm": "fjd trion c1"}, "segments": {"searchTermMatchType": "EXACT"}, "metrics": {"clicks": "10", "costMicros": "26000000", "conversions": "1"}},
                    {"campaign": {"name": "Product-R3"}, "searchTermView": {"searchTerm": "fjd trion c1"}, "segments": {"searchTermMatchType": "NEAR_PHRASE"}, "metrics": {"clicks": "1", "costMicros": "14000000", "conversions": "0"}},
                ]
            return []

        audit = audit_google_ads_account("3699224299", label="store.fjdtrion", gaql_fn=fake_gaql)
        self.assertEqual(audit["status"], "WARN_ACTIVE")
        self.assertTrue(audit["conversion_flags"]["many_per_click_primary"])
        self.assertTrue(audit["conversion_flags"]["purchase_secondary"])
        self.assertEqual(audit["st_q4"]["overlap_count"], 1)
        self.assertEqual(audit["st_q4"]["high_cpc_count"], 1)

        # Single bound account Q4 health extraction (ignores unrelated accounts)
        ctx = get_default_business_context("FJD Trion C1")
        health = extract_product_account_health(
            {"audited_at": "2026-12-04", "q4_start": "2026-10-01", "accounts": [audit, {"customer_id": "9999999999", "label": "Other"}]},
            ctx,
        )
        self.assertTrue(health["bound"])
        self.assertEqual(health["customer_id"], "3699224299")
        self.assertGreaterEqual(len(health["context_checks"]), 2)

        bp = build_launch_blueprint(
            product_name="FJD Trion C1",
            countries=[{"gl": "us", "tier": "Tier 1 · 优先主投"}, {"gl": "de", "tier": "Tier 2 · 放量测试"}],
            keywords=[{"keyword_display": "lidar scanner", "state": "HIGH_FIT", "cpc_micros": 4_000_000}],
            rules=[{"pattern": "free"}],
            business_context=ctx,
            account_health=health,
            hist_waste_terms=[{"keyword": "lidar scanner", "cost": 57.79, "clicks": 20}],
            hist_win_terms=[{"keyword": "fjd trion p2 price", "conv": 7.0, "cpl": 5.1}],
        )
        self.assertEqual(len(bp["campaigns"]), 3)
        self.assertIn("v4e", bp["cross_model_negs"])
        self.assertIn("lidar scanner", bp["auto_negatives"])
        self.assertEqual(len(bp["flagged_waste_in_pool"]), 1)
        self.assertIn("Q4 实测 Exact", bp["cpc_basis"])

    def test_odoo_crm_summarization_excludes_facebook(self) -> None:
        from domain_keyword_radar.odoo_crm import summarize_product_crm

        leads = [
            {"id": 1, "products_of_interest": "FJD Trion C1", "country": "美国", "channel_source": "Ads-Google", "source": "Google", "follow_up_status_label": "Followed up"},
            {"id": 2, "products_of_interest": "FJD Trion V4e Go", "country": "德国", "channel_source": "FJ-website-trion询盘报价", "source": "", "medium": "Website", "follow_up_status_label": "To be followed up"},
            {"id": 3, "products_of_interest": "FJD Trion P2", "country": "德国", "channel_source": "Ads-Facebook", "source": "Facebook", "follow_up_status_label": "Followed up"},
            {"id": 4, "products_of_interest": "FJD Trion C1", "country": "美国", "channel_source": "官网", "source": "chatgpt.com", "follow_up_status_label": "Followed up"},
        ]
        opps = [
            {"id": 10, "products_of_interest": "FJD Trion P2 LiDAR Scanner", "country": "德国", "channel_source": "FJ-website-trion询盘报价", "stage": "Won", "dealer_revenue": 5000.0},
            {"id": 11, "products_of_interest": "FJD Trion V4e Go", "country": "美国", "channel_source": "Ads-Facebook", "stage": "New", "dealer_revenue": 0.0},
        ]
        summary = summarize_product_crm("FJD Trion C1", leads, opps, date_range="2026-10-01 ~ 2026-12-04")
        self.assertEqual(summary["google_leads"], 1)
        self.assertEqual(summary["website_leads"], 1)
        self.assertEqual(summary["ai_assistant_leads"], 1)
        self.assertEqual(summary["non_fb_leads_total"], 3)
        self.assertEqual(summary["facebook_excluded_count"], 1)
        self.assertEqual(summary["opps_total"], 1)
        self.assertEqual(summary["won_count"], 1)
        self.assertEqual(summary["dealer_revenue"], 5000.0)

    def test_ops_csv_pack_export_structure_and_guards(self) -> None:
        import json
        from pathlib import Path
        from domain_keyword_radar.ops_export import export_ops_csv_pack

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "ops_test.db"
            pool = DomainPool(str(db_path))
            pool.set_meta("product_name", "Sveaverken F200 Auto Steer System")
            pool.set_meta("product_url", "https://www.sveaverken.com/products/f200-auto-steer-system")
            pool.set_meta(
                "business_context",
                json.dumps(
                    {
                        "account_id": "5681622427",
                        "account_label": "FJ-Click-Sveaverken-四代",
                        "brand_tokens": ["sveaverken"],
                        "cross_model_negs": ["f200 max", "f100c"],
                    },
                    ensure_ascii=False,
                ),
            )
            pool.ensure_scenario("CORE", "Core")
            pool.start_run("r1", "ca", "en")
            pool.upsert_keyword("sveaverken f200", "CORE", "seed", "r1", gl="ca", hl="en", initial_state="HIGH_FIT")
            pool.upsert_keyword("auto steer for tractor", "CORE", "seed", "r1", gl="ca", hl="en", initial_state="HIGH_FIT")
            pool.upsert_keyword("trimble auto steer", "CORE", "seed", "r1", gl="ca", hl="en", initial_state="HIGH_FIT")
            pool.upsert_keyword("gps tracker for tractor", "CORE", "seed", "r1", gl="ca", hl="en", initial_state="HIGH_FIT")
            pool.update_metrics_if_present(
                "auto steer for tractor",
                search_volume=30,
                cpc_micros=2600000,
                gl="ca",
                low_cpc_micros=1200000,
                competition="HIGH",
                competition_index=88,
            )
            pool.set_meta(
                "ops_dual_history",
                json.dumps(
                    {
                        "date_range": "2024-11-27 ~ 2026-12-04",
                        "keywords": [
                            {
                                "keyword": "auto steer for tractor",
                                "norm": "auto steer for tractor",
                                "clicks": 13,
                                "impressions": 285,
                                "cost_usd": 26.37,
                                "conversions": 2.0,
                                "match_types": ["PHRASE"],
                                "statuses": ["ENABLED"],
                                "campaigns": ["Search_Product_SVEA_F200"],
                                "ad_groups": ["Product_AutoSteering"],
                            }
                        ],
                        "search_terms": [
                            {
                                "search_term": "sveaverken f200",
                                "norm": "sveaverken f200",
                                "clicks": 5,
                                "impressions": 28,
                                "cost_usd": 10.85,
                                "conversions": 0.0,
                                "campaigns": ["Search_Brand_SVEA_F200"],
                                "ad_groups": ["Brand_Core"],
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
            )
            res = export_ops_csv_pack(pool, Path(tmp) / "out", gl="ca", daily_budget_usd=20.0)
            pool.close()

            self.assertEqual(len(res["files"]), 5)
            self.assertEqual(res["brand_count"], 1)
            self.assertEqual(res["product_count"], 1)
            exec_text = Path(res["files"][1]).read_text(encoding="utf-8-sig")
            self.assertIn("sveaverken f200", exec_text)
            self.assertIn("auto steer for tractor", exec_text)
            # Competitor & tracker must be excluded from execution table
            self.assertNotIn("trimble auto steer", exec_text)
            self.assertNotIn("gps tracker for tractor", exec_text)
            self.assertNotIn("广泛匹配", exec_text)


if __name__ == "__main__":
    unittest.main()
