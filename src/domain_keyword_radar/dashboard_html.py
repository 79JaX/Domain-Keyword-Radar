"""Self-contained interactive HTML frontend generator for Domain Keyword Radar."""

from __future__ import annotations

import html
import json
from collections import Counter, defaultdict
from typing import Any

from .pools import DomainPool


def _esc(val: Any) -> str:
    return html.escape(str(val if val is not None else ""))


def _fetch_keyword_evidences(pool: DomainPool) -> dict[int, list[dict[str, Any]]]:
    rows = pool.conn.execute(
        """
        SELECT keyword_id, result_type, position, domain, url, title, is_competitor, is_noise
        FROM serp_evidences
        ORDER BY is_competitor DESC, COALESCE(position, 999) ASC, evidence_id ASC
        """
    ).fetchall()
    grouped: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        grouped[int(r["keyword_id"])].append(dict(r))
    return grouped


def _build_ad_recommendations(
    keywords: list[dict[str, Any]], rules: list[dict[str, Any]]
) -> tuple[dict[str, list[dict[str, str]]], list[str]]:
    """Group high-fit commercial keywords into Ad Groups and build negative list."""
    ad_groups: dict[str, list[dict[str, str]]] = defaultdict(list)
    soft_c_noise = ("free", "no sign up", "reddit", "open source", "local")

    for kw in keywords:
        if kw["state"] not in {"HIGH_FIT", "MEDIUM_FIT"}:
            continue
        text = kw["keyword_display"]
        lower = text.lower()
        if any(tok in lower for tok in soft_c_noise):
            continue
        match_type = "Exact [ ]" if kw["state"] == "HIGH_FIT" and len(text.split()) <= 5 else 'Phrase " "'
        ad_groups[kw["scenario_id"]].append(
            {
                "keyword": text,
                "state": kw["state"],
                "match_type": match_type,
                "volume": "UNKNOWN" if kw["search_volume"] is None else str(kw["search_volume"]),
            }
        )

    negatives = [r["pattern"] for r in rules]
    for extra in ("free", "no sign up", "reddit", "crack", "tutorial"):
        if extra not in negatives:
            negatives.append(extra)
    return dict(ad_groups), negatives


def generate_html_dashboard(pool: DomainPool, out_path: str) -> str:
    """Render a standalone interactive HTML dashboard from the DomainPool."""
    product_name = pool.get_meta("product_name", "Product Domain Model")
    keywords = pool.list_keywords()
    runs = pool.list_runs()
    competitors = pool.get_competitor_summary()
    rules = pool.list_negative_rules()
    evidences_by_kw = _fetch_keyword_evidences(pool)

    total_kw = len(keywords)
    with_ev = sum(
        1
        for k in keywords
        if k["source_type"] == "seed"
        or str(k["source_type"]).startswith("csv_")
        or bool(k["parent_keyword"])
        or k["last_snapshot_id"] is not None
    )
    state_counts = Counter(k["state"] for k in keywords)
    ad_groups, negatives = _build_ad_recommendations(keywords, rules)
    latest_verdict = runs[0]["gate_verdict"] if runs else "PENDING"
    has_volume_data = any(k["search_volume"] is not None for k in keywords)

    kw_table_rows = []
    for k in keywords:
        kw_id = int(k["keyword_id"])
        evs = evidences_by_kw.get(kw_id, [])[:4]
        ev_parts = [
            f"<span class='tag'>{_esc(k['source_type'])}</span>"
        ]
        if k["parent_keyword"]:
            ev_parts.append(f"<div class='muted'>Parent: {_esc(k['parent_keyword'])}</div>")
        if k["last_snapshot_id"]:
            ev_parts.append(f"<div class='muted'>SERP Snapshot #{k['last_snapshot_id']}</div>")
        for ev in evs:
            badge = "comp" if ev["is_competitor"] else ("noise" if ev["is_noise"] else "org")
            label = ev["domain"] or ev["url"][:40]
            ev_parts.append(
                f"<div><span class='badge {badge}'>{_esc(label)}</span> "
                f"<a href='{_esc(ev['url'])}' target='_blank' rel='noopener'>{_esc(ev['title'][:48] or ev['url'][:48])}</a></div>"
            )
        vol = "UNKNOWN" if k["search_volume"] is None else str(k["search_volume"])
        cpc = "UNKNOWN" if k["cpc_micros"] is None else f"${k['cpc_micros']/1_000_000:.2f}"
        rule_html = f"<div class='muted'>{_esc(k['rule_code'])}</div>" if k["rule_code"] else ""
        kw_table_rows.append(
            f"<tr data-state='{_esc(k['state'])}' data-scenario='{_esc(k['scenario_id'])}'>"
            f"<td><strong>{_esc(k['keyword_display'])}</strong></td>"
            f"<td><code>{_esc(k['scenario_id'])}</code></td>"
            f"<td><span class='state state-{_esc(k['state'])}'>{_esc(k['state'])}</span>{rule_html}</td>"
            f"<td>{''.join(ev_parts)}</td>"
            f"<td>{vol} / {cpc}</td>"
            f"</tr>"
        )

    ad_group_cards = []
    for scenario_id, items in ad_groups.items():
        li_items = "".join(
            f"<li><code>{_esc(i['match_type'])}</code> <strong>{_esc(i['keyword'])}</strong> "
            f"<span class='muted'>({_esc(i['state'])}, Vol: {_esc(i['volume'])})</span></li>"
            for i in items[:15]
        )
        ad_group_cards.append(
            f"<div class='subcard'><h4>Ad Group: <code>{_esc(scenario_id)}</code> ({len(items)} 推荐词)</h4>"
            f"<ul>{li_items}</ul></div>"
        )

    run_rows = "".join(
        f"<tr><td><code>{_esc(r['run_id'])}</code></td><td>{_esc(r['gl'])}/{_esc(r['hl'])}</td>"
        f"<td>{r['api_calls']}</td><td>{r['discovered_count']}</td><td>{r['high_fit_count']}</td>"
        f"<td>{r['drift_count']}</td><td>{r['rejected_count']}</td>"
        f"<td><span class='tag'>{_esc(r['gate_verdict'])}</span></td></tr>"
        for r in runs
    )

    comp_rows = "".join(
        f"<tr><td><code>{_esc(c['domain'])}</code></td><td>{c['kw_count']}</td><td>{c['hit_count']}</td></tr>"
        for c in competitors[:15]
    )

    rule_rows = "".join(
        f"<tr><td><code>{_esc(r['pattern'])}</code></td><td><code>{_esc(r['rule_code'])}</code></td>"
        f"<td>{r['hit_count']}</td><td>{_esc(r['reason'])}</td></tr>"
        for r in rules
    )

    strategy_note = (
        "已检测到真实 Ads 搜索量数据，可优先按高搜索量 + HIGH_FIT 词放量。"
        if has_volume_data
        else "当前库内尚未导入 Google Ads 搜索量（所有词均为 UNKNOWN），建议按下方冷启动策略先用小预算跑出第一批 Search Terms。"
    )

    html_doc = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(product_name)} — Domain Keyword Radar</title>
<style>
  :root {{ --bg:#0b1120; --card:#111827; --sub:#1e293b; --text:#e2e8f0; --muted:#94a3b8; --accent:#38bdf8; --green:#22c55e; --red:#ef4444; --amber:#f59e0b; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif; background:var(--bg); color:var(--text); line-height:1.5; }}
  header {{ background:linear-gradient(135deg,#0f172a,#1e293b); padding:24px 32px; border-bottom:1px solid #334155; }}
  header h1 {{ margin:0 0 6px; font-size:22px; }}
  header p {{ margin:0; color:var(--muted); font-size:14px; }}
  main {{ max-width:1280px; margin:24px auto; padding:0 20px 60px; }}
  .kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(180px,1fr)); gap:14px; margin-bottom:20px; }}
  .kpi {{ background:var(--card); border:1px solid #1f2937; border-radius:12px; padding:16px; }}
  .kpi .label {{ color:var(--muted); font-size:12px; text-transform:uppercase; }}
  .kpi .val {{ font-size:24px; font-weight:700; margin-top:4px; color:var(--accent); }}
  .tabs {{ display:flex; gap:8px; flex-wrap:wrap; margin-bottom:18px; }}
  .tab {{ background:var(--sub); color:var(--text); border:1px solid #334155; border-radius:8px; padding:8px 14px; cursor:pointer; font-size:14px; }}
  .tab.active {{ background:var(--accent); color:#0b1120; font-weight:600; border-color:var(--accent); }}
  .panel {{ display:none; }}
  .panel.active {{ display:block; }}
  .card {{ background:var(--card); border:1px solid #1f2937; border-radius:12px; padding:20px; margin-bottom:18px; }}
  .subcard {{ background:var(--sub); border-radius:10px; padding:14px 16px; margin-bottom:12px; }}
  h2,h3,h4 {{ margin-top:0; }}
  table {{ width:100%; border-collapse:collapse; font-size:13px; }}
  th,td {{ text-align:left; padding:10px 8px; border-bottom:1px solid #1f2937; vertical-align:top; }}
  th {{ color:var(--muted); font-weight:600; }}
  code {{ background:#1e293b; padding:2px 6px; border-radius:4px; font-size:12px; color:#7dd3fc; }}
  a {{ color:#7dd3fc; text-decoration:none; }}
  a:hover {{ text-decoration:underline; }}
  .muted {{ color:var(--muted); font-size:12px; }}
  .tag,.badge,.state {{ display:inline-block; padding:2px 8px; border-radius:999px; font-size:11px; font-weight:600; }}
  .tag {{ background:#1e293b; color:#cbd5e1; }}
  .badge.comp {{ background:rgba(34,197,94,.18); color:#4ade80; }}
  .badge.noise {{ background:rgba(239,68,68,.18); color:#f87171; }}
  .badge.org {{ background:rgba(148,163,184,.15); color:#cbd5e1; }}
  .state-HIGH_FIT {{ background:rgba(34,197,94,.2); color:#4ade80; }}
  .state-MEDIUM_FIT {{ background:rgba(56,189,248,.2); color:#38bdf8; }}
  .state-DISCOVERED {{ background:rgba(148,163,184,.2); color:#cbd5e1; }}
  .state-DRIFT_RISK {{ background:rgba(245,158,11,.2); color:#fbbf24; }}
  .state-REJECTED {{ background:rgba(239,68,68,.2); color:#f87171; }}
  .filters {{ display:flex; gap:10px; flex-wrap:wrap; margin-bottom:12px; }}
  input,select,textarea {{ background:var(--sub); color:var(--text); border:1px solid #334155; border-radius:8px; padding:8px 10px; font-size:13px; }}
  textarea {{ width:100%; min-height:90px; font-family:monospace; }}
</style>
</head>
<body>
<header>
  <h1>{_esc(product_name)} — Domain Keyword Radar</h1>
  <p>产品领域模型 · 真实 Google 检索证据链 · 实际投放推荐与 Google Ads 策略</p>
</header>
<main>
  <section class="kpis">
    <div class="kpi"><div class="label">总关键词</div><div class="val">{total_kw}</div></div>
    <div class="kpi"><div class="label">HIGH_FIT (真竞品验证)</div><div class="val">{state_counts.get('HIGH_FIT', 0)}</div></div>
    <div class="kpi"><div class="label">证据完整率</div><div class="val">{with_ev}/{total_kw}</div></div>
    <div class="kpi"><div class="label">已拦截噪音词</div><div class="val">{state_counts.get('REJECTED', 0)}</div></div>
    <div class="kpi"><div class="label">最新门控结论</div><div class="val" style="font-size:16px">{_esc(latest_verdict)}</div></div>
  </section>

  <div class="tabs">
    <button class="tab active" onclick="showTab('kw', this)">1. 关键词与证据链</button>
    <button class="tab" onclick="showTab('model', this)">2. 领域模型与迭代台账</button>
    <button class="tab" onclick="showTab('ads', this)">3. 实际投放推荐</button>
    <button class="tab" onclick="showTab('strategy', this)">4. Google 投放策略</button>
  </div>

  <section id="tab-kw" class="panel active card">
    <h3>关键词池与 SERP 证据链</h3>
    <div class="filters">
      <input id="qFilter" placeholder="搜索关键词..." oninput="filterRows()">
      <select id="sFilter" onchange="filterRows()">
        <option value="">全部状态</option>
        <option value="HIGH_FIT">HIGH_FIT</option>
        <option value="MEDIUM_FIT">MEDIUM_FIT</option>
        <option value="DISCOVERED">DISCOVERED</option>
        <option value="DRIFT_RISK">DRIFT_RISK</option>
        <option value="REJECTED">REJECTED</option>
      </select>
    </div>
    <table id="kwTable">
      <thead><tr><th>关键词</th><th>场景</th><th>状态</th><th>证据来源 &amp; 竞品 SERP</th><th>月搜索量 / CPC</th></tr></thead>
      <tbody>{''.join(kw_table_rows)}</tbody>
    </table>
  </section>

  <section id="tab-model" class="panel">
    <div class="card">
      <h3>迭代台账 (Iteration Ledger)</h3>
      <table><thead><tr><th>Run ID</th><th>市场</th><th>API 调用</th><th>新发现</th><th>HIGH_FIT</th><th>跑偏</th><th>拦截</th><th>门控</th></tr></thead>
      <tbody>{run_rows}</tbody></table>
    </div>
    <div class="card">
      <h3>同赛道竞品 SERP 占领榜</h3>
      <table><thead><tr><th>竞品域名</th><th>覆盖关键词数</th><th>SERP 命中次数</th></tr></thead>
      <tbody>{comp_rows or '<tr><td colspan="3" class="muted">暂无竞品命中记录</td></tr>'}</tbody></table>
    </div>
    <div class="card">
      <h3>否定边界规则池 (Fail-Closed Negative Rules)</h3>
      <table><thead><tr><th>词根模式</th><th>规则代码</th><th>命中次数</th><th>原因</th></tr></thead>
      <tbody>{rule_rows}</tbody></table>
    </div>
  </section>

  <section id="tab-ads" class="panel">
    <div class="card">
      <h3>推荐广告组拆分（已自动过滤 free / no sign up 等白嫖词）</h3>
      {''.join(ad_group_cards) or '<p class="muted">暂无可推荐的 HIGH_FIT / MEDIUM_FIT 词，请先运行 expand。</p>'}
    </div>
    <div class="card">
      <h3>Google Ads 首批否定关键词（可直接复制导入）</h3>
      <textarea readonly>{_esc(chr(10).join(negatives))}</textarea>
    </div>
  </section>

  <section id="tab-strategy" class="panel card">
    <h3>Google Ads 分阶段投放策略</h3>
    <p><strong>当前数据状态：</strong>{_esc(strategy_note)}</p>
    <div class="subcard">
      <h4>Phase 1：冷启动小预算验证（第 1–14 天）</h4>
      <ul>
        <li><strong>匹配方式</strong>：仅用 <code>[Exact 完全匹配]</code> 和 <code>"Phrase 词组匹配"</code>，严禁开启 Broad Match（广泛匹配）。</li>
        <li><strong>出价策略</strong>：采用 <em>Maximize Clicks（尽可能争取更多点击次数）+ 设置 CPC 上限</em>，先用小预算稳定拿到点击与 Search Terms 数据。</li>
        <li><strong>必做动作</strong>：提前导入左侧「否定关键词清单」，避免积分/订阅制产品被免费党、3D 打印或 CAD 用户吃掉预算。</li>
      </ul>
    </div>
    <div class="subcard">
      <h4>Phase 2：Search Terms 回流与领域模型自迭代（第 14 天起）</h4>
      <ul>
        <li>从 Google Ads 后台导出 <strong>Search Terms 报告 CSV</strong> 与 <strong>Keyword Planner 数据</strong>。</li>
        <li>运行 <code>domain-radar ingest-csv</code> 回流库内，把真实有曝光但跑偏的词用 <code>add-rule</code> 沉淀进否定规则池，把高 CTR / 有微转化的词喂回下一轮 <code>expand</code>。</li>
      </ul>
    </div>
    <div class="subcard">
      <h4>Phase 3：扩量与多国家复制（US → DE / JP / UK）</h4>
      <ul>
        <li>仅对达到 <code>PROMOTE_AND_SCALE</code> 门控的广告组提高预算，并切换至 <em>Maximize Conversions（尽可能提高转化次数）</em>。</li>
        <li>按地区语言重新运行 <code>expand --gl de --hl de</code> / <code>--gl jp --hl ja</code>，独立建组投放本地化落地页。</li>
      </ul>
    </div>
  </section>
</main>
<script>
function showTab(id, btn) {{
  document.querySelectorAll('.panel').forEach(p => p.classList.remove('active'));
  document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
  document.getElementById('tab-' + id).classList.add('active');
  btn.classList.add('active');
}}
function filterRows() {{
  const q = document.getElementById('qFilter').value.toLowerCase();
  const s = document.getElementById('sFilter').value;
  document.querySelectorAll('#kwTable tbody tr').forEach(tr => {{
    const text = tr.innerText.toLowerCase();
    const state = tr.getAttribute('data-state');
    const ok = (!q || text.includes(q)) && (!s || state === s);
    tr.style.display = ok ? '' : 'none';
  }});
}}
</script>
</body>
</html>
"""
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html_doc)
    return out_path
