"""Measured news impact: did the ounce actually react to a story, and what has this kind of story done before?

Reaction = spot move from the publish minute to +N minutes, divided by the normal move for that hour
(sigma_by_hour from the 2-year hourly backtest, scaled to N minutes). |z| < 1 means "inside normal noise".
Every story with score >= 4 is logged once its 60-minute window has closed during market hours; per-channel
averages of |z| then tell us which kinds of news really move gold (and which, like regional skirmishes, don't).
Caveat stated to the user: other news in the same window can be the real cause.
"""
from __future__ import annotations

import json
import math
from datetime import datetime, timezone, timedelta

import numpy as np
import pandas as pd

from .data import DATA

LOG = DATA / "impact_log.json"
CALIB = DATA / "intraday_calib.json"


def _spot():
    try:
        s = pd.read_csv(DATA / "spot.csv", header=None, names=["time", "px", "dxy"])
        s["time"] = pd.to_datetime(s["time"], utc=True)
        return s.dropna(subset=["px"]).drop_duplicates("time").set_index("time")["px"].sort_index()
    except Exception:
        return pd.Series(dtype=float)


def _sigma(ts: pd.Timestamp, minutes: int) -> float | None:
    try:
        cal = json.loads(CALIB.read_text(encoding="utf-8"))
        sh = cal["sigma_by_hour"].get(str(ts.hour)) or cal["sigma_by_hour"].get(ts.hour)
        return float(sh) * math.sqrt(minutes / 60)
    except Exception:
        return None


def reaction(item: dict, minutes: int = 60, spot: pd.Series | None = None) -> dict | None:
    """Move of the ounce from publish time to +minutes (or to now if the window is still open, min 15 min).
    None when the market was closed / no prices around the publish time."""
    if not item.get("time"): return None
    spot = _spot() if spot is None else spot
    if spot.empty: return None
    t0 = pd.Timestamp(item["time"]).tz_convert("UTC")
    now = pd.Timestamp.now(tz="UTC")
    t1 = min(t0 + pd.Timedelta(minutes=minutes), now)
    span = (t1 - t0).total_seconds() / 60
    if span < 15: return None
    before = spot[(spot.index < t0) & (spot.index >= t0 - pd.Timedelta(minutes=10))]
    after = spot[(spot.index <= t1) & (spot.index > t1 - pd.Timedelta(minutes=10))]
    if before.empty or after.empty: return None  # market closed or no data
    p0, p1 = float(before.iloc[-1]), float(after.iloc[-1])
    if p0 == p1 and len(spot[(spot.index > t0) & (spot.index <= t1)].unique()) <= 1:
        return None  # frozen price = closed market
    win = spot[(spot.index >= t0) & (spot.index <= t1)]
    sg = _sigma(t0, int(span))
    r = math.log(p1 / p0)
    z = r / sg if sg else None
    return {"p0": p0, "p1": p1, "usd": p1 - p0, "pct": r * 100, "z": z, "minutes": int(span),
            "hi": float(win.max()), "lo": float(win.min()), "complete": span >= minutes - 1}


# ------------------------------------------------------------------ Tehran free dollar
IRAN_CH = {"جنگ/صلح ایران و آمریکا", "بازار داخلی ایران", "هرمز و عرضهٔ نفت"}


def _dollar():
    """Free-market dollar from live.csv (Tehran local time) as a UTC series."""
    try:
        d = pd.read_csv(DATA / "live.csv", usecols=["time", "dollar"]).dropna()
        d["time"] = pd.to_datetime(d["time"]).dt.tz_localize("Asia/Tehran").dt.tz_convert("UTC")
        return d.drop_duplicates("time").set_index("time")["dollar"].astype(float).sort_index()
    except Exception:
        return pd.Series(dtype=float)


def _dollar_sigma(d: pd.Series, minutes: int) -> float | None:
    """Typical |log move| of the dollar over `minutes`, from moments when the Tehran market was trading."""
    if len(d) < 300:
        return None
    r = d.resample("5min").last().ffill()
    ch = np.log(r).diff(max(1, minutes // 5)).dropna()
    ch = ch[ch != 0]  # only windows in which the price actually traded
    return float(ch.std()) if len(ch) >= 200 else None


def dollar_reaction(item: dict, minutes: int = 60, d: pd.Series | None = None) -> dict | None:
    """Move of the Tehran free dollar after a story. None when the Iranian market was closed or no data."""
    if not item.get("time"): return None
    d = _dollar() if d is None else d
    if d.empty: return None
    t0 = pd.Timestamp(item["time"]).tz_convert("UTC")
    t1 = min(t0 + pd.Timedelta(minutes=minutes), pd.Timestamp.now(tz="UTC"))
    if (t1 - t0).total_seconds() < 900: return None
    before = d[(d.index < t0) & (d.index >= t0 - pd.Timedelta(minutes=30))]
    after = d[(d.index <= t1) & (d.index > t1 - pd.Timedelta(minutes=30))]
    if before.empty or after.empty: return None
    win = d[(d.index >= t0 - pd.Timedelta(minutes=30)) & (d.index <= t1)]
    if win.nunique() <= 1 and t0.tz_convert("Asia/Tehran").hour not in range(10, 18):
        return None  # frozen outside Tehran trading hours = closed
    p0, p1 = float(before.iloc[-1]), float(after.iloc[-1])
    r = math.log(p1 / p0); sg = _dollar_sigma(d, minutes)
    return {"p0": p0, "p1": p1, "pct": r * 100, "toman": (p1 - p0) / 10, "z": (r / sg) if sg else None}


def dollar_label(rd: dict | None) -> str:
    if rd is None:
        return ""
    z = rd["z"]
    lvl = ("" if z is None else "در حد نوسان عادی" if abs(z) < 1 else f"{abs(z):.1f} برابر نوسان عادی" + (" ← <b>اثر قوی</b>" if abs(z) >= 2 else ""))
    return f"💵 <b>دلار آزاد تهران</b> ۶۰ دقیقه بعد: {rd['toman']:+,.0f} تومان ({rd['pct']:+.2f}%)" + (f" — {lvl}" if lvl else "")


def label(rx: dict | None, market_open: bool = True) -> str:
    if rx is None:
        return ("📊 <b>واکنش واقعی بازار:</b> بازار جهانی بسته است؛ اثر واقعی بعد از بازگشایی سنجیده می‌شود."
                if not market_open else "📊 <b>واکنش واقعی بازار:</b> هنوز زود است (کمتر از ۱۵ دقیقه از انتشار).")
    z = rx["z"]
    if z is None:
        lvl = ""
    elif abs(z) < 1:
        lvl = "در حد نوسان عادی ← <b>بازار به این خبر اهمیت نداده</b>"
    elif abs(z) < 2:
        lvl = f"{abs(z):.1f} برابر نوسان عادی ← اثر متوسط"
    else:
        lvl = f"{abs(z):.1f} برابر نوسان عادی ← <b>اثر قوی</b>"
    return (f"📊 <b>واکنش واقعی بازار</b> ({rx['minutes']} دقیقه بعد از انتشار): انس {rx['usd']:+.1f}$ ({rx['pct']:+.2f}%) — {lvl}"
            f"\n<i>(ممکن است خبر دیگری در همین فاصله علت اصلی باشد)</i>")


# ------------------------------------------------------------------ learning log
def _load():
    try: return json.loads(LOG.read_text(encoding="utf-8"))
    except Exception: return {}


def update(items: list, channel_fn, dir_fn) -> int:
    """Log the 60-min reaction (ounce, and the Tehran dollar for Iran-related stories) once the window has closed."""
    log, spot, dol, added = _load(), _spot(), _dollar(), 0
    now = datetime.now(timezone.utc)
    for i in items:
        if not i.get("time") or i["id"] in log: continue
        ch = channel_fn(i)
        # Persian/domestic stories score low for the ounce but can move Tehran's dollar: measure only the dollar
        dollar_only = i.get("score", 0) < 4
        if dollar_only and not (ch in IRAN_CH and i.get("score", 0) >= 2): continue
        t = datetime.fromisoformat(i["time"])
        if not (timedelta(minutes=61) <= now - t <= timedelta(hours=30)): continue
        rx = None if dollar_only else reaction(i, 60, spot)
        rd = dollar_reaction(i, 60, dol) if ch in IRAN_CH else None
        has_o = bool(rx and rx["z"] is not None)
        has_d = bool(rd and rd["z"] is not None)
        if not has_o and not has_d:
            log[i["id"]] = {"t": i["time"], "skip": 1}; continue  # closed markets: remember, don't count
        e = {"t": i["time"], "ch": ch, "dir": dir_fn(i), "s": i["score"], "title": i["title"][:120]}
        if has_o: e.update(z=round(rx["z"], 2), usd=round(rx["usd"], 2))
        if has_d: e.update(zd=round(rd["z"], 2), dpct=round(rd["pct"], 3))
        log[i["id"]] = e
        added += 1
    if added or len(log) > 3000:
        keep = sorted(log.items(), key=lambda kv: kv[1]["t"])[-3000:]
        LOG.write_text(json.dumps(dict(keep), ensure_ascii=False), encoding="utf-8")
    return added


def stats() -> dict:
    """Per channel: n, mean |z|, share of strong (|z|>=2), share where gold moved the way the rule predicted."""
    out = {}
    for v in _load().values():
        if v.get("skip") or v.get("z") is None: continue
        d = out.setdefault(v["ch"], {"n": 0, "az": 0.0, "big": 0, "hit": 0, "nd": 0})
        d["n"] += 1; d["az"] += abs(v["z"]); d["big"] += abs(v["z"]) >= 2
        if v.get("dir") in ("+", "-") and abs(v["z"]) >= 0.5:
            d["nd"] += 1; d["hit"] += (v["z"] > 0) == (v["dir"] == "+")
    for d in out.values():
        d["az"] = d["az"] / d["n"]
    return out


def history_line(ch: str, st: dict | None = None) -> str:
    d = (st if st is not None else stats()).get(ch)
    if not d or d["n"] < 6:
        n = d["n"] if d else 0
        return f"🧾 سابقهٔ «{ch}»: هنوز داده کافی نیست ({n} خبر سنجیده‌شده؛ از ۶ به بعد آمار می‌دهم)."
    s = (f"🧾 <b>سابقهٔ «{ch}»</b> ({d['n']} خبر سنجیده‌شده): میانگین حرکت انس در ۱ ساعت بعد {d['az']:.1f} برابر نوسان عادی؛ "
         f"{d['big'] / d['n'] * 100:.0f}% موارد اثر قوی")
    if d["nd"] >= 6:
        s += f"؛ جهت پیش‌بینی‌شده در {d['hit'] / d['nd'] * 100:.0f}% موارد درست بوده"
    return s + "."


def dollar_stats() -> dict:
    """Per channel: how much the Tehran free dollar moved in the hour after a story (|z|), and how often strongly."""
    out = {}
    for v in _load().values():
        if v.get("zd") is None: continue
        d = out.setdefault(v["ch"], {"n": 0, "az": 0.0, "big": 0, "up": 0})
        d["n"] += 1; d["az"] += abs(v["zd"]); d["big"] += abs(v["zd"]) >= 2; d["up"] += v["zd"] > 0
    for d in out.values():
        d["az"] = d["az"] / d["n"]
    return out
