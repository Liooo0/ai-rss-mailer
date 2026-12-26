# ai-rss-mailer

[![CI](https://github.com/Liooo0/ai-rss-mailer/actions/workflows/ci.yml/badge.svg)](https://github.com/Liooo0/ai-rss-mailer/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-zero%20(stdlib%20only)-brightgreen.svg)](#)

**Event-driven AI first-party release & model weight radar → instant SMTP email alerts. Pure Python stdlib, zero external dependencies.**

AI 一手源事件驱动邮件雷达：检测到官方新博客、更新日志或 HuggingFace 新权重立刻发邮件通知，不做滞后日报汇总。纯 Python 标准库实现，零第三方依赖。

```
Official Sitemaps / Release Markdown / HuggingFace API
        │
        ▼
  bridge_feeds.py  ──► local Atom feeds (bridge/*.atom)
        │                                  │
        └──────────────┬───────────────────┘
                       ▼
                 rss_mailer.py  (ETag/gzip + per-feed interval + dedup + retry queue)
                       │
                       ▼
                   SMTP Email  (instant HTML + plain-text alert)
```

## Covered First-Party Sources (`feeds.opml`)

| Lab | Sources | Mechanism |
|---|---|---|
| **DeepSeek** | Official News + HuggingFace weights (`deepseek-ai`) | Sitemap bridge + HF API |
| **OpenAI** | OpenAI News | Native RSS |
| **Anthropic** | Official News (Claude) | Sitemap + `og:title` bridge |
| **Google** | DeepMind Blog + Google AI Blog | Native RSS |
| **Zhipu GLM** | Release Notes + HuggingFace weights (`zai-org`) | Markdown parser + HF API |
| **MiniMax** | Official News/Blog + HuggingFace weights (`MiniMaxAI`) | Sitemap bridge + HF API |

## Key Engineering Details

- **Zero dependencies**: verified in CI via `python -S -c "import rss_mailer, bridge_feeds"`.
- **Portable OPML**: uses `bridge://<name>.atom` URIs dynamically expanded against `AI_RSS_MAILER_HOME` — no hardcoded user paths.
- **Bandwidth-friendly**: HTTP `ETag` / `If-Modified-Since` conditional requests + `gzip` + per-feed polling `interval`.
- **Safe first run & retry queue**: first run automatically primes `seen.json` without flooding your inbox; SMTP failures keep `pending.json` for next-tick retry.
- **Priority ordering**: set `PRIORITY_KEYWORDS=deepseek,anthropic` to bubble key announcements to the top of batched emails.

## Quick Start

```bash
git clone https://github.com/Liooo0/ai-rss-mailer.git
cd ai-rss-mailer

# 1. Copy and fill SMTP credentials (or use macOS Keychain via install.sh)
cp .env.example .env
export SMTP_HOST=smtp.gmail.com SMTP_PORT=465 SMTP_USER=you@example.com SMTP_PASS=your-app-password

# 2. Verify SMTP delivery
python3 rss_mailer.py --test

# 3. Prime baseline (marks existing items seen, sends no email)
python3 rss_mailer.py --with-bridge --prime

# 4. Run on a 60s schedule (macOS launchd installer, or Linux cron / systemd timer)
bash install.sh
```

### CLI Flags

```bash
python3 rss_mailer.py --with-bridge --dry-run   # refresh bridges + count new items, no mail/state write
python3 rss_mailer.py --with-bridge --force     # ignore intervals and poll all feeds now
python3 rss_mailer.py --prime                   # reset baseline without emailing
python3 rss_mailer.py --test                    # send one test email
```

## Testing

```bash
python3 -m unittest discover -s tests -v
```

## License

[MIT](LICENSE)
