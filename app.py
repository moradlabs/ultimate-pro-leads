# -*- coding: utf-8 -*-
"""Ultimate Pro — لوحة محرك العملاء المحتملين (نسخة حيّة).

تشتغل خدمة بايثون واحدة: لوحة عربية RTL + محرك يجمع النتائج من مصادر عامة
على جدول زمني داخلي، مع تصدير Excel. لا حسابات ولا مفاتيح ولا جلسات.
"""
import io
import os
import threading
import time
from datetime import datetime, timezone

from flask import Flask, Response, jsonify, render_template, request, send_file

import config
import engine

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("LEADS_DB", os.path.join(BASE_DIR, "leads.db"))
INTERVAL = int(os.environ.get("INTERVAL_MINUTES", config.INTERVAL_MINUTES))

app = Flask(__name__, template_folder=os.path.join(BASE_DIR, "templates"))
store = engine.Store(DB_PATH)

STATE = {
    "running": False,
    "last_run_at": None,
    "last_run_stats": None,
    "next_run_at": None,
    "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    "run_count": 0,
}

STATUSES = ["جديد", "تم التواصل", "قيد المتابعة", "تم البيع", "غير مناسب"]


def _now():
    return datetime.now(timezone.utc)


def loop():
    """جدول الفحص الداخلي: فحص أول (بأثر رجعي) ثم كل دورة."""
    backfill = True
    while True:
        try:
            STATE["running"] = True
            stats = engine.run_pipeline(store, backfill=backfill)
            backfill = False
            STATE["last_run_at"] = _now().isoformat(timespec="seconds")
            STATE["last_run_stats"] = stats
            STATE["run_count"] += 1
        except Exception as exc:  # noqa: BLE001
            STATE["last_run_stats"] = {"error": str(exc)[:200]}
        finally:
            STATE["running"] = False
            STATE["next_run_at"] = (_now().timestamp() + INTERVAL * 60)
        time.sleep(INTERVAL * 60)


def start_scheduler():
    if os.environ.get("WERKZEUG_RUN_MAIN") == "true" or not app.debug:
        t = threading.Thread(target=loop, daemon=True)
        t.start()


@app.route("/")
def index():
    return render_template(
        "dashboard.html",
        interval=INTERVAL,
        statuses=STATUSES,
        keywords=config.KEYWORDS,
        channels=config.TELEGRAM_CHANNELS,
        feeds=config.REQUEST_FEEDS,
        listings=config.LISTING_SOURCES,
    )


@app.route("/api/state")
def api_state():
    leads = store.leads()
    for lead in leads:
        lead["age_minutes"] = _age_minutes(lead.get("found_at"))
    return jsonify({
        "leads": leads,
        "counts": store.counts(),
        "runs": store.runs(),
        "state": {
            **STATE,
            "interval_minutes": INTERVAL,
            "now": _now().isoformat(timespec="seconds"),
            "channels": len(config.TELEGRAM_CHANNELS),
            "feeds": len(config.REQUEST_FEEDS),
        },
    })


def _age_minutes(iso):
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int((_now() - dt).total_seconds() // 60)
    except ValueError:
        return None


@app.route("/api/status", methods=["POST"])
def api_status():
    data = request.get_json(silent=True) or {}
    lead_id, status = data.get("id"), data.get("status")
    if not isinstance(lead_id, int) or status not in STATUSES:
        return jsonify({"ok": False, "error": "bad request"}), 400
    store.set_status(lead_id, status)
    return jsonify({"ok": True, "id": lead_id, "status": status})


@app.route("/export.xlsx")
def export_xlsx():
    from export_excel import build_workbook
    data = build_workbook(store.leads(limit=5000))
    name = "ultimate-pro-leads-" + _now().strftime("%Y%m%d-%H%M") + ".xlsx"
    return send_file(
        io.BytesIO(data),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=name,
    )


@app.route("/healthz")
def healthz():
    return Response("ok", mimetype="text/plain")


start_scheduler()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 7860))
    app.run(host="0.0.0.0", port=port, threaded=True)
