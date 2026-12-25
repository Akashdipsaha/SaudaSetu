"""PENDING MR SETTLEMENT -- MRs made but not settled yet.

One line per MR, exactly these columns (as asked):
  Broker Name · Material Receipt No · MR Date · Gatepass Date · PO Number ·
  PO Date · Gatepass Number · Jute Serial No · Vehicle Number · Mukam ·
  Party Challan · Party Challan Date · MR Approval Status
In order: unit · MR date · MR no.. Several brokers: one block per broker with its count.
The heading carries only the report's name (no group mark).
"""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (BaseDocTemplate, Frame, KeepTogether, PageTemplate,
                                Paragraph, Spacer, Table, TableStyle)

import config
from arrival_report import (GOLD, INK, LINE, MAROON, MUTE, ROSE, ROSE2, SAP_NOTE,
                            _d, make_page)

TITLE = "PENDING MR SETTLEMENT"
SOFT = colors.Color(0.975, 0.976, 0.98)


def _s(v) -> str:
    return escape(str(v or "").strip())


def _dt(v) -> str:
    d = _d(v)
    return f"{d:%d.%m.%Y}" if d else ""


from mr_report import mr_order_key, unit_of  # noqa: E402


def build_pending_mr_pdf(rows: list, title_name: str, out_dir: Path,
                         d_from: date | None = None, d_to: date | None = None,
                         all_brokers: bool = False) -> tuple[Path, dict]:
    rows = [{k: v for k, v in r.items() if k != "__metadata"} for r in rows or []]
    out_dir.mkdir(parents=True, exist_ok=True)
    PAGE = landscape(A4)
    LM = RM = 9 * mm
    W = PAGE[0] - LM - RM
    HEAD_H = 24 * mm
    today = date.today()
    path = out_dir / f"Pending_MR_Settlement_{today:%d-%m-%y}.pdf"
    if d_from and d_to:
        per = (f"gatepass {d_from:%d %b %Y}" if d_from == d_to
               else f"gatepass {d_from:%d %b %Y} to {d_to:%d %b %Y}")
    else:
        per = f"as on {today:%d %b %Y}"
    sub = ("All brokers" if all_brokers else title_name) + f"  ·  {per}"
    doc = BaseDocTemplate(str(path), pagesize=PAGE, leftMargin=LM, rightMargin=RM,
                          topMargin=HEAD_H + 4 * mm, bottomMargin=12 * mm,
                          title="Pending MR Settlement", subject="SaudaSetu")
    doc.addPageTemplates([PageTemplate(id="p", frames=[
        Frame(LM, 12 * mm, W, PAGE[1] - HEAD_H - 16 * mm, leftPadding=0, rightPadding=0,
              topPadding=0, bottomPadding=0)],
        onPage=make_page(PAGE, LM, RM, HEAD_H, TITLE, sub, "", mark=False))])

    base = ParagraphStyle("b", fontName="Helvetica", fontSize=7.7, leading=9.6, textColor=INK)
    bold = ParagraphStyle("bb", parent=base, fontName="Helvetica-Bold")
    hd = ParagraphStyle("h", parent=bold, textColor=colors.white, alignment=1,
                        fontSize=7.2, leading=8.6)
    cen = ParagraphStyle("c", parent=base, alignment=1)
    cenb = ParagraphStyle("cb", parent=bold, alignment=1)
    AMBER_BG, RED_BG = colors.HexColor("#FEF3C7"), colors.HexColor("#FDE2E2")
    AMBER_FG, RED_FG = "#92400E", "#991B1B"

    def P(t, st=base):
        return Paragraph(str(t), st)

    def age(r):
        d = _d(r.get("Mrdate"))
        return (today - d).days if d else 0

    def status_txt(r):
        t = _s(r.get("Remarks") or r.get("Mrstatus")) or "–"
        low = t.lower()
        col = ("#9a3412" if any(w in low for w in ("sent", "pend", "wait", "reject", "hold"))
               else "#11734a" if "approv" in low else "#374151")
        return f"<font color='{col}'><b>{t}</b></font>"

    has_unit = any(unit_of(r) for r in rows)
    H = ["Broker Name", "Material<br/>Receipt No", "MR Date", "Gatepass<br/>Date",
         "PO Number", "PO Date", "Gatepass<br/>Number", "Jute<br/>Serial No",
         "Vehicle<br/>Number", "Mukam", "Party<br/>Challan", "Party Challan<br/>Date",
         "MR Approval<br/>Status"]
    fr = [0.15, 0.08, 0.065, 0.065, 0.08, 0.065, 0.08, 0.06, 0.075, 0.085, 0.06,
          0.075, 0.095]
    if has_unit:                                  # Unit first, as rows are ordered
        H = ["Unit"] + H
        fr = [0.05] + fr
    cw = [f / sum(fr) * W for f in fr]

    def line(r):
        return ([P(f"<b>{unit_of(r)}</b>", cen)] if has_unit else []) + [
                P(f"<b>{_s(r.get('Brokername'))}</b>"), P(f"<b>{_s(r.get('Mrno'))}</b>", cen),
                P(_dt(r.get("Mrdate")), cenb), P(_dt(r.get("Gatedate")), cen),
                P(_s(r.get("Ponumber")), cen), P(_dt(r.get("Podate")), cen),
                P(_s(r.get("Gateno")), cen), P(_s(r.get("Jutesrno")), cen),
                P(_s(r.get("Lorry")), cen), P(_s(r.get("Mukam")), cen),
                P(_s(r.get("Challanno")), cen), P(_dt(r.get("Challandate")), cen),
                P(status_txt(r), cen)]

    def table(rs):
        t = Table([[P(x, hd) for x in H]] + [line(r) for r in rs], colWidths=cw, repeatRows=1)
        st = [("BACKGROUND", (0, 0), (-1, 0), INK), ("LINEBELOW", (0, 0), (-1, 0), 1.2, GOLD),
              ("LINEBELOW", (0, 1), (-1, -1), 0.3, LINE), ("BOX", (0, 0), (-1, -1), 0.7, MAROON),
              ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
              ("TOPPADDING", (0, 0), (-1, -1), 3.2), ("BOTTOMPADDING", (0, 0), (-1, -1), 3.2),
              ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3)]
        dc = 3 if has_unit else 2                     # the MR Date column
        for i, r in enumerate(rs, start=1):
            if i % 2 == 0:
                st.append(("BACKGROUND", (0, i), (-1, i), SOFT))
            a = age(r)
            if a > 15:                                   # MR date cell: how long waiting
                st.append(("BACKGROUND", (dc, i), (dc, i), RED_BG))
            elif a > 7:
                st.append(("BACKGROUND", (dc, i), (dc, i), AMBER_BG))
        t.setStyle(TableStyle(st))
        return t

    rows.sort(key=mr_order_key)              # unit, MR date, MR number
    groups: dict = {}
    for r in rows:
        groups.setdefault(str(r.get("Brokername") or r.get("Broker") or "—"), []).append(r)
    _ds = [d for d in (_d(r.get("Mrdate")) for r in rows) if d]
    oldest = min(_ds) if _ds else None
    over7 = sum(1 for r in rows if age(r) > 7)
    over15 = sum(1 for r in rows if age(r) > 15)

    # ---- summary tiles
    def tile(label, value, sub="", accent=MAROON):
        return Table([[P(f"<font color='#6b7280'><b>{label}</b></font>",
                         ParagraphStyle("t1", parent=base, fontSize=7, leading=9))],
                      [P(f"<b>{value}</b>",
                         ParagraphStyle("t2", parent=base, fontSize=15, leading=18))],
                      [P(f"<font color='#6b7280'>{sub}</font>",
                         ParagraphStyle("t3", parent=base, fontSize=7, leading=9))]],
                     colWidths=[W / 4 - 4 * mm],
                     style=TableStyle([("BACKGROUND", (0, 0), (-1, -1), colors.white),
                                       ("BOX", (0, 0), (-1, -1), 0.6, ROSE2),
                                       ("LINEABOVE", (0, 0), (-1, 0), 3, accent),
                                       ("LEFTPADDING", (0, 0), (-1, -1), 8),
                                       ("TOPPADDING", (0, 0), (-1, -1), 2.5),
                                       ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5)]))
    tiles = Table([[tile("PENDING MRs", len(rows), "made, not settled yet"),
                    tile("BROKERS", len(groups), "with pending MRs", INK),
                    tile("OLDEST MR", f"{oldest:%d.%m.%Y}" if oldest else "–",
                         f"{(today - oldest).days} days ago" if oldest else "", GOLD),
                    tile("WAITING > 7 DAYS", over7, f"of these {over15} over 15 days",
                         colors.HexColor("#b91c1c"))]],
                  colWidths=[W / 4] * 4,
                  style=TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0),
                                    ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
    legend = Table([[P("<font size=7 color='#6b7280'>MR Date colour:</font>"),
                     P("<font size=7>&nbsp;waiting 8–15 days&nbsp;</font>"),
                     P("<font size=7>&nbsp;waiting over 15 days&nbsp;</font>"),
                     P(f"<font size=7 color='#6b7280'>In order: unit · MR date · MR no."
                       f"{' · one block per broker' if len(groups) > 1 else ''}</font>")]],
                   colWidths=[26 * mm, 30 * mm, 34 * mm, W - 90 * mm],
                   style=TableStyle([("BACKGROUND", (1, 0), (1, 0), AMBER_BG),
                                     ("BACKGROUND", (2, 0), (2, 0), RED_BG),
                                     ("LEFTPADDING", (0, 0), (-1, -1), 3),
                                     ("TOPPADDING", (0, 0), (-1, -1), 1.5),
                                     ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5)]))
    story = [tiles, Spacer(1, 3 * mm), legend, Spacer(1, 4 * mm)]

    def band(name, g):
        a7 = sum(1 for r in g if age(r) > 7)
        return Table([[P(f"<font color='white'><b>{_s(name)}</b></font>",
                         ParagraphStyle("bn", parent=bold, fontSize=9.5, leading=12)),
                       P(f"<font color='#f5cbd4'>{len(g)} MR{'s' if len(g) != 1 else ''} pending"
                         + (f" · {a7} over 7 days" if a7 else "")
                         + (f" · oldest {_dt(min(g, key=lambda r: _d(r.get('Mrdate')) or date.max).get('Mrdate'))}"
                            if g else "") + "</font>",
                         ParagraphStyle("bs", parent=base, alignment=2, fontSize=8))]],
                     colWidths=[W * 0.55, W * 0.45],
                     style=TableStyle([("BACKGROUND", (0, 0), (-1, -1), MAROON),
                                       ("LINEBELOW", (0, 0), (-1, -1), 1.5, GOLD),
                                       ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                                       ("LEFTPADDING", (0, 0), (-1, -1), 8),
                                       ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                                       ("TOPPADDING", (0, 0), (-1, -1), 4),
                                       ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
    if len(groups) > 1:
        # brokers with the oldest pending MR first
        def _oldest(n):
            ds = [d for d in (_d(r.get("Mrdate")) for r in groups[n]) if d]
            return (min(ds) if ds else date.min, n)
        for name in sorted(groups, key=_oldest):
            g = groups[name]
            story += [KeepTogether([band(name, g), table(g[:12])])]
            if len(g) > 12:
                story += [table(g[12:])]
            story += [Spacer(1, 5 * mm)]
    else:
        name = next(iter(groups)) if groups else title_name
        story += [band(name, rows), table(rows)]
    story += [Spacer(1, 3 * mm),
              Paragraph(f"<font color='#6b7280'>{SAP_NOTE}</font>",
                        ParagraphStyle("n", parent=base, fontSize=7))]
    doc.build(story)
    return path, {"mrs": len(rows), "brokers": len(groups), "over7": over7,
                  "oldest": f"{oldest:%d-%m-%y}" if oldest else ""}
