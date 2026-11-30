use aho_corasick::AhoCorasick;
use clap::{Parser, Subcommand};
use rayon::prelude::*;
use rusqlite::{params, Connection};
use serde::Serialize;
use std::collections::HashMap;
use std::io::{Read, Write};
use std::net::TcpListener;

#[derive(Parser)]
#[command(name = "domain-radar-core")]
#[command(about = "Rust domain rule engine, evidence auditor, and dashboard for Domain Keyword Radar")]
struct Cli {
    #[command(subcommand)]
    command: Commands,
}

#[derive(Subcommand)]
enum Commands {
    /// Re-evaluate keywords against all negative rules using Aho-Corasick + Rayon
    RecomputeRules {
        #[arg(long)]
        db: String,
    },
    /// Audit that every persisted keyword has traceable evidence
    AuditEvidence {
        #[arg(long)]
        db: String,
    },
    /// Serve a lightweight local HTML dashboard for the Domain Model
    Serve {
        #[arg(long)]
        db: String,
        #[arg(long, default_value_t = 8765)]
        port: u16,
    },
}

#[derive(Clone)]
struct NegRule {
    pattern: String,
    rule_code: String,
}

#[derive(Clone)]
struct KwRow {
    keyword_id: i64,
    keyword_display: String,
    state: String,
}

#[derive(Serialize)]
struct AuditSummary {
    product_name: String,
    total_keywords: i64,
    with_evidence: i64,
    orphan_keywords: i64,
    state_counts: HashMap<String, i64>,
    top_competitors: Vec<CompetitorStat>,
    top_rules: Vec<RuleStat>,
}

#[derive(Serialize)]
struct CompetitorStat {
    domain: String,
    kw_count: i64,
    hit_count: i64,
}

#[derive(Serialize)]
struct RuleStat {
    pattern: String,
    rule_code: String,
    hit_count: i64,
}

fn open_db(path: &str) -> rusqlite::Result<Connection> {
    let conn = Connection::open(path)?;
    conn.execute_batch("PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON;")?;
    Ok(conn)
}

fn recompute_rules(db_path: &str) -> Result<(), Box<dyn std::error::Error>> {
    let mut conn = open_db(db_path)?;

    let rules: Vec<NegRule> = {
        let mut stmt = conn.prepare("SELECT pattern, rule_code FROM negative_rules ORDER BY rule_id")?;
        let rows = stmt.query_map([], |r| {
            Ok(NegRule {
                pattern: r.get(0)?,
                rule_code: r.get(1)?,
            })
        })?;
        rows.collect::<Result<Vec<_>, _>>()?
    };

    if rules.is_empty() {
        println!(r#"{{"status":"ok","retroactively_rejected":0,"rules_loaded":0}}"#);
        return Ok(());
    }

    let patterns: Vec<&str> = rules.iter().map(|r| r.pattern.as_str()).collect();
    let ac = AhoCorasick::builder()
        .ascii_case_insensitive(true)
        .build(&patterns)?;

    let candidates: Vec<KwRow> = {
        let mut stmt = conn.prepare(
            "SELECT keyword_id, keyword_display, state FROM keywords WHERE state IN ('DISCOVERED', 'MEDIUM_FIT')",
        )?;
        let rows = stmt.query_map([], |r| {
            Ok(KwRow {
                keyword_id: r.get(0)?,
                keyword_display: r.get(1)?,
                state: r.get(2)?,
            })
        })?;
        rows.collect::<Result<Vec<_>, _>>()?
    };

    let matches: Vec<(i64, String, String, String)> = candidates
        .par_iter()
        .filter_map(|kw| {
            ac.find(&kw.keyword_display).map(|m| {
                let rule = &rules[m.pattern().as_usize()];
                (
                    kw.keyword_id,
                    kw.state.clone(),
                    rule.pattern.clone(),
                    rule.rule_code.clone(),
                )
            })
        })
        .collect();

    let tx = conn.transaction()?;
    let now = "rust-recompute";
    for (kw_id, from_state, pattern, rule_code) in &matches {
        tx.execute(
            "UPDATE keywords SET state = 'REJECTED', rule_code = ?, updated_at = datetime('now') WHERE keyword_id = ?",
            params![rule_code, kw_id],
        )?;
        tx.execute(
            "UPDATE negative_rules SET hit_count = hit_count + 1 WHERE pattern = ?",
            params![pattern],
        )?;
        tx.execute(
            "INSERT INTO lineage_records(run_id, stage, keyword_id, from_state, to_state, evidence_ref, note, created_at)
             VALUES(?, 'rust_recompute_rules', ?, ?, 'REJECTED', ?, ?, datetime('now'))",
            params![now, kw_id, from_state, pattern, format!("Matched negative pattern '{pattern}'")],
        )?;
    }
    tx.commit()?;

    println!(
        "{}",
        serde_json::json!({
            "status": "ok",
            "rules_loaded": rules.len(),
            "candidates_scanned": candidates.len(),
            "retroactively_rejected": matches.len()
        })
    );
    Ok(())
}

fn collect_audit(db_path: &str) -> Result<AuditSummary, Box<dyn std::error::Error>> {
    let conn = open_db(db_path)?;

    let product_name: String = conn
        .query_row(
            "SELECT value FROM domain_meta WHERE key = 'product_name'",
            [],
            |r| r.get(0),
        )
        .unwrap_or_else(|_| "Product Domain Model".to_string());

    let total_keywords: i64 = conn.query_row("SELECT COUNT(*) FROM keywords", [], |r| r.get(0))?;
    let with_evidence: i64 = conn.query_row(
        "SELECT COUNT(*) FROM keywords
         WHERE source_type = 'seed'
            OR source_type LIKE 'csv_%'
            OR parent_keyword != ''
            OR last_snapshot_id IS NOT NULL",
        [],
        |r| r.get(0),
    )?;
    let orphan_keywords = total_keywords - with_evidence;

    let mut state_counts = HashMap::new();
    {
        let mut stmt = conn.prepare("SELECT state, COUNT(*) FROM keywords GROUP BY state")?;
        let mut rows = stmt.query([])?;
        while let Some(row) = rows.next()? {
            state_counts.insert(row.get::<_, String>(0)?, row.get::<_, i64>(1)?);
        }
    }

    let mut top_competitors = Vec::new();
    {
        let mut stmt = conn.prepare(
            "SELECT domain, COUNT(DISTINCT keyword_id) AS kc, COUNT(*) AS hc
             FROM serp_evidences WHERE is_competitor = 1 AND domain != ''
             GROUP BY domain ORDER BY kc DESC, hc DESC LIMIT 15",
        )?;
        let rows = stmt.query_map([], |r| {
            Ok(CompetitorStat {
                domain: r.get(0)?,
                kw_count: r.get(1)?,
                hit_count: r.get(2)?,
            })
        })?;
        for r in rows {
            top_competitors.push(r?);
        }
    }

    let mut top_rules = Vec::new();
    {
        let mut stmt = conn.prepare(
            "SELECT pattern, rule_code, hit_count FROM negative_rules ORDER BY hit_count DESC, rule_id ASC LIMIT 15",
        )?;
        let rows = stmt.query_map([], |r| {
            Ok(RuleStat {
                pattern: r.get(0)?,
                rule_code: r.get(1)?,
                hit_count: r.get(2)?,
            })
        })?;
        for r in rows {
            top_rules.push(r?);
        }
    }

    Ok(AuditSummary {
        product_name,
        total_keywords,
        with_evidence,
        orphan_keywords,
        state_counts,
        top_competitors,
        top_rules,
    })
}

fn serve_dashboard(db_path: &str, port: u16) -> Result<(), Box<dyn std::error::Error>> {
    let addr = format!("127.0.0.1:{port}");
    let listener = TcpListener::bind(&addr)?;
    println!("Domain Keyword Radar dashboard listening on http://{addr}");
    for stream in listener.incoming() {
        let Ok(mut stream) = stream else { continue };
        let mut buf = [0u8; 1024];
        let _ = stream.read(&mut buf);
        let audit = collect_audit(db_path)?;
        let body = format!(
            "<!doctype html><html><head><meta charset='utf-8'><title>{}</title>\
            <style>body{{font-family:system-ui,sans-serif;max-width:920px;margin:32px auto;padding:0 16px;background:#0f172a;color:#e2e8f0}}\
            .card{{background:#1e293b;border-radius:10px;padding:16px 20px;margin-bottom:16px}}\
            code{{background:#334155;padding:2px 6px;border-radius:4px}}</style></head><body>\
            <h1>{} — Domain Model</h1>\
            <div class='card'><b>Total Keywords:</b> {} | <b>With Evidence:</b> {} | <b>Orphans:</b> {}</div>\
            <div class='card'><h3>State Distribution</h3><pre>{}</pre></div>\
            <div class='card'><h3>Top Competitors</h3><pre>{}</pre></div>\
            <div class='card'><h3>Top Negative Rules</h3><pre>{}</pre></div>\
            </body></html>",
            audit.product_name,
            audit.product_name,
            audit.total_keywords,
            audit.with_evidence,
            audit.orphan_keywords,
            serde_json::to_string_pretty(&audit.state_counts)?,
            serde_json::to_string_pretty(&audit.top_competitors)?,
            serde_json::to_string_pretty(&audit.top_rules)?,
        );
        let resp = format!(
            "HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
            body.len(),
            body
        );
        let _ = stream.write_all(resp.as_bytes());
    }
    Ok(())
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let cli = Cli::parse();
    match cli.command {
        Commands::RecomputeRules { db } => recompute_rules(&db)?,
        Commands::AuditEvidence { db } => {
            let summary = collect_audit(&db)?;
            println!("{}", serde_json::to_string_pretty(&summary)?);
        }
        Commands::Serve { db, port } => serve_dashboard(&db, port)?,
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_aho_corasick_case_insensitive_rule_match() {
        let ac = AhoCorasick::builder()
            .ascii_case_insensitive(true)
            .build(["3d print", "autocad"])
            .unwrap();
        assert!(ac.find("Best 3D Print Generator").is_some());
        assert!(ac.find("image to 3d model ai").is_none());
    }
}
