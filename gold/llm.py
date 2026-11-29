"""LLM analysis via GitHub Models (free inside GitHub Actions with GITHUB_TOKEN)."""
from __future__ import annotations

import json
import os
import re

import requests

ENDPOINTS = [("https://models.github.ai/inference/chat/completions", ["openai/gpt-4.1", "openai/gpt-4.1-mini", "openai/gpt-4o-mini"]),
             ("https://models.inference.ai.azure.com/chat/completions", ["gpt-4o", "gpt-4o-mini"])]

SYSTEM = """تو تحلیلگر ارشد بازار طلا هستی و برای یک خریدار و فروشندهٔ طلای فیزیکی در ایران کار می‌کنی.
همیشه فقط فارسی روان بنویس. صادق باش: اگر اثر خبر نامشخص یا کم است، همین را بگو. عدد یا رویداد از خودت نساز.
دانش پایه: کاهش نرخ بهره، ضعف دلار، افت بازده واقعی، بحران بانکی، جنگ و تنش، خرید بانک‌های مرکزی ← معمولاً مثبت برای طلا.
افزایش نرخ بهره، دلار قوی، دادهٔ اقتصادی قوی آمریکا، کاهش تنش ← معمولاً منفی.
قیمت طلای ایران ≈ انس × دلار آزاد ÷ ۳۱٫۱ × ۰٫۷۵ + حباب؛ تنش‌های مربوط به ایران معمولاً دلار آزاد را هم بالا می‌برد."""


def chat(messages, max_tokens=600, json_mode=False):
    tok = os.environ.get("GITHUB_TOKEN")
    if not tok:
        return None
    for url, models in ENDPOINTS:
      for m in models:
        body = {"model": m, "messages": messages, "max_tokens": max_tokens, "temperature": 0.3}
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        try:
            r = requests.post(url, headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json",
                                            "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"},
                              json=body, timeout=60, allow_redirects=False)
            if r.status_code == 200:
                return r.json()["choices"][0]["message"]["content"]
            print("llm", m, r.status_code, r.text[:200])
        except Exception as e:  # noqa
            print("llm error", m, e, getattr(locals().get("r"), "status_code", None), (getattr(locals().get("r"), "text", "") or "")[:300])
    return None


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
"opinion_fa": نظر خودت به‌عنوان تحلیلگر در یک جمله (مثلاً اینکه بازار احتمالاً قبلاً این را قیمت‌گذاری کرده یا نه)"""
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
