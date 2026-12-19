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
    bot.setup_commands()
    sig = load_sig()
    snap, last_px, last_log = None, 0, 0
    while True:
        if time.time() - last_px >= 60 or snap is None:
            try:
                # a row every 5 min: the Tehran-dollar news reactions need a denser series than one row per run
                do_log = time.time() - last_log >= 300
                snap = take_snapshot(log=do_log)
                if do_log:
                    last_log = time.time()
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
    try:
        from gold import iran
        iran.run(df)
    except Exception as e:
        print("iran calib error", e)
    try:
        from gold import intraday
        intraday.backtest()
    except Exception as e:
        print("intraday backtest error", e)
    snap = take_snapshot()
    bot.send(st, "☀️ <b>گزارش روزانه</b>\n\n" + report(snap, sig))
    bot.save_state(st)


def probe():
    """Diagnostics: intraday backtest + a sample /now report."""
    from gold import intraday, bot as B, chart as C
    print("DRIVERS", json.dumps(C.drivers(), ensure_ascii=False))
    r = json.loads(intraday.CALIB.read_text()) if intraday.CALIB.exists() else intraday.backtest()
    print("CAL", json.dumps({k: r[k] for k in ("from", "to", "bars", "cov1h", "regime_now")}, ensure_ascii=False))
    for name, v in r["cues"].items():
        for hz, x in v.items():
            print("CUE", hz, name, x)
    snap = take_snapshot()
    from gold import chart
    a = chart.analyze(snap.get("ons"))
    nj = B.load_json("news.json")
    print("NOW\n" + intraday.now_report(snap.get("ons"), snap, a, nj.get("items", []), nj.get("calendar", []), B.translate))


if __name__ == "__main__":
    {"tick": tick, "daily": daily, "probe": probe}[sys.argv[1] if len(sys.argv) > 1 else "tick"]()
