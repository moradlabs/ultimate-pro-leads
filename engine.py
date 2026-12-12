# -*- coding: utf-8 -*-
"""محرك جمع وتصنيف طلبات العملاء المحتملين.

مصادر عامة فقط، بلا حساب ولا مفتاح ولا جلسة:
  1) صفحات وخلاصات المشاريع العامة (مستقل، Freelancer) — طلبات حقيقية مع رابط
  2) معاينة قنوات تليجرام العامة t.me/s/<channel> — تُقبل الطلبات فقط

كل سجل يمر ببوابة: يجب أن يكون طلباً لبرنامج/نظام في أحد مجالات العميل.
الأخبار والمقالات والوظائف وإعلانات البائعين تُستبعد وتُحصى.
"""
import hashlib
import html
import re
import sqlite3
import threading
import time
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
NSW = [norm(w) for w in config.SOFTWARE_TERMS]
NDOMAIN = {cat: [norm(w) for w in words] for cat, words in config.DOMAIN_TERMS.items()}
NNEG = [norm(w) for w in config.NEGATIVE]
NVEND = [norm(w) for w in config.VENDOR]
NREQ = [norm(w) for w in config.REQUEST]
NURG = [norm(w) for w in config.URGENT]
NNEWS = [norm(w) for w in config.NEWS_PATTERNS]


def matched_keywords(text: str):
    n = norm(text)
    return [(orig, cat) for nk, orig, cat in NKW if nk and nk in n]


def qualify(text: str):
    """يرجع (التصنيف، الكلمة المفتاحية، الأولوية) أو None إذا لم يكن طلباً مؤهلاً."""
    n = norm(text)
    if not n or len(n) < 15:
        return None
    if any(w in n for w in NNEG):          # وظيفة
        return None
    if any(w in n for w in NNEWS):         # خبر أو مقال
        return None

    head = text[:220]
    hits = matched_keywords(head)
    if hits:
        category, keyword = hits[0][1], hits[0][0]
        score = 5 + (1 if len(hits) > 1 else 0)
    else:
        nh = norm(head)
        has_sw = any(w in nh for w in NSW)
        category = next((cat for cat, words in NDOMAIN.items() if any(w in nh for w in words)), None)
        if not (has_sw and category):
            return None
        keyword = ""
        score = 4
    if any(w in n for w in NVEND) and not any(w in n for w in NREQ):
        return None                        # إعلان بائع
    if any(w in n for w in NURG):
        score += 2
    if any(w in n for w in NREQ):
        score += 1
    return category, keyword, min(score, 9)


def clean_text(raw: str, limit: int = 600) -> str:
    t = html.unescape(re.sub(r"<br\s*/?>", "\n", raw or ""))
    t = re.sub(r"<[^>]+>", " ", t)
    t = re.sub(r"[ \t\u00a0]+", " ", t)
    t = re.sub(r"\n{2,}", "\n", t).strip()
    return t[:limit]


# ---------------------------------------------------------------- مصادر المشاريع
def fetch_listing(source: dict, pages: int):
    """صفحات المشاريع العامة — طلبات حقيقية مع رابط لكل مشروع."""
    items, seen = [], set()
    base = source["url"]
    for page in range(1, max(1, pages) + 1):
        url = base if page == 1 else f"{base}?page={page}"
        try:
            r = requests.get(url, headers=HEADERS, timeout=20)
            if r.status_code != 200:
                break
        except requests.RequestException:
            break
        found = 0
        for href, raw in re.findall(r'href="(https://mostaql\.com/project/[^"]+)"[^>]*>(.*?)</a>', r.text, re.S):
            title = clean_text(raw, 300)
            if href in seen or len(title) < 10:
                continue
            seen.add(href)
            found += 1
            items.append({
                "source": "listing",
                "platform": source["label"],
                "text": title,
                "url": href.split("?")[0],
                "published": None,
            })
        if not found:
            break
    return items


def parse_feed(xml_text: str, label: str):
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
        desc = re.sub(r"<[^>]+>", " ", g("description") or g("summary"))
        text = clean_text(f"{title}. {desc}", 500)
        if len(text) < 15 or not link:
            continue
        out.append({
            "source": "feed",
            "platform": label,
            "text": text,
            "url": link,
            "published": g("pubDate") or g("published") or g("updated"),
        })
    return out


def fetch_feed(label: str, url: str):
    try:
        r = requests.get(url, headers=HEADERS, timeout=20)
        if r.status_code != 200:
            return []
        return parse_feed(r.text, label)
    except requests.RequestException:
        return []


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
        for b in re.split(r'data-post="', r.text)[1:]:
            post_id = b.split('"')[0]
            m = re.search(r'class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', b, re.S)
            if not m:
                continue
            text = clean_text(m.group(1))
            if "عنوان المشروع" in text:
                tail = text.split("عنوان المشروع", 1)[1].lstrip(" :")
                head = re.split(r"#|\n", tail)[0].strip()
                if len(head) > 15:
                    text = head
            if len(text) < 20:
                continue
            dt = re.search(r'<time datetime="([^"]+)"', b)
            items.append({
                "source": "telegram",
                "platform": f"تليجرام · @{channel}",
                "text": text,
                "url": f"https://t.me/{channel}/{post_id.split('/')[-1]}",
                "published": dt.group(1) if dt else None,
            })
        try:
            before = min(int(p.split("/")[-1]) for p in posts)
        except ValueError:
            break
    return items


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
        rows = c.execute("SELECT text FROM leads ORDER BY id DESC LIMIT 400").fetchall()
        return [set(norm(r["text"]).split()[:12]) for r in rows]

    def add_many(self, rows):
        added = 0
        with self.lock, self._conn() as c:
            recent = self._recent_tokens(c)
            for row in rows:
                base = norm(row["text"])[:180]
                fp = hashlib.sha1((base + "|" + row["url"]).encode()).hexdigest()
                toks = set(norm(row["text"]).split()[:12])
                if any(other and toks and len(toks & other) / max(1, len(toks | other)) >= 0.75 for other in recent):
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
                        recent.append(toks)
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
            by_cat = c.execute("SELECT category, COUNT(*) n FROM leads GROUP BY category ORDER BY n DESC").fetchall()
            by_status = c.execute("SELECT status, COUNT(*) n FROM leads GROUP BY status ORDER BY n DESC").fetchall()
            by_platform = c.execute("SELECT platform, COUNT(*) n FROM leads GROUP BY platform ORDER BY n DESC").fetchall()
            today = c.execute("SELECT COUNT(*) FROM leads WHERE found_at >= ?",
                              (datetime.now(timezone.utc).strftime("%Y-%m-%d"),)).fetchone()[0]
        return {
            "total": total,
            "today": today,
            "by_category": {r["category"]: r["n"] for r in by_cat},
            "by_status": {r["status"]: r["n"] for r in by_status},
            "by_platform": {r["platform"]: r["n"] for r in by_platform},
        }


# ---------------------------------------------------------------- pipeline
def run_pipeline(store: Store, backfill: bool = False):
    started = time.time()
    started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    scanned = matched = excluded = 0
    bucket, errors = [], []

    jobs = []
    for src in config.LISTING_SOURCES:
        pages = src["backfill_pages"] if backfill else src["cycle_pages"]
        jobs.append((fetch_listing, (src, pages)))
    for label, url in config.REQUEST_FEEDS:
        jobs.append((fetch_feed, (label, url)))
    tg_pages = 3 if backfill else 1
    for ch in config.TELEGRAM_CHANNELS:
        jobs.append((fetch_channel, (ch, tg_pages)))

    raw = []
    with ThreadPoolExecutor(max_workers=8) as ex:
        futures = [ex.submit(fn, *args) for fn, args in jobs]
        for f in futures:
            try:
                raw.extend(f.result(timeout=60))
            except Exception as e:  # noqa: BLE001
                errors.append(str(e)[:80])

    for item in raw:
        scanned += 1
        result = qualify(item["text"])
        if not result:
            continue
        matched += 1
        category, keyword, priority = result
        item.update(category=category, intent="طلب مباشر", priority=priority, keyword=keyword)
        bucket.append(item)

    added = store.add_many(bucket)
    excluded = scanned - len(bucket)
    finished_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    store.add_run({
        "started_at": started_at, "finished_at": finished_at, "scanned": scanned,
        "matched": matched, "added": added, "excluded": excluded,
        "duration_ms": int((time.time() - started) * 1000),
        "note": f"{len(config.LISTING_SOURCES)} صفحة مشاريع + {len(config.REQUEST_FEEDS)} خلاصة + {len(config.TELEGRAM_CHANNELS)} قناة",
    })
    return {"scanned": scanned, "matched": matched, "added": added, "excluded": excluded}
