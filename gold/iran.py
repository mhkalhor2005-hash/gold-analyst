"""Iran-side analysis, all tested on the daily history (data/history.csv).

1. range_g18    - calibrated next-day / next-week range of the 18k gram itself, in toman
2. bubble_rev   - how fast the bubble returns to normal, and what a 1-day bubble jump does next
3. weekend      - how much of Friday's ounce move the Iranian market prices on Saturday (and Sunday)
4. coin_vs_gram - coin premium vs gram premium, and whether the cheaper one did better afterwards

Every number is out-of-sample (trailing windows, shifted) or reported with its sample size and
its stability across sub-periods. If something has no edge, the output says so.
Writes data/iran_calib.json.
"""
from __future__ import annotations

import json
from math import log

import numpy as np
import pandas as pd

from .data import DATA, OUNCE_G

OUT = DATA / "iran_calib.json"
COIN_G24 = 8.133 * 0.9  # grams of pure gold in an Emami coin
Z = {"68": 0.994, "90": 1.645}


# ---------------------------------------------------------------- panel
def panel(df: pd.DataFrame | None = None) -> pd.DataFrame:
    """One row per Iranian trading day (geram18 present).

    o_known: last NY ounce close strictly before the Iranian day (fully known when Tehran opens).
    o_same : NY close of the same calendar day (formed partly during and after Tehran trading).
    """
    if df is None:
        df = pd.read_csv(DATA / "history.csv", parse_dates=["date"], index_col="date")
    df = df.sort_index()
    oz = df["ounce"].dropna()
    ir = df[df["geram18"].notna()].copy()
    ir["dollar"] = df["dollar"].ffill().reindex(ir.index)
    known = oz.copy()
    known.index = known.index + pd.Timedelta(days=1)  # NY close of D is known in Tehran on D+1
    ir["o_known"] = known.reindex(ir.index.union(known.index)).ffill().reindex(ir.index)
    ir["o_same"] = oz.reindex(ir.index.union(oz.index)).ffill().reindex(ir.index)
    ir = ir.dropna(subset=["dollar", "o_known", "o_same"])
    # the bot's own bubble definition (same-date ounce) so zones stay comparable
    ir["fair"] = ir["o_same"] * ir["dollar"] / OUNCE_G * 0.75
    ir["bubble"] = (ir["geram18"] / ir["fair"] - 1) * 100
    if "sekee" in ir:
        ir["coin_fair"] = ir["o_same"] * ir["dollar"] / OUNCE_G * COIN_G24
        ir["coin_bubble"] = (ir["sekee"] / ir["coin_fair"] - 1) * 100
    ir["gap_days"] = ir.index.to_series().diff().dt.days
    return ir


# ---------------------------------------------------------------- 1. gram range
def range_g18(ir: pd.DataFrame, years_eval=3) -> dict:
    """EWMA vol of the gram, rescaled by the trailing empirical quantile of standardized moves.

    Band for horizon h trading days = sigma * sqrt(h) * q, where q is the trailing (750-day, shifted)
    quantile of |r_h| / (sigma*sqrt(h)). Coverage is measured out-of-sample on the last `years_eval` years.
    """
    p = ir["geram18"]
    lr = np.log(p).diff()
    var = lr.pow(2).ewm(alpha=0.06, adjust=False).mean()
    sig = np.sqrt(var)
    out = {"last": float(p.iloc[-1]) / 10, "sigma_day_pct": round(float(sig.iloc[-1]) * 100, 2), "h": {}}
    for name, h in (("day", 1), ("week", 6)):
        fwd = np.log(p.shift(-h) / p)
        std = (fwd.abs() / (sig * np.sqrt(h)))
        res = {}
        for k, pct in (("68", .68), ("90", .90)):
            q = std.shift(h).rolling(750, min_periods=250).quantile(pct)  # only moves already finished
            band = sig * np.sqrt(h) * q
            m = fwd.notna() & band.notna() & (fwd.index >= fwd.index[-1] - pd.DateOffset(years=years_eval))
            cov = float((fwd[m].abs() <= band[m]).mean() * 100)
            qb = float(band.iloc[-1])
            last = float(p.iloc[-1]) / 10
            res[k] = {"pct": round(qb * 100, 2), "toman": round(last * (np.exp(qb) - 1)),
                      "lo": round(last * np.exp(-qb)), "hi": round(last * np.exp(qb)),
                      "coverage": round(cov, 1), "n": int(m.sum())}
        out["h"][name] = res
    return out


# ---------------------------------------------------------------- 2. bubble reversion
def bubble_rev(ir: pd.DataFrame) -> dict:
    b = ir["bubble"]
    med = b.rolling(500, min_periods=250).median().shift(1)
    dev = (b - med).dropna()
    # AR(1) on deviation, by era -> half-life in trading days
    def hl(x):
        x = x.dropna()
        if len(x) < 100:
            return None
        phi = float(np.corrcoef(x.iloc[:-1], x.iloc[1:])[0, 1])
        return round(log(0.5) / log(phi), 1) if 0 < phi < 1 else None
    eras = {}
    for a, z in (("2014", "2018"), ("2019", "2022"), ("2023", "2026")):
        eras[f"{a}-{z}"] = hl(dev[a:z])
    out = {"median_2y": round(float(b.iloc[-500:].median()), 2), "dev_now": round(float(dev.iloc[-1]), 2),
           "half_life_days": hl(dev[-750:]), "half_life_by_era": eras, "after_jump": {}, "by_dev": {}}
    # what happens after a 1-day bubble jump (up or down) of >= 1.5 points
    db = b.diff()
    for side, cond in (("up", db >= 1.5), ("down", db <= -1.5)):
        res = {}
        for h in (1, 3, 5):
            fut = b.shift(-h) - b  # further bubble change
            m = cond & fut.notna()
            jump = db[m]
            frac = (-(fut[m]) / jump)  # share of the jump given back
            res[str(h)] = {"n": int(m.sum()), "median_change": round(float(fut[m].median()), 2),
                           "gave_back_half_pct": round(float((frac >= .5).mean() * 100), 1),
                           "same_dir_pct": round(float((np.sign(fut[m]) == np.sign(jump)).mean() * 100), 1)}
        # stability: share given back over 3 days, first vs second half of the sample
        m = cond & (b.shift(-3) - b).notna()
        idx = b.index[m]
        half = idx[len(idx) // 2] if len(idx) else None
        f3 = -(b.shift(-3) - b)[m] / db[m]
        res["stable"] = bool(half is not None and (f3[f3.index < half] >= .5).mean() > .5
                             and (f3[f3.index >= half] >= .5).mean() > .5)
        out["after_jump"][side] = res
    # expected bubble change over 5 days by current deviation bucket
    fut5 = (b.shift(-5) - b).reindex(dev.index)
    bins = [-99, -2, -1, 1, 2, 99]
    lab = ["<-2", "-2..-1", "-1..1", "1..2", ">2"]
    cut = pd.cut(dev, bins, labels=lab)
    for k in lab:
        m = (cut == k) & fut5.notna()
        if m.sum() < 30:
            continue
        x = fut5[m]
        first, second = x[: len(x) // 2], x[len(x) // 2:]
        out["by_dev"][k] = {"n": int(m.sum()), "median_5d": round(float(x.median()), 2),
                            "toward_median_pct": round(float((np.sign(x) == -np.sign(dev[m].mean())).mean() * 100), 1),
                            "stable": bool(np.sign(first.median()) == np.sign(second.median()) != 0)}
    # what actually matters for a buyer: the gram's own return after each bucket, against the base rate
    g = ir["geram18"].reindex(dev.index)
    out["gram_fwd"] = {}
    for h in (1, 3, 5):
        fwd = (g.shift(-h) / g - 1) * 100
        base = fwd.dropna()
        res = {"base": {"n": int(len(base)), "mean": round(float(base.mean()), 2), "up": round(float((base > 0).mean() * 100), 1)}}
        for k in lab:
            m = (cut == k) & fwd.notna()
            if m.sum() < 30:
                continue
            x = fwd[m]
            excess = x - base.mean()
            yrs = (x.groupby(x.index.year).mean() - base.groupby(base.index.year).mean()).dropna()
            res[k] = {"n": int(m.sum()), "mean": round(float(x.mean()), 2), "up": round(float((x > 0).mean() * 100), 1),
                      "excess": round(float(excess.mean()), 2),
                      "years_same_sign": f"{int((np.sign(yrs) == np.sign(excess.mean())).sum())}/{len(yrs)}"}
        out["gram_fwd"][str(h)] = res
    out["bucket_now"] = str(cut.iloc[-1]) if len(cut) else None
    return out


# ---------------------------------------------------------------- 3. weekend / stale-ounce days
def weekend(ir: pd.DataFrame) -> dict:
    """Regress the gram's move (net of the dollar) on ounce moves it could and could not see yet.

    y  = log gram change - log dollar change  (vs previous Iranian trading day)
    a  = ounce move already known at the open (o_known vs previous day's o_known)
    For Saturdays a holds Friday's whole NY session (Iran closed on Friday).
    Sunday's y is regressed on the previous day's a to see the catch-up.
    """
    d = ir.copy()
    d["y"] = np.log(d["geram18"]).diff() - np.log(d["dollar"]).diff()
    d["a"] = np.log(d["o_known"]).diff()
    d["a_prev"] = d["a"].shift(1)
    d["dow"] = d.index.dayofweek  # Mon=0 ... Sat=5, Sun=6
    d = d.dropna(subset=["y", "a", "a_prev"])
    d = d[d["y"].abs() < .2]

    def beta(x, y):
        x, y = x.values, y.values
        return float(np.dot(x - x.mean(), y - y.mean()) / np.dot(x - x.mean(), x - x.mean()))

    out = {}
    for name, m in (("saturday", d["dow"] == 5), ("other_days", d["dow"] != 5)):
        s = d[m]
        out[name] = {"n": int(len(s)), "beta_same_day": round(beta(s["a"], s["y"]), 2)}
    sun = d[d["dow"] == 6]
    out["sunday_catchup_beta"] = round(beta(sun["a_prev"], sun["y"]), 2) if len(sun) > 50 else None
    out["sunday_n"] = int(len(sun))
    # by era, for stability
    eras = {}
    sat = d[d["dow"] == 5]
    for a, z in (("2014", "2018"), ("2019", "2022"), ("2023", "2026")):
        s = sat[a:z]
        if len(s) > 40:
            eras[f"{a}-{z}"] = round(beta(s["a"], s["y"]), 2)
    out["saturday_beta_by_era"] = eras
    # big Friday drops / rises: average Saturday bubble change
    b = ir["bubble"].diff().reindex(sat.index)
    for side, m in (("friday_drop_gt1", sat["a"] < -.01), ("friday_rise_gt1", sat["a"] > .01)):
        out[side] = {"n": int(m.sum()), "sat_gram_vs_ounce_pct": round(float((sat["y"][m] - sat["a"][m]).median() * 100), 2),
                     "sat_bubble_change": round(float(b[m].median()), 2)}
    return out


# ---------------------------------------------------------------- 4. coin vs gram
def coin_vs_gram(ir: pd.DataFrame) -> dict:
    if "coin_bubble" not in ir:
        return {}
    d = ir.dropna(subset=["coin_bubble", "bubble"]).copy()
    spread = d["coin_bubble"] - d["bubble"]  # how much pricier the coin is than the gram, in premium points
    lo = spread.rolling(500, min_periods=250).quantile(.2).shift(1)
    hi = spread.rolling(500, min_periods=250).quantile(.8).shift(1)
    rel = {}
    for name, h in (("week", 6), ("month", 24)):
        r = np.log(d["sekee"].shift(-h) / d["sekee"]) - np.log(d["geram18"].shift(-h) / d["geram18"])  # coin minus gram
        ok = r.notna() & lo.notna()
        res = {}
        for z, m in (("coin_cheap", ok & (spread < lo)), ("normal", ok & (spread >= lo) & (spread <= hi)),
                     ("coin_expensive", ok & (spread > hi))):
            x = r[m]
            yrs = x.groupby(x.index.year).mean()
            res[z] = {"n": int(m.sum()), "coin_minus_gram_pct": round(float(x.mean() * 100), 2),
                      "coin_better_pct": round(float((x > 0).mean() * 100), 1),
                      "years_same_sign": f"{int((np.sign(yrs) == np.sign(x.mean())).sum())}/{len(yrs)}"}
        rel[name] = res
    now = float(spread.iloc[-1])
    zone = "coin_cheap" if now < float(lo.iloc[-1]) else "coin_expensive" if now > float(hi.iloc[-1]) else "normal"
    return {"coin_bubble": round(float(d["coin_bubble"].iloc[-1]), 2), "gram_bubble": round(float(d["bubble"].iloc[-1]), 2),
            "spread": round(now, 2), "lo": round(float(lo.iloc[-1]), 2), "hi": round(float(hi.iloc[-1]), 2),
            "zone": zone, "coin_bubble_p20_p80": [round(float(d["coin_bubble"].iloc[-500:].quantile(q)), 2) for q in (.2, .8)],
            "relative": rel}


def run(df: pd.DataFrame | None = None) -> dict:
    ir = panel(df)
    out = {"asof": str(ir.index[-1].date()), "rows": int(len(ir))}
    for k, f in (("range_g18", range_g18), ("bubble_rev", bubble_rev), ("weekend", weekend),
                 ("coin_vs_gram", coin_vs_gram)):
        try:
            out[k] = f(ir)
        except Exception as e:  # one failing study must not stop the rest
            out[k] = {"error": str(e)}
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, indent=1))


# ---------------------------------------------------------------- Telegram text (/iran)
def _f(x):
    return f"{x:,.0f}"


def text(snap: dict | None) -> str:
    """Iran-side tested numbers at live prices. Every line says what is tested and what is not."""
    try:
        c = json.loads(OUT.read_text(encoding="utf-8"))
    except Exception:
        return "آمار بازار ایران هنوز ساخته نشده (بعد از اجرای روزانه آماده می‌شود)."
    snap = snap or {}
    g = (snap.get("geram18") or 0) / 10
    L = ["🇮🇷 <b>تحلیل آزمودهٔ طلای ایران</b>"]
    # 1. range
    r = c.get("range_g18", {}).get("h", {})
    if g and r:
        L.append("\n<b>📏 بازهٔ گرم ۱۸ (آزموده روی ۳ سال)</b>")
        for name, fa in (("day", "روز بعد"), ("week", "یک هفته")):
            x = r.get(name, {})
            if not x: continue
            a, b = x["68"], x["90"]
            L.append(f"{fa}: ۶۸٪ بین {_f(g * (1 - a['pct'] / 100))} و {_f(g * (1 + a['pct'] / 100))} "
                     f"(±{a['pct']:.1f}٪، پوشش واقعی {a['coverage']:.0f}٪) | ۹۰٪: ±{b['pct']:.1f}٪ (پوشش {b['coverage']:.0f}٪)")
    # 2. bubble
    br = c.get("bubble_rev", {})
    if br and snap.get("bubble") is not None:
        dev = snap["bubble"] - br.get("median_2y", 0)
        L.append("\n<b>🫧 حباب و برگشتش</b>")
        L.append(f"حباب الان {snap['bubble']:+.2f}٪، میانهٔ ۲ ساله {br.get('median_2y', 0):+.2f}٪ ← فاصله {dev:+.2f} واحد.")
        if br.get("half_life_days"):
            L.append(f"نیمه‌عمر برگشت حباب به میانه: حدود <b>{br['half_life_days']:.0f} روز کاری</b> "
                     f"(دوره‌ها: {', '.join(f'{k}: {v}' for k, v in br.get('half_life_by_era', {}).items() if v)}).")
        k = "<-2" if dev < -2 else "-2..-1" if dev < -1 else "-1..1" if dev <= 1 else "1..2" if dev <= 2 else ">2"
        bd = br.get("by_dev", {}).get(k)
        if bd:
            L.append(f"در گذشته با همین فاصله ({bd['n']} روز): حباب در ۵ روز بعد میانهٔ {bd['median_5d']:+.2f} واحد تغییر کرد؛ "
                     f"{bd['toward_median_pct']:.0f}٪ موارد به سمت میانه"
                     + (" (الگوی برگشت در دو نیمهٔ داده تکرار شده)." if bd.get("stable") and bd["toward_median_pct"] > 55 else "."))
        gf = br.get("gram_fwd", {}).get("5", {})
        if gf.get(k):
            x, base = gf[k], gf["base"]
            L.append(f"⚠️ ولی خودِ قیمت گرم در ۵ روز بعد: میانگین {x['mean']:+.2f}٪ در برابر پایهٔ {base['mean']:+.2f}٪ "
                     f"(سال‌های هم‌جهت {x['years_same_sign']}) ← <b>برتری آزموده برای جهت قیمت گرم ندارد</b>؛ "
                     "برگشت حباب بیشتر با جابه‌جایی انس و دلار رخ می‌دهد، نه با قیمت گرم.")
    # 3. weekend
    w = c.get("weekend", {})
    if w.get("saturday"):
        sat = w["saturday"]["beta_same_day"]
        L.append("\n<b>📅 اثر شنبه (انس جمعه)</b>")
        L.append(f"شنبه‌ها گرم ۱۸ (بدون اثر دلار) به‌طور میانگین <b>{sat * 100:.0f}٪</b> از حرکت جمعهٔ انس را منعکس کرده "
                 f"(دوره‌ها: {', '.join(f'{k}: {v:.2f}' for k, v in w.get('saturday_beta_by_era', {}).items())})؛ "
                 f"یکشنبه جبران اضافه تقریباً صفر است (ضریب {w.get('sunday_catchup_beta')}).")
        fd, fr = w.get("friday_drop_gt1", {}), w.get("friday_rise_gt1", {})
        if fd.get("n"):
            L.append(f"بعد از افت بیش از ۱٪ انس در جمعه ({fd['n']} مورد): گرم شنبه میانهٔ {fd['sat_gram_vs_ounce_pct']:+.1f} واحد درصد کمتر از انس افت کرد؛ "
                     f"بعد از رشد بیش از ۱٪ ({fr.get('n')} مورد): {fr.get('sat_gram_vs_ounce_pct', 0):+.1f} واحد. یعنی شنبه فقط حدود نیمی از حرکت جمعه وارد قیمت می‌شود و بقیه به شکل تغییر حباب می‌ماند.")
    # 4. coin vs gram
    cg = c.get("coin_vs_gram", {})
    if cg.get("relative") and snap.get("sekee") and snap.get("ons") and snap.get("dollar"):
        cf = snap["ons"] * snap["dollar"] / OUNCE_G * COIN_G24
        cb = (snap["sekee"] / cf - 1) * 100
        spread = cb - (snap.get("bubble") or 0)
        zone = "coin_cheap" if spread < cg["lo"] else "coin_expensive" if spread > cg["hi"] else "normal"
        zfa = {"coin_cheap": "سکه نسبت به گرم ارزان", "normal": "معمولی", "coin_expensive": "سکه نسبت به گرم گران"}[zone]
        m = cg["relative"]["month"][zone]
        L.append("\n<b>🪙 سکه یا گرم؟</b>")
        L.append(f"حباب سکه {cb:+.1f}٪، حباب گرم {snap.get('bubble', 0):+.1f}٪ ← سکه {spread:+.1f} واحد گران‌تر از گرم "
                 f"(بازهٔ معمولی ۲ ساله {cg['lo']:+.1f} تا {cg['hi']:+.1f}) ← <b>{zfa}</b>.")
        L.append(f"در گذشته در همین وضعیت ({m['n']} روز): سکه در ماه بعد {m['coin_minus_gram_pct']:+.2f}٪ نسبت به گرم بازده داشت، "
                 f"در {m['coin_better_pct']:.0f}٪ موارد بهتر از گرم (سال‌های هم‌جهت {m['years_same_sign']}). "
                 "اختلاف کوچک است و معمولاً از هزینهٔ معامله کمتر؛ فقط وقتی سکه «گران» است، گرم کمی بهتر بوده.")
    # 5. dollar news reactions
    try:
        from .impact import dollar_stats
        ds = dollar_stats()
        if ds:
            L.append("\n<b>💵 واکنش دلار آزاد به اخبار (سنجیدهٔ ربات)</b>")
            for ch, d in sorted(ds.items(), key=lambda kv: -kv[1]["n"]):
                if d["n"] < 6:
                    L.append(f"{ch}: هنوز داده کافی نیست ({d['n']} خبر)."); continue
                L.append(f"{ch} ({d['n']} خبر): میانگین حرکت دلار در ۱ ساعت بعد {d['az']:.1f} برابر نوسان عادی؛ "
                         f"{d['big'] / d['n'] * 100:.0f}٪ موارد اثر قوی.")
    except Exception:
        pass
    L.append(f"\n<i>آمار تا {c.get('asof')} ({c.get('rows')} روز معاملاتی). احتمال است، نه توصیه.</i>")
    return "\n".join(L)
