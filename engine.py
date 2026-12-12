# -*- coding: utf-8 -*-
"""محرك جمع وتصنيف العملاء المحتملين.

مصدران عامان فقط، بلا حساب ولا مفتاح ولا جلسة:
  1) معاينة قنوات تليجرام العامة  https://t.me/s/<channel>
  2) خلاصات RSS (Google Alerts / Google News) — لا تحتاج تسجيل دخول
"""
import hashlib
import html
import re
import sqlite3
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import requests

import config

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122 Safari/537.36"
HEADERS = {"User-Agent": UA, "Accept-Language": "ar,en;q=0.8"}

AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")


def norm(text: str) -> str:
    """تطبيع عربي: همزات، ياء، تاء مربوطة، تشكيل، مسافات."""
    if not text:
        return ""
    t = html.unescape(text)
    t = re.sub(r"<[^>]+>", " ", t)
    t = t.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
    t = t.replace("ى", "ي").replace("ة", "ه").replace("ـ", "")
    t = re.sub(r"[\u064B-\u0652\u0670]", "", t)
    t = t.translate(AR_DIGITS)
    t = re.sub(r"[^\w\s\u0600-\u06FF]", " ", t)
    return re.sub(r"\s+", " ", t).strip().lower()


NKW = [(norm(k), k, config.CATEGORY_MAP.get(k, "أخرى")) for k in config.KEYWORDS]


def matched_keywords(text: str):
    n = norm(text)
    out = []
    for nk, original, cat in NKW:
        if nk and nk in n:
            out.append((original, cat))
    return out


def classify(text: str):
    """يرجع (التصنيف، نوع النية، درجة الأولوية)."""
    hits = matched_keywords(text)
    n = norm(text)
    category = hits[0][1] if hits else "أخرى"

    if any(norm(w) in n for w in config.NEGATIVE):
        return category, "وظيفة", 0
    if any(norm(w) in n for w in config.VENDOR) and not any(norm(w) in n for w in config.REQUEST):
        return category, "عرض بائع", 1
    if any(norm(w) in n for w in config.REQUEST) or text.strip().endswith("؟") or text.strip().endswith("?"):
        priority = 5
        if any(norm(w) in n for w in config.URGENT):
            priority += 2
        if len(hits) > 1:
            priority += 1
        return category, "طلب مباشر", min(priority, 9)
    priority = 2
    if any(norm(w) in n for w in config.URGENT):
        priority += 1
    return category, "إشارة سوق", min(priority, 4)


def story_key(text: str) -> str:
    """مفتاح الخبر: أول كلمات العنوان بعد حذف اسم الصحيفة، لمنع تكرار نفس الخبر."""
    head = text.split(" - ")[0]
    words = norm(head).split()[:8]
    return " ".join(words)


def clean_text(raw: str, limit: int = 600) -> str:
    t = html.unescape(re.sub(r"<br\s*/?>", "\n", raw or ""))
    t = re.sub(r"<[^>]+>", " ", t)
    t = re.sub(r"[ \t\u00a0]+", " ", t)
    t = re.sub(r"\n{2,}", "\n", t).strip()
    return t[:limit]


# ---------------------------------------------------------------- Telegram
def fetch_channel(channel: str, pages: int = 1):
    """يقرأ آخر منشورات قناة عامة من معاينة الويب. لا يتطلب حساباً."""
    items, before = [], None
    for _ in range(max(1, pages)):
        url = f"https://t.me/s/{channel}" + (f"?before={before}" if before else "")
        try:
            r = requests.get(url, headers=HEADERS, timeout=15, allow_redirects=False)
            if r.status_code != 200:
                break
        except requests.RequestException:
            break
        posts = re.findall(r'data-post="([^"]+)"', r.text)
        if not posts:
            break
        blocks = re.split(r'data-post="', r.text)[1:]
        for b in blocks:
            post_id = b.split('"')[0]
            m = re.search(r'class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', b, re.S)
            if not m:
                continue
            text = clean_text(m.group(1))
            if len(text) < 12:
                continue
            dt = re.search(r'<time datetime="([^"]+)"', b)
            items.append({
                "source": "telegram",
                "platform": f"تليجرام · @{channel}",
                "channel": channel,
                "text": text,
                "url": f"https://t.me/{channel}/{post_id.split('/')[-1]}",
                "published": dt.group(1) if dt else None,
            })
        try:
            before = min(int(p.split("/")[-1]) for p in posts)
        except ValueError:
            break
    return items


# ---------------------------------------------------------------- RSS
def parse_feed(xml_text: str, label: str, keyword: str):
    out = []
    try:
        root = ET.fromstring(xml_text.encode("utf-8"))
    except ET.ParseError:
        return out
    ns = {"atom": "http://www.w3.org/2005/Atom"}
    nodes = root.findall(".//item") or root.findall(".//atom:entry", ns)
    for node in nodes:
        def g(tag):
            el = node.find(tag)
            if el is None:
                el = node.find(f"atom:{tag}", ns)
            return (el.text or "").strip() if el is not None and el.text else ""
        title = g("title")
        link = g("link")
        if not link:
            le = node.find("atom:link", ns)
            link = le.get("href") if le is not None else ""
        published = g("pubDate") or g("published") or g("updated")
        desc = g("description") or g("summary")
        text = clean_text(f"{title}. {re.sub(r'<[^>]+>', ' ', desc)}", 600)
        if len(text) < 10:
            continue
        out.append({
            "source": "rss",
            "platform": label,
            "channel": label,
            "text": text,
            "url": link,
            "published": published,
            "keyword": keyword,
        })
    return out


def fetch_rss(keyword: str):
    q = urllib.parse.quote(f'"{keyword}"')
    url = config.RSS_TEMPLATE.format(q=q)
    try:
        r = requests.get(url, headers=HEADERS, timeout=20)
        if r.status_code != 200:
            return []
        return parse_feed(r.text, "Google Alerts (RSS)", keyword)
    except requests.RequestException:
        return []


# ---------------------------------------------------------------- storage
SCHEMA = """
CREATE TABLE IF NOT EXISTS leads (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  fingerprint TEXT UNIQUE,
  platform TEXT, source TEXT, channel TEXT,
  text TEXT, url TEXT, category TEXT, intent TEXT, priority INTEGER,
  keyword TEXT, published TEXT, found_at TEXT, status TEXT DEFAULT 'جديد'
);
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  started_at TEXT, finished_at TEXT, scanned INTEGER, matched INTEGER,
  added INTEGER, excluded INTEGER, duration_ms INTEGER, note TEXT
);
"""


class Store:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        with self._conn() as c:
            c.executescript(SCHEMA)

    def _conn(self):
        conn = sqlite3.connect(self.path, timeout=20)
        conn.row_factory = sqlite3.Row
        return conn

    def _recent_tokens(self, c):
        """كلمات أول 10 من نصوص آخر 400 سجل — لكشف الأخبار المكررة بألفاظ مختلفة."""
        rows = c.execute("SELECT text FROM leads ORDER BY id DESC LIMIT 400").fetchall()
        return [set(norm(r["text"]).split()[:12]) for r in rows]

    def add_many(self, rows):
        added = 0
        with self.lock, self._conn() as c:
            recent = self._recent_tokens(c)
            for row in rows:
                base = story_key(row["text"]) if row.get("source") == "rss" else norm(row["text"])[:180]
                fp = hashlib.sha1((base + "|" + row["source"]).encode()).hexdigest()
                if row.get("source") == "rss":
                    toks = set(norm(row["text"]).split()[:12])
                    dup = False
                    for other in recent:
                        if not other or not toks:
                            continue
                        inter = len(toks & other)
                        if inter / max(1, len(toks | other)) >= 0.55:
                            dup = True
                            break
                    if dup:
                        continue
                try:
                    cur = c.execute(
                        """INSERT OR IGNORE INTO leads
                        (fingerprint, platform, source, channel, text, url, category, intent,
                         priority, keyword, published, found_at, status)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (fp, row["platform"], row["source"], row.get("channel", ""), row["text"],
                         row["url"], row["category"], row["intent"], row["priority"],
                         row.get("keyword", ""), row.get("published", ""),
                         datetime.now(timezone.utc).isoformat(timespec="seconds"), "جديد"),
                    )
                    if cur.rowcount and cur.rowcount > 0:
                        added += 1
                        recent.append(set(norm(row["text"]).split()[:12]))
                except sqlite3.Error:
                    continue
        return added

    def leads(self, limit=400):
        with self._conn() as c:
            rows = c.execute(
                "SELECT * FROM leads ORDER BY priority DESC, found_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    def set_status(self, lead_id, status):
        with self.lock, self._conn() as c:
            c.execute("UPDATE leads SET status=? WHERE id=?", (status, lead_id))

    def add_run(self, run):
        with self.lock, self._conn() as c:
            c.execute(
                """INSERT INTO runs (started_at, finished_at, scanned, matched, added, excluded,
                   duration_ms, note) VALUES (?,?,?,?,?,?,?,?)""",
                (run["started_at"], run["finished_at"], run["scanned"], run["matched"],
                 run["added"], run["excluded"], run["duration_ms"], run.get("note", "")),
            )

    def runs(self, limit=12):
        with self._conn() as c:
            rows = c.execute("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def counts(self):
        with self._conn() as c:
            total = c.execute("SELECT COUNT(*) FROM leads").fetchone()[0]
            by_cat = c.execute(
                "SELECT category, COUNT(*) n FROM leads GROUP BY category ORDER BY n DESC"
            ).fetchall()
            by_status = c.execute(
                "SELECT status, COUNT(*) n FROM leads GROUP BY status ORDER BY n DESC"
            ).fetchall()
            today = c.execute(
                "SELECT COUNT(*) FROM leads WHERE found_at >= ?",
                (datetime.now(timezone.utc).strftime("%Y-%m-%d"),),
            ).fetchone()[0]
        return {
            "total": total,
            "today": today,
            "by_category": {r["category"]: r["n"] for r in by_cat},
            "by_status": {r["status"]: r["n"] for r in by_status},
        }


# ---------------------------------------------------------------- pipeline
def run_pipeline(store: Store, backfill: bool = False):
    started = time.time()
    started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    scanned = matched = excluded = 0
    bucket = []
    rss_cap = {}
    errors = []

    pages = 3 if backfill else 1
    with ThreadPoolExecutor(max_workers=8) as ex:
        chan_futures = {ex.submit(fetch_channel, ch, pages): ch for ch in config.TELEGRAM_CHANNELS}
        rss_futures = {ex.submit(fetch_rss, kw): kw for kw in config.KEYWORDS}
        raw = []
        for f in list(chan_futures) + list(rss_futures):
            try:
                raw.extend(f.result(timeout=40))
            except Exception as e:  # noqa: BLE001
                errors.append(str(e)[:80])

    for item in raw:
        scanned += 1
        hits = matched_keywords(item["text"])
        if not hits:
            continue
        matched += 1
        ntext = norm(item["text"])
        if item.get("source") == "rss":
            if any(norm(w) in ntext for w in config.NOISE):
                excluded += 1
                continue
            if not any(norm(w) in ntext for w in config.COMMERCIAL):
                excluded += 1
                continue
        category, intent, priority = classify(item["text"])
        if intent == "وظيفة" or priority == 0:
            excluded += 1
            continue
        if item.get("source") == "rss":
            cap_key = category
            if rss_cap.get(cap_key, 0) >= config.RSS_PER_CATEGORY_CAP:
                excluded += 1
                continue
            rss_cap[cap_key] = rss_cap.get(cap_key, 0) + 1
        item.update(category=category, intent=intent, priority=priority,
                    keyword=hits[0][0])
        bucket.append(item)

    added = store.add_many(bucket)
    finished_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    store.add_run({
        "started_at": started_at, "finished_at": finished_at, "scanned": scanned,
        "matched": matched, "added": added, "excluded": excluded,
        "duration_ms": int((time.time() - started) * 1000),
        "note": f"{len(config.TELEGRAM_CHANNELS)} قناة + {len(config.KEYWORDS)} خلاصة",
    })
    return {"scanned": scanned, "matched": matched, "added": added, "excluded": excluded}
