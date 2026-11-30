"""Intraday ounce engine v3: sessions, multi-timeframe structure, VWAP, Asian range,
calibrated 1-hour / next-day ranges, and ONLY those directional cues that pass a backtest.

backtest() runs in the daily job on ~2 years of hourly COMEX bars and writes data/intraday_calib.json.
now_report() builds the live Persian report used by /now, the hourly digest and sharp-move alerts.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone, timedelta

import numpy as np
import pandas as pd

from .data import DATA
from .model import rsi

TEHRAN = timezone(timedelta(hours=3, minutes=30))
CALIB = DATA / "intraday_calib.json"
Z68, Z90 = 0.994, 1.645


def _hist(period="730d", interval="1h"):
    import yfinance as yf
    h = yf.Ticker("GC=F").history(period=period, interval=interval)
    h.index = h.index.tz_convert("UTC")
    return h[["Open", "High", "Low", "Close", "Volume"]].dropna()


def _dxy(period="730d", interval="1h"):
    import yfinance as yf
    h = yf.Ticker("DX-Y.NYB").history(period=period, interval=interval)
    h.index = h.index.tz_convert("UTC")
    return h["Close"].dropna()


def session_of(ts_utc: pd.Timestamp) -> str:
    """Sessions by UTC hour (approx., winter): Asia 23-07, London 07-12, Overlap 12-16, NY late 16-21, Close 21-23."""
    h = ts_utc.hour
    if 7 <= h < 12: return "london"
    if 12 <= h < 16: return "overlap"
    if 16 <= h < 21: return "ny"
    if h in (21, 22): return "close"
    return "asia"


SESSION_FA = {"asia": "آسیا (آرام، معمولاً رنج)", "london": "لندن (شروع روند روز)", "overlap": "هم‌پوشانی لندن و نیویورک (پرنوسان‌ترین)",
              "ny": "نیویورک (واکنش به داده‌های آمریکا)", "close": "پایان نیویورک (کم‌حجم)"}


def _features(h: pd.DataFrame, dxy: pd.Series | None = None) -> pd.DataFrame:
    c = h["Close"]
    X = pd.DataFrame(index=h.index)
    X["ret1"] = np.log(c).diff()
    X["fwd1"] = np.log(c.shift(-1) / c)
    X["fwd4"] = np.log(c.shift(-4) / c)
    X["fwd24"] = np.log(c.shift(-23) / c)
    e20, e50 = c.ewm(span=20).mean(), c.ewm(span=50).mean()
    X["tr1h"] = np.sign(e20 - e50)
    c4 = c.resample("4h").last().reindex(c.index, method="ffill")
    X["tr4h"] = np.sign(c4.ewm(span=20 * 4).mean() - c4.ewm(span=50 * 4).mean())
    X["rsi1h"] = rsi(c)
    X["mom3"] = np.log(c / c.shift(3))
    # session VWAP (trading day starts 23:00 UTC ≈ 18:00 NY)
    day = (h.index - pd.Timedelta(hours=23)).date
    tp = (h.High + h.Low + h.Close) / 3
    v = h.Volume.replace(0, np.nan).fillna(1)
    X["vwap"] = (tp * v).groupby(day).cumsum() / v.groupby(day).cumsum()
    X["above_vwap"] = np.sign(c - X["vwap"])
    # Asian range (23-07 UTC) and breakout state during the rest of the day
    asia = h[[session_of(t) == "asia" for t in h.index]]
    a_day = (asia.index - pd.Timedelta(hours=23)).date
    ah = asia.High.groupby(a_day).max(); al = asia.Low.groupby(a_day).min()
    X["asia_hi"] = pd.Series(day, index=h.index).map(ah)
    X["asia_lo"] = pd.Series(day, index=h.index).map(al)
    X["sess"] = [session_of(t) for t in h.index]
    X["brk"] = np.where((X.sess != "asia") & (c > X.asia_hi), 1, np.where((X.sess != "asia") & (c < X.asia_lo), -1, 0))
    if dxy is not None and len(dxy):
        d = dxy.reindex(h.index, method="ffill")
        X["dxy1"] = np.log(d).diff()
    X["hour"] = h.index.hour
    return X


def backtest() -> dict:
    h = _hist()
    try: dxy = _dxy()
    except Exception: dxy = None
    X = _features(h, dxy).dropna(subset=["ret1", "fwd1"])
    out = {"from": str(X.index[0].date()), "to": str(X.index[-1].date()), "bars": int(len(X))}
    # ---- volatility by hour (for 1-hour range), recent-weighted: last 120 trading days
    rec = X[X.index >= X.index[-1] - pd.Timedelta(days=170)]
    out["sigma_by_hour"] = {int(k): float(v) for k, v in rec.groupby("hour")["ret1"].std().items()}
    # calibration of 1h bands: sigma_hour scaled by recent regime (EWMA of |ret| vs hourly norm)
    sh = X["hour"].map(rec.groupby("hour")["ret1"].std())
    norm = (X["ret1"].abs() / sh).ewm(span=48).mean().shift(1) / np.sqrt(2 / np.pi)
    s1 = sh * norm.clip(0.5, 3)
    m = s1.notna() & X.fwd1.notna()
    test = X.index >= X.index[-1] - pd.Timedelta(days=365)
    nxt_sig = s1.shift(-1)  # band for the next hour uses that hour's seasonal sigma
    mm = m & test & nxt_sig.notna()
    out["cov1h"] = {"68": round(float((X.fwd1[mm].abs() <= Z68 * nxt_sig[mm]).mean() * 100), 1),
                    "90": round(float((X.fwd1[mm].abs() <= Z90 * nxt_sig[mm]).mean() * 100), 1), "n": int(mm.sum())}
    out["regime_now"] = float(norm.iloc[-1]) if norm.notna().any() else 1.0
    # ---- directional cues: tested on next 1h and next 4h, vs base rate
    cues = {
        "روند ۱ساعته و ۴ساعته هم‌جهت صعودی": (X.tr1h > 0) & (X.tr4h > 0),
        "روند ۱ساعته و ۴ساعته هم‌جهت نزولی": (X.tr1h < 0) & (X.tr4h < 0),
        "بالای VWAP روز": X.above_vwap > 0,
        "زیر VWAP روز": X.above_vwap < 0,
        "شکست سقف رنج آسیا": X.brk > 0,
        "شکست کف رنج آسیا": X.brk < 0,
        "RSI یک‌ساعته بالای ۷۰": X.rsi1h > 70,
        "RSI یک‌ساعته زیر ۳۰": X.rsi1h < 30,
        "رشد ۳ ساعت اخیر بیش از ۰٫۵٪": X.mom3 > 0.005,
        "افت ۳ ساعت اخیر بیش از ۰٫۵٪": X.mom3 < -0.005,
    }
    if "dxy1" in X:
        cues["دلار جهانی در ساعت اخیر +۰٫۱۵٪ یا بیشتر"] = X.dxy1 > 0.0015
        cues["دلار جهانی در ساعت اخیر −۰٫۱۵٪ یا کمتر"] = X.dxy1 < -0.0015
    res = {}
    for hz in ("fwd1", "fwd4"):
        base = float((X[hz] > 0).mean())
        for name, cond in cues.items():
            c = cond & X[hz].notna()
            n = int(c.sum())
            if n < 150:
                continue
            up = float((X[hz][c] > 0).mean())
            # split-half stability: same sign of edge in both halves
            idx = X.index[c]; half = idx[len(idx) // 2] if len(idx) else None
            e1 = float((X[hz][c & (X.index < half)] > 0).mean()) - base if half is not None else 0
            e2 = float((X[hz][c & (X.index >= half)] > 0).mean()) - base if half is not None else 0
            edge = up - base
            ok = abs(edge) >= 0.03 and np.sign(e1) == np.sign(e2) and min(abs(e1), abs(e2)) >= 0.015
            res.setdefault(name, {})[hz] = {"n": n, "up": round(up * 100, 1), "base": round(base * 100, 1),
                                            "edge": round(edge * 100, 1), "stable": bool(ok),
                                            "avg_move_pct": round(float(X[hz][c].mean()) * 100, 3)}
    out["cues"] = res
    CALIB.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


# ------------------------------------------------------------------ live
def now_report(spot: float | None, snap: dict | None, chart: dict, news_items: list, calendar: list,
               translate=lambda x: x) -> str:
    cal = json.loads(CALIB.read_text(encoding="utf-8")) if CALIB.exists() else {}
    h = _hist("60d", "1h")
    basis = chart.get("basis", 0.0) or 0.0
    h[["Open", "High", "Low", "Close"]] = h[["Open", "High", "Low", "Close"]] - basis
    if spot:
        h.iloc[-1, h.columns.get_loc("Close")] = spot
    X = _features(h)
    last = float(spot or h.Close.iloc[-1])
    now_utc = pd.Timestamp.now(tz="UTC")
    sess = session_of(now_utc)
    xr = X.iloc[-1]
    L = [f"<b>🧠 تحلیل لحظه‌ای انس</b> · {datetime.now(TEHRAN):%H:%M} تهران",
         f"قیمت اسپات: <b>${last:,.1f}</b>"
         + (f" · ۱۵دقیقه {chart['chg_15m']:+.2f}%" if chart.get("chg_15m") is not None else "")
         + (f" · ۱ساعت {chart['chg_1h']:+.2f}%" if chart.get("chg_1h") is not None else "")
         + f" · امروز {chart.get('chg_day', 0):+.2f}%",
         f"سشن فعلی: {SESSION_FA[sess]}"]
    if snap and snap.get("market_open") is False:
        L.append(f"<i>بازار جهانی {snap.get('market_note', 'بسته')} است.</i>")
    # ---- WHY
    from .chart import why_text
    import re as _re
    topics, seen = {}, []
    for i in news_items:
        if not i.get("time") or i["score"] < 3: continue
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(i["time"])).total_seconds() / 3600
        if age > 3: continue
        w = set(_re.findall(r"[a-z]{4,}", i["title"].lower()))
        if any(len(w & x) >= max(3, 0.5 * min(len(w), len(x))) for x in seen): continue  # same story
        seen.append(w)
        d0 = next((d for d in i["dirs"] if d in "+-"), None)
        main = next((t for t, d in zip(i["tags"], i["dirs"]) if d == d0), i["tags"][0] if i["tags"] else None)
        if not main: continue
        v = topics.setdefault(main, {"n": 0, "+": 0, "-": 0, "ex": []})
        v["n"] += 1
        if d0: v[d0] += 1
        if len(v["ex"]) < 1: v["ex"].append(i)
    L += ["", why_text(chart, [])]
    if topics:
        top = sorted(topics.items(), key=lambda kv: -kv[1]["n"])[:4]
        L.append("📰 <b>موضوع‌های خبری ۳ ساعت اخیر:</b>")
        for t, v in top:
            tilt = "به نفع طلا" if v["+"] > v["-"] else "به ضرر طلا" if v["-"] > v["+"] else "اثر دوطرفه"
            ex = v["ex"][0].get("title_fa") or translate(v["ex"][0]["title"].rsplit(" - ", 1)[0])
            L.append(f"• {t}: {v['n']} خبر مستقل ({tilt}) — مثلاً: {ex[:120]}")
    # ---- STRUCTURE
    def tr(v): return "صعودی" if v > 0 else "نزولی" if v < 0 else "خنثی"
    vw = float(xr.vwap) if pd.notna(xr.vwap) else None
    L += ["", "<b>📐 ساختار نمودار:</b>",
          f"• روند ۱۵ دقیقه: {chart.get('trend15')} · ۱ ساعت: {tr(xr.tr1h)} · ۴ ساعت: {tr(xr.tr4h)}",
          f"• RSI یک‌ساعته: {xr.rsi1h:.0f}" + (" (اشباع خرید)" if xr.rsi1h > 70 else " (اشباع فروش)" if xr.rsi1h < 30 else "")]
    if vw:
        L.append(f"• VWAP امروز ${vw:,.1f}: قیمت {'بالای' if last > vw else 'زیر'} آن است ({'خریداران' if last > vw else 'فروشندگان'} دست بالا را دارند)")
    if pd.notna(xr.asia_hi):
        st = "شکسته شده به بالا" if last > xr.asia_hi else "شکسته شده به پایین" if last < xr.asia_lo else "هنوز داخل رنج"
        L.append(f"• رنج سشن آسیا: ${xr.asia_lo:,.1f} تا ${xr.asia_hi:,.1f} — {st}")
    # ---- LEVELS
    cand = [chart.get(k) for k in ("S2", "S1", "pivot", "R1", "R2", "prev_high", "prev_low", "today_high", "today_low")]
    cand += [vw, xr.asia_hi if pd.notna(xr.asia_hi) else None, xr.asia_lo if pd.notna(xr.asia_lo) else None]
    cand += [round(last / 25) * 25 + k * 25 for k in (-2, -1, 1, 2)]
    cand = sorted({round(float(x), 1) for x in cand if x})
    gap = 0.0015
    def spaced(xs):
        out = []
        for x in xs:
            if all(abs(x / y - 1) >= gap for y in out): out.append(x)
        return out
    up = spaced([x for x in cand if x > last * 1.0008])[:2]
    dn = spaced([x for x in cand if x < last * 0.9992][::-1])[:2]
    L += ["", "<b>🎯 سطوح نزدیک:</b>",
          "مقاومت: " + " · ".join(f"${x:,.0f} ({(x / last - 1) * 100:+.1f}%)" for x in up),
          "حمایت: " + " · ".join(f"${x:,.0f} ({(x / last - 1) * 100:+.1f}%)" for x in dn)]
    # ---- RANGES
    nh = (now_utc + pd.Timedelta(hours=1)).hour
    sh = cal.get("sigma_by_hour", {}).get(str(nh)) or cal.get("sigma_by_hour", {}).get(nh)
    if sh:
        s1 = float(sh) * max(0.5, min(3, cal.get("regime_now", 1.0)))
        c1 = cal.get("cov1h", {})
        L += ["", "<b>⏱ ۱ ساعت آینده:</b>",
              f"• بازهٔ محتمل (۶۸٪): ${last * np.exp(-Z68 * s1):,.0f} تا ${last * np.exp(Z68 * s1):,.0f} (±${last * Z68 * s1:,.0f})",
              f"• بازهٔ ۹۰٪: ${last * np.exp(-Z90 * s1):,.0f} تا ${last * np.exp(Z90 * s1):,.0f}"
              + (f" · دقت در یک سال گذشته: {c1.get('90')}% داخل بازه" if c1 else "")]
    sg = json.loads((DATA / "signals.json").read_text(encoding="utf-8")).get("ounce", {}).get("range", {}) if (DATA / "signals.json").exists() else {}
    if sg.get("sigma_pct"):
        sd = sg["sigma_pct"] / 100
        L += ["<b>📅 تا همین ساعت فردا:</b>",
              f"• بازهٔ محتمل (۶۸٪): ${last * np.exp(-Z68 * sd):,.0f} تا ${last * np.exp(Z68 * sd):,.0f}",
              f"• بازهٔ ۹۰٪: ${last * np.exp(-Z90 * sd):,.0f} تا ${last * np.exp(Z90 * sd):,.0f} · دقت ۳ سال اخیر: {sg.get('coverage', {}).get('90')}%"]
    # ---- TESTED CUES ACTIVE NOW
    active = []
    now_cues = {
        "روند ۱ساعته و ۴ساعته هم‌جهت صعودی": xr.tr1h > 0 and xr.tr4h > 0,
        "روند ۱ساعته و ۴ساعته هم‌جهت نزولی": xr.tr1h < 0 and xr.tr4h < 0,
        "بالای VWAP روز": vw is not None and last > vw, "زیر VWAP روز": vw is not None and last < vw,
        "شکست سقف رنج آسیا": sess != "asia" and pd.notna(xr.asia_hi) and last > xr.asia_hi,
        "شکست کف رنج آسیا": sess != "asia" and pd.notna(xr.asia_lo) and last < xr.asia_lo,
        "RSI یک‌ساعته بالای ۷۰": xr.rsi1h > 70, "RSI یک‌ساعته زیر ۳۰": xr.rsi1h < 30,
        "رشد ۳ ساعت اخیر بیش از ۰٫۵٪": xr.mom3 > 0.005, "افت ۳ ساعت اخیر بیش از ۰٫۵٪": xr.mom3 < -0.005,
    }
    for name, on in now_cues.items():
        if not on: continue
        for hz, lab in (("fwd1", "۱ ساعت"), ("fwd4", "۴ ساعت")):
            r = cal.get("cues", {}).get(name, {}).get(hz)
            if r: active.append((name, lab, r))
    L += ["", "<b>🧪 الگوهای فعال و نتیجهٔ آن‌ها در ۲ سال گذشته:</b>"]
    edges = [a for a in active if a[2]["stable"]]
    for name, lab, r in active[:6]:
        mark = "✅ مزیت پایدار" if r["stable"] else "⚪️ بی‌اثر"
        L.append(f"• {name} → {lab} بعد: {r['up']}% صعود (پایه {r['base']}%) · {mark}")
    if not active:
        L.append("• الگوی خاصی فعال نیست.")
    if not edges:
        L.append("<i>هیچ‌کدام از الگوهای فعال در آزمون، جهت کوتاه‌مدت را بهتر از حالت عادی پیش‌بینی نکرده‌اند؛ پس جهت بعدی قطعی نیست و فقط بازه و سطوح قابل اتکاست.</i>")
    else:
        net = sum(r["edge"] for _, _, r in edges)
        if any("RSI یک‌ساعته بالای ۷۰" in a[0] for a in edges):
            L.append("<i>نکته: در ۲ سال گذشته RSI بالای ۷۰ در طلا بیشتر نشانهٔ «قدرت روند» بوده تا «برگشت»؛ یعنی برخلاف تصور رایج، فروش فقط به‌خاطر اشباع خرید معمولاً اشتباه بوده.</i>")
        L.append(f"<b>جمع‌بندی آماری:</b> تمایل {'صعودی' if net > 0 else 'نزولی'} ضعیف ({net:+.1f} واحد درصد نسبت به حالت عادی)؛ احتمال است نه قطعیت.")
    # ---- SCENARIOS
    if up and dn:
        L += ["", "<b>🔀 سناریو:</b>",
              f"• تثبیت بالای ${up[0]:,.0f} ← مسیر بعدی ${up[1] if len(up) > 1 else up[0] * 1.005:,.0f}",
              f"• شکست زیر ${dn[0]:,.0f} ← مسیر بعدی ${dn[1] if len(dn) > 1 else dn[0] * 0.995:,.0f}"]
    # ---- next events
    soon = []
    for e in calendar:
        try: t = datetime.fromisoformat(e["date"]).astimezone(TEHRAN)
        except Exception: continue
        if timedelta(0) < t - datetime.now(TEHRAN) <= timedelta(hours=24) and e.get("country") == "USD" and e.get("impact") in ("High", "Medium"):
            day = "امروز" if t.date() == datetime.now(TEHRAN).date() else "فردا"
            soon.append(f"{day} {t:%H:%M} {e.get('title')}")
    if soon:
        L += ["", "⏰ <b>رویدادهای ۲۴ ساعت آینده:</b> " + " · ".join(soon[:5])]
    return "\n".join(L)
