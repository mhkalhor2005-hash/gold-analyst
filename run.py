"""Entry point.  python run.py tick | daily | probe"""
import json
import sys
from datetime import datetime

import pandas as pd

from gold import data, model, bot

SIG = data.DATA / "signals.json"
LIVE = data.DATA / "live.csv"


def load_sig():
    return json.loads(SIG.read_text(encoding="utf-8")) if SIG.exists() else {}


def take_snapshot(log=True):
    g, ir = data.global_live(), data.iran_live()
    print("global", g, "iran", ir)
    snap = bot.snapshot(g, ir)
    if g.get("spot"):
        import time as _t
        with open(data.DATA / "spot.csv", "a") as f:
            f.write(f"{_t.strftime('%Y-%m-%dT%H:%M:00Z', _t.gmtime())},{g['spot']},{g.get('dxy') or ''}\n")
    bot.add_intraday(snap)
    if not log:
        return snap
    row = pd.DataFrame([{k: snap.get(k) for k in ("time", "ons", "dxy", "dollar", "geram18", "mesghal",
                                                    "sekee", "fair18", "bubble")}])
    row.to_csv(LIVE, mode="a", header=not LIVE.exists(), index=False)
    (data.DATA / "latest.json").write_text(json.dumps(snap, ensure_ascii=False, indent=1), encoding="utf-8")
    return snap


def report(snap, sig):
    return bot.price_text(snap) + "\n\n" + (bot.signal_text(sig, snap) if sig else "")


def tick(duration=1500):
    """Runs ~4.5 min: prices + alerts every minute, Telegram long-poll in between (near-instant replies)."""
    import time
    t0 = time.time()
    st = bot.load_state()
    sig = load_sig()
    snap, last_px = None, 0
    while True:
        if time.time() - last_px >= 60 or snap is None:
            try:
                snap = take_snapshot(log=snap is None)
                bot.check_alerts(st, snap, sig)
                bot.periodic(st, snap, sig)
            except Exception as e:  # keep the loop alive
                print("snapshot error", e)
            last_px = time.time()
            bot.save_state(st)
        left = duration - (time.time() - t0)
        if left <= 5:
            break
        bot.handle_updates(st, snap, sig, lambda: report(snap, sig), wait=int(min(25, left - 3)))
    bot.save_state(st)


def daily():
    st = bot.load_state()
    df = data.refresh_history()
    print(df.tail(3)); print(df.notna().sum())
    sig = model.run_all_v2(df)
    snap = take_snapshot()
    bot.send(st, "☀️ <b>گزارش روزانه</b>\n\n" + report(snap, sig))
    bot.save_state(st)


def probe():
    """Diagnostics."""
    from gold import news as N
    for t in ["Oil jumps as tanker hit near Strait of Hormuz", "Fed's Waller backs another rate hike in December", "Gold slips as dollar firms ahead of payrolls"]:
        print("TR", N.translate(t))
    return
    """old: compare ounce spot sources."""
    import requests as rq, time, yfinance as yf
    for name, fn in [
        ("gold-api", lambda: rq.get("https://api.gold-api.com/price/XAU", timeout=10).json()),
        ("tgju", lambda: rq.get("https://call1.tgju.org/ajax.json", timeout=10, headers=data.UA).json()["current"]["ons"]),
        ("swissquote", lambda: rq.get("https://forex-data-feed.swissquote.com/public-quotes/bboquotes/instrument/XAU/USD", timeout=10).json()[0]["spreadProfilePrices"][0]),
        ("yahoo XAUUSD=X", lambda: yf.Ticker("XAUUSD=X").history(period="1d", interval="1m").tail(1).to_dict()),
        ("yahoo GC=F 1m", lambda: (lambda h: (str(h.index[-1]), float(h.Close.iloc[-1])))(yf.Ticker("GC=F").history(period="1d", interval="1m"))),
        ("yahoo DX 1m", lambda: (lambda h: (str(h.index[-1]), float(h.Close.iloc[-1])))(yf.Ticker("DX-Y.NYB").history(period="1d", interval="1m"))),
        ("yahoo TNX", lambda: (lambda h: (str(h.index[-1]), float(h.Close.iloc[-1])))(yf.Ticker("^TNX").history(period="1d", interval="5m"))),
        ("yahoo CL=F", lambda: (lambda h: (str(h.index[-1]), float(h.Close.iloc[-1])))(yf.Ticker("CL=F").history(period="1d", interval="5m"))),
    ]:
        try: print("SPOT", name, str(fn())[:220])
        except Exception as e: print("SPOT", name, "fail", str(e)[:100])
    print("SPOT now utc", time.strftime("%H:%M:%S", time.gmtime()))


if __name__ == "__main__":
    {"tick": tick, "daily": daily, "probe": probe}[sys.argv[1] if len(sys.argv) > 1 else "tick"]()
