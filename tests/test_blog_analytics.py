"""Cloudflare integration, cache isolation and article matching, with no production credentials."""

from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlsplit

import blog_analytics as stats


SITE = stats.Site("a" * 32, "b" * 32)
NOW = datetime(2026, 12, 17, 17, 25, tzinfo=stats.CST)


def sample(at=NOW, pv=4, visits=1):
    hour = at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:00:00Z")
    metrics = {"count": pv, "sum": {"visits": visits}}
    return {
        "pages": [{**metrics, "dimensions": {"requestPath": "/a/"}}],
        "hours": [{**metrics, "dimensions": {"datetimeHour": hour}}],
        "sources": [{"count": pv, "dimensions": {"refererHost": ""}}],
        "regions": [{"count": pv, "dimensions": {"countryName": "CN"}}],
    }


def reply(content):
    return io.BytesIO(json.dumps(content).encode())


class AnalyticsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name, value in (("DATA_DIR", self.root), ("read_token", lambda _: "test-only")):
            mocked = patch.object(stats, name, value)
            mocked.start()
            self.addCleanup(mocked.stop)

    def test_dashboard_link_and_hostname(self):
        self.assertEqual(stats.Site.parse(SITE.dashboard()), SITE)
        self.assertEqual(stats.Site.parse(SITE.account), stats.Site(SITE.account))
        with self.assertRaises(ValueError):
            stats.Site.parse(SITE.dashboard().replace("dash.cloudflare.com", "other.invalid"))
        self.assertEqual(stats.page_url("/文章/"), "https://enginekang.github.io/%E6%96%87%E7%AB%A0/")
        for path in ("//other.invalid", "/\\other.invalid", "file:///tmp/foo", "https://other.invalid"):
            self.assertEqual(urlsplit(stats.page_url(path)).netloc, stats.HOST)

    def test_graphql_only_targets_site_and_converts_beijing_to_utc(self):
        for exclude in (False, True):
            with patch.object(stats, "urlopen", return_value=reply({"data": {"viewer": {"accounts": [sample()]}}})) as call:
                result = stats.query(SITE, "dummy", *stats.interval("今日", NOW), exclude)
                request = call.call_args.args[0]
                self.assertEqual(request.full_url, "https://api.cloudflare.com/client/v4/graphql")
                self.assertNotIn(b"dummy", request.data)
                self.assertEqual(request.get_header("Authorization"), "Bearer dummy")
                self.assertEqual(result, sample())
                variables = json.loads(request.data)["variables"]
                self.assertEqual(variables["account"], SITE.account)
                self.assertEqual(variables["filter"], {
                    "requestHost": stats.HOST, "siteTag": SITE.tag,
                    "datetime_geq": "2026-12-16T16:00:00Z", "datetime_lt": "2026-12-17T09:25:00Z",
                    **({"bot": 0} if exclude else {}),
                })

    def test_windows_split_and_merge_across_midnight(self):
        start, end = stats.interval("近 30 天", NOW)
        spans = []

        def chunk(site, token, left, right, exclude):
            self.assertLessEqual(right - left, timedelta(days=7))
            self.assertEqual(left, spans[-1][1] if spans else start)
            spans.append((left, right))
            return sample(left, 3, 2)

        with patch.object(stats, "query", side_effect=chunk):
            data = stats.query_range(SITE, "dummy", start, end, True)
        self.assertEqual(len(spans), 5)
        self.assertEqual(spans[-1][1], end)
        report = stats.summarize(data, start, end)
        self.assertEqual((report["views"], report["visits"]), (15, 10))
        self.assertEqual(report["pages"], [("/a/", 15, 10)])
        self.assertEqual(report["regions"], [("CN", 15)])
        self.assertEqual(report["sources"], [("直接访问", 15)])
        self.assertEqual(len(report["trend"]), 30)
        self.assertEqual(report["trend"][:2], [("11/18", 3), ("11/19", 0)])

    def test_zero_and_rolling_intervals(self):
        start, end = stats.interval("昨日", NOW)
        self.assertEqual(start.day, 16)
        self.assertEqual(end.hour, 0)
        empty = stats.summarize({key: [] for key in sample()}, start, end)
        self.assertEqual((empty["views"], empty["pages"], len(empty["trend"])), (0, [], 24))
        start, end = stats.interval("近 24 小时", NOW)
        self.assertEqual(end - start, timedelta(hours=24))
        report = stats.summarize(sample(visits=0), start, end)
        self.assertEqual((report["views"], report["visits"]), (4, 0))
        self.assertEqual(report["trend"][-1], ("12/17 17:00", 4))
        self.assertEqual(report["trend"][0], ("12/16 17:00", 0))

    def test_failed_setup_never_saves_or_echoes_token(self):
        with patch.object(stats, "save_token") as save:
            for error in (HTTPError("", 403, "dummy-secret", {}, None),
                          HTTPError("", 429, "dummy-secret", {}, None)):
                with patch.object(stats, "urlopen", side_effect=error), self.assertRaises(stats.AnalyticsError) as cm:
                    stats.refresh(SITE, "今日", True, "dummy-secret")
                self.assertNotIn("dummy-secret", str(cm.exception))
            with patch.object(stats, "urlopen", return_value=reply({"errors": [{"message": "token dummy-secret"}]})):
                with self.assertRaisesRegex(stats.AnalyticsError, "读取被拒绝") as cm:
                    stats.refresh(SITE, "今日", True, "dummy-secret")
                self.assertNotIn("dummy-secret", str(cm.exception))
            save.assert_not_called()
            self.assertFalse(list(self.root.iterdir()))

    def test_cache_cannot_cross_sites_filters_periods_or_validate_a_new_token(self):
        def live(site, token, start, end, bots):
            return sample(start, 2, 0)

        with patch.object(stats, "query", side_effect=live), patch.object(stats, "save_token") as save:
            report, stamp, warning = stats.refresh(SITE, "昨日", True, "dummy-secret")
            self.assertFalse(warning)
            save.assert_called_once_with(SITE.account, "dummy-secret")
            self.assertEqual(stats.Site.load(), SITE)
            for file in self.root.iterdir():
                self.assertNotIn("dummy-secret", file.read_text(encoding="utf-8"))
        with patch.object(stats, "query", side_effect=stats.AnalyticsError("offline")):
            cached, when, notice = stats.refresh(SITE, "昨日", True)
            self.assertEqual((report, stamp), (cached, when))
            self.assertIn("缓存", notice)
            for args in ((SITE, "昨日", False), (SITE, "今日", True), (stats.Site("c" * 32), "昨日", True),
                         (SITE, "昨日", True, "replacement")):
                with self.assertRaisesRegex(stats.AnalyticsError, "offline"):
                    stats.refresh(*args)

    def test_local_title_and_original_use_post_metadata(self):
        posts, source = self.root / "_posts", self.root / "drafts"
        for directory in (posts, source, self.root / "_data"):
            directory.mkdir()
        topics = [{"id": "test", "default": True, "title": "渲染", "lead": "_posts/2026-04-01-first.html",
                   "lead_title": "入口文章"}]
        (self.root / "_data/topics.json").write_text(json.dumps(topics), encoding="utf-8")
        (posts / "2026-04-01-first.html").write_text("---\ntitle: A\npermalink: /自定义/\n---", encoding="utf-8")
        (posts / "2026-04-02-second.html").write_text("---\ntitle: B\ndate: 2026-3-9\n---", encoding="utf-8")
        draft = source / "2026-04-01-first.markdown"
        draft.touch()
        articles = stats.articles(self.root, source)
        self.assertEqual(articles["/自定义/"], stats.Article("入口文章", "渲染", draft))
        self.assertEqual(articles["/2026/03/09/second/"].title, "B")
        self.assertIsNone(articles["/2026/03/09/second/"].source)
        self.assertEqual(articles["/"].title, "首页")

    def test_launcher_sort_refresh_and_open_preserve_selection(self):
        import tkinter as tk
        from blog_launcher import Launcher, Preview, ROOT

        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("Tk display unavailable")
        root.withdraw()
        self.addCleanup(root.destroy)
        app = Launcher(root, Preview(ROOT, []))
        tab = app.analytics
        self.assertEqual([app.tabs.tab(i, "text").strip() for i in app.tabs.tabs()],
                         ["博客管理", "自研引擎实验室", "访问统计"])
        app.tabs.select(tab)
        tab.automatic.set(False)
        pages = {"/": stats.Article("首页", "站点"), "/a/": stats.Article("测试", "引擎", self.root / "a.md")}
        data = stats.summarize(sample(), *stats.interval("今日", NOW))
        data["pages"].append(("/", 2, 2))
        tab.receive(SITE, (data, "12:00", ""), pages, "")
        tab.sort("visits")
        self.assertEqual(tab.selection()[2], "/a/")
        tab.receive(SITE, (data, "12:05", ""), pages, "")
        self.assertEqual(tab.selection()[2], "/a/")
        with patch("webbrowser.open") as browser:
            tab.open_page()
            browser.assert_called_once_with("https://enginekang.github.io/a/")
        tab.tree.selection_set("0")
        self.assertEqual(tab.selection()[2], "/")
        self.assertTrue(tab.buttons[0].instate(["disabled"]))
        self.assertFalse(app.enabled.get())
        self.assertIsNone(app.monitor.session)
