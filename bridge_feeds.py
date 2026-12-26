#!/usr/bin/env python3
"""Generate local Atom feeds for first-party AI sources that lack native RSS:
- DeepSeek official news: api-docs.deepseek.com sitemap /news/newsYYMMDD/
- Anthropic official news: anthropic.com sitemap /news/<slug>
- MiniMax official news/blog: minimax.cn sitemap /news/ + /blog/
- Zhipu GLM release notes: docs.z.ai/release-notes/new-released.md
- HuggingFace new weights: deepseek-ai / zai-org / MiniMaxAI (sorted by createdAt)
"""
import gzip
import html
import json
import os
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.request import Request, urlopen

HOME = Path(os.environ.get("AI_RSS_MAILER_HOME", Path.home() / ".local/share/ai-rss-mailer"))
BRIDGE_DIR = HOME / "bridge"
UA = "Mozilla/5.0 (compatible; ai-rss-mailer/1.0)"
CST = timezone(timedelta(hours=8))
A = "{http://www.w3.org/2005/Atom}"


def fetch(url):
    req = Request(url, headers={"User-Agent": UA, "Accept-Encoding": "gzip"})
    with urlopen(req, timeout=25) as resp:
        raw = resp.read()
        if (resp.headers.get("Content-Encoding") or "").lower() == "gzip":
            raw = gzip.decompress(raw)
        return raw.decode("utf-8", "ignore")


def load_json(name, bridge_dir=None):
    bdir = Path(bridge_dir) if bridge_dir is not None else BRIDGE_DIR
    try:
        return json.loads((bdir / name).read_text("utf-8"))
    except Exception:
        return {}


def save_json(name, obj, bridge_dir=None):
    bdir = Path(bridge_dir) if bridge_dir is not None else BRIDGE_DIR
    bdir.mkdir(parents=True, exist_ok=True)
    (bdir / name).write_text(json.dumps(obj, ensure_ascii=False), "utf-8")


def parse_iso(s):
    s = s.strip()
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(CST)
    except ValueError:
        try:
            return datetime.fromisoformat(s[:19]).replace(tzinfo=timezone.utc).astimezone(CST)
        except ValueError:
            return None


def write_atom(path, title, feed_id, entries):
    """entries: list of (datetime, url, title, summary, id)"""
    ET.register_namespace("", "http://www.w3.org/2005/Atom")
    feed = ET.Element(f"{A}feed")
    ET.SubElement(feed, f"{A}title").text = title
    ET.SubElement(feed, f"{A}id").text = feed_id
    ET.SubElement(feed, f"{A}updated").text = entries[0][0].isoformat() if entries else datetime.now(CST).isoformat()
    for dt, url, ttl, summary, eid in entries:
        e = ET.SubElement(feed, f"{A}entry")
        ET.SubElement(e, f"{A}title").text = ttl
        ET.SubElement(e, f"{A}id").text = eid
        link = ET.SubElement(e, f"{A}link")
        link.set("href", url)
        ET.SubElement(e, f"{A}updated").text = dt.isoformat()
        if summary:
            ET.SubElement(e, f"{A}summary").text = summary
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(ET.tostring(feed, encoding="utf-8", xml_declaration=True))


def deepseek_news(bridge_dir=None):
    bdir = Path(bridge_dir) if bridge_dir is not None else BRIDGE_DIR
    cache = load_json("deepseek-cache.json", bdir)
    sm = fetch("https://api-docs.deepseek.com/sitemap.xml")
    locs = re.findall(r"<loc>\s*(https://api-docs\.deepseek\.com/news/news(\d{6})/?)\s*</loc>", sm)
    entries = []
    for url, stamp in locs:
        url = url if url.endswith("/") else url + "/"
        meta = cache.get(url)
        if not meta:
            try:
                page = fetch(url)
            except Exception:
                continue
            h1 = re.search(r"<h1[^>]*>(.*?)</h1>", page, re.S)
            title = html.unescape(re.sub(r"<[^>]+>", "", h1.group(1))).strip() if h1 else ""
            meta = {"title": title or f"DeepSeek News {stamp}"}
            cache[url] = meta
        try:
            dt = datetime(2000 + int(stamp[:2]), int(stamp[2:4]), int(stamp[4:6]), tzinfo=CST)
        except ValueError:
            continue
        entries.append((dt, url, meta["title"], "", url))
    entries.sort(reverse=True)
    write_atom(bdir / "deepseek-news.atom", "DeepSeek 官方新闻", "https://api-docs.deepseek.com/news/", entries[:40])
    save_json("deepseek-cache.json", cache, bdir)
    return len(entries)


def anthropic_news(bridge_dir=None):
    bdir = Path(bridge_dir) if bridge_dir is not None else BRIDGE_DIR
    cache = load_json("anthropic-cache.json", bdir)
    sm = fetch("https://www.anthropic.com/sitemap.xml")
    pairs = re.findall(r"<loc>\s*(https://www\.anthropic\.com/news/[a-z0-9-]+)\s*</loc>\s*<lastmod>\s*([^<]+?)\s*</lastmod>", sm)
    rows = []
    for url, lm in pairs:
        dt = parse_iso(lm)
        if dt:
            rows.append((dt, url))
    rows.sort(reverse=True)
    rows = rows[:60]
    entries = []
    for dt, url in rows:
        slug = url.rsplit("/", 1)[-1]
        meta = cache.get(url)
        if not meta:
            try:
                page = fetch(url)
                m = re.search(r'<meta property="og:title" content="([^"]+)"', page)
                title = html.unescape(m.group(1)).strip() if m else ""
                if not title:
                    m = re.search(r"<title>([^<]+)</title>", page)
                    title = html.unescape(m.group(1)).strip().replace(" \\ Anthropic", "") if m else slug
                meta = {"title": title}
                cache[url] = meta
            except Exception:
                meta = {"title": slug.replace("-", " ").title()}
        entries.append((dt, url, meta["title"], "", url))
    write_atom(bdir / "anthropic-news.atom", "Anthropic 官方新闻（Claude）", "https://www.anthropic.com/news", entries)
    save_json("anthropic-cache.json", cache, bdir)
    return len(entries)


def minimax_news(bridge_dir=None):
    bdir = Path(bridge_dir) if bridge_dir is not None else BRIDGE_DIR
    cache = load_json("minimax-cache.json", bdir)
    sm = fetch("https://www.minimax.cn/sitemap.xml")
    pairs = re.findall(r"<loc>\s*(https://www\.minimax\.cn/(?:news|blog)/[^\s<]+)\s*</loc>\s*<lastmod>\s*([^<]+?)\s*</lastmod>", sm)
    rows = []
    for url, lm in pairs:
        if url.rstrip("/").endswith(("/news", "/blog")):
            continue
        dt = parse_iso(lm)
        if dt:
            rows.append((dt, url))
    rows.sort(reverse=True)
    rows = rows[:60]
    entries = []
    for dt, url in rows:
        meta = cache.get(url)
        if not meta:
            try:
                page = fetch(url)
                m = re.search(r'<meta property="og:title" content="([^"]+)"', page)
                title = html.unescape(m.group(1)).strip() if m else ""
                title = re.sub(r"\s*-\s*MiniMax(\s+(News|Research|Blog))?\s*$", "", title).strip()
                if not title:
                    m = re.search(r"<title>([^<]+)</title>", page)
                    title = html.unescape(m.group(1)).split(" - ")[0].strip() if m else url.rsplit("/", 1)[-1]
                meta = {"title": title}
                cache[url] = meta
            except Exception:
                meta = {"title": url.rsplit("/", 1)[-1]}
        entries.append((dt, url, meta["title"], "", url))
    write_atom(bdir / "minimax-news.atom", "MiniMax 官方新闻", "https://www.minimax.cn/news", entries)
    save_json("minimax-cache.json", cache, bdir)
    return len(entries)


def glm_releases(bridge_dir=None):
    bdir = Path(bridge_dir) if bridge_dir is not None else BRIDGE_DIR
    md = fetch("https://docs.z.ai/release-notes/new-released.md")
    page_url = "https://docs.z.ai/release-notes/new-released"
    lines = md.splitlines()
    entries = []
    i = 0
    while i < len(lines):
        m = re.match(r"^\*\*(\d{4}-\d{2}-\d{2})\*\*\s*$", lines[i].strip())
        if not m:
            i += 1
            continue
        dt = datetime.fromisoformat(m.group(1)).replace(tzinfo=CST)
        j = i + 1
        while j < len(lines) and not lines[j].strip():
            j += 1
        name = lines[j].strip() if j < len(lines) else ""
        j += 1
        bullets = []
        while j < len(lines) and not re.match(r"^\*\*\d{4}-\d{2}-\d{2}\*\*\s*$", lines[j].strip()):
            t = lines[j].strip()
            if t.startswith("*") or t.startswith("-"):
                t = t.lstrip("*- ").strip()
                t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t).replace("\\*", "").strip()
                if t and not t.startswith("This documentation"):
                    bullets.append(t)
            j += 1
        summary = " ".join(bullets)[:400]
        eid = f"{page_url}#{m.group(1)}-{re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')}"
        entries.append((dt, page_url, f"{name}（{m.group(1)} 发布）", summary, eid))
        i = j
    entries.sort(reverse=True)
    write_atom(bdir / "glm-releases.atom", "智谱 GLM 更新日志", "https://docs.z.ai/release-notes/new-released", entries[:30])
    return len(entries)


def hf_author(author, label, fname, bridge_dir=None):
    bdir = Path(bridge_dir) if bridge_dir is not None else BRIDGE_DIR
    url = f"https://huggingface.co/api/models?author={author}&sort=createdAt&direction=-1&limit=20"
    models = json.loads(fetch(url))
    entries = []
    for mo in models if isinstance(models, list) else []:
        mid = mo.get("id") or ""
        created = (mo.get("createdAt") or "")[:10]
        if not mid or not created:
            continue
        dt = parse_iso(created + "T00:00:00Z")
        if not dt:
            continue
        model_url = f"https://huggingface.co/{mid}"
        entries.append((dt, model_url, f"【{label}】新权重上架：{mid.split('/')[-1]}", f"{mid}（{created}）", model_url))
    entries.sort(reverse=True)
    write_atom(bdir / fname, f"{label} HuggingFace 新权重", f"https://huggingface.co/{author}", entries[:30])
    return len(entries)


def run_all(bridge_dir=None):
    tasks = {
        "deepseek": lambda: deepseek_news(bridge_dir),
        "anthropic": lambda: anthropic_news(bridge_dir),
        "minimax": lambda: minimax_news(bridge_dir),
        "glm": lambda: glm_releases(bridge_dir),
        "hf_deepseek": lambda: hf_author("deepseek-ai", "DeepSeek", "hf-deepseek.atom", bridge_dir),
        "hf_glm": lambda: hf_author("zai-org", "智谱 GLM", "hf-glm.atom", bridge_dir),
        "hf_minimax": lambda: hf_author("MiniMaxAI", "MiniMax", "hf-minimax.atom", bridge_dir),
    }
    out = {}
    for name, fn in tasks.items():
        try:
            out[name] = fn()
        except Exception as exc:
            out[name] = f"ERR: {exc}"
    return out


if __name__ == "__main__":
    print("bridge:", run_all())
