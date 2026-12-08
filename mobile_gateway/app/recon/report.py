"""Reconciliation summaries and the daily report (CSV and PDF).

Totals are always computed from the stored lines, so a report equals the sum of its rows.
Only masked payer values appear here.
"""

import csv
import io

from .parsers import CHANNELS

BUCKETS = ("reconciled", "unreconciled", "disputed", "failed", "resolved")
EXCEPTION_STATUSES = ("unmatched", "disputed", "duplicate")

BUCKET_SQL = """CASE
  WHEN l.resolution IS NOT NULL THEN 'resolved'
  WHEN l.match_status IN ('matched','allocated') THEN 'reconciled'
  WHEN l.match_status = 'unmatched' THEN 'unreconciled'
  WHEN l.match_status IN ('disputed','duplicate') THEN 'disputed'
  ELSE 'failed' END"""


def bucket_of(match_status: str, resolution) -> str:
    if resolution:
        return "resolved"
    if match_status in ("matched", "allocated"):
        return "reconciled"
    if match_status == "unmatched":
        return "unreconciled"
    if match_status in ("disputed", "duplicate"):
        return "disputed"
    return "failed"


def _zero():
    return {"count": 0, "credit": 0, "debit": 0}


def summarize(c, day_from: str, day_to: str, intents_available: bool) -> dict:
    buckets = {b: _zero() for b in BUCKETS}
    by_channel = {ch: {b: _zero() for b in BUCKETS} for ch in CHANNELS}
    total = _zero()
    rows = c.execute(
        f"""SELECT l.channel, {BUCKET_SQL} AS bucket, l.direction, COUNT(*) AS n, COALESCE(SUM(l.amount),0) AS amt
            FROM recon_lines l WHERE l.value_date BETWEEN ? AND ? GROUP BY 1,2,3""",
        (day_from, day_to)).fetchall()
    for r in rows:
        for target in (buckets[r["bucket"]], by_channel.setdefault(r["channel"], {b: _zero() for b in BUCKETS})[r["bucket"]], total):
            target["count"] += r["n"]
            target[r["direction"] if r["direction"] in ("credit", "debit") else "credit"] += r["amt"]
    missing = {"count": 0, "amount": 0}
    fineract = {"count": 0}
    exc = c.execute(
        """SELECT e.kind, COUNT(*) AS n FROM recon_intent_exceptions e
           WHERE e.status='open' AND e.day BETWEEN ? AND ? GROUP BY e.kind""", (day_from, day_to)).fetchall()
    for r in exc:
        if r["kind"] == "missing":
            missing["count"] = r["n"]
        else:
            fineract["count"] += r["n"]
    if intents_available and missing["count"]:
        missing["amount"] = c.execute(
            """SELECT COALESCE(SUM(p.amount),0) FROM recon_intent_exceptions e JOIN payments_intents p ON p.id=e.intent_id
               WHERE e.status='open' AND e.kind='missing' AND e.day BETWEEN ? AND ?""", (day_from, day_to)).fetchone()[0]
    open_props = c.execute(
        """SELECT COUNT(*) FROM recon_allocations a LEFT JOIN recon_lines l ON l.id=a.line_id
           WHERE a.status IN ('proposed','failed') AND (l.value_date BETWEEN ? AND ? OR a.day BETWEEN ? AND ?)""",
        (day_from, day_to, day_from, day_to)).fetchone()[0]
    exceptions = (buckets["unreconciled"]["count"] + buckets["disputed"]["count"] + missing["count"]
                  + fineract["count"])
    return {"from": day_from, "to": day_to, "total": total, "buckets": buckets,
            "byChannel": {k: v for k, v in by_channel.items() if any(x["count"] for x in v.values())},
            "missing": missing, "fineract": fineract, "openProposals": open_props, "openExceptions": exceptions}


def report_rows(c, day_from: str, day_to: str, intents_available: bool) -> list[dict]:
    join = "LEFT JOIN payments_intents p ON p.id=l.intent_id" if intents_available else ""
    ref = "p.reference" if intents_available else "NULL"
    rows = c.execute(
        f"""SELECT l.*, {ref} AS intent_reference, {BUCKET_SQL} AS bucket FROM recon_lines l {join}
            WHERE l.value_date BETWEEN ? AND ? ORDER BY l.value_date, l.channel, l.id""",
        (day_from, day_to)).fetchall()
    return [dict(r) for r in rows]


def exception_rows(c, day_from: str, day_to: str, intents_available: bool) -> list[dict]:
    if not intents_available:
        sel = "e.*, NULL AS reference, NULL AS amount, NULL AS channel"
        join = ""
    else:
        sel = "e.*, p.reference, p.amount, p.channel"
        join = "LEFT JOIN payments_intents p ON p.id=e.intent_id"
    return [dict(r) for r in c.execute(
        f"""SELECT {sel} FROM recon_intent_exceptions e {join}
            WHERE e.day BETWEEN ? AND ? AND e.status IN ('open','accepted') ORDER BY e.day, e.id""",
        (day_from, day_to)).fetchall()]


CSV_COLUMNS = ["line_id", "value_date", "channel", "provider", "provider_ref", "direction", "amount", "currency",
               "payer", "txn_status", "match_status", "bucket", "intent_reference", "match_reason", "resolution",
               "resolution_reason"]


def _safe_cell(v):
    """Neutralise spreadsheet formula injection from statement text."""
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") and not s.lstrip("-").isdigit() else s


def to_csv(summary: dict, rows: list[dict], exceptions: list[dict]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Zera Covenant Scheme reconciliation report", f"{summary['from']} to {summary['to']}"])
    w.writerow(["bucket", "count", "credit_ugx", "debit_ugx"])
    for b, v in summary["buckets"].items():
        w.writerow([b, v["count"], v["credit"], v["debit"]])
    w.writerow(["total", summary["total"]["count"], summary["total"]["credit"], summary["total"]["debit"]])
    w.writerow(["missing_statement_lines", summary["missing"]["count"], summary["missing"]["amount"], ""])
    w.writerow(["fineract_exceptions", summary["fineract"]["count"], "", ""])
    w.writerow([])
    w.writerow(CSV_COLUMNS)
    for r in rows:
        w.writerow([_safe_cell(x) for x in [r["id"], r["value_date"], r["channel"], r["provider"], r["provider_ref"],
                                            r["direction"], r["amount"], r["currency"], r["payer_masked"],
                                            r["txn_status"], r["match_status"], r["bucket"], r.get("intent_reference"),
                                            r["match_reason"], r["resolution"], r["resolution_reason"]]])
    if exceptions:
        w.writerow([])
        w.writerow(["intent_exception_id", "day", "kind", "intent_id", "reference", "channel", "amount", "status",
                    "detail", "resolution_reason"])
        for e in exceptions:
            w.writerow([_safe_cell(x) for x in [e["id"], e["day"], e["kind"], e["intent_id"], e.get("reference"),
                                                e.get("channel"), e.get("amount"), e["status"], e["detail"],
                                                e["resolution_reason"]]])
    return buf.getvalue()


def to_pdf(summary: dict, rows: list[dict], exceptions: list[dict], brand: str = "Zera Covenant Scheme",
           generated: str = "") -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=12 * mm, rightMargin=12 * mm,
                            topMargin=12 * mm, bottomMargin=12 * mm, title="Reconciliation report")
    ss = getSampleStyleSheet()
    small = ss["BodyText"].clone("small", fontSize=7.5, leading=9)
    story = [Paragraph(f"{brand}: daily reconciliation report", ss["Title"]),
             Paragraph(f"Period {summary['from']} to {summary['to']}. {generated}", ss["BodyText"]), Spacer(1, 6)]
    grid = TableStyle([("GRID", (0, 0), (-1, -1), 0.4, colors.grey), ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E7F0EE")),
                       ("FONTSIZE", (0, 0), (-1, -1), 8), ("ALIGN", (1, 1), (-1, -1), "RIGHT")])
    data = [["Status", "Lines", "Credits (UGX)", "Debits (UGX)"]]
    for b, v in summary["buckets"].items():
        data.append([b.title(), v["count"], f"{v['credit']:,}", f"{v['debit']:,}"])
    data.append(["Total", summary["total"]["count"], f"{summary['total']['credit']:,}", f"{summary['total']['debit']:,}"])
    data.append(["Missing (posted, no statement line)", summary["missing"]["count"], f"{summary['missing']['amount']:,}", ""])
    data.append(["Fineract cross-check exceptions", summary["fineract"]["count"], "", ""])
    t = Table(data, hAlign="LEFT")
    t.setStyle(grid)
    story += [t, Spacer(1, 8)]
    if summary["byChannel"]:
        data = [["Channel", "Reconciled", "Unreconciled", "Disputed", "Failed", "Resolved"]]
        for ch, v in summary["byChannel"].items():
            data.append([ch.upper()] + [f"{v[b]['count']} / {v[b]['credit']:,}" for b in BUCKETS])
        t = Table(data, hAlign="LEFT")
        t.setStyle(grid)
        story += [Paragraph("By channel (lines / credits UGX)", ss["Heading3"]), t, Spacer(1, 8)]
    exc = [r for r in rows if r["bucket"] in ("unreconciled", "disputed", "resolved")]
    story.append(Paragraph(f"Exceptions ({len(exc)})", ss["Heading3"]))
    if exc:
        data = [["Line", "Date", "Channel", "Reference", "Amount", "Payer", "Status", "Reason / resolution"]]
        for r in exc[:500]:
            why = r["match_reason"] or ""
            if r["resolution"]:
                why = f"{r['resolution']}: {r['resolution_reason'] or ''}"
            data.append([r["id"], r["value_date"], r["channel"], Paragraph(str(r["provider_ref"] or ""), small),
                         f"{r['amount']:,}", r["payer_masked"] or "", r["match_status"], Paragraph(why[:300], small)])
        t = Table(data, hAlign="LEFT", colWidths=[12 * mm, 20 * mm, 16 * mm, 40 * mm, 22 * mm, 26 * mm, 20 * mm, 110 * mm],
                  repeatRows=1)
        t.setStyle(grid)
        story.append(t)
    else:
        story.append(Paragraph("No statement-line exceptions.", ss["BodyText"]))
    if exceptions:
        story.append(Paragraph(f"Intent exceptions ({len(exceptions)})", ss["Heading3"]))
        data = [["Day", "Kind", "Intent", "Reference", "Amount", "Status", "Detail"]]
        for e in exceptions[:500]:
            data.append([e["day"], e["kind"], e["intent_id"], e.get("reference") or "", f"{int(e.get('amount') or 0):,}",
                         e["status"], Paragraph(str(e["resolution_reason"] or e["detail"] or "")[:300], small)])
        t = Table(data, hAlign="LEFT", repeatRows=1)
        t.setStyle(grid)
        story.append(t)
    doc.build(story)
    return buf.getvalue()
