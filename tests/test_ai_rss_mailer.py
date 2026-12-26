"""Offline unit tests for ai-rss-mailer and bridge_feeds (zero network calls)."""

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import bridge_feeds
import rss_mailer


SAMPLE_RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Example AI News</title>
    <item>
      <title><![CDATA[Introducing <b>Model X</b> &amp; SDK]]></title>
      <link>https://example.com/news/model-x</link>
      <guid>model-x-1</guid>
      <description>&lt;p&gt;Faster &amp; cheaper.&lt;/p&gt;</description>
      <pubDate>Fri, 18 Dec 2026 08:00:00 GMT</pubDate>
    </item>
  </channel>
</rss>
"""

SAMPLE_ATOM = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>DeepSeek News</title>
  <entry>
    <title>DeepSeek-V4 Released</title>
    <id>https://api-docs.deepseek.com/news/news261218/</id>
    <link rel="alternate" href="https://api-docs.deepseek.com/news/news261218/"/>
    <updated>2026-12-18T00:00:00+08:00</updated>
    <summary>New flagship model.</summary>
  </entry>
</feed>
"""


class TestRssMailer(unittest.TestCase):
    def test_resolve_bridge_url_is_portable(self):
        with tempfile.TemporaryDirectory() as tmp:
            uri = rss_mailer.resolve_feed_url("bridge://deepseek-news.atom", app_dir=tmp)
            self.assertTrue(uri.startswith("file://"))
            self.assertTrue(uri.endswith("/bridge/deepseek-news.atom"))
            https = rss_mailer.resolve_feed_url("https://openai.com/news/rss.xml", app_dir=tmp)
            self.assertEqual(https, "https://openai.com/news/rss.xml")

    def test_parse_bundled_opml(self):
        with tempfile.TemporaryDirectory() as tmp:
            feeds = rss_mailer.parse_opml(Path(__file__).resolve().parents[1] / "feeds.opml", app_dir=tmp)
            self.assertEqual(len(feeds), 10)
            for name, url, interval in feeds:
                self.assertTrue(name)
                self.assertGreaterEqual(interval, 30)
                self.assertNotIn("/Users/", url.replace(str(Path(tmp).resolve()), ""))

    def test_parse_rss_and_atom(self):
        rss_items = rss_mailer.parse_feed(SAMPLE_RSS, "Example")
        self.assertEqual(len(rss_items), 1)
        self.assertEqual(rss_items[0]["title"], "Introducing Model X & SDK")
        self.assertEqual(rss_items[0]["summary"], "Faster & cheaper.")
        self.assertIsNotNone(rss_items[0]["ts"])

        atom_items = rss_mailer.parse_feed(SAMPLE_ATOM, "DeepSeek")
        self.assertEqual(len(atom_items), 1)
        self.assertEqual(atom_items[0]["title"], "DeepSeek-V4 Released")
        self.assertEqual(atom_items[0]["link"], "https://api-docs.deepseek.com/news/news261218/")

    def test_priority_sort_and_html_escape(self):
        items = [
            {"source": "OpenAI", "title": "Later update", "ts": 200, "link": "https://a.test", "summary": "<script>x</script>"},
            {"source": "DeepSeek", "title": "Earlier release", "ts": 100, "link": "https://b.test", "summary": "ok"},
        ]
        ordered = rss_mailer.sort_pending(items, priority_keywords=["deepseek"])
        self.assertEqual(ordered[0]["source"], "DeepSeek")
        rendered = rss_mailer.render_html(ordered)
        self.assertNotIn("<script>", rendered)
        self.assertIn("&lt;script&gt;x&lt;/script&gt;", rendered)

    def test_end_to_end_prime_then_send_then_dedup(self):
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp)
            atom_path = app_dir / "bridge" / "test.atom"
            atom_path.parent.mkdir(parents=True)
            now_iso = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
            atom_v1 = (
                f'<?xml version="1.0" encoding="utf-8"?>'
                f'<feed xmlns="http://www.w3.org/2005/Atom"><title>T</title>'
                f'<entry><title>Item 1</title><id>id-1</id><link href="https://example.com/1"/>'
                f'<updated>{now_iso}</updated></entry></feed>'
            ).encode()
            atom_path.write_bytes(atom_v1)

            opml = app_dir / "feeds.opml"
            opml.write_text(
                '<opml version="2.0"><body>'
                '<outline type="rss" text="Test" xmlUrl="bridge://test.atom" interval="60"/>'
                '</body></opml>',
                encoding="utf-8",
            )

            sent_batches = []
            with mock.patch.object(rss_mailer, "APP_DIR", app_dir), \
                 mock.patch.object(rss_mailer, "STATE_FILE", app_dir / "seen.json"), \
                 mock.patch.object(rss_mailer, "PENDING_FILE", app_dir / "pending.json"), \
                 mock.patch.object(rss_mailer, "CACHE_FILE", app_dir / "http_cache.json"), \
                 mock.patch.object(rss_mailer, "SCHEDULE_FILE", app_dir / "last_checked.json"), \
                 mock.patch.object(rss_mailer, "LOG_FILE", app_dir / "mailer.log"), \
                 mock.patch.object(rss_mailer, "OPML_FILE", opml), \
                 mock.patch.object(rss_mailer, "send_mail", side_effect=lambda b, **kw: sent_batches.append(b)):
                # First run primes baseline without emailing
                self.assertEqual(rss_mailer.main(["--force"]), 0)
                self.assertEqual(len(sent_batches), 0)

                # Add item 2 -> triggers email for item 2 only
                atom_v2 = (
                    f'<?xml version="1.0" encoding="utf-8"?>'
                    f'<feed xmlns="http://www.w3.org/2005/Atom"><title>T</title>'
                    f'<entry><title>Item 1</title><id>id-1</id><link href="https://example.com/1"/>'
                    f'<updated>{now_iso}</updated></entry>'
                    f'<entry><title>Item 2</title><id>id-2</id><link href="https://example.com/2"/>'
                    f'<updated>{now_iso}</updated></entry></feed>'
                ).encode()
                atom_path.write_bytes(atom_v2)
                self.assertEqual(rss_mailer.main(["--force"]), 0)
                self.assertEqual(len(sent_batches), 1)
                self.assertEqual([i["id"] for i in sent_batches[0]], ["id-2"])

                # Third run sends nothing (deduplicated)
                self.assertEqual(rss_mailer.main(["--force"]), 0)
                self.assertEqual(len(sent_batches), 1)


class TestBridgeFeeds(unittest.TestCase):
    def test_deepseek_glm_and_hf_bridges(self):
        with tempfile.TemporaryDirectory() as tmp:
            bdir = Path(tmp)

            def fake_fetch(url):
                if "deepseek.com/sitemap.xml" in url:
                    return "<urlset><url><loc>https://api-docs.deepseek.com/news/news261218/</loc></url></urlset>"
                if "news261218" in url:
                    return "<html><body><h1>DeepSeek V4 Launch</h1></body></html>"
                if "docs.z.ai" in url:
                    return "**2026-12-15**\n\nGLM-5 Preview\n\n* Faster reasoning\n* Lower latency\n"
                if "huggingface.co/api/models" in url:
                    return json.dumps([{"id": "deepseek-ai/DeepSeek-V4", "createdAt": "2026-12-18T10:00:00Z"}])
                raise AssertionError(f"Unexpected URL: {url}")

            with mock.patch.object(bridge_feeds, "fetch", side_effect=fake_fetch):
                self.assertEqual(bridge_feeds.deepseek_news(bdir), 1)
                self.assertEqual(bridge_feeds.glm_releases(bdir), 1)
                self.assertEqual(bridge_feeds.hf_author("deepseek-ai", "DeepSeek", "hf-deepseek.atom", bdir), 1)

            ds_items = rss_mailer.parse_feed((bdir / "deepseek-news.atom").read_bytes(), "DeepSeek")
            self.assertEqual(ds_items[0]["title"], "DeepSeek V4 Launch")
            glm_items = rss_mailer.parse_feed((bdir / "glm-releases.atom").read_bytes(), "GLM")
            self.assertIn("GLM-5 Preview", glm_items[0]["title"])
            hf_items = rss_mailer.parse_feed((bdir / "hf-deepseek.atom").read_bytes(), "HF")
            self.assertIn("DeepSeek-V4", hf_items[0]["title"])


if __name__ == "__main__":
    unittest.main()
