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


KEYBOARD = {"keyboard": [[{"text": "/next"}, {"text": "/now"}, {"text": "/why"}, {"text": "/iran"}, {"text": "/price"}],
                         [{"text": "/news"}, {"text": "/calendar"}, {"text": "/signal"}],
                         [{"text": "/chart"}, {"text": "/ai"}, {"text": "/help"}]],
            "resize_keyboard": True, "is_persistent": True}
COMMANDS = [("next", "۳ ساعت آینده: بازه، رویدادها، جهت آزموده؛ اگر بازار بسته است: پیش‌بینی گپ بازگشایی"),
            ("now", "تحلیل لحظه‌ای انس: چرا حرکت کرد، سطوح، بازهٔ ۱ ساعت و فردا"),
            ("why", "چرا طلای ایران بالا/پایین رفت؟ (سهم انس، دلار، حباب)"),
            ("iran", "طلای ایران با آمار آزموده: بازهٔ گرم، برگشت حباب، اثر شنبه، سکه یا گرم"),
            ("price", "قیمت‌ها، ارزش ذاتی و حباب"),
            ("news", "اخبار مؤثر بر طلا با ترجمه"),
            ("calendar", "رویدادهای اقتصادی مؤثر این هفته"),
            ("chart", "نمودار انس و دلیل حرکت"),
            ("ai", "آخرین گزارش عمیق Claude"),
            ("signal", "ارزان یا گران؟ آمار ۱۲ ساله"),
            ("alerts", "هشدارهای من"),
            ("help", "راهنما")]


def setup_commands():
    if not TOKEN: return
    try:
        requests.post(f"{API}/setMyCommands", json={"commands": [{"command": c, "description": d} for c, d in COMMANDS]}, timeout=15)
    except requests.RequestException:
        pass


def send(st, text, chat=None, keyboard=False, silent=None):
    if not TOKEN:
        print("[no token]", text); return
    if silent is None:  # broadcasts between midnight and 07:00 Tehran arrive without sound
        silent = chat is None and datetime.now(TEHRAN).hour < 7
    if len(text) > 3900:  # Telegram limit 4096: split on paragraph boundaries
        parts, cur = [], ""
        for para in text.split("\n\n"):
            if cur and len(cur) + len(para) + 2 > 3900:
                parts.append(cur); cur = para
            else:
                cur = cur + "\n\n" + para if cur else para
        parts.append(cur)
        for p_ in parts:
            send(st, p_[:4000], chat, keyboard, silent)
        return
    for cid in ([chat] if chat else st["chat_ids"]):
        try:
            body = {"chat_id": cid, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True,
                    "disable_notification": bool(silent)}
            if keyboard: body["reply_markup"] = KEYBOARD
            requests.post(f"{API}/sendMessage", json=body, timeout=20)
        except requests.RequestException as e:
            print("send failed", e)


def fmt(v, unit):
    if v is None: return "—"
    if unit == "تومان": return f"{v/10:,.0f} تومان"
    if unit == "$": return f"${v:,.1f}"
    return f"{v:+.2f}%"


# ---------------------------------------------------------------- snapshot
def snapshot(g: dict, ir: dict) -> dict:
    snap = {"ons": g.get("spot") or ir.get("ons") or g.get("ounce"), "ons_fut": g.get("ounce"), "dxy": g.get("dxy"), **{k: ir.get(k) for k in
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
    return False, f"بسته، بازگشایی {days[t.weekday()]} ساعت {t:%H:%M} تهران"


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


REASON = {
    "بحران بانکی": "نگرانی از سلامت بانک‌ها، تقاضا برای دارایی امن یعنی طلا را بالا می‌برد",
    "سیاست پولی انبساطی": "کاهش نرخ بهره، نگه‌داشتن طلا را به‌صرفه‌تر و دلار را ضعیف‌تر می‌کند",
    "سیاست پولی انقباضی": "نرخ بهرهٔ بالاتر، طلا را در برابر اوراق و سپرده کم‌جذاب‌تر می‌کند",
    "فدرال رزرو": "مسیر نرخ بهرهٔ آمریکا مهم‌ترین محرک قیمت انس است",
    "دادهٔ اقتصادی آمریکا": "دادهٔ ضعیف‌تر از انتظار معمولاً به نفع طلا و قوی‌تر به ضرر آن است",
    "ژئوپلیتیک": "جنگ و تنش، تقاضا برای پناهگاه امن را زیاد می‌کند",
    "ایران/خاورمیانه": "تنش منطقه هم انس را بالا می‌برد و هم دلار آزاد ایران را",
    "جنگ تجاری": "تعرفه و جنگ تجاری عدم اطمینان می‌سازد که به نفع طلاست",
    "خرید بانک‌های مرکزی": "خرید بانک‌های مرکزی پشتوانهٔ تقاضای بلندمدت طلاست",
    "دلار جهانی": "دلار قوی‌تر معمولاً قیمت انس را پایین می‌آورد",
    "بازده اوراق": "بازده بالاتر اوراق، رقیب طلاست و فشار نزولی می‌آورد",
    "ریسک بحران": "ترس از بحران و ریزش بازارها تقاضای طلا را بالا می‌برد",
    "ریسک سیاسی آمریکا": "بی‌ثباتی سیاسی آمریکا به نفع طلاست",
    "طلا": "خبر مستقیم دربارهٔ بازار طلا",
}
FA_DAYS = ["دوشنبه", "سه‌شنبه", "چهارشنبه", "پنجشنبه", "جمعه", "شنبه", "یکشنبه"]
FA_MONTHS = ["فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور", "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند"]


def g2j(gy, gm, gd):
    gdm = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334]
    gy2 = gy + 1 if gm > 2 else gy
    days = 355666 + 365 * gy + (gy2 + 3) // 4 - (gy2 + 99) // 100 + (gy2 + 399) // 400 + gd + gdm[gm - 1]
    jy = -1595 + 33 * (days // 12053); days %= 12053
    jy += 4 * (days // 1461); days %= 1461
    if days > 365:
        jy += (days - 1) // 365; days = (days - 1) % 365
    if days < 186: jm, jd = 1 + days // 31, 1 + days % 31
    else: jm, jd = 7 + (days - 186) // 30, 1 + (days - 186) % 30
    return jy, jm, jd


def fa_time(iso):
    if not iso: return "زمان نامشخص"
    t = datetime.fromisoformat(iso).astimezone(TEHRAN)
    jy, jm, jd = g2j(t.year, t.month, t.day)
    mins = int((datetime.now(TEHRAN) - t).total_seconds() // 60)
    ago = f"{mins} دقیقه پیش" if mins < 60 else f"{mins // 60} ساعت پیش" if mins < 1440 else f"{mins // 1440} روز پیش"
    return f"{FA_DAYS[t.weekday()]} {jd} {FA_MONTHS[jm - 1]} {jy}، ساعت {t:%H:%M} تهران ({ago})"


def translate(text):
    from .news import translate as _t
    return _t(text)


def news_item_text(i, market_open=True):
    from . import impact
    from .news import channel, net_dir
    title = re.sub(r"\s+-\s+[^-]{2,40}$", "", i["title"])  # drop " - Publisher"
    pub = i["title"][len(title) + 3:] if len(i["title"]) > len(title) else i["src"]
    d = net_dir(i); ch = channel(i)
    sc = i.get("score", 0)
    power = "قوی" if sc >= 8 else "متوسط" if sc >= 6 else "ضعیف"
    icon = {"+": "🟢", "-": "🔴"}.get(d, "⚪️") if sc >= 6 else "⚪️"
    dtxt = {"+": "اگر بازار جدی بگیرد ← <b>به نفع طلا</b>", "-": "اگر بازار جدی بگیرد ← <b>به ضرر طلا</b>"}.get(d, "جهت اثر به جزئیات بستگی دارد")
    tags = list(dict.fromkeys(i["tags"]))
    main = next((t for t, x in zip(i["tags"], i["dirs"]) if x == d), tags[0] if tags else None)
    reason = REASON.get(main, "")
    rx = impact.reaction(i, 60) if market_open else None
    rd = impact.dollar_reaction(i, 60) if ch in impact.IRAN_CH else None
    dl = impact.dollar_label(rd)
    return (f"🕒 {fa_time(i.get('time'))}\n"
            f"📰 <b>{html_escape(i.get('title_fa') or translate(title))}</b>\n"
            f"<i>{html_escape(title[:160])}</i>\n"
            f"{icon} مسیر اثر: <b>{ch}</b> · قدرت احتمالی: <b>{power}</b>\n{dtxt}" + (f" — {reason}" if reason else "") + "\n"
            f"{impact.label(rx, market_open)}\n" + (f"{dl}\n" if dl else "") +
            f"{impact.history_line(ch)}\n"
            f"🔗 <a href='{i['link']}'>متن اصلی ({html_escape(pub.strip() or i['src'])})</a>")


def market_ctx(snap, sig=None):
    c = load_json("chart.json"); n = load_json("news.json")
    parts = []
    if snap:
        parts.append(f"انس {snap.get('ons')} دلار؛ دلار آزاد {snap.get('dollar', 0) / 10:,.0f} تومان؛ طلای ۱۸ {snap.get('geram18', 0) / 10:,.0f} تومان؛ "
                     f"حباب {snap.get('bubble', 0) or 0:+.1f}%؛ بازار جهانی {snap.get('market_note')}")
        z = zone_of(snap, sig or {})
        if z: parts.append(f"وضعیت حباب نسبت به ۲ سال: {ZONE_FA[z]}")
    if c:
        parts.append(f"نمودار ۱۵ دقیقه‌ای انس: روند {c.get('trend15')}، RSI {c.get('rsi15')}، تغییر روز {c.get('chg_day', 0):+.2f}%، "
                     f"S1 {c.get('S1', 0):.0f}، R1 {c.get('R1', 0):.0f}، سقف دیروز {c.get('prev_high', 0):.0f}، کف دیروز {c.get('prev_low', 0):.0f}")
    top = [i["title"] for i in n.get("items", [])[:8]]
    if top: parts.append("مهم‌ترین تیترهای ۲۴ ساعت: " + " | ".join(top))
    cal = [f"{e.get('date')} {e.get('title')}" for e in n.get("calendar", [])[:8]]
    if cal: parts.append("تقویم: " + " | ".join(cal))
    try:
        from . import iran
        parts.append("آمار آزمودهٔ بازار ایران: " + re.sub(r"<[^>]+>", "", iran.text(snap))[:1500])
    except Exception:
        pass
    a = load_json("ai_report.json")
    if a.get("text"): parts.append("خلاصهٔ آخرین تحلیل عمیق: " + re.sub(r"<[^>]+>", "", a["text"])[:1500])
    return "\n".join(parts)


def why_iran(snap, hours=None):
    """Decompose the change in Iranian 18k gold into ounce, dollar and bubble since yesterday's last price (or N hours)."""
    import math
    import pandas as pd
    try:
        lv = pd.read_csv(DATA / "live.csv"); lv["time"] = pd.to_datetime(lv["time"])
        lv = lv.dropna(subset=["ons", "dollar", "geram18"])
        now_t = pd.Timestamp(datetime.now(TEHRAN).replace(tzinfo=None))
        cut = now_t - pd.Timedelta(hours=hours) if hours else now_t.normalize()
        ref = lv[lv.time < cut].iloc[-1]
    except Exception:
        return "دادهٔ کافی برای مقایسه نیست."
    o0, d0, g0 = ref.ons, ref.dollar, ref.geram18
    o1, d1, g1 = snap["ons"], snap["dollar"], snap["geram18"]
    f0 = o0 * d0 / 31.1035 * 0.75; f1 = o1 * d1 / 31.1035 * 0.75
    lg, lo, ld = math.log(g1 / g0), math.log(o1 / o0), math.log(d1 / d0)
    lb = lg - lo - ld  # bubble change
    pct = lambda x: (math.exp(x) - 1) * 100
    since = f"از {ref.time:%H:%M} {'دیروز' if ref.time.date() < now_t.date() else 'امروز'}"
    parts = [("انس جهانی", lo, f"${o0:,.0f} ← ${o1:,.0f}"), ("دلار آزاد", ld, f"{d0 / 10:,.0f} ← {d1 / 10:,.0f} تومان"),
             ("حباب", lb, f"{(g0 / f0 - 1) * 100:+.2f}% ← {(g1 / f1 - 1) * 100:+.2f}%")]
    L = [f"<b>🔍 چرا طلای ۱۸ ایران {'پایین' if lg < 0 else 'بالا'} رفت؟</b> ({since})",
         f"طلای ۱۸: {g0 / 10:,.0f} ← <b>{g1 / 10:,.0f}</b> تومان (<b>{pct(lg):+.2f}%</b> = {(g1 - g0) / 10:+,.0f} تومان)", "",
         "<b>سهم هر عامل:</b>"]
    for name, x, det in sorted(parts, key=lambda p: -abs(p[1])):
        share = (x / lg * 100) if abs(lg) > 1e-6 else 0
        arrow = "🔻" if x < 0 else "🔺"
        L.append(f"{arrow} {name}: {pct(x):+.2f}% ({det}) — حدود {abs(g0 * x) / 10:,.0f} تومان"
                 + (f"، {share:.0f}% از کل حرکت" if (x < 0) == (lg < 0) and abs(lg) > 0.001 else "، خلاف جهت"))
    main = max(parts, key=lambda p: abs(p[1]))[0]
    L += ["", f"👈 <b>عامل اصلی: {main}</b>"]
    hint = {"دلار آزاد": "علتش را باید در اخبار ارزی ایران دید: مذاکرات، تنش هرمز، سیاست بانک مرکزی و عرضهٔ ارز.",
            "حباب": "حباب یعنی هیجان یا ترس بازار داخلی؛ کاهشش یعنی آرام‌شدن تقاضا یا عرضهٔ بیشتر. معمولاً با آرام‌شدن دلار هم‌زمان است.",
            "انس جهانی": "علتش در بازار جهانی است: فدرال رزرو، دلار جهانی، بازده اوراق و ژئوپلیتیک (/chart را ببین)."}[main]
    L.append(f"<i>{hint}</i>")
    return "\n".join(L)


def now_text(snap, a=None):
    from . import intraday
    a = a or load_json("chart.json")
    nj = load_json("news.json")
    try:
        return intraday.now_report(snap.get("ons") if snap else None, snap, a, nj.get("items", []), nj.get("calendar", []), translate)
    except Exception as e:
        print("now_report error", e)
        from .chart import chart_text
        return chart_text(a, snap.get("market_open", True) if snap else True, recent_news_fa())


def next_open_dt():
    from zoneinfo import ZoneInfo
    from datetime import timedelta as td
    ny = datetime.now(ZoneInfo("America/New_York"))
    wd, hm = ny.weekday(), ny.hour + ny.minute / 60
    nxt = ny.replace(hour=18, minute=0, second=0, microsecond=0)
    if wd == 4 and hm >= 17: nxt += td(days=2)
    elif wd == 5: nxt += td(days=1)
    elif hm >= 18: nxt += td(days=1)
    return nxt.astimezone(TEHRAN)


def next_text(snap, a=None):
    from . import intraday
    a = a or load_json("chart.json"); nj = load_json("news.json")
    op = bool(snap and snap.get("market_open"))
    try:
        return intraday.outlook3h(snap.get("ons") if snap else None, snap, a, nj.get("items", []), nj.get("calendar", []),
                                  event_effect, translate, op, snap.get("market_note", "") if snap else "")
    except Exception as e:
        import traceback; traceback.print_exc()
        return now_text(snap, a)


def recent_news_fa(minutes=90, n=2):
    """Persian titles of important news from the last N minutes (for 'why did it move')."""
    from datetime import datetime as dt, timezone as tz
    out = []
    for i in load_json("news.json").get("items", []):
        if i["score"] < 3 or not i.get("time"): continue
        if (dt.now(tz.utc) - dt.fromisoformat(i["time"])).total_seconds() > minutes * 60: continue
        t = re.sub(r"\s+-\s+[^-]{2,40}$", "", i["title"])
        d = next((x for x in i["dirs"] if x in "+-"), None)
        out.append(f"{i.get('title_fa') or translate(t)} ({ {'+': 'مثبت برای طلا', '-': 'منفی برای طلا'}.get(d, 'اثر نامشخص') })")
        if len(out) >= n: break
    return out


def chart_line(snap):
    c = load_json("chart.json")
    if not c: return ""
    op = bool(snap and snap.get("market_open"))
    st = "باز" if op else "بسته (اعداد مربوط به آخرین روز معاملاتی)"
    return (f"📈 انس اسپات ${c['last']:,.1f} ({c.get('chg_day', 0):+.2f}% {'امروز' if op else 'آخرین روز'}) · روند {c.get('trend15')} · RSI {c.get('rsi15')} · "
            f"بازار {st}")


def news_numbers(snap, d):
    """Numeric scenario for the ounce + translation into Iranian 18k gold."""
    c, sg = load_json("chart.json"), load_json("signals.json")
    if not c: return ""
    last = c["last"]
    sig_pct = (sg.get("ounce", {}).get("range", {}) or {}).get("sigma_pct") or 1.0
    cand = [c.get(k) for k in ("S2", "S1", "pivot", "R1", "R2", "prev_high", "prev_low", "today_high", "today_low")]
    rng = (sg.get("ounce", {}).get("range", {}) or {})
    cand += [rng.get("hi20"), rng.get("lo20"), rng.get("sma20"), rng.get("sma50")]
    cand += [round(last / 50) * 50 + k * 50 for k in (-2, -1, 1, 2)]  # round-number levels
    cand = sorted({round(x, 1) for x in cand if x})
    up = [x for x in cand if x > last * 1.001] or [last * (1 + sig_pct * 0.674 / 100)]
    dn = [x for x in cand if x < last * 0.999][::-1] or [last * (1 - sig_pct * 0.674 / 100)]
    c = {**c, "R1": up[0], "R2": up[1] if len(up) > 1 else up[0] * (1 + sig_pct / 100),
         "S1": dn[0], "S2": dn[1] if len(dn) > 1 else dn[0] * (1 - sig_pct / 100)}
    L = []
    if d == "+":
        L.append(f"🎯 اگر بازار این خبر را مثبت بگیرد: مقاومت اول ${c['R1']:,.0f} ({(c['R1'] / last - 1) * 100:+.1f}%)، بعدی ${c['R2']:,.0f} ({(c['R2'] / last - 1) * 100:+.1f}%)")
        L.append(f"↩️ اگر اثر نکند: حمایت ${c['S1']:,.0f} ({(c['S1'] / last - 1) * 100:+.1f}%)")
    elif d == "-":
        L.append(f"🎯 اگر بازار این خبر را منفی بگیرد: حمایت اول ${c['S1']:,.0f} ({(c['S1'] / last - 1) * 100:+.1f}%)، بعدی ${c['S2']:,.0f} ({(c['S2'] / last - 1) * 100:+.1f}%)")
        L.append(f"↩️ اگر اثر نکند: مقاومت ${c['R1']:,.0f} ({(c['R1'] / last - 1) * 100:+.1f}%)")
    else:
        L.append(f"🎯 سطوح کلیدی: حمایت ${c['S1']:,.0f} · مقاومت ${c['R1']:,.0f}")
    if sig_pct:
        L.append(f"📏 نوسان معمول انس در یک روز معاملاتی: حدود ±${last * sig_pct * 0.674 / 100:,.0f} (±{sig_pct * 0.674:.1f}%)")
    if snap and snap.get("dollar"):
        per10 = 10 * snap["dollar"] / 31.1035 * 0.75 / 10  # toman per gram 18k for $10 ounce move
        L.append(f"🇮🇷 هر ۱۰ دلار تغییر انس ≈ {per10:,.0f} تومان در هر گرم طلای ۱۸ (با دلار آزاد فعلی)")
    if snap and snap.get("market_open") is False:
        L.append(f"<i>بازار جهانی انس {snap.get('market_note', 'بسته')} است؛ واکنش انس بعد از بازگشایی دیده می‌شود.</i>")
    return "\n".join(L)


def news_item_ai(i, ctx, market_open=True):
    from .llm import analyze_news
    d = analyze_news(i, ctx)
    if not d:
        return news_item_text(i, market_open)
    if d.get("is_old") is True:
        return news_item_text(i, market_open) + "\n<i>⚠️ این خبر مرور رویدادی قدیمی‌تر است.</i>"
    icon = {"مثبت": "🟢", "منفی": "🔴"}.get(d.get("impact"), "⚪️")
    pub = i["title"].rsplit(" - ", 1)[-1] if " - " in i["title"] else i["src"]
    return (f"🕒 {fa_time(i.get('time'))}\n"
            f"📰 <b>{html_escape(d.get('title_fa', ''))}</b>\n"
            + (f"{html_escape(d.get('summary_fa', ''))}\n" if d.get("summary_fa") else "")
            + f"{icon} <b>برای انس: {d.get('impact', '')} ({d.get('strength', '')})</b> — {html_escape(d.get('reason_fa', ''))}\n"
            + (f"🇮🇷 {html_escape(d.get('iran_fa', ''))}\n" if d.get("iran_fa") else "")
            + (f"💡 <i>{html_escape(d.get('opinion_fa', ''))}</i>\n" if d.get("opinion_fa") else "")
            + f"🔗 <a href='{i['link']}'>متن اصلی ({html_escape(pub)})</a>"
            + ("" if d.get("has_body") else " · <i>تحلیل فقط بر اساس تیتر</i>"))


def news_text(nj, n=6, min_score=4):
    from . import intraday
    cl = intraday.cluster_news(nj.get("items", []), datetime.now(timezone.utc) - timedelta(hours=24), min_score, n)
    if not cl: return "خبر مهمی در ۲۴ ساعت اخیر پیدا نشد."
    op = bool(load_json("latest.json").get("market_open"))
    return ("<b>📰 خبرهای مستقل و مهم ۲۴ ساعت اخیر</b> (تکراری‌ها ادغام شده؛ اخبار حاشیه‌ای مثل درگیری‌های منطقه‌ای کم‌اثر حذف شده)\n\n"
            + "\n\n".join(f"<b>{k + 1}.</b> ({c['n']} منبع) " + news_item_text(c["item"], op) for k, c in enumerate(cl)))


def calendar_text(nj, today_only=False):
    cal = [e for e in nj.get("calendar", []) if event_effect(e)]
    if not cal: return "این هفته رویداد مهمی که روی انس اثر بگذارد در تقویم نیست."
    L = ["<b>🗓 رویدادهای مؤثر بر انس در این هفته</b> (ساعت تهران)", ""]
    now = datetime.now(TEHRAN)
    for e in cal:
        try:
            t = datetime.fromisoformat(e["date"]).astimezone(TEHRAN)
        except Exception:
            continue
        if t < now: continue
        jy, jm, jd = g2j(t.year, t.month, t.day)
        eff = event_effect(e)
        L.append(f"{eff[:1]} <b>{FA_DAYS[t.weekday()]} {jd} {FA_MONTHS[jm - 1]}، {t:%H:%M}</b> — {e.get('title')}"
                 + (f" (پیش‌بینی {e['forecast']}، قبلی {e['previous']})" if e.get('forecast') else ""))
    L.append("\n🔴 اثر قوی · 🟠 اثر متوسط · 🟡 اثر کم")
    return "\n".join(L)


def push_data():
    """Mid-run commit so the analyst always reads fresh data from the repo."""
    import subprocess
    if not os.environ.get("GITHUB_ACTIONS"): return
    cmd = ("git config user.name gold-bot && git config user.email bot@users.noreply.github.com && "
           "git add -A data state && (git diff --cached --quiet || git commit -qm 'data') && "
           "(git pull --rebase -q -X theirs && git push -q || true)")
    subprocess.run(cmd, shell=True, cwd=ROOT, timeout=60)


def event_effect(e):
    """Only events that really move gold, with how a surprise usually affects it. None = don't remind."""
    t, c = (e.get("title") or "").lower(), e.get("country")
    strong = "🔴 اثر قوی بر انس"
    if c == "USD":
        if ("powell" in t or "fed chair" in t) and ("speaks" in t or "testifies" in t):
            return f"{strong}. اشارهٔ پاول به ادامهٔ افزایش نرخ ← <b>منفی برای طلا</b>؛ اشاره به توقف یا کاهش ← <b>مثبت</b>."
        if "speaks" in t or "testifies" in t:
            return "🟠 اثر متوسط. اشارهٔ سخنران به نرخ بهرهٔ بالاتر ← منفی برای طلا؛ اشاره به کاهش یا توقف ← مثبت. (در دورهٔ سکوت فدرال رزرو معمولاً دربارهٔ نرخ حرف نمی‌زنند.)"
        if "inflation expectations" in t:
            return "🟠 اثر متوسط. انتظار تورم بالاتر ← نرخ بهرهٔ بالاتر ← منفی برای طلا؛ پایین‌تر ← مثبت."
        if any(k in t for k in ("non-farm", "nonfarm", "average hourly earnings", "unemployment rate")):
            return f"{strong}. اشتغال یا دستمزد <b>قوی‌تر</b> از پیش‌بینی ← انتظار نرخ بهرهٔ بالاتر ← <b>منفی برای طلا</b>؛ ضعیف‌تر ← <b>مثبت</b>."
        if "cpi" in t or "pce" in t or "ppi" in t or "inflation" in t:
            return f"{strong}. تورم <b>بالاتر</b> از پیش‌بینی ← نرخ بهرهٔ بالاتر ← <b>منفی برای طلا</b>؛ پایین‌تر ← <b>مثبت</b>."
        if "fomc" in t or "federal funds" in t or "fed chair" in t or "powell" in t:
            return f"{strong}. لحن انقباضی یا افزایش بیش از انتظار نرخ ← <b>منفی</b>؛ لحن نرم یا اشاره به توقف ← <b>مثبت</b>."
        if any(k in t for k in ("ism", "retail sales", "gdp", "jolts", "jobless claims", "adp", "consumer sentiment", "pmi")):
            return "🟠 اثر متوسط بر انس. عدد <b>قوی‌تر</b> از پیش‌بینی ← دلار قوی‌تر ← <b>منفی برای طلا</b>؛ ضعیف‌تر ← <b>مثبت</b>."
        if "crude oil" in t:
            return "🟡 اثر کم. افت ذخایر نفت ← نفت بالاتر ← انتظار تورم؛ اثرش بر طلا دوطرفه و ضعیف است."
        return None
    if e.get("impact") == "High" and any(k in t for k in ("rate decision", "monetary policy", "main refinancing", "cash rate")) and c in ("EUR", "JPY", "CNY", "GBP"):
        return "🟠 اثر غیرمستقیم بر انس، از مسیر دلار. سیاست انقباضی این بانک ← دلار ضعیف‌تر ← کمی مثبت برای طلا."
    return None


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
            a = chart.analyze(snap.get("ons") if snap else None)
            day = a.get("time_ny", "")[:10]
            for ev in a.get("events", []):
                key = f"{day}:{ev}"
                if key not in st.setdefault("chart_sent", []):
                    st["chart_sent"] = (st["chart_sent"] + [key])[-50:]
                    send(st, f"📈 <b>انس: {ev}</b>\n\n" + chart.chart_text(a, snap.get("market_open", True), recent_news_fa()))
            was = st.get("mkt_open")
            st["mkt_open"] = bool(snap.get("market_open"))
            if st["mkt_open"] and snap.get("ons"):
                st["last_open_px"] = snap["ons"]
            if was is False and st["mkt_open"]:
                gap = ""
                if st.get("close_px") and snap.get("ons"):
                    g = snap["ons"] - st["close_px"]
                    wg = load_json("intraday_calib.json").get("weekend_gap", {})
                    size = ("کوچک" if abs(g) / st["close_px"] * 100 < wg.get("abs_p50", 0.3) else
                            "معمولی" if abs(g) / st["close_px"] * 100 < wg.get("abs_p90", 1) else "بزرگ (از ۹۰٪ آخر هفته‌ها بزرگ‌تر)")
                    gap = f"گپ بازگشایی: <b>{g:+.1f}$</b> ({g / st['close_px'] * 100:+.2f}%) نسبت به بسته شدن قبلی — {size}\n\n"
                send(st, "🔔 <b>بازار جهانی انس باز شد</b>\n" + gap + next_text(snap, a))
            if was and not st["mkt_open"]:
                st["close_px"] = st.get("last_open_px")
            if not st["mkt_open"] and not st.get("close_px") and snap.get("ons"):
                st["close_px"] = snap["ons"]  # closed-market price = last close
            # pre-open briefing ~4h before the weekly open (Sunday night Tehran)
            if not st["mkt_open"]:
                from datetime import datetime as _dt
                no = next_open_dt(); left = (no - _dt.now(TEHRAN)).total_seconds() / 3600
                key = no.isoformat()
                if 0 < left <= 4.2 and no.weekday() in (0, 6) and st.get("preopen_sent") != key:
                    st["preopen_sent"] = key
                    send(st, next_text(snap, a))
            if st["mkt_open"] and now - st.get("t_digest", 0) >= 3600:
                st["t_digest"] = now
                send(st, "⏱ <b>گزارش ساعتی</b>\n\n" + next_text(snap, a))
            # sharp move in the last 15 minutes → instant explanation
            m15 = a.get("chg_15m")
            if st["mkt_open"] and m15 is not None and abs(m15) >= 0.5 and now - st.get("t_sharp", 0) >= 1800:
                st["t_sharp"] = now
                send(st, f"⚡️ <b>حرکت تند انس: {m15:+.2f}% در ۱۵ دقیقه</b>\n\n" + now_text(snap, a))
        except Exception as e:
            print("chart error", e)
        try:
            items, cal, _ = news.refresh()
            from datetime import datetime as dt, timezone as tz
            sent = st.setdefault("news_sent", [])
            try:
                from . import impact
                impact.update(items, news.channel, news.net_dir)
            except Exception as e:
                print("impact error", e)
            fresh = [i for i in items if i["score"] >= 6 and i["id"] not in sent and i["time"]
                     and (dt.now(tz.utc) - dt.fromisoformat(i["time"])).total_seconds() < 7200]
            fresh = [i for i in fresh[:6] if news.is_fresh(i, 2)]
            # semantic de-dup: skip if it shares most key words with a story already sent in the last 24h
            def words(t): return {w for w in re.findall(r"[a-z0-9\u0600-\u06ff]{4,}", t.lower())}
            recent = st.setdefault("sent_titles", [])
            uniq = []
            for i in fresh:
                w = words(i["title"])
                if any(len(w & set(r)) >= max(3, 0.5 * min(len(w), len(r))) for r in recent + [list(words(u["title"])) for u in uniq]):
                    continue
                uniq.append(i)
            fresh = uniq
            st["sent_titles"] = (recent + [list(words(i["title"])) for i in fresh[:3]])[-60:]
            first_run = not sent
            for i in fresh[:3]:
                if not first_run:
                    d = next((x for x in i["dirs"] if x in "+-"), None)
                    send(st, "🚨 <b>خبر مهم</b>\n" + news_item_ai(i, market_ctx(snap, sig), bool(snap.get("market_open"))) + "\n\n" + chart_line(snap)
                         + "\n" + news_numbers(snap, d))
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
            eff = event_effect(e)
            if eff and timedelta(0) < t - tnow <= timedelta(minutes=30) and key not in st.setdefault("cal_sent", []):
                st["cal_sent"] = (st["cal_sent"] + [key])[-100:]
                send(st, f"⏰ <b>تا {int((t - tnow).total_seconds() // 60)} دقیقهٔ دیگر:</b> {e.get('title')} ({e.get('country')})"
                         + (f"\nپیش‌بینی {e.get('forecast')} · قبلی {e.get('previous')}" if e.get("forecast") else "")
                         + f"\n{eff}")
    except Exception as e:
        print("calendar error", e)


HELP = """<b>🤖 دستیار طلا</b>
/price — قیمت‌ها، ارزش ذاتی و حباب
/signal — ارزان یا گران؟ + آمار ۱۲ ساله
/report — گزارش کامل
/next — ۳ ساعت آینده: بازه، رویدادها، جهت آزموده (اگر بازار بسته: پیش‌بینی گپ بازگشایی)
/now — تحلیل کامل لحظه‌ای انس: چرا حرکت کرد، ساختار، سطوح، بازهٔ ۱ ساعت و تا فردا
/chart — تحلیل نمودار انس و دلیل حرکتش
/why — چرا طلای ایران بالا/پایین رفت؟ (سهم انس، دلار، حباب از دیروز)
/why 3 — همین برای ۳ ساعت اخیر
/iran — طلای ایران با آمار آزموده: بازهٔ گرم به تومان، سرعت برگشت حباب، اثر شنبه، سکه یا گرم، واکنش دلار به اخبار
/news — اخبار مؤثر
/calendar — تقویم اقتصادی هفته
/ai — آخرین تحلیل عمیق Claude
💬 هر سؤالی داری همین‌جا بنویس (بدون /)؛ با دادهٔ زنده جواب می‌دهم
/alert انس بالای 4200
/alert طلا زیر 7000000   (تومان)
/alert حباب زیر 1
/alert دلار بالای 120000
/move 1.5 — هشدار حرکت تند بیش از ۱٫۵٪
/alerts — لیست هشدارها   /del 2 — حذف هشدار ۲
/users — کاربران ربات (فقط مدیر)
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
    for u in r.get("result", []):
        st["offset"] = u["update_id"]
        msg = u.get("message") or {}
        cid, text = msg.get("chat", {}).get("id"), (msg.get("text") or "").strip()
        if not cid: continue
        if not st["chat_ids"]:
            st["chat_ids"] = [cid]  # first person to message the bot becomes the owner
        own = st["chat_ids"][0]
        if cid not in st["chat_ids"]:
            u = msg.get("from", {})
            name = " ".join(x for x in (u.get("first_name"), u.get("last_name")) if x) or "بدون نام"
            pend = st.setdefault("pending", {})
            if str(cid) not in pend:
                pend[str(cid)] = name
                send(st, f"👤 <b>{html_escape(name)}</b>" + (f" (@{u['username']})" if u.get("username") else "")
                         + f" می‌خواهد پیام‌های ربات را دریافت کند.\nبرای تأیید: <code>/approve {cid}</code>\nبرای رد: <code>/deny {cid}</code>", own)
                send(st, "درخواست شما برای مدیر ربات فرستاده شد؛ بعد از تأیید، پیام‌ها برایتان می‌آید.", cid)
            continue
        if text.startswith(("/approve", "/deny", "/users", "/remove")) and cid != own:
            send(st, "این دستور فقط برای مدیر ربات است.", cid); continue
        if text.startswith("/approve"):
            try:
                nid = int(text.split()[1]); st["chat_ids"].append(nid) if nid not in st["chat_ids"] else None
                nm = st.get("pending", {}).pop(str(nid), str(nid)); st.setdefault("names", {})[str(nid)] = nm
                send(st, f"✅ {html_escape(nm)} اضافه شد.", own); send(st, "✅ تأیید شدید. از این به بعد همهٔ اخبار، هشدارها و تحلیل‌ها برایتان می‌آید.\n\n" + HELP, nid)
            except Exception: send(st, "مثال: /approve 123456", own)
            continue
        if text.startswith("/deny"):
            try:
                nid = text.split()[1]; st.get("pending", {}).pop(nid, None); send(st, "رد شد.", own)
            except Exception: pass
            continue
        if text.startswith("/users"):
            names = st.get("names", {})
            send(st, "👥 کاربران:\n" + "\n".join(f"{'👑' if c == own else '•'} {html_escape(names.get(str(c), 'شما' if c == own else str(c)))} <code>{c}</code>" for c in st["chat_ids"]), own)
            continue
        if text.startswith("/remove"):
            try:
                rid = int(text.split()[1])
                if rid != own and rid in st["chat_ids"]: st["chat_ids"].remove(rid); send(st, "حذف شد.", own)
            except Exception: send(st, "مثال: /remove 123456", own)
            continue
        if text.startswith("/price"): send(st, price_text(snap), cid)
        elif text.startswith("/signal"): send(st, signal_text(sig, snap) if sig else "سیگنال هنوز آماده نیست.", cid)
        elif text.startswith("/report"): send(st, report_fn(), cid)
        elif text.startswith("/chart"):
            from .chart import chart_text
            send(st, chart_text(load_json("chart.json"), snap.get("market_open", True) if snap else True, recent_news_fa()), cid)
        elif text.startswith("/claude"):
            send(st, "برای تحلیل Claude، در اپ Claude داخل پروژهٔ «طلا» بپرس. تحلیل فوری خود ربات:", cid)
            send(st, now_text(snap), cid)
        elif text.startswith("/next") or text.startswith("/بعد") or text.startswith("/آینده"):
            send(st, next_text(snap), cid)
        elif text.startswith("/now") or text.startswith("/الان"):
            send(st, now_text(snap), cid)
        elif text.startswith("/why") or text.startswith("/چرا"):
            arg = text.split()[1] if len(text.split()) > 1 else ""
            send(st, why_iran(snap, int(arg) if arg.isdigit() else None), cid)
        elif text.startswith("/iran") or text.startswith("/ایران"):
            from . import iran
            send(st, iran.text(snap), cid)
        elif text.startswith("/news"): send(st, news_text(load_json("news.json")), cid)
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
        elif text.startswith("/ask") or (text and not text.startswith("/")):
            q = text[4:].strip() if text.startswith("/ask") else text
            if not q: send(st, "سؤالت را بنویس، مثلاً: الان برای خرید آب‌شده وقت خوبیه؟", cid); continue
            from .llm import answer
            a = answer(q, market_ctx(snap, sig))
            send(st, ("🤖 " + a) if a else "الان نتوانستم به مدل هوش مصنوعی وصل شوم؛ چند دقیقهٔ دیگر دوباره بپرس.", cid)
        elif text.startswith("/help") or text.startswith("/start"):
            send(st, HELP, cid, keyboard=True)
        else: send(st, HELP, cid, keyboard=True)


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
