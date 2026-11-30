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


def drivers() -> dict:
    """Moves of the usual gold drivers over the last hour and since the day's start."""
    d = {}
    for k, tk in (("dxy", "DX-Y.NYB"), ("us10y", "^TNX"), ("oil", "CL=F"), ("silver", "SI=F"), ("spx", "ES=F")):
        s = _last(tk, "2d", "5m")
        if len(s) < 3:
            continue
        stale = (datetime.now(timezone.utc) - s.index[-1].to_pydatetime()).total_seconds() > 3 * 3600
        if stale:
            continue
        if k == "us10y":
            ref1 = s[s.index <= s.index[-1] - pd.Timedelta(minutes=60)]
            d[k] = {"last": float(s.iloc[-1]), "chg_1h_bp": float((s.iloc[-1] - ref1.iloc[-1]) * 100) if len(ref1) else None,
                    "chg_day_bp": float((s.iloc[-1] - s.iloc[0]) * 100)}
        else:
            d[k] = {"last": float(s.iloc[-1]), "chg_1h": _chg(s, 60), "chg_6h": _chg(s, 360)}
    return d


def why_text(a: dict, news: list | None = None) -> str:
    """Rule-based explanation of the latest move."""
    g1, gd = a.get("chg_1h"), a.get("chg_day")
    if g1 is None:
        return ""
    D = a.get("drivers", {})
    L, reasons = [], []
    up = g1 > 0
    if abs(g1) < 0.15:
        L.append(f"🧭 <b>انس در یک ساعت اخیر تقریباً ثابت ({g1:+.2f}%)</b>")
    else:
        L.append(f"🧭 <b>چرا انس در یک ساعت اخیر {'بالا' if up else 'پایین'} رفت ({g1:+.2f}%)؟</b>")
    dx = (D.get("dxy") or {}).get("chg_1h")
    if dx is not None and abs(dx) >= 0.05:
        reasons.append(f"شاخص دلار {dx:+.2f}% ({'دلار ضعیف‌تر به نفع طلا' if dx < 0 else 'دلار قوی‌تر به ضرر طلا'}) — "
                       + ("✅ هم‌جهت؛ احتمالاً یکی از دلایل" if (dx < 0) == up else "↔️ خلاف جهت؛ عامل اصلی نبوده"))
    def tag(effect_up: bool):
        return "✅ هم‌جهت؛ احتمالاً یکی از دلایل" if effect_up == up else "↔️ خلاف جهت؛ عامل اصلی نبوده"
    y = (D.get("us10y") or {}).get("chg_1h_bp")
    if y is not None and abs(y) >= 2:
        reasons.append(f"بازده اوراق ۱۰ ساله {y:+.0f} واحد پایه ({'افت بازده به نفع طلا' if y < 0 else 'رشد بازده به ضرر طلا'}) — {tag(y < 0)}")
    o = (D.get("oil") or {}).get("chg_1h")
    if o is not None and abs(o) >= 0.5:
        reasons.append(f"نفت {o:+.1f}% ({'جهش نفت معمولاً به نفع طلا' if o > 0 else 'افت نفت معمولاً به ضرر طلا'}) — {tag(o > 0)}")
    sv = (D.get("silver") or {}).get("chg_1h")
    if sv is not None and abs(sv) >= 0.3:
        reasons.append(f"نقره {sv:+.1f}% — " + ("کل فلزات گران‌بها هم‌جهت‌اند (حرکت گسترده)" if (sv > 0) == up else "فقط طلا حرکت کرده (احتمالاً خبر یا جریان خاص طلا)"))
    sp = (D.get("spx") or {}).get("chg_1h")
    if sp is not None and abs(sp) >= 0.3:
        reasons.append(f"آتی سهام آمریکا {sp:+.1f}% ({'ریسک‌گریزی، به نفع طلا' if sp < 0 else 'اشتهای ریسک، به ضرر طلا'}) — {tag(sp < 0)}")
    for n in (news or [])[:2]:
        reasons.append(f"خبر: {n}")
    if not any("✅" in r or r.startswith("خبر") or "نقره" in r for r in reasons) and abs(g1) >= 0.15:
        reasons.append("هیچ محرک بیرونیِ هم‌جهتی دیده نشد؛ احتمالاً حرکت تکنیکال (سود‌گیری، شکست سطح) یا سفارش‌های بزرگ است")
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
