"""Product document & Feishu docx ingestion for Domain Keyword Radar.

Supports:
  - Feishu/Lark docx URLs or tokens (via `lark-cli docs +fetch`)
  - Public product intro/landing page URLs (`http://` / `https://`)
  - Local .md, .txt, and .docx files (stdlib zipfile + XML parsing)
  - Optional OpenAI/DeepSeek-compatible LLM decomposition into a Domain Playbook
  - Deterministic heuristic fallback when no LLM key is provided
"""

from __future__ import annotations

import html
import json
import os
import re
import shutil
import ssl
import subprocess
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from typing import Any


FEISHU_URL_RE = re.compile(r"(feishu\.cn|larksuite\.com)/(docx|docs|wiki)/", re.I)


def is_feishu_doc_ref(source: str) -> bool:
    """Return True if source looks like a Feishu/Lark document URL or bare token."""
    s = source.strip()
    if FEISHU_URL_RE.search(s):
        return True
    return not os.path.exists(s) and bool(re.fullmatch(r"[A-Za-z0-9]{20,40}", s))


def html_to_text(raw_html: str) -> str:
    """Convert HTML content into clean structured text (stripping script/style/nav)."""
    cleaned = re.sub(
        r"<(script|style|noscript|svg)[^>]*>.*?</\1>",
        " ",
        raw_html,
        flags=re.I | re.S,
    )
    text = re.sub(r"<(h[1-6]|p|li|tr|blockquote|section|div)[^>]*>", "\n", cleaned, flags=re.I)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    lines = [" ".join(line.split()) for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def is_http_url(source: str) -> bool:
    """Return True if source is an HTTP/HTTPS web page URL (non-Feishu)."""
    s = source.strip().lower()
    return (s.startswith("http://") or s.startswith("https://")) and not is_feishu_doc_ref(source)


def fetch_web_page(url: str, timeout: int = 20) -> tuple[str, str]:
    """Fetch a public product intro/landing page and extract title + clean text."""
    ua = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Safari/537.36"
    )
    req = urllib.request.Request(
        url.strip(),
        headers={"User-Agent": ua, "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw_html = resp.read().decode("utf-8", errors="replace")
    except (urllib.error.URLError, TimeoutError):
        if shutil.which("curl"):
            cmd = ["curl", "-sSL", "--retry", "2", "--max-time", str(max(timeout, 30)), "-A", ua]
            if os.name == "nt":
                cmd.append("--ssl-no-revoke")
            cmd.append(url.strip())
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=True,
            )
            raw_html = proc.stdout
        else:
            raise
    title_match = re.search(r"<title[^>]*>(.*?)</title>", raw_html, flags=re.I | re.S)
    title = html.unescape(title_match.group(1)).strip() if title_match else url.strip()
    meta_match = re.search(
        r'<meta[^>]+name=["\']description["\'][^>]+content=["\'](.*?)["\']',
        raw_html,
        flags=re.I | re.S,
    )
    meta_desc = html.unescape(meta_match.group(1)).strip() if meta_match else ""
    body_text = html_to_text(raw_html)
    full_text = f"{meta_desc}\n\n{body_text}".strip() if meta_desc else body_text
    return title, full_text


def fetch_feishu_doc(doc_ref: str) -> tuple[str, str]:
    """Fetch Feishu document title and text via installed `lark-cli`."""
    lark_bin = shutil.which("lark-cli") or shutil.which("lark-cli.cmd")
    if not lark_bin:
        raise RuntimeError(
            "lark-cli not found in PATH. Install @larksuite/cli and sign in first."
        )
    proc = subprocess.run(
        [lark_bin, "docs", "+fetch", "--doc", doc_ref.strip()],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"lark-cli failed: {proc.stderr.strip() or proc.stdout.strip()}")
    payload = json.loads(proc.stdout)
    if not payload.get("ok"):
        raise RuntimeError(f"lark-cli returned error: {payload}")
    raw_html = payload.get("data", {}).get("document", {}).get("content", "")
    title_match = re.search(r"<title>(.*?)</title>", raw_html, flags=re.I | re.S)
    title = html.unescape(title_match.group(1)).strip() if title_match else "Feishu Product Doc"
    return title, html_to_text(raw_html)


def read_docx_text(path: str) -> str:
    """Extract paragraph text from a .docx file using stdlib zipfile + XML."""
    with zipfile.ZipFile(path) as zf:
        xml_bytes = zf.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    paragraphs: list[str] = []
    for p in root.iter():
        if p.tag.endswith("}p"):
            runs = [t.text for t in p.iter() if t.tag.endswith("}t") and t.text]
            line = "".join(runs).strip()
            if line:
                paragraphs.append(line)
    return "\n".join(paragraphs)


def load_product_document(source: str) -> tuple[str, str]:
    """Load product title and plain text from Feishu URL, web page URL, or local file."""
    if is_feishu_doc_ref(source):
        return fetch_feishu_doc(source)
    if is_http_url(source):
        return fetch_web_page(source)

    if not os.path.exists(source):
        raise FileNotFoundError(f"Product document not found: {source}")

    ext = os.path.splitext(source)[1].lower()
    title = os.path.splitext(os.path.basename(source))[0]
    if ext == ".docx":
        return title, read_docx_text(source)
    if ext in {".md", ".markdown", ".txt"}:
        with open(source, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("# "):
                title = stripped[2:].strip()
                break
        return title, text
    raise ValueError(f"Unsupported local file format '{ext}'. Use .md, .txt, .docx, or a Feishu URL.")


def decompose_doc_with_llm(
    title: str,
    doc_text: str,
    api_key: str,
    base_url: str = "https://api.deepseek.com/v1",
    model: str = "deepseek-chat",
    gl: str = "us",
    hl: str = "en",
    prior_d: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Use Domain Model D + LLM prior to build Knowledge System (KS) and 2-4 word seeds."""
    system_prompt = (
        "You are a Product Domain Modeling & Knowledge System (KS) Architect. "
        "Given a product document and optional prior Domain Model D (A=private boundaries, "
        "R=market-measured residuals), build a Layer-0 Knowledge Card first: "
        "(1) what_it_is, (2) what_it_is_not (CRITICAL: exclude cheap consumer tools, laser distance "
        "meters/tapes, free mobile apps, 3D printing small-object scanners, drones/total stations), "
        "(3) industry terminology mapping (translate casual phrases into real B2B buyer queries grounded "
        "in the product's core category, e.g. 'handheld lidar scanner', 'indoor lidar scanner', 'floor plan lidar scanner'). "
        "NEVER generate bare generic software/mechanical-engineering seeds (like 'scan to cad' or 'floor plan draft' "
        "without 'lidar'/'scanner'/'as-built') that collide with SolidWorks/CNC reverse-engineering or free CAD apps. "
        "NEVER turn secondary features (like a 60m laser measurer) into standalone seeds that collide "
        "with $30 hardware tools. NEVER use internal brand names in seeds. Keep 2-to-4-word seeds, "
        "AT MOST 5-6 scenarios x 2-3 seeds (<= 18 seeds total). "
        "Return ONLY valid JSON with keys: "
        "product_name, gl, hl, scenarios (JSON object mapping scenario_id -> list of 2-3 seed strings), "
        "include_terms (list), exclude_terms (list: MUST include consumer/free/app/reverse-engineering modifiers derived from what_it_is_not), competitor_domains (list: include direct & category competitors), noise_domains (list), "
        "gate1_veto_titles (list of 6-10 short 2-3 word lowercase generic SERP title phrases proving an off-category product, derived from what_it_is_not; avoid overly specific specs like '60m'), "
        "competitor_relevance_terms (list of 5-8 concise lowercase category tokens like 'lidar', '3d scanner', 'floor plan', 'reality capture' that a multi-product competitor's SERP title/snippet must contain to count as a same-category match), "
        "target_markets (list of 6-8 objects {gl, hl, country_name, seeds} covering US, GB, DE, SG, CA, AU, FR, JP with localized 2-3 word seeds), "
        "domain_d (object with A_private_boundaries: {product_boundaries: list, what_it_is: str, "
        "what_it_is_not: list, terminology_map: dict}, knowledge_system: {core_device_terms: list, buyer_personas: list})."
    )
    d_block = (
        f"\nPrior Domain Model D (must respect A boundaries and R residuals):\n"
        f"{json.dumps(prior_d, ensure_ascii=False)}\n"
        if prior_d
        else ""
    )
    user_prompt = (
        f"Target market: gl={gl}, hl={hl}\n"
        f"Document title: {title}\n"
        f"{d_block}\n"
        f"Document content (truncated to 12000 chars):\n{doc_text[:12000]}"
    )
    payload = json.dumps(
        {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.2,
            "max_tokens": 8192,
        }
    ).encode("utf-8")
    endpoint = base_url.rstrip("/") + "/chat/completions"
    req = urllib.request.Request(
        endpoint,
        data=payload,
        headers={
            "Authorization": f"Bearer {api_key.strip()}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"LLM HTTP {exc.code} at {endpoint} (model={model}): {body}") from exc
        msg = data["choices"][0]["message"]
        content = (msg.get("content") or "").strip()
        if not content:
            if attempt == 0:
                continue
            raise RuntimeError(
                f"LLM returned empty content (reasoning_len={len(msg.get('reasoning_content') or '')})"
            )
        content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content, flags=re.S)
        start = content.find("{")
        end = content.rfind("}")
        if start != -1 and end > start:
            content = content[start : end + 1]
        try:
            return json.loads(content)
        except json.JSONDecodeError:
            if attempt == 0:
                continue
            raise
    raise RuntimeError("LLM decomposition failed after 2 attempts")


def build_heuristic_playbook(
    title: str, doc_text: str, gl: str = "us", hl: str = "en"
) -> dict[str, Any]:
    """Deterministic zero-LLM fallback that builds an initial Domain Playbook from doc signals."""
    lower = doc_text.lower()
    scenarios: dict[str, list[str]] = {}
    include_terms: list[str] = []
    exclude_terms = [
        "crack",
        "keygen",
        "without login",
        "free download",
        "wallpaper",
        "tattoo",
    ]
    competitor_domains: list[str] = []

    if any(k in lower for k in ("image to 3d", "text to 3d", "glb", "usdz", "pbr")):
        scenarios["core_ai_3d"] = [
            "image to 3d model ai",
            "text to 3d model generator",
            "ai 3d model generator pbr",
        ]
        if "usdz" in lower or "ar" in lower:
            scenarios["ecommerce_ar"] = [
                "product photo to 3d model",
                "image to usdz converter ai",
            ]
        if "topology" in lower or "game" in lower:
            scenarios["game_assets"] = [
                "ai 3d game asset generator",
                "ai 3d model smart topology",
            ]
        if "hugging face" in lower or "viewer" in lower:
            scenarios["web_viewer"] = [
                "online glb usdz viewer wireframe",
                "hugging face 3d model viewer",
            ]
        include_terms = ["3d", "glb", "usdz", "pbr", "mesh", "topology", "model", "viewer"]
        exclude_terms.extend(["3d print", "stl file", "autocad", "revit", "solidworks"])
        competitor_domains = ["meshy.ai", "tripo3d.ai", "hyper3d.ai", "sloyd.ai", "kaedim3d.com"]
    elif any(k in lower for k in ("point cloud", "lidar", "slam", "laser scanner", "点云")):
        scenarios["reality_capture"] = [
            "handheld lidar scanner",
            "point cloud to 3d model software",
            "scan to bim software",
        ]
        include_terms = ["lidar", "slam", "point cloud", "scanner", "3d", "bim", "cad"]
        exclude_terms.extend(["barcode scanner", "document scanner", "pdf scanner"])
        competitor_domains = ["leica-geosystems.com", "faro.com", "navvis.com", "matterport.com"]
    else:
        # Generic fallback: extract top multi-word ASCII phrases or title terms
        clean_title = re.sub(r"[^A-Za-z0-9\s-]", " ", title).strip()
        seed = " ".join(clean_title.split()[:5]) or "3d software"
        scenarios["general"] = [seed]
        include_terms = [w.lower() for w in seed.split() if len(w) > 2]

    return {
        "product_name": title,
        "gl": gl,
        "hl": hl,
        "scenarios": scenarios,
        "include_terms": include_terms,
        "exclude_terms": exclude_terms,
        "competitor_domains": competitor_domains,
        "noise_domains": ["pinterest.com", "canva.com"],
        "domain_architecture": {
            "positioning": "Browser-based AI 3D Asset Generation & Web Inspection Workspace",
            "capabilities": [
                {"name": "Image to 3D & Text to 3D", "pain_point": "手工建模门槛高、周期长", "deliverable": "带 PBR 贴图或白模的 3D 资产"},
                {"name": "High Detail & Smart Topology", "pain_point": "面数不可控、引擎直接导入卡顿", "deliverable": "低模拓扑 / 高细节双模式"},
                {"name": "Native GLB & USDZ Export", "pain_point": "格式转换繁琐、AR 不兼容", "deliverable": "GLB 2.0 / Apple AR USDZ"},
                {"name": "Zero-Install Web 3D Viewer & HF Sync", "pain_point": "本地软件重、HF 仓库预览割裂", "deliverable": "4 视图浏览器检视 + HF 双向互传"},
            ],
            "personas": [
                {"role": "Game & Indie Developers", "focus": "道具/武器/角色原型、Smart Topology、GLB"},
                {"role": "E-Commerce & Marketing", "focus": "商品图转 3D、PBR 贴图、Web/AR USDZ 展示"},
                {"role": "Concept & Industrial Designers", "focus": "2D 草图转可旋转 3D 白模快速评审"},
                {"role": "AI & Open-Source Builders", "focus": "Hugging Face 3D 模型在线预览与双向同步"},
            ],
            "intent_layers": [
                {"layer": "L1 · Transactional (强购买/找工具)", "examples": "image to 3d model ai, ai 3d game asset generator, image to usdz converter ai"},
                {"layer": "L2 · Workflow / Format (格式与管线)", "examples": "2d image to 3d glb, online glb usdz viewer, ai 3d model smart topology"},
                {"layer": "L3 · Comparison (竞品对比)", "examples": "meshy alternative, tripo ai 3d price, rodin 3d"},
                {"layer": "L4 · Noise Boundary (严格切掉)", "examples": "3d print, stl, autocad, solidworks, free no sign up"},
            ],
        },
    }
