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
GNFA = "https://news.google.com/rss/search?hl=fa&gl=IR&ceid=IR:fa&q="
FEEDS = {
    # name: url
    "GoogleNews·gold": GN + "gold+price+OR+bullion+OR+%22safe+haven%22+when:1d",
    "GoogleNews·Fed": GN + "Federal+Reserve+OR+Powell+OR+FOMC+OR+%22rate+cut%22+when:1d",
    "GoogleNews·banks": GN + "bank+failure+OR+FDIC+OR+%22bank+collapse%22+OR+%22credit+downgrade%22+when:2d",
    "GoogleNews·geopolitics": GN + "Iran+OR+Israel+OR+Russia+OR+Ukraine+OR+China+Taiwan+war+when:1d",
    "GoogleNews·US data": GN + "CPI+OR+inflation+OR+%22jobs+report%22+OR+payrolls+OR+PCE+when:1d",
    "GoogleNews·oil": GN + "oil+prices+OR+OPEC+OR+Brent+OR+crude+when:1d",
    "GoogleNews·Hormuz": GN + "%22Strait+of+Hormuz%22+OR+%22Red+Sea%22+OR+Houthi+OR+tanker+when:2d",
    "GoogleNews·Iran nuclear": GN + "Iran+nuclear+OR+IAEA+OR+%22Iran+talks%22+OR+%22Iran+sanctions%22+when:2d",
    "GoogleNews·trade": GN + "tariffs+OR+%22trade+war%22+OR+Trump+tariff+when:1d",
    "GoogleNews·central banks": GN + "%22central+bank%22+gold+OR+BRICS+OR+dedollarization+OR+PBOC+gold+when:3d",
    "GoogleNews·dollar": GN + "%22dollar+index%22+OR+%22Treasury+yields%22+OR+%22US+debt%22+when:1d",
    "GoogleNews·فارسی": GNFA + "%D8%B7%D9%84%D8%A7+OR+%D8%AF%D9%84%D8%A7%D8%B1+OR+%D8%B3%DA%A9%D9%87+OR+%D8%A8%D8%A7%D9%86%DA%A9+%D9%85%D8%B1%DA%A9%D8%B2%DB%8C+when:1d",
    "GoogleNews·دلار و ارز": GNFA + "%D9%82%DB%8C%D9%85%D8%AA+%D8%AF%D9%84%D8%A7%D8%B1+OR+%D8%A8%D8%A7%D8%B2%D8%A7%D8%B1+%D8%A7%D8%B1%D8%B2+OR+%D9%86%D8%B1%D8%AE+%D8%A7%D8%B1%D8%B2+OR+%D8%AF%D9%84%D8%A7%D8%B1+%D8%A2%D8%B2%D8%A7%D8%AF+when:1d",
    "GoogleNews·مذاکره و تحریم": GNFA + "%D9%85%D8%B0%D8%A7%DA%A9%D8%B1%D9%87+%D8%A7%DB%8C%D8%B1%D8%A7%D9%86+%D8%A2%D9%85%D8%B1%DB%8C%DA%A9%D8%A7+OR+%D8%AA%D9%88%D8%A7%D9%81%D9%82+%D9%87%D8%B3%D8%AA%D9%87%E2%80%8C%D8%A7%DB%8C+OR+%D8%AA%D8%AD%D8%B1%DB%8C%D9%85+%D8%A7%DB%8C%D8%B1%D8%A7%D9%86+OR+%D8%B9%D8%B1%D8%A7%D9%82%DA%86%DB%8C+when:1d",
    "GoogleNews·بانک مرکزی و سکه": GNFA + "%D8%A8%D8%A7%D9%86%DA%A9+%D9%85%D8%B1%DA%A9%D8%B2%DB%8C+%D8%A7%D8%B1%D8%B2+OR+%D9%85%D8%B1%DA%A9%D8%B2+%D9%85%D8%A8%D8%A7%D8%AF%D9%84%D9%87+OR+%D8%AD%D8%B1%D8%A7%D8%AC+%D8%B3%DA%A9%D9%87+OR+%D9%BE%DB%8C%D8%B4%E2%80%8C%D9%81%D8%B1%D9%88%D8%B4+%D8%B3%DA%A9%D9%87+OR+%D8%A8%D8%A7%D8%B2%D8%A7%D8%B1+%D8%B7%D9%84%D8%A7+when:1d",
    "GoogleNews·gold desks": GN + "gold+OR+XAU+site:kitco.com+OR+site:fxstreet.com+OR+site:reuters.com+OR+site:bloomberg.com+when:1d",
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
    # pattern, weight, direction for gold (+ up, - down, ? depends), Persian tag
    (r"\b(bank (failure|failed|collapse|run)|fdic|closed by regulators|receivership|bank seized|bank rescue)\b", 4, "+", "بحران بانکی"),
    (r"\b(rate cut|cuts rates|dovish|easing|pause)\b", 2, "+", "سیاست پولی انبساطی"),
    (r"\b(rate hike|raises rates|hawkish|tightening)\b", 2, "-", "سیاست پولی انقباضی"),
    (r"\b(powell|fomc|federal reserve|fed (chair|minutes|decision|governor)|fed's)\b", 2, "?", "فدرال رزرو"),
    (r"\b(nonfarm|non-farm|payrolls|jobs report|jobless claims|pce|u\.?s\.? (cpi|inflation|gdp|retail sales|unemployment)|(cpi|inflation|gdp|retail sales|unemployment)\b.{0,40}\b(u\.?s\.?|america|fed))\b", 2, "?", "دادهٔ اقتصادی آمریکا"),
    (r"\b(war|missile|airstrike|strikes? on|attack|invasion|escalat|drone|bombing|troops|military)\w*", 2, "+", "ژئوپلیتیک"),
    (r"\b(ceasefire|peace (deal|talks|agreement)|truce|de-escalat)\w*", 2, "-", "کاهش تنش"),
    (r"\b(iran|israel|tehran|gaza|lebanon|hezbollah)\b", 2, "+", "ایران/خاورمیانه"),
    (r"\b(hormuz|persian gulf|gulf of oman|bab el-mandeb|red sea shipping)\w*", 2, "+", "تنگهٔ هرمز/کشتیرانی"),
    (r"\b(nuclear|iaea|enrichment|snapback)\b", 2, "+", "پروندهٔ هسته‌ای"),
    (r"\b(sanction)\w*", 2, "+", "تحریم"),
    (r"\b(oil|crude|brent|wti|opec)\b", 2, "?", "نفت"),
    (r"\b(opec\+? (agrees?|cuts?|hikes?|raises?|decision|meeting|output)|output (cut|hike))\w*", 2, "?", "تصمیم اوپک"),
    (r"\b(oil (surge|jump|spike|soar)|crude (surge|jump|spike|soar)|supply disruption)\w*", 1, "+", "جهش نفت/تورم"),
    (r"\b(russia|ukraine|putin|zelensky|kremlin)\b", 1, "+", "روسیه/اوکراین"),
    (r"\b(china|taiwan|beijing|xi jinping|north korea)\b", 1, "?", "چین/شرق آسیا"),
    (r"\b(tariff|trade war|trade deal|export ban)\w*", 2, "+", "جنگ تجاری"),
    (r"\b(trump)\b", 1, "?", "ترامپ"),
    (r"\b(central bank(s)? (buy|purchas|add)|pboc|reserves|brics|de-?dollari[sz]ation)\w*", 2, "+", "خرید بانک‌های مرکزی"),
    (r"\b(dollar (rall|surge|jump|strength|gains)|dxy|dollar index)\w*", 1, "-", "دلار جهانی"),
    (r"\b(dollar (slump|falls|weak|drops|slides))\w*", 1, "+", "ضعف دلار"),
    (r"\b(treasury yields?|bond yields?|10-year|real yields?)\b", 1, "?", "بازده اوراق"),
    (r"\b(gold|bullion|xau|precious metals?|safe[- ]haven)\b", 1, "?", "طلا"),
    (r"\b(gold etf|spdr|gld)\b", 1, "?", "صندوق‌های طلا"),
    (r"\b(recession|default|crisis|crash|selloff|sell-off|panic|turmoil)\b", 2, "+", "ریسک بحران"),
    (r"\b(shutdown|debt ceiling|downgrade|deficit)\b", 1, "+", "ریسک مالی/سیاسی آمریکا"),
    (r"\b(ecb|lagarde|boj|bank of japan|bank of england)\b", 1, "?", "بانک‌های مرکزی دیگر"),
    # Persian (Iranian domestic market)
    (r"(طلا|سکه|مثقال|دلار|ارز|ریال|بانک مرکزی|حراج|پیش.?فروش|نرخ ارز|مرکز مبادله)", 2, "?", "بازار داخلی ایران"),
    (r"(تحریم|مذاکره|توافق|حمله|جنگ|تنش|اسنپ.?بک|آژانس)", 2, "?", "سیاست ایران"),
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


MARKET_TAGS = {"طلا", "فدرال رزرو", "دادهٔ اقتصادی آمریکا", "نفت", "جهش نفت/تورم", "دلار جهانی", "ضعف دلار", "بازده اوراق",
               "بحران بانکی", "سیاست پولی انبساطی", "سیاست پولی انقباضی", "خرید بانک‌های مرکزی", "صندوق‌های طلا",
               "تنگهٔ هرمز/کشتیرانی", "بازار داخلی ایران", "ریسک بحران", "جنگ تجاری", "تحریم"}


def score(title):
    t = title.lower()
    s, tags, dirs = 0, [], []
    for pat, w, d, fa in RULES:
        if re.search(pat, t):
            s += w; tags.append(fa); dirs.append(d)
    # de-escalation wording flips the geopolitical tags to "negative for gold"
    if re.search(r"\b(reopen|resum|transits? (rise|increase|jump|recover)|(increased|rising|higher) (hormuz )?(transits?|traffic|shipments?)|traffic (rise|increase|recover)|eases?|easing tension|calm|deal reached|agreement reached|truce)\w*", t):
        dirs = ["-" if (tg in ("تنگهٔ هرمز/کشتیرانی", "ژئوپلیتیک", "ایران/خاورمیانه") and d == "+") else d for tg, d in zip(tags, dirs)]
    if re.search(r"\b(oil|crude|brent)\b.*\b(fall|drop|slid|slump|tumbl|loss|lower|declin)\w*", t):
        dirs = ["-" if tg in ("نفت", "جهش نفت/تورم") and d != "-" else d for tg, d in zip(tags, dirs)]
    if s and not MARKET_TAGS.intersection(tags):
        s = min(s, 3)  # pure politics/war chatter without a market link: never an instant alert alone
    if "بحران بانکی" in tags:
        s = max(s, 4)
    if "تنگهٔ هرمز/کشتیرانی" in tags and re.search(r"\b(attack|mine|seiz|clos|block|strike|explo|hit|sink|halt|disrupt|reopen)\w*", t):
        s = max(s, 4)
    if "ایران/خاورمیانه" in tags and {"کاهش تنش", "ژئوپلیتیک", "تحریم", "پروندهٔ هسته‌ای"} & set(tags):
        s = max(s, 4)  # Iran war/peace/sanctions move both the ounce and Tehran's dollar
    if re.search(r"\b(poll|survey|opinion|op-ed|explainer|podcast|how to|what to know|quiz|horoscope)\b", t):
        s -= 2
    # ---- v2 relevance: boosts for direct shocks first, then caps (caps always win)
    core_ship = re.search(r"\b(hormuz|tankers?|shipping|oil (field|facilit|terminal|export|infrastructure)|aramco|abqaiq|refiner)\w*", t)
    direct = re.search(r"\b(iran\w*|tehran|irgc|u\.?s\.? (strike|military|navy|forces)|pentagon)\b", t)
    if "تنگهٔ هرمز/کشتیرانی" in tags and re.search(r"\b(clos(ed|ure|es)|block|mine[sd]?|seiz|explo|sink|struck|hit|attack|halt)\w*", t):
        s = max(s, 6)
    if "تنگهٔ هرمز/کشتیرانی" in tags and re.search(r"\b(reopen|resum|transits? (rise|resume)|deal)\w*", t):
        s = max(s, 6)
    if re.search(r"\b(fed|fomc|powell|warsh|federal reserve)\b.{0,40}\b(cut|cuts|raised|raises|hiked|hikes|holds|held|keeps|kept|leaves|left)\b.{0,20}\b(rates?|interest)", t):
        s = max(s, 6)
    if re.search(r"\b(payrolls|nonfarm|jobs report|cpi|pce)\b.{0,40}\b(beat|miss|surge|jump|slow|cool|hot|rise[sn]?|rose|fell|fall|unexpected)\w*", t):
        s = max(s, 6)
    if "بحران بانکی" in tags:
        s = max(s, 7)
    if re.search(r"\b(houthis?|yemen\w*|saudi|riyadh|gaza|hamas|hezbollah|lebanon|syria|sudan|somalia|libya)\b", t) and not core_ship and not direct:
        s = min(s, 2); tags.append("درگیری منطقه‌ای (کم‌اثر بر انس)"); dirs.append("?")
    if re.search(r"(₹|\brs\.? ?\d|\b(india|indian|rbi|sitharaman|rupee|lakh|crore|dalal|sensex|nifty|fii|pakistan|nigeria|philippines?|malaysia|kerala|mumbai|vietnam|sri lanka)\b)", t):
        s = min(s, 2)  # other countries' local markets say nothing about the ounce
    if re.search(r"\b(crypto|bitcoin|binance)\b", t):
        s = min(s, 2)
    if re.search(r"\b(week ahead|this week|preview|what to watch|what to expect|key (events|factors)|outlook|explained|analysis|forecast|prediction|expected to|could|may)\b", t):
        s = min(s, 3)  # previews and speculation: the calendar covers the event itself
    if re.search(r"\biran\w*\b.*\b(inflation|food|prices|rial|economy|economic crisis|protest|wages|poverty)\b", t) and not core_ship:
        s = min(s, 3); tags.append("اقتصاد داخلی ایران"); dirs.append("?")
    if set(tags) <= {"طلا", "صندوق‌های طلا", "ریسک بحران", "ترامپ", "چین/شرق آسیا", "روسیه/اوکراین"}:
        s = min(s, 3)  # 'gold rose/fell' reports describe a move, they don't cause it
    return s, tags, dirs


# channel = the economic route by which a story can move the ounce (used for learning measured reactions)
CHANNELS = [("بحران بانکی", "بحران بانکی"), ("سیاست پولی انقباضی", "فدرال رزرو و نرخ بهره"), ("سیاست پولی انبساطی", "فدرال رزرو و نرخ بهره"),
            ("فدرال رزرو", "فدرال رزرو و نرخ بهره"), ("دادهٔ اقتصادی آمریکا", "دادهٔ اقتصادی آمریکا"),
            ("تنگهٔ هرمز/کشتیرانی", "هرمز و عرضهٔ نفت"), ("کاهش تنش", "جنگ/صلح ایران و آمریکا"), ("ایران/خاورمیانه", "جنگ/صلح ایران و آمریکا"),
            ("پروندهٔ هسته‌ای", "جنگ/صلح ایران و آمریکا"), ("خرید بانک‌های مرکزی", "خرید بانک‌های مرکزی"),
            ("جنگ تجاری", "تعرفه و جنگ تجاری"), ("نفت", "قیمت نفت"), ("دلار جهانی", "دلار و بازده اوراق"), ("ضعف دلار", "دلار و بازده اوراق"),
            ("بازده اوراق", "دلار و بازده اوراق"), ("روسیه/اوکراین", "روسیه و اوکراین"), ("درگیری منطقه‌ای (کم‌اثر بر انس)", "درگیری منطقه‌ای"),
            ("بازار داخلی ایران", "بازار داخلی ایران"), ("اقتصاد داخلی ایران", "بازار داخلی ایران"),
            ("سیاست ایران", "جنگ/صلح ایران و آمریکا")]


def channel(item):
    tg = item.get("tags", [])
    for tag, ch in CHANNELS:
        if tag in tg: return ch
    return "سایر"


def net_dir(item):
    d = [x for x in item.get("dirs", []) if x in "+-"]
    if not d: return None
    k = d.count("+") - d.count("-")
    return "+" if k > 0 else "-" if k < 0 else None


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
    for it in items:
        if it["score"] >= 3 and len([x for x in items if x.get("title_fa")]) < 70:
            it["title_fa"] = translate(clean_title(it["title"]))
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


# ---------------------------------------------------------------- translation (reliable)
TR_CACHE = DATA / "tr_cache.json"


def _load_tr():
    try:
        return json.loads(TR_CACHE.read_text(encoding="utf-8"))
    except Exception:
        return {}


_TR = _load_tr()


def _has_fa(t):
    return bool(re.search(r"[\u0600-\u06FF]", t or ""))


def translate(text: str) -> str:
    """English → Persian. Google (2 tries) → MyMemory fallback. Cached on disk."""
    if not text or _has_fa(text):
        return text
    if text in _TR:
        return _TR[text]
    import time
    out = None
    for i in range(2):
        try:
            r = requests.get("https://translate.googleapis.com/translate_a/single",
                             params={"client": "gtx", "sl": "en", "tl": "fa", "dt": "t", "q": text}, timeout=10)
            if r.status_code == 200:
                out = "".join(seg[0] for seg in r.json()[0] if seg and seg[0])
                if _has_fa(out): break
            else:
                print("translate google", r.status_code)
        except Exception as e:  # noqa
            print("translate google error", str(e)[:80])
        time.sleep(1.5 * (i + 1))
    if not _has_fa(out or ""):
        try:
            r = requests.get("https://api.mymemory.translated.net/get", params={"q": text[:480], "langpair": "en|fa"}, timeout=12)
            cand = r.json().get("responseData", {}).get("translatedText", "")
            if _has_fa(cand): out = cand
            else: print("translate mymemory failed", r.status_code)
        except Exception as e:  # noqa
            print("translate mymemory error", str(e)[:80])
    if _has_fa(out or ""):
        _TR[text] = out
        if len(_TR) > 3000:
            for k in list(_TR)[:1000]: _TR.pop(k)
        TR_CACHE.write_text(json.dumps(_TR, ensure_ascii=False), encoding="utf-8")
        return out
    return text


def clean_title(t):
    return re.sub(r"\s+-\s+[^-]{2,40}$", "", t)
