"""Broker pending-PO report (WhatsApp PDF), same look as the arrival report.

Input: rows of OData ZPENDING_PO_SRV/PendingPOSet -- ONE ROW PER PO AND
GRADE, with the PO's balances repeated on every grade row. Here they are
folded back to one line per PO (grades and rates listed together) and
totals count each PO once, exactly as the PO outstanding report does.

WHICH COLUMNS BROKERS SEE is the list COLUMNS below -- change it there.
Every field SAP returns is available in `po` (see _fold).
"""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (BaseDocTemplate, Frame, PageTemplate,
                                Paragraph, Spacer, Table, TableStyle)

import config
from arrival_report import (GOLD, GREEN1, INK, LINE, MAROON, MUTE, ROSE,
                            ROSE2, make_page, mill_label, mill_colour, SAP_NOTE)
from broker_reports import odate

NOTE = ""        # optional footer note, e.g. "Balances as per SAP at print time."

AREA = {"SB": "South Bengal", "SN": "Semi Northern", "LA": "Lower Assam",
        "BR": "Bihar", "NR": "Northern"}


def _n(v) -> float:
    try:
        return float(str(v).strip() or 0)
    except ValueError:
        return 0.0


def _fmt(v, dec=0) -> str:
    x = _n(v)
    return f"{x:,.{dec}f}" if x else "—"


def _d(v) -> str:
    d = odate(v)
    return f"{d:%d-%m-%y}" if d else "—"


def _fold(rows: list[dict]) -> list[dict]:
    """PO x grade rows -> one dict per PO (keyed by PO number + PO date)."""
    pos: dict = {}
    for r in rows:
        k = (r.get("Purchaseorder"), str(r.get("Purchaseorderdate")))
        po = pos.get(k)
        if po is None:
            po = dict(r)
            po["_grades"] = []
            pos[k] = po
        g = (str(r.get("Jutegrade") or "").strip(), _n(r.get("Totalrate")))
        if g[0] and g not in po["_grades"]:
            po["_grades"].append(g)
    out = list(pos.values())
    out.sort(key=lambda p: (odate(p.get("Purchaseorderdate")) or date.min,
                            str(p.get("Purchaseorder"))))
    return out


UNIT_WORD = {"BL": "BALES", "DR": "DRUMS", "HBL": "HALF BALES"}


def _unit(p) -> str:
    return str(p.get("Unit") or "").strip().upper()


def _by_unit(items) -> list:
    """[(unit, balance)] -- bales and drums are never added together."""
    t: dict = {}
    for p in items:
        t[_unit(p)] = t.get(_unit(p), 0) + _n(p.get("BalanceBale"))
    return sorted(t.items(), key=lambda x: (x[0] != "BL", x[0] != "DR", x[0]))


def _units_txt(items) -> str:
    return "  ·  ".join(f"{v:,.0f} {u or ''}".strip() for u, v in _by_unit(items)) or "—"


def _grades(po) -> str:
    gs = po.get("_grades") or []
    if not gs:
        return "—"
    rates = {r for _, r in gs}
    if len(rates) == 1:                          # one rate for all grades
        r = next(iter(rates))
        return " · ".join(g for g, _ in gs) + (f"  @ Rs {r:,.0f}" if r else "")
    return "<br/>".join(f"{g} @ Rs {r:,.0f}" if r else g for g, r in gs)


def _mukam(po) -> str:
    m = str(po.get("Mukam") or "").strip()
    a = AREA.get(str(po.get("Area") or "").strip()[:2].upper(), "")
    return f"{m}<br/><font color='#6b7280' size=7>{a}</font>" if m and a else (m or a or "—")


# header, width share, align, value(po)
COLUMNS = [
    ("PO NO.",          7.6, "L", lambda p: f"<b>{str(p.get('Purchaseorder') or p.get('PoShort') or '').strip()}</b>"),
    ("PO DATE",         6.0, "L", lambda p: _d(p.get("Purchaseorderdate"))),
    ("MUKAM / AREA",   10.5, "L", _mukam),
    ("GRADE @ RATE",   14.0, "L", _grades),
    ("TOTAL LORRY",     5.5, "R", lambda p: _fmt(p.get("TotalLorry"))),
    ("USED",            4.5, "R", lambda p: _fmt(p.get("UsedLorry"))),
    ("BAL. LORRY",      5.5, "R", lambda p: f"<b>{_n(p.get('BalanceLorry')):,.0f}</b>"),
    ("BAL. BALES",      7.0, "R", lambda p: f"<b>{_n(p.get('BalanceBale')):,.0f}</b> {_unit(p)}"),
    ("BAL. QTL",        6.5, "R", lambda p: f"<b>{_fmt(p.get('BalanceWeight'), 2)}</b>"),
    ("DELIVERY",        6.0, "L", lambda p: _d(p.get("Deliverydate"))),
    ("PAYMENT",         8.0, "L", lambda p: p.get("Paymenttermtext") or "—"),
    ("MR NOS.",        11.0, "L", lambda p: (p.get("MrNumbers") or "—").replace(",", ", ")),
]


def build_pending_pdf(rows: list[dict], broker_name: str, out_dir: Path,
                      d_from: date | None = None, d_to: date | None = None,
                      groups: list[dict] | None = None,
                      skipped: list[str] | None = None) -> tuple[Path, dict]:
    """One broker: `rows` + `broker_name` (unchanged layout).

    Several brokers on one number: `groups` = [{name, code, rows}] -- ONE
    PDF, combined totals at the top, a broker-wise summary, then each
    broker in its own section (its own mill tables and totals), so the
    figures are together but never mixed. `skipped` = lines for brokers
    that could not be fetched (shown, never silently dropped)."""
    from arrival_report import _clean_rows, broker_band, broker_summary
    from xml.sax.saxutils import escape
    if groups:
        groups = [{**g, "rows": _clean_rows(g.get("rows") or []),
                   "pos": _fold(_clean_rows(g.get("rows") or []))} for g in groups]
        rows = [r for g in groups for r in g["rows"]]
    else:
        rows = _clean_rows(rows)
    multi = bool(groups) and (len(groups) > 1 or bool(skipped))
    broker_name = escape(str(broker_name or ""))
    out_dir.mkdir(parents=True, exist_ok=True)
    PAGE = landscape(A4)
    LM = RM = 11 * mm
    W = PAGE[0] - LM - RM
    HEAD_H = 30 * mm
    period = (f"PO dates {d_from:%d %b %Y} to {(d_to or date.today()):%d %b %Y}"
              if d_from else f"As on {date.today():%d %B %Y}")
    pos = [p for g in groups for p in g["pos"]] if groups else _fold(rows)
    stats = {"pos": len(pos),
             "lorries": sum(_n(p.get("BalanceLorry")) for p in pos),
             "bales": sum(_n(p.get("BalanceBale")) for p in pos),
             "units": _by_unit(pos),
             "qtl": sum(_n(p.get("BalanceWeight")) for p in pos)}

    path = out_dir / f"Pending_PO_{datetime.now():%Y-%m-%d_%H%M%S}.pdf"
    doc = BaseDocTemplate(str(path), pagesize=PAGE, leftMargin=LM, rightMargin=RM,
                          topMargin=HEAD_H + 6 * mm, bottomMargin=16 * mm,
                          title="Pending PO", subject=config.GROUP_TITLE)
    doc.addPageTemplates([PageTemplate(id="p", frames=[
        Frame(LM, 16 * mm, W, PAGE[1] - HEAD_H - 6 * mm - 16 * mm,
              leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)],
        onPage=make_page(PAGE, LM, RM, HEAD_H, "PENDING PO", period, NOTE))])

    cell = ParagraphStyle("c", fontName="Helvetica", fontSize=8.2, leading=10.3, textColor=INK)
    by_align = {"L": cell, "R": ParagraphStyle("r", parent=cell, alignment=2),
                "C": ParagraphStyle("cc", parent=cell, alignment=1)}
    head = ParagraphStyle("h", parent=cell, fontName="Helvetica-Bold", fontSize=7.2,
                          leading=9, textColor=colors.white)
    headr = ParagraphStyle("hr", parent=head, alignment=2)
    h2 = ParagraphStyle("h2", fontName="Helvetica-Bold", fontSize=11.5, leading=14,
                        textColor=MAROON, spaceAfter=4)
    P = lambda t, s=cell: Paragraph("" if t is None else str(t), s)

    if multi:
        story = [Paragraph(f"Pending POs for <b>{len(groups)} brokers</b>", h2),
                 Paragraph(" · ".join(f"<b>{escape(g['name'])}</b>"
                                      + (f" ({g['code']})" if g.get("code") else "")
                                      for g in groups),
                           ParagraphStyle("bn", parent=cell, fontSize=9, leading=12,
                                          textColor=INK, spaceAfter=5))]
    else:
        story = [Paragraph(f"Pending POs for <b>{broker_name}</b>", h2)]

    def kpi(v, lab):
        return [Paragraph(f"<b>{v}</b>", ParagraphStyle("k", fontName="Helvetica-Bold",
                          fontSize=16, textColor=MAROON, alignment=1, leading=19)),
                Paragraph(lab, ParagraphStyle("kl", fontName="Helvetica-Bold", fontSize=7,
                          alignment=1, leading=9, textColor=MUTE))]
    ks = [kpi(stats["pos"], "PENDING POs"), kpi(f"{stats['lorries']:,.0f}", "BALANCE LORRIES")]
    for u, v in stats["units"]:
        ks.append(kpi(f"{v:,.0f}", f"BALANCE {UNIT_WORD.get(u, u or 'BALES')}"))
    ks.append(kpi(f"{stats['qtl']:,.2f}", "BALANCE QTL"))
    GAP = 3 * mm
    tw_ = (W - GAP * (len(ks) - 1)) / len(ks)
    r1, r2, cw = [], [], []
    for i, k in enumerate(ks):
        if i:
            r1.append(""); r2.append(""); cw.append(GAP)
        r1.append(k[0]); r2.append(k[1]); cw.append(tw_)
    kt = Table([r1, r2], colWidths=cw)
    kst = [("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
           ("TOPPADDING", (0, 0), (-1, 0), 8), ("BOTTOMPADDING", (0, 1), (-1, 1), 7)]
    for i, tone in enumerate([MAROON, GREEN1, GOLD, INK, MAROON, GREEN1][:len(ks)]):
        kst += [("BACKGROUND", (i * 2, 0), (i * 2, 1), ROSE),
                ("LINEABOVE", (i * 2, 0), (i * 2, 0), 2.6, tone),
                ("BOX", (i * 2, 0), (i * 2, 1), 0.4, ROSE2)]
    kt.setStyle(TableStyle(kst))
    story += [kt, Spacer(1, 6 * mm)]

    tot = sum(c[1] for c in COLUMNS)
    widths = [c[1] / tot * W for c in COLUMNS]
    def mill_tables(pos):
        out = []
        # MILL-WISE: one section per mill (plant), company shown alongside
        by_co: dict = {}
        for p in pos:
            by_co.setdefault(str(p.get("Plant") or "").strip().upper(), []).append(p)
        for co in sorted(by_co, key=lambda m: (m == "", m)):
            items = by_co[co]
            comp = str(items[0].get("Companycode") or "").strip()
            c_l = sum(_n(p.get("BalanceLorry")) for p in items)
            c_b = sum(_n(p.get("BalanceBale")) for p in items)
            c_q = sum(_n(p.get("BalanceWeight")) for p in items)
            band = Table([[Paragraph(f"<font size=7.5 color='#6b7280'>MILL"
                                     f"{('  ·  ' + comp) if comp else ''}</font><br/>"
                                     f"<b>{mill_label(co)}</b>",
                                     ParagraphStyle("b", parent=cell, fontSize=12.5, leading=15,
                                                    textColor=MAROON)),
                           Paragraph(f"{len(items)} PO{'s' if len(items) != 1 else ''}  ·  "
                                     f"{c_l:,.0f} lorries  ·  <b>{_units_txt(items)}</b>  ·  {c_q:,.2f} Qtl",
                                     ParagraphStyle("bs", parent=cell, alignment=2, fontSize=9,
                                                    textColor=INK))]],
                         colWidths=[W * 0.35, W * 0.65])
            band.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), mill_colour(co)),
                                      ("BOX", (0, 0), (-1, -1), 0.6, LINE),
                                      ("LINEBEFORE", (0, 0), (0, 0), 4, MAROON),
                                      ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                                      ("TOPPADDING", (0, 0), (-1, -1), 5),
                                      ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                                      ("LEFTPADDING", (0, 0), (0, 0), 9),
                                      ("RIGHTPADDING", (-1, 0), (-1, 0), 9)]))
            data = [[band] + [""] * (len(COLUMNS) - 1),
                    [P(c[0], headr if c[2] == "R" else head) for c in COLUMNS]]
            st = [("SPAN", (0, 0), (-1, 0)),
                  ("LEFTPADDING", (0, 0), (-1, 0), 0), ("RIGHTPADDING", (0, 0), (-1, 0), 0),
                  ("TOPPADDING", (0, 0), (-1, 0), 0), ("BOTTOMPADDING", (0, 0), (-1, 0), 4),
                  ("BACKGROUND", (0, 1), (-1, 1), INK),
                  ("LINEBELOW", (0, 1), (-1, 1), 1.2, GOLD),
                  ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                  ("TOPPADDING", (0, 1), (-1, -1), 3.4), ("BOTTOMPADDING", (0, 1), (-1, -1), 3.4),
                  ("LEFTPADDING", (0, 1), (-1, -1), 4), ("RIGHTPADDING", (0, 1), (-1, -1), 4)]
            for i, p in enumerate(items):
                data.append([P(c[3](p), by_align[c[2]]) for c in COLUMNS])
                row = len(data) - 1
                st.append(("LINEBELOW", (0, row), (-1, row), 0.25, LINE))
                if i % 2:
                    st.append(("BACKGROUND", (0, row), (-1, row), ROSE))
            # totals under the balance columns
            trow = []
            for c in COLUMNS:
                v = {"BAL. LORRY": f"{c_l:,.0f}",
                     "BAL. BALES": "<br/>".join(f"{v_:,.0f} {u_}" for u_, v_ in _by_unit(items)),
                     "BAL. QTL": f"{c_q:,.2f}"}.get(c[0], "")
                trow.append(P(f"<b>{v}</b>" if v else "", by_align[c[2]]))
            trow[0] = P("<b>TOTAL</b>")
            data.append(trow)
            st += [("LINEABOVE", (0, -1), (-1, -1), 1, MAROON),
                   ("BACKGROUND", (0, -1), (-1, -1), ROSE2)]
            t = Table(data, colWidths=widths, repeatRows=2)
            t.setStyle(TableStyle(st))
            out += [t, Spacer(1, 6 * mm)]
        return out

    if not multi:
        story += mill_tables(pos)
    else:
        story += broker_summary(
            W, ["BROKER", "CODE", "POs", "BAL. LORRY", "BAL. BALES", "BAL. QTL"],
            [8, 3, 2, 3, 5, 3],
            [[g["name"], g.get("code") or "—", f"{len(g['pos'])}",
              f"{sum(_n(p.get('BalanceLorry')) for p in g['pos']):,.0f}",
              _units_txt(g["pos"]) if g["pos"] else "—",
              f"{sum(_n(p.get('BalanceWeight')) for p in g['pos']):,.2f}"]
             for g in groups],
            ["TOTAL", "", f"{stats['pos']}", f"{stats['lorries']:,.0f}",
             _units_txt(pos), f"{stats['qtl']:,.2f}"])
        for g in groups:
            gp = g["pos"]
            story.append(broker_band(
                W, g["name"], g.get("code"),
                (f"{len(gp)} PO{'s' if len(gp) != 1 else ''}  ·  "
                 f"{sum(_n(p.get('BalanceLorry')) for p in gp):,.0f} lorries  ·  "
                 f"<b>{_units_txt(gp)}</b>  ·  "
                 f"{sum(_n(p.get('BalanceWeight')) for p in gp):,.2f} Qtl")
                if gp else "No pending POs"))
            story.append(Spacer(1, 3 * mm))
            story += mill_tables(gp) if gp else [Spacer(1, 3 * mm)]
        for line in skipped or []:
            story.append(Paragraph(f"<b>Not included:</b> {escape(line)}", ParagraphStyle(
                "sk", parent=cell, fontSize=9, textColor=MAROON, spaceAfter=3)))
    stats["brokers"] = [{"name": g["name"], "code": g.get("code") or "",
                         "pos": len(g["pos"]),
                         "qtl": sum(_n(p.get("BalanceWeight")) for p in g["pos"])}
                        for g in (groups or [])]
    story.append(Spacer(1, 4 * mm))
    story.append(Paragraph(SAP_NOTE, ParagraphStyle("sapn", parent=cell, fontSize=9.5, leading=13,
                           textColor=MAROON, backColor=ROSE, borderColor=ROSE2,
                           borderWidth=0.6, borderPadding=7)))
    doc.build(story)
    return path, stats
