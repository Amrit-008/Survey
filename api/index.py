"""PulseSurvey - a survey and analytics web app in a single Python file.

Pure standard library: no pip installs.

RUN LOCALLY            python survey.py          (opens http://localhost:8000)
DEPLOY ON VERCEL       this file lives at api/index.py and vercel.json routes every page to it.
                       See README.md for the 5-minute steps.

SETTINGS (environment variables, all optional)
    SURVEY_ADMIN_KEY             secret that protects the Responses page, export and deletion
    UPSTASH_REDIS_REST_URL       permanent storage (free Upstash Redis from the Vercel Marketplace).
    UPSTASH_REDIS_REST_TOKEN     (KV_REST_API_URL / KV_REST_API_TOKEN also work)
    SURVEY_CSV                   CSV file used when Redis is not configured (local use)
"""

from __future__ import annotations

import base64
import csv
from datetime import datetime, timezone
import hashlib
import hmac
import html
import io
import json
import math
import os
import statistics
import sys
import tempfile
import threading
import urllib.request
import webbrowser
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, quote, urlparse

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE) if os.path.basename(_HERE) == "api" else _HERE
DEFAULT_CSV_PATH = os.path.join(_ROOT, "survey_responses.csv")  # project folder, next to survey.py


def now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

FIELDNAMES = [
    "timestamp",
    "respondent_name",
    "age",
    "satisfaction",
    "preferred_platform",
    "recommend",
    "primary_use",
]

PLATFORM_OPTIONS = ["Web", "Mobile App", "Desktop", "Other"]
RECOMMEND_OPTIONS = ["Yes", "No", "Maybe"]
USE_OPTIONS = ["Work", "Education", "Personal", "Other"]


def load_responses(csv_path: str = DEFAULT_CSV_PATH) -> list[dict[str, str]]:
    """Load all survey responses from a CSV file."""
    if not os.path.exists(csv_path):
        return []

    with open(csv_path, mode="r", newline="", encoding="utf-8") as file:
        reader = csv.DictReader(file)
        return [
            row
            for row in reader
            if any(isinstance(value, str) and value.strip() for value in row.values())
        ]


def save_response(response: dict[str, Any], csv_path: str = DEFAULT_CSV_PATH) -> None:
    """Append a single survey response to the CSV file, writing headers if needed."""
    parent_dir = os.path.dirname(csv_path)
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)
    file_exists = os.path.exists(csv_path) and os.path.getsize(csv_path) > 0
    with open(csv_path, mode="a", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=FIELDNAMES)
        if not file_exists:
            writer.writeheader()
        writer.writerow({field: response.get(field, "") for field in FIELDNAMES})


def count_answers(responses: list[dict[str, str]], field: str) -> dict[str, int]:
    """Count occurrences of each answer for a given field using a dictionary."""
    counts: dict[str, int] = {}
    for row in responses:
        answer = (row.get(field) or "").strip()
        if not answer:
            continue
        counts[answer] = counts.get(answer, 0) + 1
    return counts


def calculate_percentages(counts: dict[str, int]) -> dict[str, float]:
    """Calculate the percentage share for each answer in a counts dictionary."""
    total = sum(counts.values())
    if total == 0:
        return {}
    return {answer: (count / total) * 100.0 for answer, count in counts.items()}


def calculate_average(responses: list[dict[str, str]], field: str) -> float | None:
    """Calculate the arithmetic mean for a numeric field, ignoring invalid values."""
    values: list[float] = []
    for row in responses:
        raw = (row.get(field) or "").strip()
        if not raw:
            continue
        try:
            num = float(raw)
        except ValueError:
            continue
        if math.isfinite(num):
            values.append(num)
    if not values:
        return None
    return sum(values) / len(values)


def most_common_response(counts: dict[str, int]) -> tuple[list[str], int]:
    """Identify the most common response(s) and their frequency from a counts dict."""
    if not counts:
        return [], 0
    max_count = max(counts.values())
    winners = sorted(answer for answer, count in counts.items() if count == max_count)
    return winners, max_count


def validate_response(
    name: str, age: Any, satisfaction: Any, platform: str, recommend: str, primary_use: str
) -> tuple[dict[str, Any] | None, list[str]]:
    """Validate raw form input. Returns (response_dict, errors); response is None on errors."""
    errors: list[str] = []

    def to_int(value: Any, label: str, lo: int, hi: int) -> int | None:
        try:
            number = int(str(value).strip())
        except ValueError:
            errors.append(f"{label} must be a whole number between {lo} and {hi}.")
            return None
        if not lo <= number <= hi:
            errors.append(f"{label} must be between {lo} and {hi}.")
            return None
        return number

    age_val = to_int(age, "Age", 10, 120)
    sat_val = to_int(satisfaction, "Satisfaction", 1, 5)
    for label, value, options in (
        ("Platform", platform, PLATFORM_OPTIONS),
        ("Recommendation", recommend, RECOMMEND_OPTIONS),
        ("Primary use", primary_use, USE_OPTIONS),
    ):
        if value not in options:
            errors.append(f"{label} must be one of: {', '.join(options)}.")
    if errors:
        return None, errors
    return {
        "timestamp": now_utc(),
        "respondent_name": (name or "").strip() or "Anonymous",
        "age": age_val,
        "satisfaction": sat_val,
        "preferred_platform": platform,
        "recommend": recommend,
        "primary_use": primary_use,
    }, []


def rewrite_responses(responses: list[dict[str, Any]], csv_path: str = DEFAULT_CSV_PATH) -> None:
    """Replace the CSV contents with the given responses (headers always written)."""
    parent_dir = os.path.dirname(csv_path)
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)
    with open(csv_path, mode="w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=FIELDNAMES)
        writer.writeheader()
        for row in responses:
            writer.writerow({field: row.get(field) or "" for field in FIELDNAMES})


def delete_response(index: int, csv_path: str = DEFAULT_CSV_PATH) -> bool:
    """Delete the response at a 0-based index. Returns False if the index is invalid."""
    responses = load_responses(csv_path)
    if not 0 <= index < len(responses):
        return False
    del responses[index]
    rewrite_responses(responses, csv_path)
    return True


def clear_responses(csv_path: str = DEFAULT_CSV_PATH) -> None:
    """Remove every stored response (keeps the CSV header)."""
    rewrite_responses([], csv_path)


def build_summary(responses: list[dict[str, str]]) -> dict[str, Any]:
    """Return all analysis results as structured data (used by the GUI)."""
    summary: dict[str, Any] = {
        "total": len(responses),
        "avg_age": calculate_average(responses, "age"),
        "avg_satisfaction": calculate_average(responses, "satisfaction"),
        "fields": {},
    }
    for label, field in (
        ("Satisfaction Rating", "satisfaction"),
        ("Preferred Platform", "preferred_platform"),
        ("Would Recommend", "recommend"),
        ("Primary Use Case", "primary_use"),
    ):
        counts = count_answers(responses, field)
        top, top_count = most_common_response(counts)
        summary["fields"][field] = {
            "label": label,
            "counts": counts,
            "percentages": calculate_percentages(counts),
            "most_common": top,
            "most_common_count": top_count,
        }
    return summary


def load_sample_data(csv_path: str = DEFAULT_CSV_PATH) -> int:
    """Append a small set of sample responses to the CSV file for demonstration."""
    samples = [
        {"respondent_name": "Alice", "age": 28, "satisfaction": 5, "preferred_platform": "Web", "recommend": "Yes", "primary_use": "Work"},
        {"respondent_name": "Bob", "age": 34, "satisfaction": 4, "preferred_platform": "Mobile App", "recommend": "Yes", "primary_use": "Personal"},
        {"respondent_name": "Charlie", "age": 22, "satisfaction": 3, "preferred_platform": "Web", "recommend": "Maybe", "primary_use": "Education"},
        {"respondent_name": "Diana", "age": 41, "satisfaction": 5, "preferred_platform": "Desktop", "recommend": "Yes", "primary_use": "Work"},
        {"respondent_name": "Ethan", "age": 19, "satisfaction": 2, "preferred_platform": "Mobile App", "recommend": "No", "primary_use": "Education"},
    ]
    now = now_utc()
    for sample in samples:
        save_response({"timestamp": now, **sample}, csv_path)
    return len(samples)




APP_NAME = "PulseSurvey"
TAGLINE = "Collect feedback. Understand it instantly."
ON_VERCEL = bool(os.environ.get("VERCEL"))
HOSTED = ON_VERCEL or bool(os.environ.get("PORT"))  # public server: never leave admin tools open
CSV_PATH = os.environ.get("SURVEY_CSV", "/tmp/survey_responses.csv" if ON_VERCEL else DEFAULT_CSV_PATH)
REDIS_URL = (os.environ.get("UPSTASH_REDIS_REST_URL") or os.environ.get("KV_REST_API_URL") or "").rstrip("/")
REDIS_TOKEN = os.environ.get("UPSTASH_REDIS_REST_TOKEN") or os.environ.get("KV_REST_API_TOKEN") or ""
USE_REDIS = bool(REDIS_URL and REDIS_TOKEN)
REDIS_KEY = "pulsesurvey:responses"
PNG_ROUTES = {"/icon-192.png": "192", "/icon-512.png": "512", "/icon-maskable.png": "maskable",
              "/apple-touch-icon.png": "apple", "/favicon.ico": "192"}
ADMIN_KEY = os.environ.get("SURVEY_ADMIN_KEY", "")
LOCK = threading.Lock()
MAX_BODY = 64 * 1024
COLORS = ["#6366f1", "#06b6d4", "#10b981", "#f59e0b", "#ef4444", "#8b5cf6"]
AGE_BANDS = [("Under 18", 0, 17), ("18-24", 18, 24), ("25-34", 25, 34), ("35-44", 35, 44), ("45-59", 45, 59), ("60+", 60, 200)]

CSS = """
:root{--bg:#f6f7fb;--card:#fff;--text:#111827;--muted:#6b7280;--accent:#4f46e5;--accent2:#7c3aed;--line:#e5e7eb;--ok:#dcfce7;--okt:#166534;--bad:#fee2e2;--badt:#991b1b;--shadow:0 8px 30px rgba(17,24,39,.07);color-scheme:light}
:root[data-theme=dark]{--bg:#0b1020;--card:#151b2e;--text:#e8eaf2;--muted:#9aa4bf;--accent:#818cf8;--accent2:#a78bfa;--line:#27304a;--ok:#14532d;--okt:#bbf7d0;--bad:#7f1d1d;--badt:#fecaca;--shadow:0 8px 30px rgba(0,0,0,.35);color-scheme:dark}
*{box-sizing:border-box}[hidden]{display:none!important}html{scroll-behavior:smooth}
body{margin:0;background:var(--bg);color:var(--text);font:16px/1.6 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;min-height:100vh;display:flex;flex-direction:column;padding:env(safe-area-inset-top) 0 env(safe-area-inset-bottom)}
a{color:var(--accent)}.wrap{width:100%;max-width:1040px;margin:auto;padding:0 18px}
header.site{position:sticky;top:0;z-index:20;background:color-mix(in srgb,var(--bg) 88%,transparent);backdrop-filter:blur(10px);border-bottom:1px solid var(--line)}
.bar-top{display:flex;align-items:center;gap:14px;padding:12px 0;flex-wrap:wrap}
.brand{display:flex;align-items:center;gap:10px;font-weight:800;font-size:19px;color:var(--text);text-decoration:none;margin-right:auto}
.brand img{width:30px;height:30px;border-radius:8px}
nav.links{display:flex;gap:4px;flex-wrap:wrap}nav.links a{padding:7px 12px;border-radius:9px;color:var(--muted);text-decoration:none;font-weight:600;font-size:15px}
nav.links a:hover{color:var(--text);background:var(--card)}nav.links a.on{color:var(--accent);background:var(--card)}
.tools{display:flex;gap:8px;align-items:center}
.btn,button{padding:10px 18px;border-radius:11px;border:1px solid var(--line);background:var(--card);color:var(--text);font:inherit;font-weight:600;cursor:pointer;text-decoration:none;display:inline-flex;align-items:center;gap:8px;line-height:1.2}
.btn:hover,button:hover{border-color:var(--accent)}
.btn.p,button.p{background:linear-gradient(135deg,var(--accent),var(--accent2));color:#fff;border-color:transparent}
.lg{padding:14px 26px;font-size:17px}.danger{color:#dc2626}.icon{padding:9px 12px}
.hero{padding:64px 0 40px;text-align:center}
.hero h1{font-size:clamp(34px,6vw,58px);line-height:1.1;margin:0 0 16px;letter-spacing:-.02em}
.hero h1 span{background:linear-gradient(135deg,var(--accent),var(--accent2));-webkit-background-clip:text;background-clip:text;color:transparent}
.hero p{max-width:620px;margin:0 auto 26px;color:var(--muted);font-size:18px}.hero .row{justify-content:center}
.pill{display:inline-block;padding:5px 12px;border-radius:999px;background:var(--card);border:1px solid var(--line);color:var(--muted);font-size:13px;font-weight:600;margin-bottom:18px}
.row{display:flex;gap:10px;flex-wrap:wrap;align-items:center}
.card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:22px;margin-bottom:16px;box-shadow:var(--shadow)}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:16px}.grid .card{margin:0}
.ico{width:44px;height:44px;border-radius:12px;background:linear-gradient(135deg,var(--accent),var(--accent2));color:#fff;display:grid;place-items:center;font-size:21px;margin-bottom:12px}
h2{font-size:28px;margin:44px 0 6px;letter-spacing:-.01em}h3{margin:0 0 6px}.sub{color:var(--muted);margin:0 0 20px}.muted{color:var(--muted);font-size:14px}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin:0 0 16px}
.stat{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px;box-shadow:var(--shadow)}.stat small{color:var(--muted)}.stat b{display:block;font-size:28px;color:var(--accent);line-height:1.2}
.steps{counter-reset:s;display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:16px}
.steps div{counter-increment:s;background:var(--card);border:1px solid var(--line);border-radius:16px;padding:20px}
.steps div:before{content:counter(s);display:grid;place-items:center;width:32px;height:32px;border-radius:50%;background:var(--accent);color:#fff;font-weight:700;margin-bottom:10px}
.cta{margin:48px 0;text-align:center;background:linear-gradient(135deg,var(--accent),var(--accent2));color:#fff;border-radius:22px;padding:40px 20px}
.cta h2{margin:0 0 8px;color:#fff}.cta p{margin:0 0 18px;opacity:.9}.cta .btn{color:var(--accent);background:#fff;border:0}
label,.l{display:block;font-weight:600;margin:18px 0 8px}label.f{margin-top:0}fieldset{border:0;padding:0;margin:0}
input[type=text],input[type=number],input[type=password],input[type=search],select{width:100%;padding:12px;border-radius:10px;border:1px solid var(--line);background:var(--bg);color:var(--text);font:inherit}
input:focus,select:focus,button:focus-visible,a:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.opts{display:flex;flex-wrap:wrap;gap:8px}.opts label{margin:0;font-weight:500;display:flex;gap:8px;align-items:center;padding:9px 14px;border:1px solid var(--line);border-radius:999px;cursor:pointer;background:var(--bg)}
.opts label:has(input:checked){border-color:var(--accent);color:var(--accent);font-weight:700}
.msg{padding:12px 16px;border-radius:12px;margin:16px 0 0}.msg.ok{background:var(--ok);color:var(--okt)}.msg.bad{background:var(--bad);color:var(--badt)}
.h{display:flex;justify-content:space-between;flex-wrap:wrap;gap:4px;margin-bottom:10px}.h span{color:var(--muted);font-size:13px}
.bar{display:grid;grid-template-columns:92px 1fr auto;gap:10px;align-items:center;margin:8px 0;font-size:14px}.bar i{display:block;height:16px;border-radius:6px;min-width:4px}.bar em{font-style:normal;color:var(--muted)}
.donut{display:flex;align-items:center;gap:22px;flex-wrap:wrap}.ring{width:130px;height:130px;border-radius:50%;display:grid;place-items:center}
.ring b{width:84px;height:84px;border-radius:50%;background:var(--card);display:grid;place-items:center;font-size:20px}
.legend span{display:flex;align-items:center;gap:8px;font-size:14px}.legend i{width:12px;height:12px;border-radius:3px;display:inline-block}
.two{display:grid;grid-template-columns:1fr 1fr;gap:16px}.two .card{margin:0}
.tw{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:14px}th,td{text-align:left;padding:10px;border-bottom:1px solid var(--line);white-space:nowrap}th{color:var(--muted);font-weight:600}
.empty{text-align:center;color:var(--muted);padding:44px 10px}.empty .ico{margin:0 auto 12px}
.filters{display:grid;grid-template-columns:2fr 1fr 1fr auto;gap:8px;margin-bottom:14px}
details{border-bottom:1px solid var(--line);padding:14px 0}summary{cursor:pointer;font-weight:600}details p{margin:8px 0 0;color:var(--muted)}
.big{text-align:center;padding:50px 20px}.big .ico{margin:0 auto 14px;width:64px;height:64px;font-size:32px}
footer.site{margin-top:auto;border-top:1px solid var(--line);padding:26px 0;color:var(--muted);font-size:14px}
footer.site .wrap{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap}footer.site a{color:var(--muted);margin-right:14px}
dialog{border:1px solid var(--line);border-radius:18px;background:var(--card);color:var(--text);max-width:440px;width:calc(100% - 32px);padding:24px;box-shadow:var(--shadow)}
dialog::backdrop{background:rgba(0,0,0,.5)}dialog ol{padding-left:20px;margin:10px 0 18px}dialog li{margin:6px 0}
main.wrap{padding-bottom:30px}
@media(max-width:700px){.two,.filters{grid-template-columns:1fr}.bar{grid-template-columns:72px 1fr auto}.hero{padding-top:40px}nav.links{order:3;width:100%}}
"""

THEME_BOOT = ("<script>(function(){try{var t=localStorage.getItem('theme');if(!t)t=matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light';"
              "document.documentElement.dataset.theme=t}catch(e){}})()</script>")
JS = """<script>
(function(){
var d=document.documentElement;
document.getElementById('tt').onclick=function(){var n=d.dataset.theme==='dark'?'light':'dark';d.dataset.theme=n;try{localStorage.setItem('theme',n)}catch(e){}};
if('serviceWorker' in navigator)navigator.serviceWorker.register('/sw.js').catch(function(){});
var standalone=matchMedia('(display-mode: standalone)').matches||navigator.standalone;
var btns=document.querySelectorAll('.js-install'),dlg=document.getElementById('ins-dlg'),dp=null;
function vis(v){btns.forEach(function(b){b.hidden=!v})}
vis(!standalone);
addEventListener('beforeinstallprompt',function(e){e.preventDefault();dp=e});
addEventListener('appinstalled',function(){dp=null;vis(false)});
var ios=/iphone|ipad|ipod/i.test(navigator.userAgent);
document.getElementById('ins-ios').hidden=!ios;document.getElementById('ins-other').hidden=ios;
btns.forEach(function(b){b.onclick=function(){
  if(dp){dp.prompt();dp.userChoice.then(function(c){if(c.outcome==='accepted')vis(false);dp=null})}
  else if(dlg&&dlg.showModal){dlg.showModal()}
}});
var x=document.getElementById('ins-x');if(x)x.onclick=function(){dlg.close()};
})();
</script>"""

PNG_ICONS = {
    "192": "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",
    "512": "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",
    "maskable": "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",
    "apple": "iVBORw0KGgoAAAANSUhEUgAAALQAAAC0CAMAAAAKE/YAAAAAkFBMVEVtPepZQuZiQOj+/v7H0v7Oy/paM+aznvSxofSCZe5hLuh+Ze5eL+d4WeuYfPCVhPK4vPvQ4P/v6/ykifLKu/e9xPzi3PsAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA6PsQzAAAAMHRSTlP//////////////////////////////wAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAs3k/wAAAC/0lEQVR42tXcbbOaMBCG4aePEtDW13Pa//9T+0K1AmEgWmHv/aLjONnLTAaHzQZ9iREuCQHREnCeY6BLzSKaRTSLaBbRLKJZRLOIZhHNIppFNItoFtEsollEs4hmEc0imkU0i2gW0SyiWUSziGYRzSKaRTSLaBbRLKJZRLOIZhHNIppFNItoFtEsolkrmJUGUWbW8ubkuupGc0hFZi1vPlw3gzilErMWX8/6scnEQTFmOm9Ox5x506QQ6JErRGqy6G0I9NhlLdVZdBUBPXotHpnpCGgD0QaiDUQbiDYQbSDaT6LX/Bs3EG0g2kC0gWgD0QaiDUQbiDYQbSDaQHTf1c0w7x5xaXS/gDT4DQHRPePp3K15fa+tcOieubls+1Ed7mrFQPeWwulSDczbRvdabgh0fwGft7n4O9WKgR5Ucass+mu61Z8DoAcV0TG0bvXn9dEuQSsG2iVoxUAbiDYQbSDaQLSBaAPRBqINRBuINhBtINpAtIFoP4nerYg2EG0gur0L7IdCo1vyrm7a+PNa18dORSkaur3Z/hx2lxxSWHS7NqpMuutD1SsWujXvsvnqFBM91clTgP62FHpyLz4g2kC0gWgvhP6fbZsGog1EuwStGOi5HZe3vYkI6Nk9U7e9iQBol6AVA+0StGKgS1rqbnsTa6Of6QOcg96/EW0g2kC0gWgD0QaiDUQbiDYQbSDaQLSBaAPRLzcvroA2EG0g2kC0gWgD0QaiDUQbiJ7fGT9dWg6IHjnyXYYeG6QkSs4gfGTzfT6cfxxvRb6voJFB9m9Cy9l8/6bx15uRpu/HhNf8IG9C559j8NHdLRm211/Oj1+w8oO8Cf1753JX9eZpe+wfjs0dZOhGZpD9m9DtfmsaPBXFU0NOJ1VplD1PZpBgmHH6g9ej9Bk4r07SgmjFCqJZRLOIZhHNIppFNItoFtEsollEs4hmEc0imkU0i2gW0SyiWUSziGYRzSKaRTSLaBbRLKJZRLOIZhHNIppFNItoFtEsollEs4hmEc0imn8CtW2dmDW1YSYAAAAASUVORK5CYII=",
}
ICON = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512"><defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
        '<stop offset="0" stop-color="#4f46e5"/><stop offset="1" stop-color="#7c3aed"/></linearGradient></defs><rect width="512" height="512" rx="112" fill="url(#g)"/>'
        '<rect x="112" y="270" width="70" height="140" rx="14" fill="#fff"/><rect x="221" y="190" width="70" height="220" rx="14" fill="#c7d2fe"/>'
        '<rect x="330" y="105" width="70" height="305" rx="14" fill="#fff"/></svg>')
MANIFEST = {"name": APP_NAME, "short_name": APP_NAME, "description": TAGLINE, "start_url": "/", "scope": "/", "display": "standalone",
            "background_color": "#f6f7fb", "theme_color": "#4f46e5",
            "icons": [{"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
                      {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
                      {"src": "/icon-maskable.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
                      {"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any"}],
            "shortcuts": [{"name": "Take the survey", "url": "/survey"}, {"name": "View results", "url": "/results"}]}
SW = """const C='ps-v1';
self.addEventListener('install',e=>{self.skipWaiting();e.waitUntil(caches.open(C).then(c=>c.addAll(['/offline','/icon.svg'])))});
self.addEventListener('activate',e=>e.waitUntil(caches.keys().then(k=>Promise.all(k.filter(x=>x!==C).map(x=>caches.delete(x)))).then(()=>clients.claim())));
self.addEventListener('fetch',e=>{if(e.request.method!=='GET')return;
e.respondWith(fetch(e.request).catch(()=>caches.match(e.request).then(m=>m||caches.match('/offline'))))});"""


def _redis(*cmd):
    """Run one Redis command through the Upstash REST API (standard library only)."""
    req = urllib.request.Request(REDIS_URL, data=json.dumps(list(cmd)).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {REDIS_TOKEN}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=8) as r:
        out = json.loads(r.read().decode())
    if "error" in out:
        raise RuntimeError(out["error"])
    return out.get("result")


def _clean(row: dict) -> dict:
    return {f: "" if row.get(f) is None else str(row.get(f)) for f in FIELDNAMES}


def db_load() -> list[dict]:
    if USE_REDIS:
        return [json.loads(x) for x in (_redis("LRANGE", REDIS_KEY, 0, -1) or [])]
    return load_responses(CSV_PATH)


def db_add(resp: dict) -> None:
    if USE_REDIS:
        _redis("RPUSH", REDIS_KEY, json.dumps(_clean(resp)))
    else:
        save_response(resp, CSV_PATH)


def db_delete(index: int) -> bool:
    if not USE_REDIS:
        return delete_response(index, CSV_PATH)
    if index < 0:
        return False
    raw = _redis("LINDEX", REDIS_KEY, index)
    if raw is None:
        return False
    return bool(_redis("LREM", REDIS_KEY, 1, raw))  # removes just that entry; never rewrites the list


def db_clear() -> None:
    if USE_REDIS:
        _redis("DEL", REDIS_KEY)
    else:
        clear_responses(CSV_PATH)


def db_demo() -> int:
    if not USE_REDIS:
        return load_sample_data(CSV_PATH)
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "demo.csv")
        n = load_sample_data(path)
        _redis("RPUSH", REDIS_KEY, *[json.dumps(_clean(r)) for r in load_responses(path)])
    return n


def esc(v) -> str:
    return html.escape("" if v is None else str(v), quote=True)


def same(a: str, b: str) -> bool:
    """Constant-time string comparison that is safe for any characters."""
    return hmac.compare_digest(str(a).encode("utf-8"), str(b).encode("utf-8"))


def token() -> str:
    return hmac.new(ADMIN_KEY.encode(), b"admin", hashlib.sha256).hexdigest()


def extended_summary(responses: list[dict]) -> dict:
    """build_summary() plus median age, recommend rate and age groups."""
    s = build_summary(responses)
    ages = []
    for r in responses:
        try:
            a = float((r.get("age") or "").strip())
            if math.isfinite(a):
                ages.append(a)
        except ValueError:
            pass
    s["median_age"] = statistics.median(ages) if ages else None
    rec = s["fields"]["recommend"]["counts"]
    s["recommend_rate"] = rec.get("Yes", 0) / sum(rec.values()) * 100 if rec else None
    bands = {label: n for label, lo, hi in AGE_BANDS if (n := sum(1 for a in ages if lo <= a <= hi))}
    top, top_n = most_common_response(bands)
    s["age_groups"] = {"counts": bands, "percentages": calculate_percentages(bands), "most_common": top, "most_common_count": top_n}
    return s


def bars(info: dict, numeric: bool = False, order: list | None = None) -> str:
    counts = info["counts"]
    mx = max(counts.values())
    keys = [k for k in order if k in counts] if order else sorted(counts, key=(lambda k: float(k)) if numeric else (lambda k: (-counts[k], k)))
    return "".join(
        f'<div class="bar"><span>{esc(k)}</span><div><i style="width:{counts[k] / mx * 100:.1f}%;background:{COLORS[i % 6]}"></i></div>'
        f'<em>{counts[k]} ({info["percentages"][k]:.0f}%)</em></div>' for i, k in enumerate(keys))


def chart(title: str, info: dict, **kw) -> str:
    if not info["counts"]:
        return ""
    top = ", ".join(info["most_common"])
    return f'<div class="card"><div class="h"><b>{esc(title)}</b><span>Top: {esc(top)}</span></div>{bars(info, **kw)}</div>'


def donut(info: dict) -> str:
    c, p = info["counts"], info["percentages"]
    palette = {"Yes": "#10b981", "Maybe": "#f59e0b", "No": "#ef4444"}
    if not c:
        return ""
    acc, parts, legend = 0.0, [], []
    for k in RECOMMEND_OPTIONS:
        if k in c:
            parts.append(f"{palette[k]} {acc:.2f}% {acc + p[k]:.2f}%")
            acc += p[k]
            legend.append(f'<span><i style="background:{palette[k]}"></i>{k}: {c[k]} ({p[k]:.0f}%)</span>')
    yes = p.get("Yes", 0)
    return (f'<div class="card"><div class="h"><b>Would recommend</b></div><div class="donut"><div class="ring" style="background:conic-gradient({", ".join(parts)})">'
            f'<b>{yes:.0f}%</b></div><div class="legend">{"".join(legend)}</div></div></div>')


def radios(name: str, opts, default=None, required: bool = False) -> str:
    req = " required" if required else ""
    return '<div class="opts">' + "".join(
        f'<label><input type="radio" name="{name}" value="{esc(o)}"{" checked" if o == default else ""}{req}> {esc(o)}</label>' for o in opts) + "</div>"


def layout(title: str, body: str, active: str = "", msg: str = "", bad: bool = False, authed: bool = True,
           desc: str = TAGLINE) -> bytes:
    tabs = [("/", "Home"), ("/survey", "Take survey"), ("/results", "Results"), ("/responses", "Responses"), ("/about", "About")]
    nav = "".join(f'<a href="{u}"{" class=on" if u == active else ""}>{t}</a>' for u, t in tabs)
    flash = f'<div class="msg {"bad" if bad else "ok"}" role="status">{esc(msg)}</div>' if msg else ""
    lock = ""
    if ADMIN_KEY:
        lock = '<a class="btn icon" href="/logout" title="Lock admin">🔒</a>' if authed else '<a class="btn icon" href="/login" title="Admin sign in">🔑</a>'
    full_title = APP_NAME if title == "Home" else f"{title} · {APP_NAME}"
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{esc(full_title)}</title>'
            '<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">'
            f'<meta name="description" content="{esc(desc)}"><meta name="theme-color" content="#4f46e5">'
            f'<meta property="og:title" content="{esc(full_title)}"><meta property="og:description" content="{esc(desc)}">'
            '<link rel="manifest" href="/manifest.webmanifest"><link rel="icon" href="/icon.svg"><link rel="apple-touch-icon" href="/apple-touch-icon.png">'
            '<meta name="apple-mobile-web-app-capable" content="yes"><meta name="mobile-web-app-capable" content="yes">'
            f'<meta name="apple-mobile-web-app-title" content="{APP_NAME}">{THEME_BOOT}<style>{CSS}</style></head><body>'
            f'<header class="site"><div class="wrap bar-top"><a class="brand" href="/"><img src="/icon.svg" alt="">{APP_NAME}</a>'
            f'<nav class="links" aria-label="Main">{nav}</nav>'
            f'<div class="tools"><button class="p js-install" hidden>⬇ Install app</button>{lock}'
            '<button class="icon" id="tt" type="button" aria-label="Switch dark or light theme" title="Switch theme">🌓</button></div></div></header>'
            f'<main class="wrap">{flash}{body}</main>'
            f'<footer class="site"><div class="wrap"><div>© {datetime.now().year} {APP_NAME}. Built with Python.</div>'
            '<div><a href="/survey">Survey</a><a href="/results">Results</a><a href="/about">About</a><a href="/privacy">Privacy</a></div></div></footer>'
            '<dialog id="ins-dlg"><h3>Install ' + APP_NAME + '</h3><p class="muted">Get a full-screen app with its own icon.</p>'
            '<ol id="ins-ios" hidden><li>Tap the <b>Share</b> button in Safari.</li><li>Choose <b>Add to Home Screen</b>.</li><li>Tap <b>Add</b>.</li></ol>'
            '<ol id="ins-other" hidden><li>Open your browser menu (⋮ or the address bar icon).</li><li>Choose <b>Install app</b> or <b>Add to Home screen</b>.</li><li>Confirm.</li></ol>'
            f'<button class="p" id="ins-x">Got it</button></dialog>{JS}</body></html>').encode()


def home_page(rs: list[dict]) -> str:
    s = extended_summary(rs)
    avg = s["avg_satisfaction"]
    live = ""
    if rs and avg is not None and s["recommend_rate"] is not None:
        live = ('<div class="stats">'
                f'<div class="stat"><small>Responses collected</small><b>{s["total"]}</b></div>'
                f'<div class="stat"><small>Average satisfaction</small><b>{avg:.1f} / 5</b></div>'
                f'<div class="stat"><small>Would recommend</small><b>{s["recommend_rate"]:.0f}%</b></div></div>')
    feats = [("📝", "Quick survey", "A clean, validated form that takes under a minute to complete."),
             ("📊", "Instant analytics", "Counts, percentages, averages and top answers update the moment someone responds."),
             ("🌗", "Dark & light", "Comfortable in any lighting, and it follows your device setting."),
             ("📱", "Install as an app", "Works on phones and desktops with its own icon, full-screen, even offline-friendly."),
             ("🔒", "Private by design", "Names are optional and responses live in a database you own."),
             ("⬇", "Export anytime", "Download every response as a CSV for Excel, Sheets or further analysis.")]
    return (
        '<section class="hero"><span class="pill">✨ Free · No sign-up · Works on any device</span>'
        f'<h1>Collect feedback.<br><span>Understand it instantly.</span></h1>'
        f'<p>{APP_NAME} turns survey answers into clear charts and insights, in real time.</p>'
        '<div class="row"><a class="btn p lg" href="/survey">Take the survey</a><a class="btn lg" href="/results">See results</a>'
        '<button class="lg js-install" hidden>⬇ Install app</button></div></section>' + live +
        '<h2>Everything you need</h2><p class="sub">Simple to use, thoughtful where it counts.</p><div class="grid">'
        + "".join(f'<div class="card"><div class="ico">{i}</div><h3>{t}</h3><p class="muted" style="margin:0">{d}</p></div>' for i, t, d in feats) +
        '</div><h2>How it works</h2><p class="sub">Three steps from question to insight.</p><div class="steps">'
        '<div><h3>Answer</h3><p class="muted" style="margin:0">Fill in the short survey. Your name is optional.</p></div>'
        '<div><h3>Analyse</h3><p class="muted" style="margin:0">Responses are counted and turned into percentages and averages.</p></div>'
        '<div><h3>Decide</h3><p class="muted" style="margin:0">Spot the most common answers and trends at a glance.</p></div></div>'
        '<section class="cta"><h2>Ready to share your opinion?</h2><p>It takes less than a minute.</p><a class="btn lg" href="/survey">Start now →</a></section>')


def survey_page(v: dict | None = None) -> str:
    v = v or {}
    return (
        '<h2 style="margin-top:32px">Take the survey</h2><p class="sub">Five quick questions. Your name is optional.</p>'
        '<form class="card" method="post" action="/submit">'
        f'<label class="f" for="nm">Name <span class="muted">(optional)</span></label><input id="nm" name="name" type="text" maxlength="60" value="{esc(v.get("name"))}" placeholder="Leave blank to stay anonymous" autocomplete="off">'
        f'<label for="ag">Age</label><input id="ag" name="age" type="number" min="10" max="120" required inputmode="numeric" placeholder="10 to 120" value="{esc(v.get("age"))}">'
        f'<fieldset><div class="l">Overall, how satisfied are you? <span class="muted">(1 = very unhappy, 5 = very happy)</span></div>{radios("satisfaction", list("12345"), str(v.get("satisfaction", "")), True)}</fieldset>'
        f'<fieldset><div class="l">Which platform do you prefer?</div>{radios("platform", PLATFORM_OPTIONS, v.get("platform", PLATFORM_OPTIONS[0]))}</fieldset>'
        f'<fieldset><div class="l">Would you recommend it to others?</div>{radios("recommend", RECOMMEND_OPTIONS, v.get("recommend", RECOMMEND_OPTIONS[0]))}</fieldset>'
        '<label for="us">What do you mainly use it for?</label><select id="us" name="primary_use">'
        + "".join(f'<option{" selected" if o == v.get("primary_use") else ""}>{esc(o)}</option>' for o in USE_OPTIONS) +
        '</select><div class="row" style="margin-top:22px"><button class="p lg" type="submit">Submit response</button><a class="btn" href="/survey">Clear</a></div></form>')


def thanks_page() -> str:
    return ('<div class="card big"><div class="ico">✓</div><h2 style="margin:0 0 6px">Thank you!</h2>'
            '<p class="sub">Your response has been recorded.</p><div class="row" style="justify-content:center">'
            '<a class="btn p" href="/results">See the results</a><a class="btn" href="/survey">Submit another</a></div></div>')


def results_page(rs: list[dict], can_demo: bool = False) -> str:
    head = '<h2 style="margin-top:32px">Results</h2><p class="sub">Live analysis of every response so far.</p>'
    if not rs:
        demo = ('<form method="post" action="/demo"><button class="p" type="submit">Load demo data</button></form>' if can_demo else "")
        return head + ('<div class="card empty"><div class="ico">📊</div><h3>No responses yet</h3><p>Be the first to take the survey.</p>'
                       f'<div class="row" style="justify-content:center"><a class="btn p" href="/survey">Take the survey</a>{demo}</div></div>')
    s = extended_summary(rs)
    f = s["fields"]
    fmt = lambda x, suf="": "N/A" if x is None else f"{x:.1f}{suf}"
    stats = "".join(f'<div class="stat"><small>{k}</small><b>{v}</b></div>' for k, v in [
        ("Responses", s["total"]), ("Average age", fmt(s["avg_age"])), ("Median age", fmt(s["median_age"])),
        ("Avg satisfaction", "N/A" if s["avg_satisfaction"] is None else f'{s["avg_satisfaction"]:.2f} / 5')])
    return (head + f'<div class="stats">{stats}</div>' + chart("Satisfaction rating", f["satisfaction"], numeric=True)
            + f'<div class="two">{donut(f["recommend"])}{chart("Preferred platform", f["preferred_platform"])}</div><div style="height:16px"></div>'
            + f'<div class="two">{chart("Primary use", f["primary_use"])}{chart("Age groups", s["age_groups"], order=[b[0] for b in AGE_BANDS])}</div>')


def filtered(rs: list[dict], q: dict) -> list[tuple[int, dict]]:
    items = list(enumerate(rs))
    text = q.get("q", [""])[0].strip().lower()
    plat = q.get("platform", [""])[0]
    if text:
        items = [(i, r) for i, r in items if text in " ".join(str(r.get(f) or "") for f in FIELDNAMES).lower()]
    if plat in PLATFORM_OPTIONS:
        items = [(i, r) for i, r in items if r.get("preferred_platform") == plat]

    def num(r, k):
        try:
            return float(r.get(k) or 0)
        except ValueError:
            return 0.0
    sort = q.get("sort", ["newest"])[0]
    if sort == "newest":
        items.reverse()
    elif sort == "age":
        items.sort(key=lambda t: num(t[1], "age"))
    elif sort == "satisfaction":
        items.sort(key=lambda t: -num(t[1], "satisfaction"))
    return items


def responses_page(rs: list[dict], q: dict) -> str:
    items = filtered(rs, q)
    sel = lambda cur, v: " selected" if cur == v else ""
    cp, cs = q.get("platform", [""])[0], q.get("sort", ["newest"])[0]
    head = ('<h2 style="margin-top:32px">Responses</h2><p class="sub">Search, sort and manage every submission.</p>'
            '<form class="filters" method="get" action="/responses">'
            f'<input type="search" name="q" placeholder="Search…" value="{esc(q.get("q", [""])[0])}" aria-label="Search">'
            '<select name="platform" aria-label="Platform"><option value="">All platforms</option>'
            + "".join(f'<option{sel(cp, o)}>{esc(o)}</option>' for o in PLATFORM_OPTIONS) + '</select><select name="sort" aria-label="Sort">'
            + "".join(f'<option value="{v}"{sel(cs, v)}>{t}</option>' for v, t in [("newest", "Newest"), ("oldest", "Oldest"), ("age", "Age"), ("satisfaction", "Satisfaction")])
            + '</select><button class="p" type="submit">Apply</button></form>')
    note = ('<div class="msg bad">Temporary storage: connect a free Upstash Redis database so responses are kept permanently (see README).</div>'
            if ON_VERCEL and not USE_REDIS else '')
    tools = note + ('<div class="row" style="margin-bottom:14px"><a class="btn" href="/export.csv">⬇ Export CSV</a>'
             '<form method="post" action="/clear" onsubmit="return confirm(\'Permanently delete ALL responses?\')"><button class="danger" type="submit">Clear all</button></form></div>')
    if not items:
        return head + tools + '<div class="card empty"><div class="ico">🗂</div><h3>Nothing here yet</h3><p>No responses match.</p></div>'
    rows = "".join(
        f'<tr><td>{i + 1}</td><td>{esc(r.get("respondent_name"))}</td><td>{esc(r.get("age"))}</td><td>{esc(r.get("satisfaction"))}</td>'
        f'<td>{esc(r.get("preferred_platform"))}</td><td>{esc(r.get("recommend"))}</td><td>{esc(r.get("primary_use"))}</td><td>{esc(r.get("timestamp"))}</td>'
        f'<td><form method="post" action="/delete" onsubmit="return confirm(\'Delete this response?\')"><input type="hidden" name="index" value="{i}">'
        '<button class="danger" type="submit">Delete</button></form></td></tr>' for i, r in items)
    return (head + tools + f'<p class="muted">Showing {len(items)} of {len(rs)}</p><div class="card tw" style="padding:8px"><table>'
            '<tr><th>#</th><th>Name</th><th>Age</th><th>Rating</th><th>Platform</th><th>Recommend</th><th>Use</th><th>Submitted (UTC)</th><th></th></tr>'
            f'{rows}</table></div>')


FAQ = [("What is this project?", f"{APP_NAME} is a survey tool: it collects responses, stores them, and turns them into live statistics."),
       ("Do I need an account?", "No. Anyone can respond. Only the administrator can manage stored responses."),
       ("Can I install it like an app?", "Yes. Use the Install app button, or your browser's Add to Home Screen option."),
       ("Where is my data kept?", "In your own Upstash Redis database when hosted on Vercel, or in a CSV file when run on your computer. It is never sold or shared."),
       ("What do the statistics mean?", "Percentages show each answer's share of all answers, averages use numeric answers, and the top answer is the most frequent one.")]


def about_page() -> str:
    faq = "".join(f"<details><summary>{esc(q)}</summary><p>{esc(a)}</p></details>" for q, a in FAQ)
    return ('<h2 style="margin-top:32px">About</h2>'
            f'<div class="card"><p style="margin-top:0">{APP_NAME} is a lightweight survey and analytics app written entirely in Python with no external dependencies. '
            'It counts answers with dictionaries, calculates percentages and averages, and highlights the most common response.</p>'
            '<div class="row"><span class="pill">Python 3</span><span class="pill">Standard library only</span><span class="pill">Installable PWA</span><span class="pill">Dark &amp; light</span></div></div>'
            f'<h2>FAQ</h2><div class="card" style="padding:4px 22px">{faq}</div>')


def privacy_page() -> str:
    return ('<h2 style="margin-top:32px">Privacy</h2><div class="card"><p style="margin-top:0">We collect only what you type into the survey: an optional name, your age and your answers, '
            'plus the time you submitted. We use cookies only to keep the administrator signed in, and your theme choice is stored on your own device.</p>'
            '<p>Responses are used only to produce the statistics on the Results page and are not sold or shared. '
            'Leave the name blank to respond anonymously.</p></div>')


class Handler(BaseHTTPRequestHandler):
    server_version = "PulseSurvey/1.0"

    def log_message(self, fmt, *args):
        pass

    def authed(self) -> bool:
        if not ADMIN_KEY:
            return not HOSTED  # open on your own computer, locked when hosted without a key
        try:
            c = cookies.SimpleCookie(self.headers.get("Cookie", "")).get("admin")
        except cookies.CookieError:
            return False
        return bool(c) and same(c.value, token())

    def send(self, body: bytes, ctype="text/html; charset=utf-8", status=200, headers=None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "same-origin")
        if "Cache-Control" not in (headers or {}):
            self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def redirect(self, to: str, msg: str = "", bad: bool = False, headers=None) -> None:
        if msg:
            to += f"{'&' if '?' in to else '?'}{'err' if bad else 'msg'}={quote(msg)}"
        self.send(b"", status=303, headers={"Location": to, **(headers or {})})

    def read_form(self) -> dict:
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return {}
        if n < 0 or n > MAX_BODY:
            return {}
        return {k: v[0] for k, v in parse_qs(self.rfile.read(n).decode("utf-8", "replace")).items()}

    def need_admin(self) -> bool:
        if self.authed():
            return True
        if not ADMIN_KEY:
            body = ('<div class="card big"><div class="ico">🔒</div><h2 style="margin:0">Admin tools are locked</h2>'
                    '<p class="sub">Add an environment variable named <b>SURVEY_ADMIN_KEY</b> with a secret value, then redeploy.</p>'
                    '<a class="btn p" href="/">Back home</a></div>')
            self.send(layout("Locked", body, "", "", False, False), status=403)
            return False
        self.redirect("/login", "Please sign in as admin.", True)
        return False

    def data(self) -> list[dict]:
        with LOCK:
            return db_load()

    def do_GET(self) -> None:
        try:
            self._get()
        except Exception as exc:  # never leave the visitor with a blank error
            self._fail(exc)

    def do_POST(self) -> None:
        try:
            self._post()
        except Exception as exc:
            self._fail(exc)

    def _fail(self, exc: Exception) -> None:
        print(f"Error: {exc!r}", file=sys.stderr)
        body = '<div class="card big"><div class="ico">⚠</div><h2 style="margin:0">Something went wrong</h2><p class="sub">Please try again in a moment.</p><a class="btn p" href="/">Back home</a></div>'
        try:
            self.send(layout("Error", body), status=500)
        except Exception:
            pass

    def _get(self) -> None:
        u = urlparse(self.path)
        q = parse_qs(u.query)
        msg, bad = (q["err"][0][:200], True) if q.get("err") else (q.get("msg", [""])[0][:200], False)
        a, p = self.authed(), u.path
        if p == "/":
            try:
                rows = self.data()
            except Exception as exc:  # the home page must load even if storage is down
                print(f"Storage error on home page: {exc!r}", file=sys.stderr)
                rows = []
            self.send(layout("Home", home_page(rows), "/", msg, bad, a))
        elif p == "/survey":
            self.send(layout("Take survey", survey_page(), "/survey", msg, bad, a, "Take the short survey."))
        elif p == "/thanks":
            self.send(layout("Thank you", thanks_page(), "/survey", "", False, a))
        elif p == "/results":
            self.send(layout("Results", results_page(self.data(), a), "/results", msg, bad, a, "Live survey results and statistics."))
        elif p == "/responses":
            if self.need_admin():
                self.send(layout("Responses", responses_page(self.data(), q), "/responses", msg, bad, a))
        elif p == "/about":
            self.send(layout("About", about_page(), "/about", msg, bad, a, f"About {APP_NAME} and frequently asked questions."))
        elif p == "/privacy":
            self.send(layout("Privacy", privacy_page(), "", msg, bad, a))
        elif p == "/login" and ADMIN_KEY:
            body = ('<h2 style="margin-top:32px">Admin sign in</h2><form class="card" method="post" action="/login" style="max-width:420px">'
                    '<label class="f" for="k">Admin key</label><input id="k" name="key" type="password" required autocomplete="current-password">'
                    '<div class="row" style="margin-top:18px"><button class="p">Sign in</button></div></form>')
            self.send(layout("Admin", body, "", msg, bad, a))
        elif p == "/logout":
            self.redirect("/", "Signed out.", headers={"Set-Cookie": "admin=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict"})
        elif p == "/export.csv":
            if not self.need_admin():
                return
            buf = io.StringIO()
            w = csv.DictWriter(buf, fieldnames=FIELDNAMES)
            w.writeheader()
            for r in self.data():
                w.writerow({f: ("'" + v if v[:1] in ("=", "+", "-", "@", "\t", "\r") else v) for f, v in ((f, str(r.get(f) or "")) for f in FIELDNAMES)})
            self.send(buf.getvalue().encode(), "text/csv; charset=utf-8", headers={"Content-Disposition": 'attachment; filename="responses.csv"'})
        elif p == "/manifest.webmanifest":
            self.send(json.dumps(MANIFEST).encode(), "application/manifest+json")
        elif p in PNG_ROUTES:
            self.send(base64.b64decode(PNG_ICONS[PNG_ROUTES[p]]), "image/png", headers={"Cache-Control": "public, max-age=86400"})
        elif p == "/icon.svg":
            self.send(ICON.encode(), "image/svg+xml", headers={"Cache-Control": "public, max-age=86400"})
        elif p == "/sw.js":
            self.send(SW.encode(), "text/javascript", headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"})
        elif p == "/offline":
            self.send(layout("Offline", '<div class="card big"><div class="ico">📡</div><h2 style="margin:0">You are offline</h2><p class="sub">Reconnect to continue.</p></div>'))
        else:
            self.send(layout("Not found", '<div class="card big"><div class="ico">🧭</div><h2 style="margin:0">Page not found</h2><p class="sub">That page does not exist.</p><a class="btn p" href="/">Back home</a></div>', "", "", False, a), status=404)

    def _post(self) -> None:
        p = urlparse(self.path).path
        form = self.read_form()
        if p == "/submit":
            resp, errors = validate_response(form.get("name", ""), form.get("age", ""), form.get("satisfaction", ""),
                                             form.get("platform", ""), form.get("recommend", ""), form.get("primary_use", ""))
            if errors:
                self.send(layout("Take survey", survey_page(form), "/survey", " ".join(errors), True, self.authed()), status=400)
                return
            resp["respondent_name"] = resp["respondent_name"][:60]
            with LOCK:
                db_add(resp)
            self.redirect("/thanks")
        elif p == "/login" and ADMIN_KEY:
            if same(form.get("key", ""), ADMIN_KEY):
                self.redirect("/responses", "Signed in.", headers={"Set-Cookie": f"admin={token()}; Path=/; HttpOnly; SameSite=Strict{'; Secure' if ON_VERCEL else ''}"})
            else:
                self.redirect("/login", "Incorrect key.", True)
        elif p == "/demo":
            if not self.need_admin():
                return
            with LOCK:
                n = db_demo()
            self.redirect("/results", f"Loaded {n} demo responses.")
        elif p in ("/delete", "/clear"):
            if not self.need_admin():
                return
            with LOCK:
                if p == "/clear":
                    db_clear()
                    msg = "All responses cleared."
                else:
                    try:
                        msg = "Response deleted." if db_delete(int(form.get("index", ""))) else "Could not delete that response."
                    except ValueError:
                        msg = "Could not delete that response."
            self.redirect("/responses", msg)
        else:
            self.send(b"Not found", "text/plain", 404)


handler = Handler  # Vercel looks for a class named `handler`


def make_server(host: str = "127.0.0.1", port: int = 8000) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), Handler)


def main() -> None:
    hosted = bool(os.environ.get("PORT"))
    host = os.environ.get("HOST", "0.0.0.0" if hosted else "127.0.0.1")
    port = int(os.environ.get("PORT", "8000"))
    server = None
    for p in ([port] if hosted else range(port, port + 20)):  # try next ports if one is busy
        try:
            server = make_server(host, p)
            port = p
            break
        except OSError:
            continue
    if server is None:
        sys.exit(f"Could not start the server on port {port}. Set another PORT and retry.")
    url = f"http://localhost:{port}"
    print(f"{APP_NAME} is running at {url}  (press Ctrl+C to stop)")
    if not hosted:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
