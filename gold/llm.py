"""LLM analysis via GitHub Models (free inside GitHub Actions with GITHUB_TOKEN)."""
from __future__ import annotations

import json
import os
import re

import requests


SYSTEM = """تو تحلیلگر ارشد بازار طلا هستی و برای یک خریدار و فروشندهٔ طلای فیزیکی در ایران کار می‌کنی.
همیشه فقط فارسی روان بنویس. صادق باش: اگر اثر خبر نامشخص یا کم است، همین را بگو. عدد یا رویداد از خودت نساز.
دانش پایه: کاهش نرخ بهره، ضعف دلار، افت بازده واقعی، بحران بانکی، جنگ و تنش، خرید بانک‌های مرکزی ← معمولاً مثبت برای طلا.
افزایش نرخ بهره، دلار قوی، دادهٔ اقتصادی قوی آمریکا، کاهش تنش ← معمولاً منفی.
قیمت طلای ایران ≈ انس × دلار آزاد ÷ ۳۱٫۱ × ۰٫۷۵ + حباب؛ تنش‌های مربوط به ایران معمولاً دلار آزاد را هم بالا می‌برد."""


def chat(messages, max_tokens=600, json_mode=False):
    """Uses whichever key is configured: ANTHROPIC_API_KEY > GEMINI_API_KEY > OPENROUTER_API_KEY > GROQ_API_KEY."""
    sys_msg = next((m["content"] for m in messages if m["role"] == "system"), "")
    conv = [m for m in messages if m["role"] != "system"]
    if json_mode:
        conv[-1] = {**conv[-1], "content": conv[-1]["content"] + "\n\nفقط یک شیء JSON معتبر برگردان، بدون هیچ متن اضافه."}
    k = os.environ.get("ANTHROPIC_API_KEY")
    if k:
        try:
            r = requests.post("https://api.anthropic.com/v1/messages", timeout=90, headers={
                "x-api-key": k, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                json={"model": os.environ.get("CLAUDE_MODEL", "claude-sonnet-5-5"), "max_tokens": max_tokens,
                      "system": sys_msg, "messages": conv})
            if r.status_code == 200:
                return _clean("".join(b.get("text", "") for b in r.json()["content"]), json_mode)
            print("claude", r.status_code, r.text[:200])
        except Exception as e:  # noqa
            print("claude error", e)
    k = os.environ.get("GEMINI_API_KEY")
    if k:
        for model in [os.environ.get("GEMINI_MODEL", "gemini-flash-latest"), "gemini-2.5-flash", "gemini-2.0-flash"]:
            try:
                body = {"contents": [{"role": "user" if m["role"] == "user" else "model", "parts": [{"text": m["content"]}]} for m in conv],
                        "generationConfig": {"maxOutputTokens": max_tokens, "temperature": 0.3,
                                             **({"responseMimeType": "application/json"} if json_mode else {})}}
                if sys_msg: body["systemInstruction"] = {"parts": [{"text": sys_msg}]}
                r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                                  params={"key": k}, json=body, timeout=90)
                if r.status_code == 200:
                    parts = r.json()["candidates"][0]["content"]["parts"]
                    return _clean("".join(p.get("text", "") for p in parts), json_mode)
                print("gemini", model, r.status_code, r.text[:200])
            except Exception as e:  # noqa
                print("gemini error", model, e)
    for env, url, model in (("OPENROUTER_API_KEY", "https://openrouter.ai/api/v1/chat/completions",
                             os.environ.get("OPENROUTER_MODEL", "anthropic/claude-sonnet-5.5")),
                            ("GROQ_API_KEY", "https://api.groq.com/openai/v1/chat/completions", "llama-3.3-70b-versatile")):
        k = os.environ.get(env)
        if not k:
            continue
        try:
            r = requests.post(url, timeout=90, headers={"Authorization": f"Bearer {k}"},
                              json={"model": model, "max_tokens": max_tokens, "temperature": 0.3,
                                    "messages": ([{"role": "system", "content": sys_msg}] if sys_msg else []) + conv})
            if r.status_code == 200:
                return _clean(r.json()["choices"][0]["message"]["content"], json_mode)
            print(env, r.status_code, r.text[:200])
        except Exception as e:  # noqa
            print(env, "error", e)
    return None


def _clean(t, json_mode):
    if json_mode:
        m = re.search(r"\{.*\}", t, re.S)
        return m.group(0) if m else t
    return t


def article_text(url, limit=3500):
    """Best-effort article body (direct links; Google News redirects usually yield little)."""
    try:
        r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=15, allow_redirects=True)
        h = re.sub(r"(?is)<(script|style|nav|header|footer|aside)[^>]*>.*?</\1>", " ", r.text)
        ps = re.findall(r"(?is)<p[^>]*>(.*?)</p>", h)
        txt = " ".join(re.sub(r"<[^>]+>", "", p).strip() for p in ps)
        txt = re.sub(r"\s+", " ", txt)
        return txt[:limit] if len(txt) > 200 else ""
    except Exception:
        return ""


def analyze_news(item, ctx: str):
    body = article_text(item["link"])
    user = f"""وضعیت فعلی بازار: {ctx}

خبر (منبع: {item['src']}، زمان: {item.get('time')}):
تیتر: {item['title']}
{('متن خبر: ' + body) if body else '(فقط تیتر در دسترس است)'}

این خبر را تحلیل کن و فقط JSON با این کلیدها بده:
"title_fa": ترجمهٔ روان و کوتاه تیتر،
"summary_fa": خلاصهٔ مفید خبر در حداکثر ۲ جمله (اگر فقط تیتر داری، همین را بگو و چیزی اضافه نکن)،
"impact": یکی از "مثبت"، "منفی"، "خنثی/نامشخص" برای انس،
"strength": یکی از "ضعیف"، "متوسط"، "قوی"،
"reason_fa": دلیل در یک جملهٔ کوتاه،
"iran_fa": اثر احتمالی بر طلای ایران در یک جملهٔ کوتاه،
"opinion_fa": نظر خودت به‌عنوان تحلیلگر در یک جمله (مثلاً اینکه بازار احتمالاً قبلاً این را قیمت‌گذاری کرده یا نه)،
"is_old": اگر رویداد اصلی خبر مربوط به بیش از ۲ روز پیش است (مثلاً مرور یا یادآوری خبر قدیمی) true وگرنه false

فقط رویداد اصلی خود خبر را تحلیل کن؛ لینک‌ها، «مطالب مرتبط» و خبرهای قدیمی‌تری که داخل صفحه آمده‌اند را نادیده بگیر."""
    out = chat([{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}], 500, json_mode=True)
    try:
        d = json.loads(out)
        d["has_body"] = bool(body)
        return d
    except Exception:
        return None


def answer(question: str, ctx: str):
    user = f"""دادهٔ زندهٔ بازار و ربات:
{ctx}

سؤال کاربر: {question}

جواب دقیق، کوتاه (حداکثر ۱۲ خط) و کاربردی بده. اگر سؤال دربارهٔ خرید یا فروش است، عوامل له و علیه را بگو، به وضعیت حباب (ارزان/معمولی/گران) اشاره کن و صریح بگو که جهت کوتاه‌مدت قابل پیش‌بینی قطعی نیست و تصمیم با خود کاربر است. فقط از HTML تلگرام (<b>, <i>) استفاده کن."""
    return chat([{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}], 900)
