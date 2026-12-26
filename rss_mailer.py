#!/usr/bin/env python3
"""Event-driven AI first-party RSS/Atom -> SMTP mailer (zero external dependencies)."""

import argparse
import gzip
import hashlib
import html
import json
import os
import re
import smtplib
import ssl
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from email.message import EmailMessage
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

APP_DIR = Path(os.environ.get("AI_RSS_MAILER_HOME", Path.home() / ".local/share/ai-rss-mailer"))
STATE_FILE = APP_DIR / "seen.json"
PENDING_FILE = APP_DIR / "pending.json"
CACHE_FILE = APP_DIR / "http_cache.json"
SCHEDULE_FILE = APP_DIR / "last_checked.json"
LOG_FILE = APP_DIR / "mailer.log"
OPML_FILE = Path(os.environ.get("AI_RSS_MAILER_OPML", Path(__file__).resolve().with_name("feeds.opml")))

UA = "Mozilla/5.0 (compatible; ai-rss-mailer/1.0)"
ATOM = "{http://www.w3.org/2005/Atom}"
MAX_PER_MAIL = int(os.environ.get("MAX_PER_MAIL", "40"))
MAX_PENDING = 500
MAX_AGE_DAYS = float(os.environ.get("MAX_AGE_DAYS", "3"))
FETCH_TIMEOUT = 25
DEFAULT_INTERVAL = 300
PRIORITY_KEYWORDS = [
    kw.strip().lower()
    for kw in os.environ.get("PRIORITY_KEYWORDS", "deepseek").split(",")
    if kw.strip()
]


def log(msg):
    APP_DIR.mkdir(parents=True, exist_ok=True)
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line)
    try:
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def load_json(path, default):
    try:
        return json.loads(path.read_text("utf-8"))
    except Exception:
        return default


def save_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False), "utf-8")
    tmp.replace(path)


def load_seen():
    data = load_json(STATE_FILE, [])
    return set(data) if isinstance(data, list) else set()


def save_seen(seen):
    save_json(STATE_FILE, sorted(seen)[-50000:])


def load_pending():
    data = load_json(PENDING_FILE, [])
    return [it for it in data if isinstance(it, dict)] if isinstance(data, list) else []


def save_pending(items):
    save_json(PENDING_FILE, items[:MAX_PENDING])


def resolve_feed_url(url, app_dir=None):
    """Expand portable bridge:// URIs or ${AI_RSS_MAILER_HOME} placeholders."""
    base = Path(app_dir) if app_dir is not None else APP_DIR
    if url.startswith("bridge://"):
        rel = url[len("bridge://"):].lstrip("/")
        return (base / "bridge" / rel).resolve().as_uri()
    if "${AI_RSS_MAILER_HOME}" in url:
        return url.replace("${AI_RSS_MAILER_HOME}", str(base.resolve()))
    return url


def parse_opml(opml_path=None, app_dir=None):
    tree = ET.parse(opml_path or OPML_FILE)
    feeds = []
    for outline in tree.iter("outline"):
        url = outline.get("xmlUrl")
        if not url:
            continue
        url = resolve_feed_url(url.strip(), app_dir=app_dir)
        try:
            interval = max(30, int(outline.get("interval", DEFAULT_INTERVAL)))
        except (TypeError, ValueError):
            interval = DEFAULT_INTERVAL
        feeds.append((outline.get("title") or outline.get("text") or url, url, interval))
    return feeds


def clean(text, limit=320):
    text = re.sub(r"<[^>]+>", " ", text or "")
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


def to_ts(value):
    if not value:
        return None
    try:
        dt = parsedate_to_datetime(value)
    except Exception:
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except Exception:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.now().astimezone().tzinfo)
    return dt.timestamp()


def parse_feed(raw, source):
    root = ET.fromstring(raw)
    items = []

    for node in root.iter("item"):
        title = clean(node.findtext("title"), 300) or "(untitled)"
        link = (node.findtext("link") or "").strip()
        guid = (node.findtext("guid") or link or title).strip()
        summary = clean(node.findtext("description") or "")
        ts = to_ts(node.findtext("pubDate"))
        items.append({
            "source": source, "title": title, "link": link,
            "id": guid, "summary": summary, "ts": ts,
        })

    for node in root.iter(f"{ATOM}entry"):
        title = clean(node.findtext(f"{ATOM}title"), 300) or "(untitled)"
        link_node = node.find(f"{ATOM}link[@rel='alternate']")
        if link_node is None:
            link_node = node.find(f"{ATOM}link")
        link = (link_node.get("href") or "").strip() if link_node is not None else ""
        guid = (node.findtext(f"{ATOM}id") or link or title).strip()
        summary = clean(node.findtext(f"{ATOM}summary") or node.findtext(f"{ATOM}content") or "")
        ts = to_ts(node.findtext(f"{ATOM}published") or node.findtext(f"{ATOM}updated"))
        items.append({
            "source": source, "title": title, "link": link,
            "id": guid, "summary": summary, "ts": ts,
        })

    return items


def item_key(item):
    raw = f"{item.get('source')}|{item.get('id')}"
    return hashlib.sha1(raw.encode("utf-8", "ignore")).hexdigest()


def sort_pending(items, priority_keywords=None):
    kws = PRIORITY_KEYWORDS if priority_keywords is None else [k.lower() for k in priority_keywords]

    def _key(x):
        hay = ((x.get("source") or "") + " " + (x.get("title") or "")).lower()
        prio = 0 if any(kw in hay for kw in kws) else 1
        return (prio, -(x.get("ts") or 0))

    return sorted(items, key=_key)


def load_cache():
    data = load_json(CACHE_FILE, {})
    return data if isinstance(data, dict) else {}


def load_schedule():
    data = load_json(SCHEDULE_FILE, {})
    return data if isinstance(data, dict) else {}


def save_schedule(schedule):
    save_json(SCHEDULE_FILE, schedule)


def fetch(url, cache):
    headers = {"User-Agent": UA, "Accept-Encoding": "gzip"}
    meta = cache.get(url, {})
    if meta.get("etag"):
        headers["If-None-Match"] = meta["etag"]
    if meta.get("last_modified"):
        headers["If-Modified-Since"] = meta["last_modified"]

    req = Request(url, headers=headers)
    try:
        with urlopen(req, timeout=FETCH_TIMEOUT) as resp:
            data = resp.read()
            if (resp.headers.get("Content-Encoding") or "").lower() == "gzip":
                data = gzip.decompress(data)
            cache[url] = {
                "etag": resp.headers.get("ETag"),
                "last_modified": resp.headers.get("Last-Modified"),
            }
            return data
    except HTTPError as exc:
        if exc.code == 304:
            return None
        raise


def render_html(items):
    blocks = []
    for it in items:
        when = datetime.fromtimestamp(it["ts"]).strftime("%m-%d %H:%M") if it.get("ts") else ""
        link = html.escape(it.get("link") or "", quote=True)
        title = html.escape(it.get("title") or "")
        source = html.escape(it.get("source") or "")
        summary = html.escape(it.get("summary") or "")
        title_html = (
            f'<a href="{link}" style="color:#1558d6;text-decoration:none">{title}</a>'
            if link else title
        )
        blocks.append(
            '<div style="padding:12px 0;border-bottom:1px solid #eee">'
            f'<div style="font-size:12px;color:#888;margin-bottom:4px">{source} &middot; {when}</div>'
            f'<div style="font-size:16px;font-weight:600;line-height:1.4">{title_html}</div>'
            f'<div style="font-size:13px;color:#444;line-height:1.5;margin-top:6px">{summary}</div>'
            '</div>'
        )
    if not blocks:
        blocks.append("<p>Test email from ai-rss-mailer: SMTP delivery is working.</p>")
    return (
        '<html><body style="margin:0;padding:24px;background:#fafafa">'
        '<div style="max-width:720px;margin:0 auto;background:#fff;border-radius:10px;'
        'padding:20px 24px;font-family:-apple-system,BlinkMacSystemFont,Segoe UI,sans-serif">'
        + "".join(blocks) +
        '<div style="font-size:11px;color:#aaa;margin-top:18px">Sent automatically by ai-rss-mailer</div>'
        '</div></body></html>'
    )


def get_password():
    pwd = os.environ.get("SMTP_PASS")
    if pwd:
        return pwd
    try:
        out = subprocess.run(
            ["security", "find-generic-password", "-s", "ai-rss-mailer", "-w"],
            capture_output=True, text=True, check=True,
        )
        return out.stdout.strip()
    except Exception as exc:
        raise RuntimeError(
            "SMTP password not configured: set SMTP_PASS env var "
            "or store it in macOS Keychain under service=ai-rss-mailer"
        ) from exc


def send_mail(items, test=False):
    host = os.environ.get("SMTP_HOST", "smtp.gmail.com")
    port = int(os.environ.get("SMTP_PORT", "465"))
    user = (os.environ.get("SMTP_USER") or "").strip()
    if not user:
        raise RuntimeError("Missing SMTP_USER environment variable")
    password = get_password()
    to_addr = (os.environ.get("MAIL_TO") or user).strip()
    from_addr = (os.environ.get("MAIL_FROM") or user).strip()

    msg = EmailMessage()
    msg["From"] = from_addr
    msg["To"] = to_addr

    if test:
        msg["Subject"] = "[AI First-Party] Test Email"
        body_html = render_html([])
        body_text = "Test email from ai-rss-mailer: SMTP delivery is working."
    else:
        if len(items) == 1:
            only = items[0]
            msg["Subject"] = f"[AI First-Party] {only.get('source', '')}: {only.get('title', '')[:80]}"
        else:
            msg["Subject"] = f"[AI First-Party] {len(items)} new updates · {time.strftime('%H:%M')}"
        body_html = render_html(items)
        lines = []
        for it in items:
            when = datetime.fromtimestamp(it["ts"]).strftime("%m-%d %H:%M") if it.get("ts") else ""
            lines.append(f"- [{it.get('source', '')}] {it.get('title', '')} ({when})")
            lines.append(f"  {it.get('link', '')}")
        body_text = "\n".join(lines)

    msg.set_content(body_text)
    msg.add_alternative(body_html, subtype="html")

    context = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=30, context=context) as server:
            server.login(user, password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=30) as server:
            server.starttls(context=context)
            server.login(user, password)
            server.send_message(msg)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Event-driven AI first-party RSS/Atom mailer")
    parser.add_argument("--test", action="store_true", help="Send a test email to verify SMTP")
    parser.add_argument("--dry-run", action="store_true", help="Fetch and count new items without sending or writing state")
    parser.add_argument("--prime", action="store_true", help="Mark all current items as seen without sending")
    parser.add_argument("--force", action="store_true", help="Ignore per-feed intervals and check all feeds now")
    parser.add_argument("--with-bridge", action="store_true", help="Run bridge_feeds.py before polling feeds")
    args = parser.parse_args(argv)

    if args.test:
        send_mail([], test=True)
        log("test mail sent")
        return 0

    if args.with_bridge:
        import bridge_feeds
        summary = bridge_feeds.run_all()
        log(f"bridge refreshed: {summary}")

    APP_DIR.mkdir(parents=True, exist_ok=True)
    seen = load_seen()
    pending = load_pending()
    cache = load_cache()
    schedule = load_schedule()
    first_run = not STATE_FILE.exists()
    feeds = parse_opml()
    now = time.time()
    due = [
        (source, url, interval) for source, url, interval in feeds
        if args.force or first_run or now - schedule.get(url, 0) >= interval
    ]
    log(f"start: {len(due)}/{len(feeds)} feeds due, first_run={first_run}, dry_run={args.dry_run}")

    errors = 0
    total_new = 0
    cutoff = now - MAX_AGE_DAYS * 86400

    for source, url, interval in due:
        try:
            data = fetch(url, cache)
            if data is None:
                schedule[url] = time.time()
                log(f"{source}: not modified")
                continue
            items = parse_feed(data, source)
            schedule[url] = time.time()
        except Exception as exc:
            errors += 1
            log(f"{source}: FETCH ERROR {exc}")
            continue

        fresh = 0
        for it in items:
            key = item_key(it)
            if key in seen:
                continue
            seen.add(key)
            fresh += 1
            if not first_run and not args.prime and not args.dry_run:
                if it.get("ts") is None or it["ts"] >= cutoff:
                    pending.append(it)
        total_new += fresh
        log(f"{source}: {len(items)} items, {fresh} new")

    if args.dry_run:
        log(f"dry run: {total_new} new items, errors={errors}")
        return 0

    if first_run or args.prime:
        save_seen(seen)
        save_pending([])
        save_json(CACHE_FILE, cache)
        save_schedule(schedule)
        log(f"primed: {len(seen)} items marked as seen, no mail sent")
        return 0

    pending = sort_pending(pending)[:MAX_PENDING]
    batch, rest = pending[:MAX_PER_MAIL], pending[MAX_PER_MAIL:]

    if not batch:
        save_seen(seen)
        save_pending(rest)
        save_json(CACHE_FILE, cache)
        save_schedule(schedule)
        log("no new items")
        return 0

    try:
        send_mail(batch)
    except Exception as exc:
        save_seen(seen)
        save_pending(pending)
        save_json(CACHE_FILE, cache)
        save_schedule(schedule)
        log(f"send failed: {exc}")
        raise SystemExit(1)

    save_seen(seen)
    save_pending(rest)
    save_json(CACHE_FILE, cache)
    save_schedule(schedule)
    log(f"sent {len(batch)} items, {len(rest)} pending, {errors} fetch errors")
    return 0


if __name__ == "__main__":
    sys.exit(main())
