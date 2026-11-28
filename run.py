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


def take_snapshot():
    g, ir = data.global_live(), data.iran_live()
    print("global", g, "iran", ir)
    snap = bot.snapshot(g, ir)
    row = pd.DataFrame([{k: snap.get(k) for k in ("time", "ons", "dxy", "dollar", "geram18", "mesghal",
                                                    "sekee", "fair18", "bubble")}])
    row.to_csv(LIVE, mode="a", header=not LIVE.exists(), index=False)
    (data.DATA / "latest.json").write_text(json.dumps(snap, ensure_ascii=False, indent=1), encoding="utf-8")
    return snap


def report(snap, sig):
    return bot.price_text(snap) + "\n\n" + (bot.signal_text(sig) if sig else "")


def tick():
    st = bot.load_state()
    snap = take_snapshot()
    sig = load_sig()
    bot.handle_updates(st, snap, sig, lambda: report(snap, sig))
    bot.check_alerts(st, snap, sig)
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
    """Diagnostics: which sources work from this runner."""
    print("global_live", data.global_live())
    print("iran_live", data.iran_live())
    for k, slug in data.TGJU.items():
        s = data.iran_history(slug, pages=2)
        print("hist", k, len(s), s.tail(2).to_dict() if len(s) else "")


if __name__ == "__main__":
    {"tick": tick, "daily": daily, "probe": probe}[sys.argv[1] if len(sys.argv) > 1 else "tick"]()
