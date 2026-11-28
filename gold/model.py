"""Features, walk-forward backtest and probability signals.

Honesty rules baked in:
- every probability is out-of-sample (walk-forward, model never sees the future)
- each signal is reported next to its measured historical hit-rate and the naive baseline
- if the model does not beat the baseline, the report says so
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from .data import DATA, OUNCE_G

HORIZONS = {"day": 1, "short": 5, "mid": 20}  # trading days ≈ one week, one month


def rsi(s: pd.Series, n=14) -> pd.Series:
    d = s.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn.replace(0, np.nan))


FEATURE_FA = {
    "r5": "بازده ۵ روزه", "r20": "بازده ۲۰ روزه", "r60": "بازده ۳ ماهه",
    "sma20": "فاصله از میانگین ۲۰", "sma50": "فاصله از میانگین ۵۰", "sma200": "فاصله از میانگین ۲۰۰",
    "rsi": "RSI", "macd": "MACD", "vol20": "نوسان ۲۰ روزه", "dd52": "فاصله از سقف یک‌ساله",
    "dxy20": "روند شاخص دلار", "real20": "تغییر نرخ بهره واقعی", "us10y20": "تغییر بازده اوراق ۱۰ ساله",
    "gsr": "نسبت طلا به نقره", "ounce20": "روند انس", "usd20": "روند دلار آزاد", "usd5": "دلار آزاد ۵ روزه",
    "bubble": "حباب طلا",
}


def build_features(df: pd.DataFrame, target: str) -> pd.DataFrame:
    df = df.copy().sort_index()
    # business calendar of the target asset, forward-fill others (Iran trades Saturdays, etc.)
    df = df[df[target].notna()].join(df.drop(columns=[target]).ffill(), rsuffix="_ff", how="left")
    df = df[[c for c in df.columns if not c.endswith("_ff")]]
    df = df.ffill()
    p = df[target]
    X = pd.DataFrame(index=df.index)
    X["r5"] = p.pct_change(5)
    X["r20"] = p.pct_change(20)
    X["r60"] = p.pct_change(60)
    for n in (20, 50, 200):
        X[f"sma{n}"] = p / p.rolling(n).mean() - 1
    X["rsi"] = rsi(p) / 100
    ema12, ema26 = p.ewm(span=12).mean(), p.ewm(span=26).mean()
    macd = ema12 - ema26
    X["macd"] = (macd - macd.ewm(span=9).mean()) / p
    X["vol20"] = p.pct_change().rolling(20).std()
    X["dd52"] = p / p.rolling(250).max() - 1
    if "dxy" in df:
        X["dxy20"] = df["dxy"].pct_change(20)
    if "real10y" in df and df["real10y"].notna().sum() > 500:
        X["real20"] = df["real10y"].diff(20)
    elif "us10y" in df:
        X["us10y20"] = df["us10y"].diff(20)
    if "silver" in df:
        X["gsr"] = np.log(df["ounce"] / df["silver"])
        X["gsr"] = X["gsr"] - X["gsr"].rolling(250).mean()
    if target != "ounce" and "ounce" in df:
        X["ounce20"] = df["ounce"].pct_change(20)
    if "dollar" in df and df["dollar"].notna().sum() > 300:
        X["usd20"] = df["dollar"].pct_change(20)
        X["usd5"] = df["dollar"].pct_change(5)
        if target == "geram18":
            fair = df["ounce"] * df["dollar"] / OUNCE_G * 0.75
            X["bubble"] = df["geram18"] / fair - 1
    for name, h in HORIZONS.items():
        X[f"y_{name}"] = (p.shift(-h) / p - 1)
    X["price"] = p
    return X


def feature_cols(X):
    return [c for c in X.columns if not c.startswith("y_") and c != "price"]


def walk_forward(X: pd.DataFrame, horizon: str, start_years=4, step=60):
    """Expanding-window out-of-sample probabilities."""
    cols = feature_cols(X)
    D = X.dropna(subset=cols)
    y = (D[f"y_{horizon}"] > 0).astype(float)
    y[D[f"y_{horizon}"].isna()] = np.nan
    first = D.index[0] + pd.DateOffset(years=start_years)
    idx = np.where(D.index >= first)[0]
    h = HORIZONS[horizon]
    probs = pd.Series(np.nan, index=D.index)
    for k in range(idx[0] if len(idx) else len(D), len(D), step):
        train = D.iloc[: max(0, k - h)]  # gap = horizon, no leakage
        ytr = y.iloc[: max(0, k - h)]
        m = ytr.notna()
        if m.sum() < 400:
            continue
        mdl = make_pipeline(StandardScaler(), LogisticRegression(C=0.3, max_iter=500))
        mdl.fit(train[cols][m], ytr[m])
        sl = slice(k, min(k + step, len(D)))
        probs.iloc[sl] = mdl.predict_proba(D[cols].iloc[sl])[:, 1]
    return D, y, probs


def evaluate(D, y, probs, horizon):
    m = probs.notna() & y.notna()
    p, t = probs[m], y[m]
    ret = D[f"y_{horizon}"][m]
    res = {
        "samples": int(m.sum()),
        "from": str(p.index.min().date()) if len(p) else None,
        "base_up_rate": round(float(t.mean()) * 100, 1),
        "accuracy": round(float(((p > 0.5) == (t == 1)).mean()) * 100, 1),
        "brier": round(float(((p - t) ** 2).mean()), 4),
        "brier_naive": round(float(((t.mean() - t) ** 2).mean()), 4),
    }
    buckets = []
    for lo, hi in [(0, .35), (.35, .45), (.45, .55), (.55, .65), (.65, 1.01)]:
        b = (p >= lo) & (p < hi)
        if b.sum() >= 20:
            buckets.append({"range": f"{int(lo*100)}-{min(100,int(hi*100))}%", "n": int(b.sum()),
                            "real_up_pct": round(float(t[b].mean()) * 100, 1),
                            "avg_return_pct": round(float(ret[b].mean()) * 100, 2)})
    res["calibration"] = buckets
    hi_c = (p >= 0.6) | (p <= 0.4)
    res["confident_share_pct"] = round(float(hi_c.mean()) * 100, 1)
    res["confident_accuracy"] = (round(float(((p[hi_c] > 0.5) == (t[hi_c] == 1)).mean()) * 100, 1)
                                 if hi_c.sum() > 20 else None)
    res["beats_baseline"] = bool(res["brier"] < res["brier_naive"] - 0.001)
    return res


def fit_latest(X, horizon, C=0.3):
    cols = feature_cols(X)
    D = X.dropna(subset=cols)
    yv = D[f"y_{horizon}"]
    m = yv.notna()
    mdl = make_pipeline(StandardScaler(), LogisticRegression(C=C, max_iter=500))
    mdl.fit(D[cols][m], (yv[m] > 0).astype(int))
    last = D[cols].iloc[[-1]]
    prob = float(mdl.predict_proba(last)[0, 1])
    # contribution of each feature (standardized value × coefficient)
    sc, lr = mdl.named_steps["standardscaler"], mdl.named_steps["logisticregression"]
    z = (last.values[0] - sc.mean_) / sc.scale_
    contrib = sorted(zip(cols, z * lr.coef_[0]), key=lambda x: -abs(x[1]))
    return prob, contrib[:5], str(D.index[-1].date())


def run_all(df: pd.DataFrame | None = None) -> dict:
    if df is None:
        df = pd.read_csv(DATA / "history.csv", parse_dates=["date"], index_col="date")
    out = {}
    targets = ["ounce"]
    if "geram18" in df and df["geram18"].notna().sum() > 800:
        targets.append("geram18")
    for tgt in targets:
        X = build_features(df, tgt)
        out[tgt] = {}
        for hz in HORIZONS:
            D, y, probs = walk_forward(X, hz)
            ev = evaluate(D, y, probs, hz)
            prob, contrib, asof = fit_latest(X, hz)
            out[tgt][hz] = {
                "prob_up": round(prob * 100, 1), "asof": asof, "backtest": ev,
                "drivers": [{"f": c, "fa": FEATURE_FA.get(c, c), "push": round(float(v), 3)} for c, v in contrib],
            }
    (DATA / "signals.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


def label(prob: float) -> str:
    if prob >= 65: return "صعودی قوی"
    if prob >= 55: return "متمایل به صعود"
    if prob > 45: return "خنثی / نامشخص"
    if prob > 35: return "متمایل به نزول"
    return "نزولی قوی"


# ================================================================ v2: honest blend + analogs
KEY = {"geram18": ["usd20", "r20", "bubble", "dd52", "rsi"], "ounce": ["dd52", "rsi", "r60", "dxy20", "real20"]}


def analog_walk(X, tgt, horizon, k=150, start_years=4):
    """Nearest-neighbour 'similar past situations' — walk-forward evaluated."""
    cols = [c for c in KEY[tgt] if c in X]
    D = X.dropna(subset=cols)
    h = HORIZONS[horizon]
    Z = ((D[cols] - D[cols].mean()) / D[cols].std()).values
    r = D[f"y_{horizon}"].values
    first = np.argmax(D.index >= D.index[0] + pd.DateOffset(years=start_years))
    P = np.full(len(D), np.nan); B = P.copy()
    for i in range(first, len(D)):
        j = i - h  # only outcomes known at time i
        past_r = r[:j]; ok = ~np.isnan(past_r)
        if ok.sum() < 300: continue
        d = ((Z[:j][ok] - Z[i]) ** 2).sum(1)
        nn = np.argsort(d)[:k]
        P[i] = (past_r[ok][nn] > 0).mean(); B[i] = (past_r[ok] > 0).mean()
    t = (D[f"y_{horizon}"] > 0).astype(float).where(D[f"y_{horizon}"].notna())
    return D, pd.Series(P, D.index), pd.Series(B, D.index), t, cols


def skill(p, b, t):
    m = p.notna() & b.notna() & t.notna()
    bs, bn = ((p[m] - t[m]) ** 2).mean(), ((b[m] - t[m]) ** 2).mean()
    return float(100 * (1 - bs / bn)), int(m.sum())


def analog_now(D, cols, horizon, k=150):
    h = HORIZONS[horizon]
    Z = (D[cols] - D[cols].mean()) / D[cols].std()
    past = D.iloc[:-h]; r = past[f"y_{horizon}"]; ok = r.notna()
    d = ((Z.iloc[:-h][ok] - Z.iloc[-1]) ** 2).sum(1)
    nn = d.nsmallest(k).index
    rr = r.loc[nn]
    return {"up_pct": round(float((rr > 0).mean() * 100), 1), "median_ret_pct": round(float(rr.median() * 100), 2),
            "p25_pct": round(float(rr.quantile(.25) * 100), 2), "p75_pct": round(float(rr.quantile(.75) * 100), 2),
            "n": int(len(rr)), "base_up_pct": round(float((r[ok] > 0).mean() * 100), 1)}


def run_all_v2(df=None) -> dict:
    if df is None:
        df = pd.read_csv(DATA / "history.csv", parse_dates=["date"], index_col="date")
    out = {}
    targets = ["ounce"] + (["geram18"] if "geram18" in df and df["geram18"].notna().sum() > 800 else [])
    for tgt in targets:
        X = build_features(df, tgt)
        out[tgt] = {}
        for hz in HORIZONS:
            # 1) logistic model (strongly regularised), walk-forward
            Dl, yl, pl = walk_forward_c(X, hz, C=0.01)
            bl = yl.expanding().mean().shift(HORIZONS[hz])
            sk_model, n1 = skill(pl, bl, yl)
            # 2) analog model, walk-forward
            Da, pa, ba, ta, cols = analog_walk(X, tgt, hz)
            sk_an, n2 = skill(pa, ba, ta)
            an = analog_now(Da, cols, hz)
            prob_m, contrib, asof = fit_latest(X, hz, C=0.01)
            base = an["base_up_pct"]
            # blend weights proportional to proven skill (0 if none)
            wm, wa = max(0, sk_model) / 3, max(0, sk_an) / 3
            wm, wa = min(wm, 1), min(wa, 1)
            tot = wm + wa
            raw = (wm * prob_m * 100 + wa * an["up_pct"]) / tot if tot else base
            prob = base + min(1, tot) * (raw - base)
            out[tgt][hz] = {
                "prob_up": round(prob, 1), "base_up": base, "asof": asof,
                "edge": "دارد" if tot > 0 else "ندارد",
                "skill_model_pct": round(sk_model, 1), "skill_analog_pct": round(sk_an, 1), "eval_n": n2,
                "analog": an, "model_prob": round(prob_m * 100, 1),
                "drivers": [{"f": c, "fa": FEATURE_FA.get(c, c), "push": round(float(v), 3)} for c, v in contrib],
            }
    for tgt in list(out):
        out[tgt]["range"] = range_forecast(df[tgt])
    if "geram18" in out:
        out["zones"] = bubble_zones(df)
    (DATA / "signals.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


def walk_forward_c(X, horizon, C=0.01, start_years=4, step=60):
    cols = feature_cols(X)
    D = X.dropna(subset=cols)
    y = (D[f"y_{horizon}"] > 0).astype(float).where(D[f"y_{horizon}"].notna())
    first = np.argmax(D.index >= D.index[0] + pd.DateOffset(years=start_years))
    h = HORIZONS[horizon]
    probs = pd.Series(np.nan, index=D.index)
    for k in range(first, len(D), step):
        ytr = y.iloc[: k - h]; m = ytr.notna()
        mdl = make_pipeline(StandardScaler(), LogisticRegression(C=C, max_iter=500))
        mdl.fit(D[cols].iloc[: k - h][m], ytr[m])
        sl = slice(k, min(k + step, len(D)))
        probs.iloc[sl] = mdl.predict_proba(D[cols].iloc[sl])[:, 1]
    return D, y, probs


# ================================================================ next-day range (testable)
from math import exp
Z = {"68": 0.994, "90": 1.645}


def range_forecast(p: pd.Series) -> dict:
    """Next-day price range from EWMA volatility, with walk-forward coverage check."""
    p = p.dropna()
    lr = np.log(p).diff().dropna()
    var = lr.pow(2).ewm(alpha=0.06, adjust=False).mean()
    sig = np.sqrt(var)
    # coverage over last 3 years: was tomorrow's close inside today's interval?
    nxt = lr.shift(-1)
    m = nxt.notna() & (lr.index >= lr.index[-1] - pd.DateOffset(years=3))
    cov = {k: round(float((nxt[m].abs() <= z * sig[m]).mean() * 100), 1) for k, z in Z.items()}
    last, s = float(p.iloc[-1]), float(sig.iloc[-1])
    out = {"last": last, "sigma_pct": round(s * 100, 2), "coverage": cov}
    for k, z in Z.items():
        out[k] = [last * exp(-z * s), last * exp(z * s)]
    out["hi20"], out["lo20"] = float(p.iloc[-20:].max()), float(p.iloc[-20:].min())
    out["sma20"], out["sma50"] = float(p.iloc[-20:].mean()), float(p.iloc[-50:].mean())
    return out


# ================================================================ bubble zones (the tested edge)
def bubble_zones(df: pd.DataFrame) -> dict:
    """Walk-forward bubble percentiles (trailing ~2y) and the historical outcome of each zone."""
    X = build_features(df, "geram18").dropna(subset=["bubble"])
    b = X["bubble"]
    lo = b.rolling(500, min_periods=250).quantile(.2).shift(1)
    hi = b.rolling(500, min_periods=250).quantile(.8).shift(1)
    out = {"lo": float(b.iloc[-500:].quantile(.2)) * 100, "hi": float(b.iloc[-500:].quantile(.8)) * 100,
           "median": float(b.iloc[-500:].median()) * 100, "stats": {}}
    for col, name in (("y_short", "week"), ("y_mid", "month")):
        r = X[col]; ok = r.notna() & lo.notna()
        zones = {"cheap": ok & (b < lo), "normal": ok & (b >= lo) & (b <= hi), "expensive": ok & (b > hi), "all": ok}
        st = {}
        for z, m in zones.items():
            rr = r[m]
            st[z] = {"n": int(m.sum()), "up": round(float((rr > 0).mean() * 100), 1),
                     "mean": round(float(rr.mean() * 100), 2), "median": round(float(rr.median() * 100), 2)}
        ex = r[zones["cheap"]].groupby(r[zones["cheap"]].index.year).mean() - r[ok].groupby(r[ok].index.year).mean()
        st["cheap_better_years"] = f"{int((ex > 0).sum())}/{int(ex.notna().sum())}"
        out["stats"][name] = st
    return out
