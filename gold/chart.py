"""Intraday ounce chart analysis (COMEX gold futures, 5-min bars → 15-min)."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from .data import DATA
from .model import rsi


def analyze() -> dict:
    import yfinance as yf
    h = yf.Ticker("GC=F").history(period="5d", interval="5m")
    if not len(h):
        return {}
    h.index = h.index.tz_convert("America/New_York")
    b = h.resample("15min").agg({"Open": "first", "High": "max", "Low": "min", "Close": "last"}).dropna()
    c = b["Close"]
    ema20, ema50 = c.ewm(span=20).mean(), c.ewm(span=50).mean()
    tr = pd.concat([b.High - b.Low, (b.High - c.shift()).abs(), (b.Low - c.shift()).abs()], axis=1).max(axis=1)
    atr = tr.rolling(14).mean()
    # trading day = 18:00 NY to 17:00 NY
    day = (b.index - pd.Timedelta(hours=18)).date
    today = b[day == day[-1]]
    prev = b[day == sorted(set(day))[-2]] if len(set(day)) > 1 else today
    last = float(c.iloc[-1])
    r = float(rsi(c).iloc[-1])
    trend = "صعودی" if last > ema20.iloc[-1] > ema50.iloc[-1] else "نزولی" if last < ema20.iloc[-1] < ema50.iloc[-1] else "خنثی/رنج"
    out = {
        "time_ny": str(b.index[-1]), "last": last, "rsi15": round(r, 1), "trend15": trend,
        "ema20": float(ema20.iloc[-1]), "ema50": float(ema50.iloc[-1]), "atr15": float(atr.iloc[-1]),
        "today_high": float(today.High.max()), "today_low": float(today.Low.min()), "today_open": float(today.Open.iloc[0]),
        "prev_high": float(prev.High.max()), "prev_low": float(prev.Low.min()), "prev_close": float(prev.Close.iloc[-1]),
        "chg_1h": float(c.iloc[-1] / c.iloc[-5] - 1) * 100 if len(c) > 5 else None,
        "chg_day": float(last / prev.Close.iloc[-1] - 1) * 100,
        "bars_age_min": round((datetime.now(timezone.utc) - b.index[-1].tz_convert("UTC")).total_seconds() / 60, 1),
    }
    # pivots (classic, previous day)
    P = (out["prev_high"] + out["prev_low"] + out["prev_close"]) / 3
    out["pivot"] = P; out["R1"] = 2 * P - out["prev_low"]; out["S1"] = 2 * P - out["prev_high"]
    out["R2"] = P + (out["prev_high"] - out["prev_low"]); out["S2"] = P - (out["prev_high"] - out["prev_low"])
    events = []
    if last > out["prev_high"]: events.append("شکست سقف دیروز")
    if last < out["prev_low"]: events.append("شکست کف دیروز")
    if r > 70: events.append("اشباع خرید (RSI>70)")
    if r < 30: events.append("اشباع فروش (RSI<30)")
    out["events"] = events
    (DATA / "chart.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


def chart_text(a: dict, market_open=True) -> str:
    if not a:
        return "دادهٔ نمودار در دسترس نیست."
    L = ["<b>📈 نمودار انس (۱۵ دقیقه‌ای، قرارداد آتی COMEX)</b>"]
    if not market_open:
        L.append("<i>بازار بسته است؛ این آخرین وضعیت قبل از تعطیلی است.</i>")
    L.append(f"قیمت: <b>${a['last']:,.1f}</b> · روز: {a['chg_day']:+.2f}%" + (f" · ۱ساعت: {a['chg_1h']:+.2f}%" if a.get('chg_1h') is not None else ""))
    L.append(f"روند ۱۵ دقیقه‌ای: <b>{a['trend15']}</b> · RSI: {a['rsi15']} · نوسان هر کندل (ATR): ${a['atr15']:.1f}")
    L.append(f"امروز: کف ${a['today_low']:,.1f} · سقف ${a['today_high']:,.1f}")
    L.append(f"سطوح: S2 ${a['S2']:,.0f} · S1 ${a['S1']:,.0f} · پیوت ${a['pivot']:,.0f} · R1 ${a['R1']:,.0f} · R2 ${a['R2']:,.0f}")
    if a["events"]:
        L.append("⚡️ " + "، ".join(a["events"]))
    return "\n".join(L)
