"""Broker arrival report (WhatsApp PDF) -- same look as the sauda report.

Input rows come from OData service ZDAILY_ARRIVAL_SRV (entity Arrival),
one row per gate-entry item. Only the columns the purchase desk chose for
brokers are printed:

  Lorry No · Agency · Marka · Grade · Bales · Quality Claim · New/Old ·
  Moisture · Dust · Degrade Reason · Remarks · MR No.

"Agency" is the consignor (Consign). Rows are grouped by arrival (gate)
date; totals per day and for the whole period.
"""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (BaseDocTemplate, Frame, KeepTogether,
                                PageTemplate, Paragraph, Spacer, Table,
                                TableStyle)

import config

NOTE = "Report based on initial findings, quality claim and MR is final."
SAP_NOTE = "* These are the findings from SAP. Do confirm with the Jute department if required."

# plant code -> mill name (used for the mill-wise sections)
MILLS = {"SHJM": "Hastings", "SSKT": "Shaktigarh", "SGJM": "Gondalpara",
         "HMPL": "Shaktigarh Trading", "MIJM": "India Jute"}


# one colour per mill, the same in every report
MILL_COLOURS = {"MIJM": "#FFF1A8",   # yellow
                "SHJM": "#F9CFDD",   # pink
                "SGJM": "#CDEFD6",   # green
                "SSKT": "#CFE2FA",   # blue
                "HMPL": "#FFFFFF"}   # white


def mill_colour(code):
    from reportlab.lib import colors as _c
    return _c.HexColor(MILL_COLOURS.get(str(code or "").strip().upper(), "#F3F4F6"))


def mill_label(code) -> str:
    c = str(code or "").strip().upper()
    return f"{c} · {MILLS[c]}" if c in MILLS else (c or "Mill not set")

MAROON = colors.Color(0x7f / 255, 0x00 / 255, 0x15 / 255)
MAROON2 = colors.Color(0.66, 0.086, 0.204)
INK = colors.Color(0x1f / 255, 0x23 / 255, 0x29 / 255)
GOLD = colors.Color(0.831, 0.647, 0.216)
GREEN1 = colors.Color(0.047, 0.384, 0.251)
GREEN2 = colors.Color(0.118, 0.541, 0.353)
ROSE = colors.Color(0.988, 0.945, 0.953)
ROSE2 = colors.Color(0.965, 0.84, 0.863)
MUTE = colors.Color(0.42, 0.45, 0.50)
LINE = colors.Color(0.83, 0.85, 0.88)
OKGREEN = colors.Color(0.07, 0.45, 0.25)


def _d(v) -> date | None:
    """OData V2 dates arrive as '/Date(1727136000000)/' -- or as a date."""
    if v in (None, ""):
        return None
    if isinstance(v, (date, datetime)):
        return v if isinstance(v, date) else v.date()
    s = str(v)
    if s.startswith("/Date("):
        ms = int(s[6:].split(")")[0].split("+")[0].split("-")[0])
        return datetime.utcfromtimestamp(ms / 1000).date()
    for f in ("%Y-%m-%d", "%d-%m-%Y", "%d.%m.%Y", "%Y%m%d"):
        try:
            return datetime.strptime(s[:10], f).date()
        except ValueError:
            pass
    return None


def _num(v) -> float:
    try:
        return float(str(v).strip() or 0)
    except ValueError:
        return 0.0


def _claim(q) -> str:
    q = str(q or "").strip()
    if not q:
        return "—"
    if q.upper() == "PASS":
        return "PASS"
    return f"{q}%" if q.replace(".", "").isdigit() else q


def make_page(PAGE, LM, RM, HEAD_H, title: str, period: str, note: str,
              mark: bool = True):
    """Page painter shared by the broker PDFs: group mark, title block,
    footer note. Returns the onPage callback."""
    def _page(c, doc_):
        c.saveState()
        top = PAGE[1] - 8 * mm
        parts = [p.strip() for p in str(config.GROUP_TITLE).split("/")
                 if p.strip()] if mark else []
        fills = [(MAROON, MAROON2, colors.white),
                 (GREEN1, GREEN2, colors.white),
                 (GOLD, colors.Color(0.92, 0.77, 0.41), INK)]
        chh, fs, track, pad = 12 * mm, 17, 2.6, 4.2 * mm
        sl = chh * 0.34
        x, yb = LM, top - chh - 3 * mm
        for i, p_ in enumerate(parts):
            c1, c2, fg = fills[i % 3]
            tw = c.stringWidth(p_, "Helvetica-Bold", fs) + track * (len(p_) - 1)
            w = tw + 2 * pad + sl
            pth = c.beginPath()
            pth.moveTo(x + sl, yb + chh); pth.lineTo(x + w, yb + chh)
            pth.lineTo(x + w - sl, yb); pth.lineTo(x, yb); pth.close()
            c.saveState(); c.clipPath(pth, stroke=0, fill=0)
            c.linearGradient(x, yb, x + w, yb, (c1, c2), extend=False)
            c.restoreState()
            c.saveState(); c.setFillColor(fg)
            t = c.beginText(x + (w - tw) / 2, yb + (chh - fs * 0.72) / 2)
            t.setFont("Helvetica-Bold", fs); t.setCharSpace(track)
            t.textOut(p_); t.setCharSpace(0); c.drawText(t)
            c.restoreState()
            x += w - sl + 1.6 * mm
        # title block
        yr = PAGE[1] - HEAD_H
        bx = PAGE[0] - 118 * mm
        s_ = HEAD_H * 0.45
        pth = c.beginPath()
        pth.moveTo(bx + s_, PAGE[1]); pth.lineTo(PAGE[0], PAGE[1])
        pth.lineTo(PAGE[0], yr); pth.lineTo(bx, yr); pth.close()
        c.setFillColor(MAROON); c.drawPath(pth, stroke=0, fill=1)
        c.saveState(); c.clipPath(pth, stroke=0, fill=0)
        c.setFillColor(MAROON2)
        for i in range(4):
            x0 = bx + 6 * mm + i * 7 * mm
            st = c.beginPath()
            st.moveTo(x0, yr); st.lineTo(x0 + 3 * mm, yr)
            st.lineTo(x0 + 3 * mm + s_, PAGE[1]); st.lineTo(x0 + s_, PAGE[1])
            st.close(); c.drawPath(st, stroke=0, fill=1)
        c.restoreState()
        c.setFillColor(colors.white); c.setFont("Helvetica-Bold", 16)
        c.drawRightString(PAGE[0] - RM, PAGE[1] - 13 * mm, title)
        c.setFillColor(colors.Color(0.96, 0.80, 0.84)); c.setFont("Helvetica", 10)
        c.drawRightString(PAGE[0] - RM, PAGE[1] - 19.5 * mm, period)
        c.setFillColor(GOLD); c.rect(0, yr - 1.2 * mm, PAGE[0], 1.2 * mm, stroke=0, fill=1)
        c.setFillColor(INK); c.rect(0, yr - 1.6 * mm, PAGE[0], 0.4 * mm, stroke=0, fill=1)
        # footer: the note on every page
        c.setStrokeColor(LINE); c.setLineWidth(0.4)
        c.line(LM, 12 * mm, PAGE[0] - RM, 12 * mm)
        c.setFillColor(MAROON); c.setFont("Helvetica-Bold", 8)
        if note:
                c.drawString(LM, 8 * mm, "Note: " + note)
        c.setFillColor(MUTE); c.setFont("Helvetica", 7.5)
        c.drawRightString(PAGE[0] - RM, 8 * mm,
                          f"{config.GROUP_TITLE + '  ·  ' if mark else ''}SaudaSetu  ·  "
                          f"{datetime.now():%d-%m-%Y %H:%M}  ·  Page {doc_.page}")
        c.setFillColor(MAROON); c.rect(0, 0, PAGE[0], 3 * mm, stroke=0, fill=1)
        c.setFillColor(GOLD); c.rect(0, 3 * mm, PAGE[0], 0.6 * mm, stroke=0, fill=1)
        c.restoreState()
    return _page



def broker_band(W, name, code, right_text):
    """Section heading for ONE broker inside a combined (several-broker)
    report: dark band, broker name + code left, his subtotal right."""
    from xml.sax.saxutils import escape
    st = ParagraphStyle("bb", fontName="Helvetica", fontSize=12.5, leading=15,
                        textColor=colors.white)
    left = (f"<font size=7.5 color='#d4a537'>BROKER"
            f"{('  ·  ' + escape(str(code))) if code else ''}</font><br/>"
            f"<b>{escape(str(name or ''))}</b>")
    t = Table([[Paragraph(left, st),
                Paragraph(right_text, ParagraphStyle("bbr", parent=st, fontSize=9,
                                                     leading=12, alignment=2))]],
              colWidths=[W * 0.45, W * 0.55])
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), INK),
                           ("LINEBEFORE", (0, 0), (0, 0), 5, GOLD),
                           ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                           ("TOPPADDING", (0, 0), (-1, -1), 6),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
                           ("LEFTPADDING", (0, 0), (0, 0), 10),
                           ("RIGHTPADDING", (-1, 0), (-1, 0), 10)]))
    return t


def broker_summary(W, headers, shares, rows, total):
    """Broker-wise summary table of a combined report (one row per broker
    + TOTAL). Values are plain text and escaped here."""
    from xml.sax.saxutils import escape
    cell = ParagraphStyle("bs_c", fontName="Helvetica", fontSize=8.6, leading=10.8,
                          textColor=INK)
    cr = ParagraphStyle("bs_r", parent=cell, alignment=2)
    hd = ParagraphStyle("bs_h", parent=cell, fontName="Helvetica-Bold", fontSize=7.4,
                        textColor=colors.white)
    hr = ParagraphStyle("bs_hr", parent=hd, alignment=2)
    tot = sum(shares)
    widths = [x / tot * W for x in shares]

    def P(v, i, bold=False, head=False):
        txt = escape(str(v))
        if head:
            return Paragraph(txt, hd if i < 2 else hr)
        return Paragraph(f"<b>{txt}</b>" if bold else txt, cell if i < 2 else cr)
    data = [[P(h, i, head=True) for i, h in enumerate(headers)]]
    data += [[P(v, i) for i, v in enumerate(r)] for r in rows]
    data.append([P(v, i, bold=True) for i, v in enumerate(total)])
    t = Table(data, colWidths=widths, repeatRows=1)
    st = [("BACKGROUND", (0, 0), (-1, 0), INK),
          ("LINEBELOW", (0, 0), (-1, 0), 1.2, GOLD),
          ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
          ("TOPPADDING", (0, 0), (-1, -1), 3.4), ("BOTTOMPADDING", (0, 0), (-1, -1), 3.4),
          ("LINEABOVE", (0, -1), (-1, -1), 1, MAROON),
          ("BACKGROUND", (0, -1), (-1, -1), ROSE2)]
    for i in range(1, len(data) - 1):
        st.append(("LINEBELOW", (0, i), (-1, i), 0.25, LINE))
        if i % 2 == 0:
            st.append(("BACKGROUND", (0, i), (-1, i), ROSE))
    t.setStyle(TableStyle(st))
    title = Paragraph("<b>BROKER-WISE SUMMARY</b>", ParagraphStyle(
        "bs_t", fontName="Helvetica-Bold", fontSize=9, textColor=MAROON, spaceAfter=3))
    return [title, t, Spacer(1, 6 * mm)]


def _clean_rows(rows: list[dict]) -> list[dict]:
    """Copies of the rows with every text value XML-escaped (PDF paragraphs
    are markup: a stray '<' in a remark must never break the report)."""
    from xml.sax.saxutils import escape
    out = []
    for r in rows or []:
        out.append({k: (escape(v.strip()) if isinstance(v, str) else v)
                    for k, v in r.items()})
    return out


def build_arrival_pdf(rows: list[dict], broker_name: str, d_from: date,
                      d_to: date, out_dir: Path, groups: list[dict] | None = None,
                      skipped: list[str] | None = None) -> Path:
    """One broker: `rows` + `broker_name` (unchanged layout).
    Several brokers on one number: `groups` = [{name, code, rows}] --
    combined totals first, a broker-wise summary, then one section per
    broker (its own day / mill tables and totals)."""
    from xml.sax.saxutils import escape
    if groups:
        groups = [{**g, "rows": _clean_rows(g.get("rows") or [])} for g in groups]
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
    one_day = d_from == d_to
    period = (f"{d_from:%d %B %Y}" if one_day
              else f"{d_from:%d %b %Y}  to  {d_to:%d %b %Y}")

    _page = make_page(PAGE, LM, RM, HEAD_H, "ARRIVAL REPORT", period, NOTE)

    fname = (f"Arrival_{d_from:%Y-%m-%d}.pdf" if one_day
             else f"Arrival_{d_from:%Y-%m-%d}_to_{d_to:%Y-%m-%d}.pdf")
    path = out_dir / fname
    doc = BaseDocTemplate(str(path), pagesize=PAGE, leftMargin=LM,
                          rightMargin=RM, topMargin=HEAD_H + 6 * mm,
                          bottomMargin=16 * mm, title="Arrival report",
                          subject=config.GROUP_TITLE)
    doc.addPageTemplates([PageTemplate(id="p", frames=[
        Frame(LM, 16 * mm, W, PAGE[1] - HEAD_H - 6 * mm - 16 * mm,
              leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)],
        onPage=_page)])

    cell = ParagraphStyle("c", fontName="Helvetica", fontSize=8.4, leading=10.5, textColor=INK)
    cellb = ParagraphStyle("cb", parent=cell, fontName="Helvetica-Bold")
    cellr = ParagraphStyle("cr", parent=cell, alignment=2)
    cellc = ParagraphStyle("cc", parent=cell, alignment=1)
    head = ParagraphStyle("h", parent=cellb, fontSize=7.4, leading=9, textColor=colors.white)
    headr = ParagraphStyle("hr", parent=head, alignment=2)
    headc = ParagraphStyle("hc", parent=head, alignment=1)
    h2 = ParagraphStyle("h2", fontName="Helvetica-Bold", fontSize=11.5, leading=14,
                        textColor=MAROON, spaceAfter=4)
    P = lambda t, s=cell: Paragraph("" if t is None else str(t), s)

    story = []

    # ---- the same view as ZRJARRIVAL (ALV layout of the purchase desk) ----
    def unit(r):
        return str(r.get("Unitm") or "").strip().upper() or "—"

    def by_unit(items):
        t: dict = {}
        for r in items:
            t[unit(r)] = t.get(unit(r), 0) + _num(r.get("Nobales"))
        order = sorted(t, key=lambda u: (u != "BL", u != "DR", u))
        return [(u, t[u]) for u in order]

    def units_txt(items, bold=False):
        parts = [f"{v:,.0f} {u}" for u, v in by_unit(items)]
        return "  ·  ".join(f"<b>{x}</b>" if bold else x for x in parts) or "—"

    lorries = len({(r.get("Zgpno"), r.get("Lorry")) for r in rows})
    if multi:
        story.append(Paragraph(f"Raw Jute Daily Arrival Quality Report — "
                               f"<b>{len(groups)} brokers</b>", h2))
        story.append(Paragraph(" · ".join(
            f"<b>{escape(g['name'])}</b>" + (f" ({g['code']})" if g.get("code") else "")
            for g in groups), ParagraphStyle("bn", parent=cell, fontSize=9, leading=12,
                                             spaceAfter=5)))
    else:
        story.append(Paragraph(f"Raw Jute Daily Arrival Quality Report — <b>{broker_name}</b>", h2))

    def kpi(v, lab):
        return [Paragraph(f"<b>{v}</b>", ParagraphStyle("k", fontName="Helvetica-Bold",
                          fontSize=15, textColor=MAROON, alignment=1, leading=18)),
                Paragraph(lab, ParagraphStyle("kl", fontName="Helvetica-Bold", fontSize=7,
                          alignment=1, leading=9, textColor=MUTE))]
    ks = [kpi(lorries, "TOTAL NO. LORRIES")]
    UNIT_WORD = {"BL": "NO. OF BALES", "DR": "NO. OF DRUMS", "HBL": "NO. OF HALF BALES"}
    for u, v in by_unit(rows):
        ks.append(kpi(f"{v:,.0f}", UNIT_WORD.get(u, f"NO. OF {u}")))
    ks.append(kpi(f"{datetime.now():%d.%m.%Y %H:%M}", "RUN DATE & TIME"))
    GAP = 3 * mm
    tw_ = (W - GAP * (len(ks) - 1)) / len(ks)
    r1, r2, cw = [], [], []
    for i, k in enumerate(ks):
        if i:
            r1.append(""); r2.append(""); cw.append(GAP)
        r1.append(k[0]); r2.append(k[1]); cw.append(tw_)
    kt = Table([r1, r2], colWidths=cw)
    tone = [MAROON, GREEN1, GOLD, INK, MAROON, GREEN1]
    kst = [("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
           ("TOPPADDING", (0, 0), (-1, 0), 8), ("BOTTOMPADDING", (0, 1), (-1, 1), 7)]
    for i in range(len(ks)):
        c_ = i * 2
        kst += [("BACKGROUND", (c_, 0), (c_, 1), ROSE),
                ("LINEABOVE", (c_, 0), (c_, 0), 2.6, tone[i % len(tone)]),
                ("BOX", (c_, 0), (c_, 1), 0.4, ROSE2)]
    kt.setStyle(TableStyle(kst))
    story += [kt, Spacer(1, 5 * mm)]

    if not rows:
        story.append(Paragraph("No lorries arrived in this period.", cellb))
        doc.build(story)
        return path

    small = ParagraphStyle("sm", parent=cell, fontSize=7.3, leading=9)
    smallb = ParagraphStyle("smb", parent=small, fontName="Helvetica-Bold")
    smallr = ParagraphStyle("smr", parent=small, alignment=2)
    smallbr = ParagraphStyle("smbr", parent=smallb, alignment=2)
    smallc = ParagraphStyle("smc", parent=small, alignment=1)
    hd = ParagraphStyle("hd", parent=head, fontSize=6.6, leading=8)
    hdr = ParagraphStyle("hdr", parent=hd, alignment=2)
    hdc = ParagraphStyle("hdc", parent=hd, alignment=1)
    # the columns the purchase desk chose for brokers (ZRJARRIVAL titles);
    # the broker's name is in the heading, so no Broker Name column
    cols = [("Lorry No.", 8.0, hd), ("Agency", 9.0, hd), ("Marks", 7.4, hd),
            ("Grade", 5.4, hd), ("No. Of Bales", 6.4, hdr), ("Quality Clm(%)", 6.0, hdc),
            ("Moisture (%)", 5.6, hdr), ("Dust (%)", 4.4, hdr),
            ("Degrade Reason", 10.0, hd), ("Remarks", 8.6, hd),
            ("Ins. Status", 6.4, hdc), ("PO No.", 8.0, hd), ("MR No.", 8.0, hd)]
    tot = sum(c[1] for c in cols)
    widths = [c[1] / tot * W for c in cols]
    NC = len(cols)
    BALES = 4                                   # column index of No. Of Bales

    def srno(r):
        return str(r.get("Jgate") or "").strip().lstrip("0")

    def srkey(r):
        j = srno(r)
        return (0, int(j)) if j.isdigit() else (1, j or str(r.get("Zgpno") or ""))

    def num0(v):
        return f"{_num(v):,.0f}"

    def day_tables(rows):
        out = []
        by_day: dict = {}
        for r in rows:
            by_day.setdefault(_d(r.get("Gatedate")), []).append(r)
        for day in sorted(by_day, key=lambda x: x or date.min, reverse=True):
            items = by_day[day]
            d_lor = len({(r.get("Zgpno"), r.get("Lorry")) for r in items})
            band = Table([[Paragraph(
                (f"<font size=7.5 color='#f2c4cc'>JUTE ARRIVAL DATE</font><br/><b>{day:%d.%m.%Y}</b>"
                 if day else "<b>Arrival date not set</b>"),
                ParagraphStyle("b", parent=cell, fontSize=12.5, leading=15, textColor=colors.white)),
                Paragraph(f"Total No. Lorries: <b>{d_lor}</b>  ·  {units_txt(items, True)}",
                          ParagraphStyle("bs", parent=cell, alignment=2, fontSize=9,
                                         textColor=colors.white))]],
                colWidths=[W * 0.4, W * 0.6])
            band.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), MAROON),
                                      ("LINEBEFORE", (0, 0), (0, 0), 4, GOLD),
                                      ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                                      ("TOPPADDING", (0, 0), (-1, -1), 5),
                                      ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                                      ("LEFTPADDING", (0, 0), (0, 0), 9),
                                      ("RIGHTPADDING", (-1, 0), (-1, 0), 9)]))
            data = [[band] + [""] * (NC - 1), [P(c[0], c[2]) for c in cols]]
            st = [("SPAN", (0, 0), (-1, 0)),
                  ("LEFTPADDING", (0, 0), (-1, 0), 0), ("RIGHTPADDING", (0, 0), (-1, 0), 0),
                  ("TOPPADDING", (0, 0), (-1, 0), 0), ("BOTTOMPADDING", (0, 0), (-1, 0), 4),
                  ("BACKGROUND", (0, 1), (-1, 1), INK),
                  ("LINEBELOW", (0, 1), (-1, 1), 1.2, GOLD),
                  ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                  ("TOPPADDING", (0, 1), (-1, -1), 3), ("BOTTOMPADDING", (0, 1), (-1, -1), 3),
                  ("LEFTPADDING", (0, 1), (-1, -1), 3.5), ("RIGHTPADDING", (0, 1), (-1, -1), 3.5)]
            # MILL-WISE: one sub-heading per mill, then its lorries in the same
            # order as ZRJARRIVAL (by Jute Sr No.)
            mills: dict = {}
            for r in items:
                mills.setdefault(str(r.get("Werks") or "").strip().upper(), []).append(r)
            for mc in sorted(mills, key=lambda m: (m == "", m)):
              m_items = mills[mc]
              m_lor = len({(r.get("Zgpno"), r.get("Lorry")) for r in m_items})
              mrow = [Paragraph(f"<b>{mill_label(mc)}</b>   "
                                f"<font color='#6b7280'>{m_lor} lorr{'y' if m_lor == 1 else 'ies'}"
                                f"  ·  {units_txt(m_items)}</font>",
                                ParagraphStyle("mh", parent=cell, fontSize=8.8, leading=11,
                                               textColor=MAROON))] + [""] * (NC - 1)
              data.append(mrow)
              k = len(data) - 1
              st += [("SPAN", (0, k), (-1, k)), ("BACKGROUND", (0, k), (-1, k), mill_colour(mc)),
                     ("LINEBEFORE", (0, k), (0, k), 3, MAROON),
                     ("BOX", (0, k), (-1, k), 0.4, LINE),
                     ("TOPPADDING", (0, k), (-1, k), 4), ("BOTTOMPADDING", (0, k), (-1, k), 4)]
              groups: dict = {}
              for r in m_items:
                groups.setdefault(srno(r) or f"~{r.get('Zgpno')}", []).append(r)
              for gk in sorted(groups, key=lambda k: srkey(groups[k][0])):
                g = sorted(groups[gk], key=lambda r: (str(r.get("Zgpno")), str(r.get("Subgr")),
                                                       str(r.get("Item"))))
                first = True
                for r in g:
                    q = str(r.get("Quality") or "").strip()
                    qst = ParagraphStyle("q", parent=smallc, fontName="Helvetica-Bold",
                                         textColor=OKGREEN if q.upper() == "PASS" else MAROON)
                    mr = str(r.get("Mrnum") or "").strip()
                    data.append([
                        P((r.get("Lorry") or "") if first else "", smallb),
                        P((r.get("Mukam") or "") if first else "", small),
                        P((r.get("Marka") or "") if first else "", small),
                        P(r.get("Grade") or "", small),
                        P(f"{num0(r.get('Nobales'))} {unit(r) if unit(r) != '—' else ''}".strip(), smallr),
                        P(q, qst),
                        P(num0(r.get("Moist")) if str(r.get("Moist") or "").strip() else "", smallr),
                        P(num0(r.get("Dust")) if str(r.get("Dust") or "").strip() else "", smallr),
                        P(r.get("Dreason") or "", small),
                        P(r.get("Remarks") or "", small),
                        P(r.get("Istatus") or "", smallc),
                        P(str(r.get("Ponum") or "").strip().lstrip("0") and str(r.get("Ponum")).strip() or "", small),
                        P(mr if mr.strip("0") else "Pending",
                          small if mr.strip("0") else ParagraphStyle("pm", parent=small, textColor=MUTE)),
                    ])
                    st.append(("LINEBELOW", (0, len(data) - 1), (-1, len(data) - 1), 0.2, LINE))
                    first = False
            for u, v in by_unit(items):         # day total per unit (BL and DR apart)
                row = [P("")] * NC
                row[0] = P("TOTAL", smallb)
                row[BALES] = P(f"{v:,.0f} {u}", smallbr)
                data.append(row)
                k = len(data) - 1
                st += [("BACKGROUND", (0, k), (-1, k), ROSE2),
                       ("LINEABOVE", (0, k), (-1, k), 0.6, MAROON)]
            t = Table(data, colWidths=widths, repeatRows=2)
            t.setStyle(TableStyle(st))
            out += [t, Spacer(1, 5 * mm)]
        return out

    def _lor(items):
        return len({(r.get("Zgpno"), r.get("Lorry")) for r in items})

    if not multi:
        story += day_tables(rows)
        by_day = {_d(r.get("Gatedate")) for r in rows}
    else:
        by_day = {_d(r.get("Gatedate")) for r in rows}
        story += broker_summary(
            W, ["BROKER", "CODE", "LORRIES", "BALES / DRUMS"], [9, 3, 2.5, 6],
            [[g["name"], g.get("code") or "—", f"{_lor(g['rows'])}",
              units_txt(g["rows"]) if g["rows"] else "—"] for g in groups],
            ["TOTAL", "", f"{lorries}", units_txt(rows)])
        for g in groups:
            gr = g["rows"]
            story.append(broker_band(
                W, g["name"], g.get("code"),
                (f"Lorries: <b>{_lor(gr)}</b>  ·  {units_txt(gr, True)}")
                if gr else "No arrivals in this period"))
            story.append(Spacer(1, 3 * mm))
            story += day_tables(gr) if gr else [Spacer(1, 3 * mm)]
        for line in skipped or []:
            story.append(Paragraph(f"<b>Not included:</b> {escape(line)}",
                                   ParagraphStyle("sk", parent=cell, fontSize=9,
                                                  textColor=MAROON, spaceAfter=3)))

    if len(by_day) > 1 or multi:
        story.append(Paragraph(
            f"<b>Grand total:</b> {lorries} lorries  ·  {units_txt(rows, True)}",
            ParagraphStyle("gt", parent=cell, fontSize=10, leading=13, textColor=INK)))
        story.append(Spacer(1, 3 * mm))
    story.append(KeepTogether([Paragraph(
        f"<b>Note:</b> {NOTE}<br/>{SAP_NOTE}",
        ParagraphStyle("n", parent=cell, fontSize=9.5, leading=13, textColor=MAROON,
                       backColor=ROSE, borderColor=ROSE2, borderWidth=0.6,
                       borderPadding=7))]))
    doc.build(story)
    return path
