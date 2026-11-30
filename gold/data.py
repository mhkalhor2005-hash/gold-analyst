"""Data collection: global gold, DXY, yields (Yahoo/FRED) and Iran market (tgju, with fallbacks).

All Iranian prices are stored in RIAL internally; the UI shows Toman.
"""
from __future__ import annotations

import io
import json
import re
import time
from pathlib import Path

import pandas as pd
import requests

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
DEBUG = ROOT / "debug"
DATA.mkdir(exist_ok=True)

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
      "Accept": "application/json,text/html,*/*"}

OUNCE_G = 31.1034768
MESGHAL_DIVISOR = 9.5742  # مظنه = انس × دلار ÷ 9.5742

# tgju slugs
TGJU = {
    "dollar": "price_dollar_rl",   # دلار آزاد
    "geram18": "geram18",          # طلای ۱۸ عیار (گرم)
    "mesghal": "mesghal",          # مثقال
    "sekee": "sekee",              # سکه امامی
    "ons": "ons",                  # انس
}

_FA_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def num(x) -> float | None:
    if x is None:
        return None
    if isinstance(x, (int, float)):
        return float(x)
    s = re.sub(r"<[^>]+>", "", str(x)).translate(_FA_DIGITS)
    s = s.replace(",", "").replace("٬", "").strip()
    m = re.search(r"-?\d+(\.\d+)?", s)
    return float(m.group(0)) if m else None


def _get(url, **kw):
    for i in range(3):
        try:
            r = requests.get(url, headers=UA, timeout=25, **kw)
            if r.status_code == 200:
                return r
        except requests.RequestException:
            pass
        time.sleep(2 * (i + 1))
    return None


def _debug(name, text):
    DEBUG.mkdir(exist_ok=True)
    (DEBUG / name).write_text(text[:20000], encoding="utf-8")


# ---------------------------------------------------------------- global
def global_history(period="15y") -> pd.DataFrame:
    """Daily close for gold futures, DXY, US10Y nominal; FRED 10y real yield."""
    import yfinance as yf

    tickers = {"ounce": "GC=F", "dxy": "DX-Y.NYB", "us10y": "^TNX", "silver": "SI=F"}
    frames = {}
    for k, t in tickers.items():
        try:
            h = yf.Ticker(t).history(period=period, interval="1d", auto_adjust=False)
            if len(h):
                s = h["Close"].copy()
                s.index = pd.to_datetime(s.index).tz_localize(None).normalize()
                frames[k] = s
        except Exception as e:  # noqa
            print("yfinance failed", t, e)
    df = pd.DataFrame(frames)
    r = _get("https://fred.stlouisfed.org/graph/fredgraph.csv?id=DFII10")
    if r is not None:
        try:
            f = pd.read_csv(io.StringIO(r.text))
            f.columns = ["date", "real10y"]
            f["date"] = pd.to_datetime(f["date"])
            f["real10y"] = pd.to_numeric(f["real10y"], errors="coerce")
            df = df.join(f.set_index("date")["real10y"], how="left")
        except Exception as e:  # noqa
            print("FRED parse failed", e)
    df.index.name = "date"
    return df.sort_index()


def spot_ounce() -> float | None:
    """Real-time XAU/USD spot (Swissquote broker feed, mid of best bid/ask)."""
    r = _get("https://forex-data-feed.swissquote.com/public-quotes/bboquotes/instrument/XAU/USD")
    if r is None:
        return None
    try:
        quotes = [p for q in r.json() for p in q.get("spreadProfilePrices", [])]
        best = min(quotes, key=lambda p: p["ask"] - p["bid"])
        return round((best["bid"] + best["ask"]) / 2, 2)
    except Exception:
        return None


def global_live() -> dict:
    """Latest intraday values (≈ real time during market hours)."""
    import yfinance as yf

    out = {}
    sp = spot_ounce()
    if sp:
        out["spot"] = sp
    for k, t in {"ounce": "GC=F", "dxy": "DX-Y.NYB", "silver": "SI=F"}.items():
        try:
            h = yf.Ticker(t).history(period="2d", interval="5m")
            if len(h):
                out[k] = float(h["Close"].iloc[-1])
        except Exception as e:  # noqa
            print("live failed", t, e)
    return out


# ---------------------------------------------------------------- Iran
def iran_live() -> dict:
    """Current free-market prices in rial. Tries tgju, then bonbast-style fallbacks."""
    out = {}
    r = _get("https://call1.tgju.org/ajax.json")
    if r is not None:
        try:
            cur = r.json().get("current", {})
            for k, slug in TGJU.items():
                if slug in cur:
                    v = cur[slug]
                    out[k] = num(v.get("p") if isinstance(v, dict) else v)
        except Exception as e:  # noqa
            _debug("tgju_live.txt", r.text)
            print("tgju live parse failed", e)
    else:
        print("tgju live unreachable")
    if "dollar" not in out or "geram18" not in out:
        for k, slug in TGJU.items():
            if k in out:
                continue
            r = _get(f"https://www.tgju.org/profile/{slug}")
            if r is None:
                continue
            m = re.search(r'data-col="info\.last_trade\.PDrCotVal"[^>]*>([^<]+)<', r.text)
            if m:
                out[k] = num(m.group(1))
    if out.get("ons") and out["ons"] > 100000:  # sanity
        out.pop("ons")
    return {k: v for k, v in out.items() if v}


def iran_history(slug: str, pages: int = 40) -> pd.Series:
    """Daily close history (rial) from tgju's table API."""
    rows = []
    for p in range(pages):
        url = (f"https://api.tgju.org/v1/market/indicator/summary-table-data/{slug}"
               f"?lang=fa&order_dir=desc&start={p*100}&length=100&draw={p+1}")
        r = _get(url)
        if r is None:
            break
        try:
            data = r.json().get("data", [])
        except Exception:
            _debug(f"tgju_hist_{slug}.txt", r.text)
            break
        if not data:
            break
        for row in data:
            # row: open, low, high, close, change, pct, gregorian date, jalali date
            cells = [re.sub(r"<[^>]+>", "", str(c)) for c in row]
            date = next((c for c in cells if re.match(r"\d{4}/\d{2}/\d{2}$", c.strip())
                         and c.strip().startswith(("19", "20"))), None)
            close = num(cells[3]) if len(cells) > 3 else None
            if date and close:
                rows.append((pd.to_datetime(date.strip()), close))
        time.sleep(0.5)
    if not rows:
        return pd.Series(dtype=float, name=slug)
    s = pd.Series(dict(rows)).sort_index()
    s = s[~s.index.duplicated()]
    s.name = slug
    return s


# ---------------------------------------------------------------- calc
def intrinsic(ounce_usd: float, dollar_rial: float) -> dict:
    g24 = ounce_usd * dollar_rial / OUNCE_G
    return {"g18": g24 * 0.75, "g24": g24, "mesghal": ounce_usd * dollar_rial / MESGHAL_DIVISOR}


def bubble(market: float | None, fair: float | None) -> float | None:
    if not market or not fair:
        return None
    return (market - fair) / fair * 100


def refresh_history() -> pd.DataFrame:
    """Rebuild data/history.csv (daily) from all sources; keeps old rows if a source fails."""
    path = DATA / "history.csv"
    old = pd.read_csv(path, parse_dates=["date"], index_col="date") if path.exists() else None
    g = global_history()
    parts = [g]
    for k in ("dollar", "geram18", "sekee"):
        s = iran_history(TGJU[k])
        if len(s):
            parts.append(s.rename(k))
        else:
            print("no Iran history for", k)
    df = pd.concat(parts, axis=1).sort_index()
    if old is not None:
        df = df.combine_first(old)
    df.index.name = "date"
    df = df[df.index >= "2008-01-01"]
    df.to_csv(path)
    return df
