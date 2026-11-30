"""Intraday ounce analysis in SPOT terms + 'why did it move' attribution.

Bars: COMEX futures (GC=F, Yahoo, ~10 min delayed) shifted by the measured futures-spot basis,
so every level is in the same units as the live spot price (Swissquote, real time).
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from .data import DATA
from .model import rsi


def _spot_series() -> pd.Series:
    p = DATA / "spot.csv"
    if not p.exists():
        return pd.Series(dtype=float)
    df = pd.read_csv(p, header=None, names=["t", "spot", "dxy"], on_bad_lines="skip")
    df["t"] = pd.to_datetime(df["t"], utc=True, errors="coerce")
    s = df.dropna(subset=["t"]).drop_duplicates("t", keep="last").set_index("t")["spot"].astype(float)
    return s[s.index >= s.index.max() - pd.Timedelta(days=4)] if len(s) else s


def _last(tk, period="2d", interval="5m"):
    import yfinance as yf
    try:
        h = yf.Ticker(tk).history(period=period, interval=interval)
        h.index = h.index.tz_convert("UTC")
        return h["Close"].dropna()
    except Exception:
        return pd.Series(dtype=float)


def _chg(s: pd.Series, minutes: int):
    if len(s) < 2:
        return None
    ref = s[s.index <= s.index[-1] - pd.Timedelta(minutes=minutes)]
    return None if ref.empty else float(s.iloc[-1] / ref.iloc[-1] - 1) * 100


def analyze(spot_now: float | None = None) -> dict:
    import yfinance as yf
    h = yf.Ticker("GC=F").history(period="5d", interval="5m")
    if not len(h):
        return {}
    h.index = h.index.tz_convert("UTC")
    fut1 = _last("GC=F", "1d", "1m")
    spot = _spot_series()
    # ---- basis (futures - spot), measured on matching minutes
    basis = None
    if len(spot) and len(fut1):
        j = pd.concat([fut1.rename("f"), spot.rename("s")], axis=1, join="inner").dropna()
        if len(j) >= 3:
            basis = float((j.f - j.s).tail(60).median())
    if basis is None and spot_now and len(fut1):
        basis = float(fut1.iloc[-1] - spot_now)
    basis = basis or 0.0
    b = h.resample("15min").agg({"Open": "first", "High": "max", "Low": "min", "Close": "last"}).dropna() - basis
    c = b["Close"].copy()
    if spot_now:  # live spot as the latest print
        c.iloc[-1] = spot_now
    ema20, ema50 = c.ewm(span=20).mean(), c.ewm(span=50).mean()
    tr = pd.concat([b.High - b.Low, (b.High - c.shift()).abs(), (b.Low - c.shift()).abs()], axis=1).max(axis=1)
    atr = tr.rolling(14).mean()
    ny = b.index.tz_convert("America/New_York")
    day = (ny - pd.Timedelta(hours=18)).date
    today, days = b[day == day[-1]], sorted(set(day))
    prev = b[day == days[-2]] if len(days) > 1 else today
    last = float(spot_now or c.iloc[-1])
    r = float(rsi(c).iloc[-1])
    trend = "صعودی" if last > ema20.iloc[-1] > ema50.iloc[-1] else "نزولی" if last < ema20.iloc[-1] < ema50.iloc[-1] else "خنثی/رنج"
    out = {
        "unit": "spot", "basis": round(basis, 2), "time_ny": str(ny[-1]), "last": last, "rsi15": round(r, 1), "trend15": trend,
        "ema20": float(ema20.iloc[-1]), "ema50": float(ema50.iloc[-1]), "atr15": float(atr.iloc[-1]),
        "today_high": max(float(today.High.max()), last), "today_low": min(float(today.Low.min()), last),
        "today_open": float(today.Open.iloc[0]),
        "prev_high": float(prev.High.max()), "prev_low": float(prev.Low.min()), "prev_close": float(prev.Close.iloc[-1]),
        "chg_day": float(last / prev.Close.iloc[-1] - 1) * 100,
        "chg_1h": _chg(spot, 60) if len(spot) > 30 else (float(c.iloc[-1] / c.iloc[-5] - 1) * 100 if len(c) > 5 else None),
        "chg_15m": _chg(spot, 15) if len(spot) > 10 else None,
    }
    P = (out["prev_high"] + out["prev_low"] + out["prev_close"]) / 3
    out.update(pivot=P, R1=2 * P - out["prev_low"], S1=2 * P - out["prev_high"],
               R2=P + (out["prev_high"] - out["prev_low"]), S2=P - (out["prev_high"] - out["prev_low"]))
    ev = []
    if last > out["prev_high"]: ev.append("شکست سقف دیروز")
    if last < out["prev_low"]: ev.append("شکست کف دیروز")
    if r > 70: ev.append("اشباع خرید (RSI>70)")
    if r < 30: ev.append("اشباع فروش (RSI<30)")
    out["events"] = ev
    out["drivers"] = drivers()
    (DATA / "chart.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


DRV = (("dxy", "DX-Y.NYB", "شاخص دلار"), ("us10y", "^TNX", "بازده اوراق ۱۰ ساله"), ("oil", "CL=F", "نفت"),
       ("silver", "SI=F", "نقره"), ("spx", "ES=F", "آتی سهام آمریکا"))


def drivers() -> dict:
    """Moves of gold's usual drivers (1h) + their MEASURED relationship with gold over the last 30 days."""
    import yfinance as yf
    try:
        g = yf.Ticker("GC=F").history(period="30d", interval="1h")["Close"]
        g.index = g.index.tz_convert("UTC")
        gr = np.log(g).diff()
    except Exception:
        gr = None
    d = {}
    for k, tk, _ in DRV:
        s = _last(tk, "2d", "5m")
        info = {}
        if len(s) >= 3 and (datetime.now(timezone.utc) - s.index[-1].to_pydatetime()).total_seconds() <= 3 * 3600:
            if k == "us10y":
                ref1 = s[s.index <= s.index[-1] - pd.Timedelta(minutes=60)]
                info["chg_1h"] = float((s.iloc[-1] - ref1.iloc[-1]) * 100) if len(ref1) else None  # bp
            else:
                info["chg_1h"] = _chg(s, 60)
            info["last"] = float(s.iloc[-1])
        if gr is not None:
            try:
                h = yf.Ticker(tk).history(period="30d", interval="1h")["Close"]
                h.index = h.index.tz_convert("UTC")
                hr = h.diff() if k == "us10y" else np.log(h).diff()
                j = pd.concat([gr.rename("g"), hr.rename("x")], axis=1, join="inner").dropna()
                if len(j) > 100:
                    info["corr30"] = round(float(j.g.corr(j.x)), 2)
            except Exception:
                pass
        if info:
            d[k] = info
    return d


def why_text(a: dict, news: list | None = None) -> str:
    """Explain the last hour's move using each driver's MEASURED 30-day correlation with gold."""
    g1 = a.get("chg_1h")
    if g1 is None:
        return ""
    D = a.get("drivers", {})
    up = g1 > 0
    L = [f"🧭 <b>انس در یک ساعت اخیر تقریباً ثابت ({g1:+.2f}%)</b>" if abs(g1) < 0.15 else
         f"🧭 <b>چرا انس در یک ساعت اخیر {'بالا' if up else 'پایین'} رفت ({g1:+.2f}%)؟</b>"]
    thr = {"dxy": 0.04, "us10y": 1.5, "oil": 0.3, "silver": 0.12, "spx": 0.12}
    reasons, explained = [], False
    for k, _, fa in DRV:
        v = D.get(k) or {}
        ch, cr = v.get("chg_1h"), v.get("corr30")
        if ch is None or abs(ch) < thr[k]:
            continue
        unit = " واحد پایه" if k == "us10y" else "%"
        val = f"{ch:+.0f}{unit}" if k == "us10y" else f"{ch:+.2f}{unit}"
        if cr is None or abs(cr) < 0.12:
            reasons.append(f"{fa} {val} — در ۳۰ روز اخیر رابطهٔ معناداری با طلا نداشته (همبستگی {cr if cr is not None else '؟'})")
            continue
        rel = "هم‌جهت" if cr > 0 else "معکوس"
        expect_up = (ch > 0) == (cr > 0)
        match = expect_up == up
        explained |= match and abs(g1) >= 0.15
        reasons.append(f"{fa} {val} — در ۳۰ روز اخیر با طلا <b>{rel}</b> حرکت کرده (همبستگی {cr:+.2f})، پس انتظار {'صعود' if expect_up else 'افت'} طلا می‌رفت — "
                       + ("✅ با حرکت طلا جور است؛ احتمالاً یکی از دلایل" if match else "↔️ با حرکت طلا جور نیست؛ عامل اصلی نبوده"))
    for n in (news or [])[:2]:
        reasons.append(f"خبر: {n}")
    if not explained and abs(g1) >= 0.15 and not news:
        reasons.append("هیچ عامل بیرونیِ هم‌جهتی دیده نشد؛ احتمالاً حرکت تکنیکال (سودگیری، شکست سطح) یا سفارش‌های بزرگ است")
    if not reasons:
        reasons.append("عوامل اصلی (دلار، اوراق، نفت، نقره، بورس) در ساعت اخیر تغییر محسوسی نداشته‌اند")
    L += [f"• {r}" for r in reasons]
    return "\n".join(L)


def chart_text(a: dict, market_open=True, news: list | None = None) -> str:
    if not a:
        return "دادهٔ نمودار در دسترس نیست."
    L = ["<b>📈 انس جهانی (قیمت نقدی/اسپات، لحظه‌ای)</b>"]
    if not market_open:
        L.append("<i>بازار بسته است؛ اعداد مربوط به آخرین وضعیت قبل از تعطیلی است.</i>")
    ch = f"روز: {a['chg_day']:+.2f}%"
    if a.get("chg_1h") is not None: ch += f" · ۱ساعت: {a['chg_1h']:+.2f}%"
    if a.get("chg_15m") is not None: ch += f" · ۱۵دقیقه: {a['chg_15m']:+.2f}%"
    L.append(f"قیمت: <b>${a['last']:,.1f}</b> · {ch}")
    L.append(f"روند ۱۵ دقیقه‌ای: <b>{a['trend15']}</b> · RSI: {a['rsi15']} · نوسان هر کندل: ${a['atr15']:.1f}")
    L.append(f"امروز: کف ${a['today_low']:,.1f} · سقف ${a['today_high']:,.1f}")
    L.append(f"سطوح: S2 ${a['S2']:,.0f} · S1 ${a['S1']:,.0f} · پیوت ${a['pivot']:,.0f} · R1 ${a['R1']:,.0f} · R2 ${a['R2']:,.0f}")
    if a.get("events"):
        L.append("⚡️ " + "، ".join(a["events"]))
    w = why_text(a, news)
    if w:
        L += ["", w]
    return "\n".join(L)
