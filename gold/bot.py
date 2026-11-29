"""Telegram bot (polled each run), alert rules and Persian messages."""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone, timedelta
from pathlib import Path

import requests

from .data import ROOT, DATA, intrinsic, bubble
from .model import label

STATE = ROOT / "state" / "state.json"
TEHRAN = timezone(timedelta(hours=3, minutes=30))
TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
API = f"https://api.telegram.org/bot{TOKEN}"

ASSETS = {  # key -> (fa name, unit)
    "ons": ("انس جهانی", "$"), "dollar": ("دلار آزاد", "تومان"), "geram18": ("طلای ۱۸ عیار", "تومان"),
    "mesghal": ("مثقال", "تومان"), "sekee": ("سکه امامی", "تومان"), "bubble": ("حباب طلای ۱۸", "%"),
}
ALIASES = {"انس": "ons", "ounce": "ons", "دلار": "dollar", "usd": "dollar", "طلا": "geram18", "گرم": "geram18",
           "18": "geram18", "مثقال": "mesghal", "سکه": "sekee", "coin": "sekee", "حباب": "bubble"}


def load_state() -> dict:
    if STATE.exists():
        return json.loads(STATE.read_text(encoding="utf-8"))
    return {"chat_ids": [], "alerts": [], "offset": 0, "last": {}, "sent_signal": {}, "move_pct": 1.5}


def save_state(st):
    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")


def send(st, text, chat=None):
    if not TOKEN:
        print("[no token]", text); return
    for cid in ([chat] if chat else st["chat_ids"]):
        try:
            requests.post(f"{API}/sendMessage", json={"chat_id": cid, "text": text, "parse_mode": "HTML",
                                                     "disable_web_page_preview": True}, timeout=20)
        except requests.RequestException as e:
            print("send failed", e)


def fmt(v, unit):
    if v is None: return "—"
    if unit == "تومان": return f"{v/10:,.0f} تومان"
    if unit == "$": return f"${v:,.1f}"
    return f"{v:+.2f}%"


# ---------------------------------------------------------------- snapshot
def snapshot(g: dict, ir: dict) -> dict:
    snap = {"ons": ir.get("ons") or g.get("ounce"), "ons_fut": g.get("ounce"), "dxy": g.get("dxy"), **{k: ir.get(k) for k in
            ("dollar", "geram18", "mesghal", "sekee")}}
    if snap["ons"] and snap["dollar"]:
        f = intrinsic(snap["ons"], snap["dollar"])
        snap["fair18"], snap["fair_mesghal"] = f["g18"], f["mesghal"]
        snap["bubble"] = bubble(snap["geram18"], f["g18"])
        snap["bubble_mesghal"] = bubble(snap["mesghal"], f["mesghal"])
    if snap.get("ons_fut") and snap.get("dollar") and snap.get("geram18"):
        snap["bubble_fut"] = bubble(snap["geram18"], intrinsic(snap["ons_fut"], snap["dollar"])["g18"])
    snap["time"] = datetime.now(TEHRAN).strftime("%Y-%m-%d %H:%M")
    snap["market_open"], snap["market_note"] = market_status()
    return snap


def market_status():
    """COMEX/Globex gold: Sun 18:00 – Fri 17:00 New York, daily break 17:00–18:00."""
    from zoneinfo import ZoneInfo
    ny = datetime.now(ZoneInfo("America/New_York"))
    wd, hm = ny.weekday(), ny.hour + ny.minute / 60  # Mon=0
    closed = (wd == 5) or (wd == 6 and hm < 18) or (wd == 4 and hm >= 17) or (wd < 4 and 17 <= hm < 18)
    if not closed:
        return True, "باز"
    # next open in Tehran time
    from datetime import timedelta as td
    nxt = ny.replace(hour=18, minute=0, second=0, microsecond=0)
    if wd == 4 and hm >= 17: nxt += td(days=2)
    elif wd == 5: nxt += td(days=1)
    t = nxt.astimezone(TEHRAN)
    days = ["دوشنبه", "سه‌شنبه", "چهارشنبه", "پنجشنبه", "جمعه", "شنبه", "یکشنبه"]
    return False, f"بسته — بازگشایی {days[t.weekday()]} ساعت {t:%H:%M} تهران"


def add_intraday(snap):
    """Change vs previous daily close and vs ~1 hour ago."""
    import pandas as pd
    try:
        h = pd.read_csv(DATA / "history.csv", parse_dates=["date"], index_col="date")
        today = pd.Timestamp.now(tz=TEHRAN).normalize().tz_localize(None)
        prev = h[h.index < today]
        for k, col in (("ons", "ounce"), ("dollar", "dollar"), ("geram18", "geram18")):
            v, ref = snap.get(k), prev[col].dropna().iloc[-1] if col in prev and prev[col].notna().any() else None
            if v and ref: snap[f"{k}_day"] = (v - ref) / ref * 100
        lv = pd.read_csv(DATA / "live.csv")
        if len(lv) > 12:
            old = lv.iloc[-12]
            for k in ("ons", "dollar", "geram18"):
                if snap.get(k) and old.get(k) == old.get(k) and old.get(k):
                    snap[f"{k}_1h"] = (snap[k] - old[k]) / old[k] * 100
    except Exception as e:
        print("intraday", e)


def price_text(s):
    L = [f"<b>💰 وضعیت بازار</b>  <i>{s['time']} تهران</i>", ""]
    for k in ("ons", "dollar", "geram18", "mesghal", "sekee"):
        if s.get(k):
            ch = ""
            if s.get(f"{k}_day") is not None: ch += f"  روز: {s[f'{k}_day']:+.2f}%"
            if s.get(f"{k}_1h") is not None: ch += f"  ۱ساعت: {s[f'{k}_1h']:+.2f}%"
            L.append(f"{ASSETS[k][0]}: <b>{fmt(s[k], ASSETS[k][1])}</b>{ch}")
    if s.get("fair18"):
        L += ["", f"ارزش ذاتی ۱۸ عیار: {fmt(s['fair18'], 'تومان')}"]
        if s.get("bubble") is not None:
            L.append(f"حباب طلای ۱۸: <b>{s['bubble']:+.2f}%</b>")
    L.append(f"🌐 بازار جهانی انس: {s.get('market_note', '')}")
    if s.get("market_open") is False:
        L.append("<i>تا بازگشایی، طلای ایران فقط با دلار و حباب تکان می‌خورد.</i>")
    return "\n".join(L)


def bubble_note(b):
    if b is None: return ""
    if b < -1: return "(زیر ارزش ذاتی)"
    if b < 1.5: return "(نزدیک ارزش ذاتی)"
    if b < 4: return "(حباب معمولی)"
    return "(حباب بالا ⚠️)"


ZONE_FA = {"cheap": "🟢 ارزان", "normal": "⚪️ معمولی", "expensive": "🔴 گران"}


def zone_of(snap, sig):
    z = (sig or {}).get("zones")
    b = snap.get("bubble_fut", snap.get("bubble")) if snap else None
    if not z or b is None: return None
    return "cheap" if b < z["lo"] else "expensive" if b > z["hi"] else "normal"


def signal_text(sig: dict, snap: dict | None = None) -> str:
    L = ["<b>🎯 جمع‌بندی برای تصمیم</b>", ""]
    z = sig.get("zones")
    zone = zone_of(snap, sig)
    if z and zone:
        b = snap.get("bubble_fut", snap.get("bubble"))
        m = z["stats"]["month"]
        L.append(f"وضعیت قیمت نسبت به ارزش ذاتی: <b>{ZONE_FA[zone]}</b>")
        L.append(f"شاخص حباب (روش آزمون‌شده) {b:+.1f}% · در ۲ سال اخیر: زیر {z['lo']:+.1f}% ارزان، بالای {z['hi']:+.1f}% گران")
        L.append("")
        L.append("<b>نتیجهٔ ۱۲ سال گذشته (بازده ۱ ماه بعد از خرید):</b>")
        for k in ("cheap", "normal", "expensive"):
            mark = " ◀️ الان" if k == zone else ""
            L.append(f"  {ZONE_FA[k]}: میانگین {m[k]['mean']:+.1f}% · احتمال سود {m[k]['up']:.0f}%{mark}")
        L.append(f"  (خرید در حالت ارزان در {m['cheap_better_years']} سال بهتر از میانگین بوده)")
        L.append("")
    names = {"ounce": "انس", "geram18": "طلای ۱۸"}
    for tgt in ("geram18", "ounce"):
        d = sig.get(tgt)
        if not d: continue
        rg = d.get("range"); u = "$" if tgt == "ounce" else "تومان"
        if rg:
            L.append(f"<b>{names[tgt]}</b> · کف ۲۰ روزه {fmt(rg['lo20'], u)} · سقف {fmt(rg['hi20'], u)}")
            L.append(f"  نوسان عادی یک روز معاملاتی: حدود ±{rg['sigma_pct'] * 0.674:.1f}% (نیمی از روزها کمتر از این)")
    L.append("")
    L.append("<b>جهت کوتاه‌مدت (فردا / یک هفته):</b> قابل پیش‌بینی نیست. "
             "تست ۱۲ ساله نشان داد هیچ اندیکاتوری بهتر از شیر یا خط نبوده؛ برای همین عدد ساختگی نمی‌دهم.")
    L.append("<i>آمار گذشته است نه تضمین؛ تصمیم با خودتان.</i>")
    return "\n".join(L)


def load_json(name):
    p = DATA / name
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except Exception:
        return {}


def news_text(nj, n=10, min_score=2):
    items = [i for i in nj.get("items", []) if i["score"] >= min_score][:n]
    if not items: return "خبر مهمی در ۲۴ ساعت اخیر پیدا نشد."
    L = ["<b>📰 اخبار مؤثر بر طلا (۲۴ ساعت)</b>", ""]
    for i in items:
        d = {"+": "🟢 مثبت برای طلا", "-": "🔴 منفی برای طلا"}.get(next((x for x in i["dirs"] if x in "+-"), ""), "⚪️")
        L.append(f"• <a href='{i['link']}'>{html_escape(i['title'][:140])}</a>\n  {('، '.join(dict.fromkeys(i['tags'])))} · {d}")
    return "\n".join(L)


def calendar_text(nj, today_only=False):
    cal = nj.get("calendar", [])
    if not cal: return "تقویم در دسترس نیست."
    L = ["<b>🗓 تقویم اقتصادی و سخنرانی‌های مهم این هفته</b> (ساعت تهران)", ""]
    for e in cal:
        try:
            t = datetime.fromisoformat(e["date"]).astimezone(TEHRAN).strftime("%a %d %H:%M")
        except Exception:
            t = e.get("date", "")
        L.append(f"{'🔴' if e.get('impact') == 'High' else '🟠' if e.get('impact') == 'Medium' else '🟡'} {t} — {e.get('country')} {e.get('title')}"
                 + (f" (پیش‌بینی {e['forecast']}، قبلی {e['previous']})" if e.get('forecast') else ""))
    return "\n".join(L)


def push_data():
    """Mid-run commit so the analyst always reads fresh data from the repo."""
    import subprocess
    if not os.environ.get("GITHUB_ACTIONS"): return
    cmd = ("git config user.name gold-bot && git config user.email bot@users.noreply.github.com && "
           "git add -A data state && (git diff --cached --quiet || git commit -qm 'data') && "
           "(git pull --rebase -q -X theirs && git push -q || true)")
    subprocess.run(cmd, shell=True, cwd=ROOT, timeout=60)


def gh_raw(path):
    import base64
    repo, tok = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_TOKEN")
    if not repo: return None
    try:
        h = {"Accept": "application/vnd.github.raw"}
        if tok: h["Authorization"] = f"Bearer {tok}"
        r = requests.get(f"https://api.github.com/repos/{repo}/contents/{path}", headers=h, timeout=15)
        return r.content if r.status_code == 200 else None
    except Exception:
        return None


def gh_json(path):
    b = gh_raw(path)
    try: return json.loads(b) if b else {}
    except Exception: return {}


def send_doc(st, name, content: bytes):
    if not TOKEN: print("[no token] doc", name); return
    for cid in st["chat_ids"]:
        try:
            requests.post(f"{API}/sendDocument", data={"chat_id": cid}, files={"document": (name, content)}, timeout=40)
        except requests.RequestException as e:
            print("doc failed", e)


def html_escape(t):
    return t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def periodic(st, snap, sig):
    """Every ~10 min: chart + news refresh, alerts; every minute: relay Claude's analysis."""
    import time
    from . import chart, news
    now = time.time()
    if now - st.get("t_periodic", 0) >= 540:
        st["t_periodic"] = now
        try:
            a = chart.analyze()
            day = a.get("time_ny", "")[:10]
            for ev in a.get("events", []):
                key = f"{day}:{ev}"
                if key not in st.setdefault("chart_sent", []):
                    st["chart_sent"] = (st["chart_sent"] + [key])[-50:]
                    send(st, f"📈 <b>انس: {ev}</b>\n\n" + chart.chart_text(a, snap.get("market_open", True)))
        except Exception as e:
            print("chart error", e)
        try:
            items, cal, _ = news.refresh()
            from datetime import datetime as dt, timezone as tz
            sent = st.setdefault("news_sent", [])
            fresh = [i for i in items if i["score"] >= 4 and i["id"] not in sent and i["time"]
                     and (dt.now(tz.utc) - dt.fromisoformat(i["time"])).total_seconds() < 7200]
            first_run = not sent
            for i in fresh[:3]:
                if not first_run:
                    send(st, "🚨 <b>خبر مهم</b>\n" + news_text({"items": [i]}, 1, 0).split("\n", 2)[-1])
            st["news_sent"] = (sent + [i["id"] for i in items])[-400:]
        except Exception as e:
            print("news error", e)
        save_state(st); push_data()
    if now - st.get("t_ai", 0) >= 60:
        st["t_ai"] = now
        a = gh_json("data/ai_report.json") or load_json("ai_report.json")
        if a.get("id") and a["id"] != st.get("ai_sent"):
            st["ai_sent"] = a["id"]
            send(st, a.get("text", ""))
            if a.get("file"):
                body = gh_raw(a["file"])
                if body: send_doc(st, a["file"].split("/")[-1], body)
    # calendar: morning digest + 30-min reminders before high-impact events
    try:
        from datetime import datetime as dt, timedelta
        nj = load_json("news.json"); tnow = dt.now(TEHRAN)
        if tnow.hour == 7 and st.get("cal_day") != tnow.date().isoformat():
            st["cal_day"] = tnow.date().isoformat(); send(st, calendar_text(nj, today_only=False))
        for e in nj.get("calendar", []):
            t = dt.fromisoformat(e["date"]).astimezone(TEHRAN)
            key = f"{e['date']}:{e.get('title')}"
            if e.get("impact") == "High" and timedelta(0) < t - tnow <= timedelta(minutes=30) and key not in st.setdefault("cal_sent", []):
                st["cal_sent"] = (st["cal_sent"] + [key])[-100:]
                send(st, f"⏰ <b>تا {int((t - tnow).total_seconds() // 60)} دقیقهٔ دیگر:</b> {e.get('title')} ({e.get('country')})"
                         + (f"\nپیش‌بینی {e.get('forecast')} · قبلی {e.get('previous')}" if e.get("forecast") else "")
                         + "\n<i>این رویداد معمولاً نوسان شدید در انس ایجاد می‌کند.</i>")
    except Exception as e:
        print("calendar error", e)


HELP = """<b>🤖 دستیار طلا</b>
/price — قیمت‌ها، ارزش ذاتی و حباب
/signal — ارزان یا گران؟ + آمار ۱۲ ساله
/report — گزارش کامل
/chart — تحلیل نمودار انس
/news — اخبار مؤثر
/calendar — تقویم اقتصادی هفته
/ai — آخرین تحلیل عمیق Claude
/alert انس بالای 4200
/alert طلا زیر 7000000   (تومان)
/alert حباب زیر 1
/alert دلار بالای 120000
/move 1.5 — هشدار حرکت تند بیش از ۱٫۵٪
/alerts — لیست هشدارها   /del 2 — حذف هشدار ۲
(قیمت‌ها هر دقیقه چک می‌شوند)"""


def parse_alert(text):
    t = text.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789")).replace(",", "")
    m = re.match(r"/alert\s+(\S+)\s+(بالای|بالا|above|>|زیر|پایین|below|<)\s+(-?[\d.]+)", t)
    if not m: return None
    asset = ALIASES.get(m.group(1).lower(), m.group(1).lower())
    if asset not in ASSETS: return None
    op = ">" if m.group(2) in ("بالای", "بالا", "above", ">") else "<"
    val = float(m.group(3))
    if ASSETS[asset][1] == "تومان": val *= 10  # store rial
    return {"asset": asset, "op": op, "value": val}


def handle_updates(st, snap, sig, report_fn, wait=0):
    if not TOKEN:
        import time; time.sleep(wait); return
    try:
        r = requests.get(f"{API}/getUpdates", params={"offset": st.get("offset", 0) + 1, "timeout": wait}, timeout=wait + 15).json()
    except Exception as e:
        print("getUpdates failed", e); return
    owner = os.environ.get("TELEGRAM_CHAT_ID")
    for u in r.get("result", []):
        st["offset"] = u["update_id"]
        msg = u.get("message") or {}
        cid, text = msg.get("chat", {}).get("id"), (msg.get("text") or "").strip()
        if not cid: continue
        if owner and str(cid) != str(owner): continue
        if not st["chat_ids"]:
            st["chat_ids"] = [cid]  # first person to message the bot becomes the owner
        if cid not in st["chat_ids"]: continue
        if text.startswith("/price"): send(st, price_text(snap), cid)
        elif text.startswith("/signal"): send(st, signal_text(sig, snap) if sig else "سیگنال هنوز آماده نیست.", cid)
        elif text.startswith("/report"): send(st, report_fn(), cid)
        elif text.startswith("/chart"):
            from .chart import chart_text
            send(st, chart_text(load_json("chart.json"), snap.get("market_open", True) if snap else True), cid)
        elif text.startswith("/news"): send(st, news_text(load_json("news.json"), 10), cid)
        elif text.startswith("/calendar"): send(st, calendar_text(load_json("news.json")), cid)
        elif text.startswith("/ai"):
            a = load_json("ai_report.json"); send(st, a.get("text", "هنوز تحلیلی ثبت نشده."), cid)
        elif text.startswith("/alerts"):
            al = st["alerts"]
            send(st, "\n".join(f"{i+1}. {ASSETS[a['asset']][0]} {'بالای' if a['op']=='>' else 'زیر'} "
                               f"{fmt(a['value'], ASSETS[a['asset']][1]) if a['asset']!='bubble' else a['value']}"
                               for i, a in enumerate(al)) or "هشداری ثبت نشده.", cid)
        elif text.startswith("/del"):
            try:
                a = st["alerts"].pop(int(text.split()[1]) - 1); send(st, "حذف شد ✅", cid)
            except Exception: send(st, "شماره نامعتبر", cid)
        elif text.startswith("/move"):
            try: st["move_pct"] = float(text.split()[1]); send(st, f"هشدار حرکت تند: {st['move_pct']}% ✅", cid)
            except Exception: send(st, "مثال: /move 1.5", cid)
        elif text.startswith("/alert"):
            a = parse_alert(text)
            if a: st["alerts"].append(a); send(st, "هشدار ثبت شد ✅", cid)
            else: send(st, "فرمت درست نیست. مثال: /alert انس بالای 4200", cid)
        else: send(st, HELP, cid)


def check_alerts(st, snap, sig):
    last = st.get("last", {})
    keep = []
    for a in st["alerts"]:
        v = snap.get(a["asset"])
        hit = v is not None and ((a["op"] == ">" and v > a["value"]) or (a["op"] == "<" and v < a["value"]))
        if hit:
            u = ASSETS[a["asset"]][1]
            send(st, f"🔔 <b>هشدار:</b> {ASSETS[a['asset']][0]} به {fmt(v, u)} رسید "
                     f"({'بالای' if a['op']=='>' else 'زیر'} {fmt(a['value'], u) if u!='%' else a['value']})\n\n" + price_text(snap))
        else:
            keep.append(a)
    st["alerts"] = keep  # one-shot alerts
    # sharp moves since last reference
    for k in ("ons", "dollar", "geram18"):
        ref, v = last.get(k), snap.get(k)
        if ref and v:
            ch = (v - ref) / ref * 100
            if abs(ch) >= st.get("move_pct", 1.5):
                send(st, f"⚡️ <b>حرکت تند</b> {ASSETS[k][0]}: {ch:+.2f}% → {fmt(v, ASSETS[k][1])}")
                last[k] = v
        elif v:
            last[k] = v
    # zone change (the tested edge)
    zone = zone_of(snap, sig)
    if zone and last.get("zone") and zone != last["zone"]:
        send(st, f"🫧 <b>تغییر وضعیت قیمت:</b> {ZONE_FA[last['zone']]} ← {ZONE_FA[zone]}\n\n" + signal_text(sig, snap))
    if zone: last["zone"] = zone
    st["last"] = last
