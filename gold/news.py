"""Global news + economic calendar for gold. Sources verified from GitHub runners."""
from __future__ import annotations

import hashlib
import html
import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import requests

from .data import DATA, UA

GN = "https://news.google.com/rss/search?hl=en-US&gl=US&ceid=US:en&q="
FEEDS = {
    # name: url
    "GoogleNews·gold": GN + "gold+price+OR+bullion+when:1d",
    "GoogleNews·Fed": GN + "Federal+Reserve+OR+Powell+OR+FOMC+when:1d",
    "GoogleNews·banks": GN + "bank+failure+OR+FDIC+OR+%22bank+collapse%22+when:2d",
    "GoogleNews·geopolitics": GN + "Iran+OR+Israel+OR+Russia+OR+Ukraine+OR+China+Taiwan+war+when:1d",
    "GoogleNews·US data": GN + "CPI+OR+inflation+OR+%22jobs+report%22+OR+payrolls+OR+PCE+when:1d",
    "ForexLive": "https://www.forexlive.com/feed/news",
    "Investing·commodities": "https://www.investing.com/rss/news_11.rss",
    "Investing·economy": "https://www.investing.com/rss/news_14.rss",
    "CNBC·economy": "https://www.cnbc.com/id/20910258/device/rss/rss.html",
    "MarketWatch": "https://feeds.content.dowjones.io/public/rss/mw_topstories",
    "FederalReserve": "https://www.federalreserve.gov/feeds/press_all.xml",
}
CALENDAR = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"

# keyword -> (impact score, direction hint for gold, Persian tag)
RULES = [
    (r"\b(bank (failure|failed|collapse|run)|fdic|closed by regulators|receivership|bank seized)\b", 4, "+", "بحران بانکی"),
    (r"\b(rate cut|cuts rates|dovish|easing)\b", 2, "+", "سیاست پولی انبساطی"),
    (r"\b(rate hike|raises rates|hawkish|tightening)\b", 2, "-", "سیاست پولی انقباضی"),
    (r"\b(powell|fomc|federal reserve|fed (chair|minutes|decision))\b", 2, "?", "فدرال رزرو"),
    (r"\b(cpi\b(?! \|)|inflation|pce|nonfarm|payrolls|jobs report|unemployment|gdp)\b", 2, "?", "دادهٔ اقتصادی آمریکا"),
    (r"\b(war|missile|strike|attack|invasion|escalat|ceasefire|sanction)\w*", 2, "+", "ژئوپلیتیک"),
    (r"\b(iran|israel|hormuz)\b", 2, "+", "ایران/خاورمیانه"),
    (r"\b(tariff|trade war)\w*", 1, "+", "جنگ تجاری"),
    (r"\b(central bank(s)? (buy|purchas)|pboc|reserves)\w*", 2, "+", "خرید بانک‌های مرکزی"),
    (r"\b(dollar (rall|surge|jump|strength)|dxy)\w*", 1, "-", "دلار جهانی"),
    (r"\b(treasury yields?|bond yields?|10-year)\b", 1, "?", "بازده اوراق"),
    (r"\b(gold|bullion|xau)\b", 1, "?", "طلا"),
    (r"\b(recession|default|crisis|crash|selloff|sell-off)\b", 2, "+", "ریسک بحران"),
    (r"\b(shutdown|debt ceiling)\b", 1, "+", "ریسک سیاسی آمریکا"),
]


def _text(el, tag):
    x = el.find(tag)
    return html.unescape(re.sub(r"<[^>]+>", "", x.text or "")).strip() if x is not None and x.text else ""


def fetch_feed(name, url):
    try:
        r = requests.get(url, headers=UA, timeout=20)
        if r.status_code != 200:
            return [], f"HTTP {r.status_code}"
        root = ET.fromstring(r.content)
    except Exception as e:  # noqa
        return [], str(e)[:80]
    items = []
    for it in root.iter():
        if it.tag.split("}")[-1] not in ("item", "entry"):
            continue
        title = _text(it, "title") or _text(it, "{http://www.w3.org/2005/Atom}title")
        link = _text(it, "link")
        if not link:
            l = it.find("{http://www.w3.org/2005/Atom}link")
            link = l.get("href") if l is not None else ""
        ds = _text(it, "pubDate") or _text(it, "{http://www.w3.org/2005/Atom}updated") or _text(it, "{http://www.w3.org/2005/Atom}published")
        try:
            dt = parsedate_to_datetime(ds) if "," in ds else datetime.fromisoformat(ds.replace("Z", "+00:00"))
            if dt.tzinfo is None: dt = dt.replace(tzinfo=timezone.utc)
        except Exception:
            dt = None
        if title:
            items.append({"src": name, "title": title, "link": link, "time": dt.isoformat() if dt else None})
    return items, "ok"


def score(title):
    t = title.lower()
    s, tags, dirs = 0, [], []
    for pat, w, d, fa in RULES:
        if re.search(pat, t):
            s += w; tags.append(fa); dirs.append(d)
    return s, tags, dirs


def collect(max_age_h=24):
    now = datetime.now(timezone.utc)
    seen, out, status = set(), [], {}
    for name, url in FEEDS.items():
        items, st = fetch_feed(name, url)
        status[name] = f"{st} ({len(items)})"
        for it in items:
            key = re.sub(r"\W+", " ", it["title"].lower())[:70]
            if key in seen:
                continue
            if it["time"]:
                age = (now - datetime.fromisoformat(it["time"])).total_seconds() / 3600
                if age > max_age_h:
                    continue
            seen.add(key)
            s, tags, dirs = score(it["title"])
            it.update(score=s, tags=tags, dirs=dirs, id=hashlib.md5(key.encode()).hexdigest()[:10])
            out.append(it)
    out.sort(key=lambda x: (x["score"], x["time"] or ""), reverse=True)
    return out, status


def calendar():
    try:
        r = requests.get(CALENDAR, headers=UA, timeout=20)
        ev = r.json()
    except Exception as e:  # noqa
        return [], str(e)[:80]
    def important(e):
        t = (e.get("title") or "").lower()
        if e.get("impact") == "High": return True
        if e.get("country") == "USD" and e.get("impact") == "Medium": return True
        return any(k in t for k in ("speaks", "crude oil", "opec", "fomc", "president", "testifies", "press conference"))
    keep = [e for e in ev if important(e)]
    return keep, "ok"


def refresh():
    items, status = collect()
    cal, cst = calendar()
    status["calendar"] = f"{cst} ({len(cal)})"
    (DATA / "news.json").write_text(json.dumps({"updated": datetime.now(timezone.utc).isoformat(),
                                                "items": items[:80], "calendar": cal, "status": status},
                                               ensure_ascii=False, indent=1), encoding="utf-8")
    return items, cal, status


def article_date(url):
    """Publication date from the article page itself (meta tags / JSON-LD). None if unknown."""
    try:
        r = requests.get(url, headers=UA, timeout=12, allow_redirects=True)
        if "news.google.com" in r.url:
            return None
        for pat in (r'article:published_time"\s+content="([^"]+)"', r'"datePublished"\s*:\s*"([^"]+)"',
                    r'name="(?:pubdate|publishdate|date)"\s+content="([^"]+)"', r'itemprop="datePublished"\s+content="([^"]+)"'):
            m = re.search(pat, r.text)
            if m:
                d = datetime.fromisoformat(m.group(1).replace("Z", "+00:00")[:25])
                return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except Exception:
        return None
    return None


def is_fresh(item, max_hours=6):
    """Reject items whose own article date is old even if the feed shows them as new."""
    now = datetime.now(timezone.utc)
    if not item.get("time"):
        return False
    if (now - datetime.fromisoformat(item["time"])).total_seconds() > max_hours * 3600:
        return False
    d = article_date(item["link"])
    if d and (now - d).total_seconds() > 24 * 3600:
        print("stale article skipped", item["title"][:80], d)
        return False
    # titles that explicitly refer to older periods
    if re.search(r"\b(last week|weekly recap|week in review|month in review|this week in)\b", item["title"].lower()):
        return False
    return True
