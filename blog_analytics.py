"""Read-only Cloudflare Web Analytics for the local blog launcher."""

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
from urllib.error import HTTPError
from urllib.parse import parse_qs, quote, unquote, urlsplit
from urllib.request import Request, urlopen

from blog_credentials import read_token, save_token
from gen_resources import DATE_PATTERN, DEFAULT_SOURCE, ROOT, grouped_posts


HOST = "enginekang.github.io"
DASHBOARD = "https://dash.cloudflare.com"
DATA_DIR = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".cache") / "EngineKang" / "BlogAssistant"
PERIODS = ("近 24 小时", "今日", "昨日", "近 7 天", "近 30 天")
CST = timezone(timedelta(hours=8))
QUERY = """
query BlogTraffic($account: String!, $filter: AccountRumPageloadEventsAdaptiveGroupsFilter_InputObject!) {
  viewer {
    accounts(filter: {accountTag: $account}) {
      pages: rumPageloadEventsAdaptiveGroups(filter: $filter, limit: 1000, orderBy: [count_DESC]) {
        count sum { visits } dimensions { requestPath }
      }
      hours: rumPageloadEventsAdaptiveGroups(filter: $filter, limit: 744) {
        count sum { visits } dimensions { datetimeHour }
      }
      sources: rumPageloadEventsAdaptiveGroups(filter: $filter, limit: 1000, orderBy: [count_DESC]) {
        count dimensions { refererHost }
      }
      regions: rumPageloadEventsAdaptiveGroups(filter: $filter, limit: 300, orderBy: [count_DESC]) {
        count dimensions { countryName }
      }
    }
  }
}
"""


class AnalyticsError(Exception):
    """Safe, actionable text for the launcher, never the server's raw response."""


@dataclass(frozen=True)
class Site:
    account: str
    tag: str = ""

    @classmethod
    def parse(cls, value):
        value = value.strip()
        if re.fullmatch(r"[a-f0-9]{32}", value):
            return cls(value)
        url = urlsplit(value)
        match = re.match(r"^/([a-f0-9]{32})/web-analytics(?:/|$)", url.path)
        tag = parse_qs(url.query).get("siteTag~in", [""])[0]
        if url.hostname != "dash.cloudflare.com" or not match or (tag and not re.fullmatch(r"[a-f0-9]{32}", tag)):
            raise ValueError("请粘贴 Cloudflare Web Analytics 报表网址或 32 位账户 ID。")
        return cls(match[1], tag)

    def dashboard(self, exclude_bots=True):
        root = f"{DASHBOARD}/{self.account}/web-analytics"
        if not self.tag:
            return root
        query = f"siteTag~in={self.tag}" + ("&excludeBots=Yes" if exclude_bots else "")
        return f"{root}/overview/page-views?{query}"

    def save(self):
        # Only the non-secret dashboard link goes in local settings.
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        (DATA_DIR / "site.txt").write_text(self.dashboard(), encoding="utf-8")

    @classmethod
    def load(cls):
        try:
            return cls.parse((DATA_DIR / "site.txt").read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None


def interval(period, now):
    now = now.astimezone(CST).replace(microsecond=0)
    today = now.replace(hour=0, minute=0, second=0)
    if period == "近 24 小时":
        return now - timedelta(days=1), now
    if period == "昨日":
        return today - timedelta(days=1), today
    days = {"今日": 1, "近 7 天": 7, "近 30 天": 30}[period]
    return today - timedelta(days=days - 1), now


def query(site, token, start, end, exclude_bots):
    if not token.isascii() or not token.isprintable() or " " in token or not token:
        raise AnalyticsError("请填写 Cloudflare API 令牌。")
    filters = {
        "requestHost": HOST,
        "datetime_geq": start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "datetime_lt": end.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    if site.tag:
        filters["siteTag"] = site.tag
    if exclude_bots:
        filters["bot"] = 0
    body = {"query": QUERY, "variables": {"account": site.account, "filter": filters}}
    req = Request("https://api.cloudflare.com/client/v4/graphql", data=json.dumps(body).encode(),
                  headers={"Content-Type": "application/json", "User-Agent": "EngineKang-BlogAssistant/1.0"})
    req.add_unredirected_header("Authorization", "Bearer " + token)
    denied = "读取被拒绝，请核对账户 ID 和令牌的 Account Analytics 读取权限。"
    try:
        with urlopen(req, timeout=15) as response:
            payload = json.load(response)
    except HTTPError as exc:
        if exc.code in (401, 403):
            raise AnalyticsError(denied) from None
        if exc.code == 429:
            raise AnalyticsError("Cloudflare 限制了请求频率，请稍后刷新。") from None
        raise AnalyticsError(f"Cloudflare 请求失败（HTTP {exc.code}）。") from None
    except (OSError, HTTPException):
        raise AnalyticsError("无法连接 Cloudflare，请检查网络后刷新。") from None
    if payload.get("errors"):
        errors = str(payload["errors"]).lower()
        if any(word in errors for word in ("auth", "access", "permission", "token")):
            raise AnalyticsError(denied)
        raise AnalyticsError("Cloudflare 查询失败，请缩短统计时间或稍后刷新。")
    accounts = payload["data"]["viewer"]["accounts"]
    if not accounts:
        raise AnalyticsError(denied)
    return accounts[0]


def query_range(site, token, start, end, exclude_bots):
    # Longer adaptive queries can omit low-volume days. Use adjacent half-open
    # windows, with each split at local midnight so hourly bins stay intact.
    data = {name: [] for name in ("pages", "hours", "sources", "regions")}
    while start < end:
        stop = min(end, start + timedelta(days=7))
        part = query(site, token, start, stop, exclude_bots)
        for key in data:
            data[key].extend(part[key])
        start = stop
    return data


def summarize(data, start, end):
    # Group UTC hours into local calendar days, including days without traffic.
    daily = end - start > timedelta(days=1)
    step = timedelta(days=1) if daily else timedelta(hours=1)
    label = "%m/%d" if daily else "%H:%M"
    slot = start.replace(minute=0, second=0, microsecond=0)
    buckets = {}
    while slot < end:
        buckets[slot] = 0
        slot += step
    visits = 0
    for row in data["hours"]:
        stamp = datetime.fromisoformat(row["dimensions"]["datetimeHour"].replace("Z", "+00:00")).astimezone(CST)
        key = stamp.replace(hour=0) if daily else stamp
        buckets[key] += row["count"]
        visits += row["sum"]["visits"]
    views, entrances = Counter(), Counter()
    for row in data["pages"]:
        path = unquote(row["dimensions"]["requestPath"] or "/")
        views[path] += row["count"]
        entrances[path] += row["sum"]["visits"]
    pages = [(path, count, entrances[path]) for path, count in views.most_common()]

    def top(series, dimension, missing):
        totals = Counter()
        for row in data[series]:
            totals[row["dimensions"][dimension] or missing] += row["count"]
        return totals.most_common(5)

    sources = top("sources", "refererHost", "直接访问")
    regions = top("regions", "countryName", "未知")
    if not daily and len({t.date() for t in buckets}) > 1:
        label = "%m/%d %H:%M"
    trend = [(t.strftime(label), count) for t, count in buckets.items()]
    return {"visits": visits, "views": sum(buckets.values()), "pages": pages, "sources": sources,
            "regions": regions, "trend": trend}


def refresh(site, period, exclude_bots, new_token=""):
    """Run off the Tk thread. A failed setup never replaces a working credential."""
    now = datetime.now(CST)
    start, end = interval(period, now)
    key = f"{site.account}-{site.tag}-{PERIODS.index(period)}-{int(exclude_bots)}"
    cache = DATA_DIR / f"report-{key}.json"
    try:
        token = new_token or read_token(site.account)
        if not token:
            raise AnalyticsError("尚未连接，请在「设置」中配置只读 API 令牌。")
        data = query_range(site, token, start, end, exclude_bots)
        result = summarize(data, start, end)
    except (KeyError, TypeError, ValueError, AttributeError):
        raise AnalyticsError("Cloudflare 数据格式异常，请重新刷新。") from None
    except AnalyticsError as exc:
        if new_token:
            raise
        try:
            saved = json.loads(cache.read_text(encoding="utf-8"))
            cached = summarize(saved["data"], *map(datetime.fromisoformat, saved["range"]))
            return cached, saved["stamp"], f"{exc}  显示缓存"
        except (OSError, KeyError, TypeError, ValueError, AttributeError):
            raise exc from None
    if new_token:
        save_token(site.account, new_token)
        site.save()
    stamp = now.strftime("%Y-%m-%d %H:%M")
    # Cache only the four aggregate series, outside the published repository.
    saved = {"data": data, "range": [start.isoformat(), end.isoformat()], "stamp": stamp}
    warning = ""
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = cache.with_suffix(".tmp")
        tmp.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
        tmp.replace(cache)
    except OSError:
        warning = "本地缓存写入失败"
    return result, stamp, warning


@dataclass(frozen=True)
class Article:
    title: str
    topic: str
    source: Path | None = None


def page_url(path):
    # A reported path must never control the origin or open a local file.
    return f"https://{HOST}/" + quote(path.lstrip("/"), safe="/-_.~()")


def articles(root=ROOT, source=DEFAULT_SOURCE):
    topics = json.loads((root / "_data/topics.json").read_text(encoding="utf-8"))
    posts = root / "_posts"
    groups = grouped_posts(posts, topics)
    result = {"/": Article("首页", "站点")}
    for topic in topics:
        for date, relative, title, _, _ in groups[topic["id"]]:
            header = (posts / relative).read_text(encoding="utf-8").split("\n---", 1)[0]
            match = re.search(r"^permalink:[ \t]*(.+)$", header, re.M)
            name = DATE_PATTERN.sub(r"\4", Path(relative).stem)
            path = match[1].strip().strip("'\"") if match else "/%04d/%02d/%02d/%s/" % (*date, name)
            if topic.get("lead") == "_posts/" + relative:
                title = topic.get("lead_title", title)
            originals = [(source / relative).with_suffix(ext) for ext in (".md", ".markdown")]
            original = next((p for p in originals if p.is_file() and p.resolve().is_relative_to(source.resolve())), None)
            result[unquote(path)] = Article(title, topic["title"], original)
    return result
