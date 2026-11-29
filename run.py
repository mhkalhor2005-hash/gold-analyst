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
    """Diagnostics: which sources work from this runner."""
    from gold import news
    print("TRANSLATE", bot.translate("Small US bank closed by regulators, FDIC named receiver"))
    from gold import llm
    import requests as rq, os, socket
    for u in ["https://models.github.ai/catalog/models", "https://models.github.ai/inference/chat/completions"]:
        try:
            x = rq.get(u, timeout=15); print("GHM noauth", u, x.status_code, x.headers.get("content-type"), x.headers.get("server"), x.text[:60])
        except Exception as e: print("GHM noauth", u, e)
    print("GHM dns", socket.gethostbyname_ex("models.github.ai"))
    x = rq.post("https://models.github.ai/inference/chat/completions", headers={"Authorization": "Bearer " + os.environ.get("GITHUB_TOKEN", ""), "Accept": "application/json", "Content-Type": "application/json"},
                data='{"model":"openai/gpt-4.1-mini","messages":[{"role":"user","content":"say hi"}]}', timeout=30)
    print("GHM auth", x.status_code, x.headers, x.text[:200])
    print("LLM", llm.chat([{"role": "user", "content": "در یک جمله: کاهش نرخ بهره فدرال رزرو چه اثری بر طلا دارد؟"}], 120))
    items, cal, status = news.refresh()
    for k, v in status.items(): print("NEWS", k, v)
    for it in items[:15]: print("TOP", it["score"], it["src"], it["title"][:110])
    for e in cal[:8]: print("CAL", e.get("date"), e.get("impact"), e.get("title"))
    import yfinance as yf
    for t in ("GC=F", "XAUUSD=X"):
        try:
            h = yf.Ticker(t).history(period="5d", interval="5m"); print("INTRADAY", t, len(h), h.index[-1] if len(h) else None)
        except Exception as e: print("INTRADAY", t, "fail", e)
    print("global_live", data.global_live())
    print("iran_live", data.iran_live())
    for k, slug in data.TGJU.items():
        s = data.iran_history(slug, pages=2)
        print("hist", k, len(s), s.tail(2).to_dict() if len(s) else "")


if __name__ == "__main__":
    {"tick": tick, "daily": daily, "probe": probe}[sys.argv[1] if len(sys.argv) > 1 else "tick"]()
