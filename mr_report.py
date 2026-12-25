"""PERFORMA REPORT -- the MR for brokers on WhatsApp, in the printed MR's
format (ZMM_MR_MASS_PRINT), STRICTLY one A4 landscape page per MR.

Blocks, top to bottom, as on the print:
  settlement strip . party grid (account / consignor / broker / Ex./From /
  lorry with codes, JCI DI, contract, MR no, G.No, Jute Sr. No, CH.No,
  Ruka No and their dates) . items (bales, grade, crop year / marka,
  challan & actual weight, purc. price @ P.Q., gross, moisture & dust claim,
  quality claim, total claim, net) . pay terms / mukam / marka / remarks
  with late delivery, short/excess, misc, lump-sum, final value, advance,
  amount payable . Ex./From with details of buying and the basis line.
The look is the one of all SaudaSetu reports. Every MR is fitted to one
page: if it has many lines, the type and spacing shrink until it fits.
"""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (BaseDocTemplate, Frame, PageBreak, PageTemplate,
                                Paragraph, Spacer, Table, TableStyle)

import config
from arrival_report import (GOLD, INK, LINE, MAROON, MUTE, ROSE, ROSE2, SAP_NOTE,
                            _d, _num, make_page, mill_colour, mill_label)

TITLE = "PERFORMA REPORT"
NOTE = ("Bill will be accepted only against the hard-copy MR signed by the "
        "Raw Jute Department. This MR is for information purpose only.")
GRID = colors.Color(0.86, 0.80, 0.82)        # soft rose-grey grid lines
SOFT = colors.Color(0.975, 0.976, 0.98)


def _s(v) -> str:
    return escape(str(v or "").strip())


def _t(v) -> str:
    """SAP text typed by hand: drop stray trailing marks ("NO MARK`", "HARIPAL.")"""
    return escape(str(v or "").strip().rstrip("`'\".,;: ").strip())


def _dt(v) -> str:
    d = _d(v)
    return f"{d:%d.%m.%Y}" if d else ""


def _amt(v) -> str:
    """whole rupees, as the printed MR (853,830)"""
    return f"{round(_num(v)):,.0f}"


def _amt_blank(v) -> str:
    """footer amounts: blank when zero, as the print"""
    x = _num(v)
    return f"{round(x):,.0f}" if x else ""


def _code(v) -> str:
    return str(v or "").strip().lstrip("0")


def _mktg(h: dict, settled: bool) -> str:
    """The MR print's marketing line (ZMM_MR_MASS_PRINT, 'REMARKS FOR
    MARKETING', added 27.08.26): for areas SN / SB / NR -- exactly the MRs
    whose marketing remark reads '*CHALLAN AND MARKETING PAID RECEIPT
    ATTACHED WITH MR*' -- MKTG.AMT.SH.BE RS. ceil(final value x 85/100/100)
    SHORT RS.__________"""
    import math
    if not settled or "MARKETING" not in str(h.get("Mrrem") or "").upper():
        return ""
    fv = _num(str(h.get("Finalvalue") or "").replace(",", ""))   # '1,23,456.50' too
    if fv <= 0:
        return ""
    amt = math.ceil(round(fv * 85 / 100 / 100, 6))
    return f"MKTG.AMT.SH.BE RS.{amt} SHORT RS.__________"


def _buying(raw: str) -> list:
    out = []
    for part in str(raw or "").split("|"):
        f = [x.strip() for x in part.split(";")]
        if len(f) >= 5 and f[0]:
            out.append((f[0], _num(f[1]), _num(f[2]), _num(f[3]), _num(f[4])))
    return out


# ---- one order everywhere: UNIT (mill), then MR date, then MR number --
# (a mill's MR register is kept that way, so the report matches it)
_UNIT_KEYS = ("Werks", "Plant", "Unitcode", "Unit_code", "Millcode", "Mill",
              "Unitname", "Bukrs")


def unit_of(r: dict) -> str:
    for k in _UNIT_KEYS:
        v = str((r or {}).get(k) or "").strip().upper()
        if v:
            return v
    return ""


def _mrno_key(v):
    s = str(v or "").strip()
    return (0, int(s), "") if s.isdigit() else (1, 0, s)


def mr_order_key(r: dict):
    """Sort key: unit, MR date, MR number (numeric)."""
    return (unit_of(r), _d(r.get("Mrdate")) or date.max, _mrno_key(r.get("Mrno")))


def build_mr_pdf(rows: list[dict], broker_name: str, d_from: date, d_to: date,
                 out_dir: Path, groups: list | None = None,
                 skipped: list | None = None) -> tuple[Path, dict]:
    if groups:
        rows = [r for g in groups for r in (g.get("rows") or [])]
    rows = [{k: v for k, v in r.items() if k != "__metadata"} for r in rows or []]
    out_dir.mkdir(parents=True, exist_ok=True)
    PAGE = landscape(A4)
    LM = RM = 10 * mm
    W = PAGE[0] - LM - RM
    HEAD_H = 24 * mm
    TOPM, BOTM = HEAD_H + 3.5 * mm, 11 * mm
    FRAME_H = PAGE[1] - TOPM - BOTM
    span = (f"{d_from:%d-%m-%y}" if d_from == d_to else f"{d_from:%d-%m-%y}_to_{d_to:%d-%m-%y}")
    path = out_dir / f"Performa_Report_{span}.pdf"
    if path.exists():                       # same dates twice: keep both files
        path = out_dir / f"Performa_Report_{span}_{datetime.now():%H%M%S}.pdf"
    period = (f"Settled on {d_from:%d %b %Y}" if d_from == d_to
              else f"Settled {d_from:%d %b %Y} to {d_to:%d %b %Y}")
    doc = BaseDocTemplate(str(path), pagesize=PAGE, leftMargin=LM, rightMargin=RM,
                          topMargin=TOPM, bottomMargin=BOTM,
                          title="Performa Report (MR)", subject=config.GROUP_TITLE)
    doc.addPageTemplates([PageTemplate(id="p", frames=[
        Frame(LM, BOTM, W, FRAME_H, leftPadding=0, rightPadding=0,
              topPadding=0, bottomPadding=0)],
        onPage=make_page(PAGE, LM, RM, HEAD_H, TITLE, period, "", mark=False))])

    by_mr: dict = {}
    for r in rows:
        # one MR = unit + MR number (two mills never share a block)
        by_mr.setdefault(f'{unit_of(r)}|{str(r.get("Mrno") or "")}', []).append(r)
    # unit by unit, then MR date, then MR number -- easy to match the register
    order = sorted(by_mr, key=lambda k: mr_order_key(by_mr[k][0]))

    def page_for(k: str, sc: float) -> list:
        """All blocks of one MR at type scale `sc` (1.0 = normal)."""
        its = sorted(by_mr[k], key=lambda r: str(r.get("Item") or "").zfill(6))
        h = its[0]
        settled = any(str(r.get("Settled") or "").upper() == "X" for r in its)
        mc = str(h.get("Werks") or "").strip().upper()
        fs, ld = 8.0 * sc, 10.0 * sc
        pad = max(1.2, 2.6 * sc)
        base = ParagraphStyle("b", fontName="Helvetica", fontSize=fs, leading=ld, textColor=INK)
        bold = ParagraphStyle("bb", parent=base, fontName="Helvetica-Bold")
        lab = ParagraphStyle("l", parent=base, fontName="Helvetica-Bold", textColor=MAROON,
                             fontSize=fs * 0.94, leading=ld * 0.94)
        labr = ParagraphStyle("lr", parent=lab, alignment=2)
        labc = ParagraphStyle("lc", parent=lab, alignment=1)
        num = ParagraphStyle("n", parent=base, alignment=2)
        numb = ParagraphStyle("nb", parent=bold, alignment=2)
        hd = ParagraphStyle("h", parent=bold, textColor=colors.white, alignment=1,
                            fontSize=fs * 0.92, leading=ld * 0.92)
        cen = ParagraphStyle("c", parent=base, alignment=1)

        def P(t, st=base):
            return Paragraph(str(t), st)

        def money(v, st=num):
            return P(_amt(v) if settled else "–", st)

        out = []
        # ---- 1. head of the MR, as the print (in the mill's colour)
        sd = _d(h.get("Settldate"))
        st_ = str(h.get("Settltime") or "")
        tm = ""
        if st_.startswith("PT"):                       # OData time PT10H35M35S
            import re as _re
            parts = {u: int(v) for v, u in _re.findall(r"(\d+)([HMS])", st_)}
            tm = f" {parts.get('H', 0):02d}:{parts.get('M', 0):02d}:{parts.get('S', 0):02d}"
        comp = _s(h.get("Company")) or mill_label(mc)
        line2 = " &nbsp;||&nbsp; ".join(x for x in (
            f"UNIT : {_s(h.get('Unitname'))}" if h.get("Unitname") else "",
            f"CIN : {_s(h.get('Cin'))}" if h.get("Cin") else "",
            f"GSTIN : {_s(h.get('Gstin'))}" if h.get("Gstin") else "") if x)
        head_t = Table([
            [P(f"<b>Settlement Date:</b> {f'{sd:%d.%m.%Y}' + tm if sd else '–'}", base),
             P(f"<b>{comp}</b>", ParagraphStyle("co", parent=bold, alignment=1,
                                               fontSize=fs * 1.45, leading=ld * 1.45,
                                               textColor=MAROON)),
             P("<font color='#11734a'><b>SETTLED</b></font>" if settled
               else "<font color='#9a3412'><b>NOT SETTLED YET</b></font>", num)],
            ["", P(line2, cen), ""],
            [P(f"<b>{mill_label(mc)}</b>", base),
             P(f"REGD. OFFICE &amp; MILLS : {_s(h.get('Regdoffice'))}" if h.get("Regdoffice")
               else "", cen),
             P(f"<b>{_s(h.get('Lorryseq'))}</b>", ParagraphStyle("ls", parent=bold, alignment=2,
                                                                 fontSize=fs * 1.2))]],
            colWidths=[W * 0.24, W * 0.52, W * 0.24])
        head_t.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), mill_colour(mc)),
            ("LINEBEFORE", (0, 0), (0, -1), 3.5, MAROON), ("BOX", (0, 0), (-1, -1), 0.5, GRID),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), max(0.8, 1.6 * sc)),
            ("BOTTOMPADDING", (0, 0), (-1, -1), max(0.8, 1.6 * sc)),
            ("LEFTPADDING", (0, 0), (-1, -1), 7), ("RIGHTPADDING", (0, 0), (-1, -1), 7)]))
        out += [head_t, Spacer(1, 2 * mm * sc)]

        # ---- 2. party grid -- 5 rows x 10 columns, as the print
        def nc(nm):
            return P(f"<b>{_s(nm)}</b>" if nm else "")
        g = [
            [P("ACCOUNT:", labr), nc(h.get("Accountname")), "", P(_s(h.get("Panaccount")) if (h.get("Accountname") or _code(h.get("Accountno"))) else "", cen),
             P("Code No.", lab),
             P(_code(h.get("Accountno"))), P("MR No.:", labr), P(f"<b>{_s(k.split('|', 1)[-1])}</b>"),
             P("MR DATE:", labr), P(_dt(h.get("Mrdate")))],
            [P("CONSIGNOR:", labr), nc(h.get("Consignor")), "", P(_s(h.get("Panconsign")) if (h.get("Consignor") or _code(h.get("Consigncode"))) else "", cen),
             P("Code No.", lab),
             P(_code(h.get("Consigncode"))), P("G.No.:", labr), P(_s(h.get("Godown"))),
             P("G.Sr.No.:", labr), P(_s(h.get("Gateno")))],
            [P("BROKER:", labr), nc(h.get("Brokername")), "", P(_s(h.get("Panbroker")), cen),
             P("Code No.", lab),
             P(_code(h.get("Broker"))), P("Jute Sr. No.:", labr), P(_s(h.get("Jutesrno"))),
             P("GATE DATE:", labr), P(_dt(h.get("Gatedate")))],
            [P("Ex./FROM:", labr), P(_t(h.get("Mukam"))), P("JCI DI", labr),
             P(_s(h.get("Jcidino"))), P("CONT No.:", labr), P(_s(h.get("Contno"))),
             P("CH.No.:", labr), P(_s(h.get("Challanno"))), P("CHALLAN DATE:", labr),
             P(_dt(h.get("Challandate")))],
            [P("LORRY No.:", labr), P(f"<b>{_s(h.get('Lorry'))}</b>"), P("JCI DI DATE:", labr),
             P(_dt(h.get("Jcididate"))), P("CONT. DATE:", labr), P(_dt(h.get("Contdate"))),
             P("Ruka No.:", labr), P(_s(h.get("Ponumber"))), P("RUKA DATE:", labr),
             P(_dt(h.get("Rukadate")) or _dt(h.get("Podate")))],
        ]
        fr = [0.085, 0.145, 0.078, 0.092, 0.075, 0.095, 0.092, 0.12, 0.093, 0.125]
        gt = Table(g, colWidths=[f * W for f in fr])
        gt.setStyle(TableStyle([
            ("SPAN", (1, 0), (2, 0)), ("SPAN", (1, 1), (2, 1)), ("SPAN", (1, 2), (2, 2)),
            ("GRID", (0, 0), (-1, -1), 0.4, GRID), ("BOX", (0, 0), (-1, -1), 0.8, MAROON),
            ("BACKGROUND", (0, 0), (0, -1), ROSE), ("BACKGROUND", (6, 0), (6, -1), ROSE),
            ("BACKGROUND", (8, 0), (8, -1), ROSE), ("BACKGROUND", (4, 0), (4, 2), ROSE),
            ("BACKGROUND", (2, 3), (2, 4), ROSE), ("BACKGROUND", (4, 3), (4, 4), ROSE),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), pad), ("BOTTOMPADDING", (0, 0), (-1, -1), pad),
            ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4)]))
        out += [gt, Spacer(1, 2 * mm * sc)]

        # ---- 3. items -- the print's columns
        pset = (f"{_num(h.get('Psetprice')):.2f}<br/>PSet {_s(h.get('Priceset')) or '0'}"
                if (h.get("Psetprice") or h.get("Priceset")) else "")
        H1 = ["NO. OF BALES<br/>HBL/DS", "GRADE<br/>VARIETY<br/>QUALITY", "CROP YEAR<br/>MARKA",
              "WEIGHT IN QTLS", "", "PURC.<br/>PRICE Rs @<br/>P.Q.", "GROSS<br/>AMOUNT Rs.",
              "MOISTURE AND DUST CLAIM", "", "", "QUALITY CLAIM", "", "",
              "TOTAL CLAIM<br/>AMT (Rs.)", "NET AMOUNT<br/>(Rs.)"]
        H2 = ["", "", _s(h.get("Cropyear")), "CHALLAN<br/>WEIGHT", "ACTUAL<br/>WEIGHT", pset, "",
              "TOTAL %", "CLAIM %", "CLAIM Rs.", "CLAIM %", "Per Qtl @<br/>Rs.", "CLAIM Rs.", "", ""]
        it = [[P(x, hd) for x in H1], [P(x, hd) for x in H2]]
        for r in its:
            u = str(r.get("Unit") or "").strip().upper()
            it.append([
                P(f"{_num(r.get('Bales')):,.0f} {_s(u)}", num),
                P(f"<b>{_s(r.get('Grade'))}</b>", cen),
                P(_t(r.get("Marka")) or "No Marka", cen),
                P(f"{_num(r.get('Challanwt')):,.2f}", num),
                P(f"<b>{_num(r.get('Actualwt')):,.2f}</b>", num),
                money(r.get("Rate")), money(r.get("Gross")),
                *((P("PASS", cen), P("PASS", cen))
                  if (not _num(r.get("Mdclmpct")) and not _num(r.get("Mdclaim")))
                  else (P(f"{_num(r.get('Mdpct')):g}", num), P(f"{_num(r.get('Mdclmpct')):g}", num))),
                money(r.get("Mdclaim")),
                P(f"{_num(r.get('Qcpct')):g}", num), money(r.get("Qcperqtl")),
                money(r.get("Qcclaim")), money(r.get("Totclaim")),
                money(r.get("Netamt"), numb)])
        S = lambda f: sum(_num(r.get(f)) for r in its)
        units = {}
        for r in its:
            u_ = str(r.get("Unit") or "").strip().upper()
            units[u_] = units.get(u_, 0) + _num(r.get("Bales"))
        bales_tot = "<br/>".join(f"{v:,.0f} {u_}" for u_, v in units.items())
        it.append([P(f"<b>{bales_tot}</b>", num), "", P("<b>TOTAL</b>", cen), P(f"{S('Challanwt'):,.2f}", numb),
                   P(f"{S('Actualwt'):,.2f}", numb), "", money(S("Gross"), numb), "", "",
                   money(S("Mdclaim"), numb), "", "", money(S("Qcclaim"), numb),
                   money(S("Totclaim"), numb), money(S("Netamt"), numb)])
        n = len(it)
        fr = [0.07, 0.065, 0.075, 0.07, 0.07, 0.075, 0.08,
              0.055, 0.055, 0.07, 0.055, 0.065, 0.07, 0.075, 0.08]
        tot = sum(fr)
        itb = Table(it, colWidths=[f / tot * W for f in fr])
        ist = [("BACKGROUND", (0, 0), (-1, 1), INK), ("LINEBELOW", (0, 1), (-1, 1), 1.1, GOLD),
               ("SPAN", (3, 0), (4, 0)), ("SPAN", (7, 0), (9, 0)), ("SPAN", (10, 0), (12, 0)),
               ("SPAN", (0, 0), (0, 1)), ("SPAN", (1, 0), (1, 1)),
               ("SPAN", (6, 0), (6, 1)), ("SPAN", (13, 0), (13, 1)), ("SPAN", (14, 0), (14, 1)),
               ("INNERGRID", (0, 0), (-1, 1), 0.3, colors.Color(1, 1, 1, 0.25)),
               ("GRID", (0, 2), (-1, -1), 0.35, GRID), ("BOX", (0, 0), (-1, -1), 0.8, MAROON),
               ("BACKGROUND", (0, n - 1), (-1, n - 1), ROSE2),
               ("LINEABOVE", (0, n - 1), (-1, n - 1), 0.9, MAROON),
               ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
               ("TOPPADDING", (0, 0), (-1, -1), pad), ("BOTTOMPADDING", (0, 0), (-1, -1), pad),
               ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 4)]
        for i in range(2, n - 1):
            if i % 2 == 1:
                ist.append(("BACKGROUND", (0, i), (-1, i), SOFT))
        itb.setStyle(TableStyle(ist))
        out += [itb, Spacer(1, 2 * mm * sc)]

        # ---- 4. pay terms / mukam / marka | deductions
        markas = _t(h.get("Pomarka")) or "No Marka"          # the print: the PO's marka
        dd = lambda key: (P(_amt_blank(h.get(key)), num) if settled else P("–", num))
        days = _num(h.get("Latedays"))
        fg = [
            [P("PAY TERMS", labc), P("Late Delivery @Rs.", labc),
             P(f"{_num(h.get('Ldrate')):,.2f}", num), P("Per day", labc),
             P(f"{days:,.0f}" if days else "", num), P("days", labc), P("Rs.(-)", labc),
             dd("Ldclaim")],
            [P(_s(h.get("Payterms")) or "–", cen), P("Short/Excess Claim", labc),
             P(_s(h.get("Sctext")), cen), "", "", "",
             P("Rs.(+/-)", labc), dd("Scclaim")],
            [P("MUKAM/AREA", labc), P("Misc. Claim", labc), P(_s(h.get("Misctext")), cen),
             "", "", "", P("Rs.(-)", labc), dd("Dedmisc")],
            [P(_t(h.get("Pomukam") or h.get("Mukam")) or "–", cen), P("Lum-Sum Claim", labc),
             P(_s(h.get("Lumptext")), cen), "", "", "", P("Rs.(-)", labc), dd("Lumpsum")],
            ["", P("FINAL VALUE", labc), "", "", "", "", P("Rs.(=)", labc),
             P(f"<b>{_amt(h.get('Finalvalue'))}</b>" if settled else "–", num)],
            [P("MARKA", labc), P("Advance (IF ANY)", labc), "", "", "", "", P("Rs.(-)", labc),
             P("", num)],
            [P(markas, cen), P("<font color='#7F0015'>AMOUNT PAYABLE</font>",
                               ParagraphStyle("ap", parent=bold, alignment=1)), "", "", "", "",
             P("Rs.(=)", labc), P("", num)],
            [P("REMARKS -", labc), P(_s(h.get("Remarks")) or "", base), "", "", "", "", "", ""],
            ["", P((f"<b>{_s(h.get('Mrrem'))}</b>" if h.get("Mrrem") else "")
                   + ("&nbsp;&nbsp;&nbsp;&nbsp;" if h.get("Mrrem") and h.get("Trfnote") else "")
                   + (f"<b>{_s(h.get('Trfnote'))}</b>" if h.get("Trfnote") else ""),
                   ParagraphStyle("mk", parent=base, textColor=MAROON)),
             "", "", "", P(_mktg(h, settled), ParagraphStyle("mg", parent=bold, alignment=2,
                                                           textColor=MAROON)), "", ""],
        ]
        fr = [0.18, 0.17, 0.10, 0.07, 0.10, 0.08, 0.10, 0.20]
        ft = Table(fg, colWidths=[f * W for f in fr])
        fst = [("GRID", (0, 0), (-1, -1), 0.4, GRID), ("BOX", (0, 0), (-1, -1), 0.8, MAROON),
               ("BACKGROUND", (0, 0), (0, 0), ROSE), ("BACKGROUND", (0, 2), (0, 2), ROSE),
               ("BACKGROUND", (0, 5), (0, 5), ROSE), ("BACKGROUND", (0, 7), (0, 7), ROSE),
               ("BACKGROUND", (1, 0), (1, 6), ROSE), ("BACKGROUND", (6, 0), (6, 6), ROSE),
               ("BACKGROUND", (3, 0), (3, 0), ROSE), ("BACKGROUND", (5, 0), (5, 0), ROSE),
               ("BACKGROUND", (1, 4), (-1, 4), SOFT), ("LINEABOVE", (1, 4), (-1, 4), 0.8, INK),
               ("BACKGROUND", (1, 6), (-1, 6), ROSE2), ("LINEABOVE", (1, 6), (-1, 6), 0.9, MAROON),
               ("SPAN", (1, 7), (-1, 7)), ("SPAN", (1, 8), (4, 8)), ("SPAN", (5, 8), (-1, 8)),
               ("SPAN", (0, 7), (0, 8)),
               ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
               ("TOPPADDING", (0, 0), (-1, -1), pad), ("BOTTOMPADDING", (0, 0), (-1, -1), pad),
               ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4)]
        for rr in range(1, 7):
            fst.append(("SPAN", (2, rr), (5, rr)))
        ft.setStyle(TableStyle(fst))
        out += [ft, Spacer(1, 2 * mm * sc)]

        # ---- 5. Ex./From | details of buying (+ basis line)
        buy = _buying(h.get("Buying"))
        lw = W * 0.30
        rw = W - lw
        bb = [[P("Ex./FROM", labc), P("DETAILS OF BUYING", labc), "", "", "", ""],
              [P(_t(h.get("Mukam")) or "–", cen), P("GRADE", hd), P("PURC.", hd),
               P("PURC. Wt. (Qtl)", hd), P("RECD.", hd), P("RECD. Wt. (Qtl)", hd)]]
        for gr, pu, pw, rc, rcw in buy:
            bb.append(["", P(f"<b>{_s(gr)}</b>", cen), P(f"{pu:,.0f}" if pu else "", num),
                       P(f"{pw:,.2f}", num), P(f"{rc:,.0f}" if rc else "", num),
                       P(f"{rcw:,.2f}", num)])
        ba, bp = _num(h.get("Basisarrival")), _num(h.get("Basispurch"))
        bb.append([P(f"Basis on Arrival: <b>{ba:,.2f}</b> , Basis on Purchase: <b>{bp:,.2f}</b>",
                     base),
                   P("TOTAL", labc), P(f"{sum(b[1] for b in buy):,.0f}", numb),
                   P(f"{sum(b[2] for b in buy):,.2f}", numb),
                   P(f"{sum(b[3] for b in buy):,.0f}", numb),
                   P(f"{sum(b[4] for b in buy):,.2f}", numb)])
        nb = len(bb)
        bt = Table(bb, colWidths=[lw] + [rw * f for f in (0.2, 0.18, 0.22, 0.18, 0.22)])
        bst = [("SPAN", (1, 0), (-1, 0)), ("GRID", (0, 0), (-1, -1), 0.4, GRID),
               ("BOX", (0, 0), (-1, -1), 0.8, MAROON),
               ("BACKGROUND", (0, 0), (-1, 0), ROSE),
               ("BACKGROUND", (1, 1), (-1, 1), INK), ("LINEBELOW", (1, 1), (-1, 1), 1, GOLD),
               ("BACKGROUND", (1, nb - 1), (-1, nb - 1), ROSE2),
               ("LINEABOVE", (1, nb - 1), (-1, nb - 1), 0.9, MAROON),
               ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
               ("TOPPADDING", (0, 0), (-1, -1), pad), ("BOTTOMPADDING", (0, 0), (-1, -1), pad),
               ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4)]
        if nb > 3:
            bst.append(("SPAN", (0, 1), (0, nb - 2)))
        bt.setStyle(TableStyle(bst))
        out += [bt, Spacer(1, 2.2 * mm * sc)]

        # ---- 6. note
        out.append(Paragraph(f"<b>Note:</b> {NOTE}<br/><font size={7 * sc:.1f}>{SAP_NOTE}</font>",
                             ParagraphStyle("nt", parent=base, textColor=MAROON, backColor=ROSE,
                                            borderColor=ROSE2, borderWidth=0.6,
                                            borderPadding=4.5, fontSize=fs, leading=ld * 1.1)))
        return out

    def height(flows) -> float:
        return sum(f.wrap(W, FRAME_H)[1] for f in flows)

    story = []
    for i, k in enumerate(order):
        sc = 1.0
        flows = page_for(k, sc)
        while height(flows) > FRAME_H - 6 and sc > 0.42:   # shrink until ONE page
            sc -= 0.05
            flows = page_for(k, sc)
        story += flows
        if i < len(order) - 1:
            story.append(PageBreak())
    if not story:
        story.append(Paragraph("No MRs.", ParagraphStyle("x")))
    doc.build(story)

    units: dict = {}
    for r in rows:
        u = str(r.get("Unit") or "").strip().upper() or "–"
        units[u] = units.get(u, 0) + _num(r.get("Bales"))
    S = lambda f: sum(_num(r.get(f)) for r in rows)
    stats = {"mrs": len(order),
             "settled": sum(1 for k in order if any(str(r.get("Settled") or "").upper() == "X"
                                                     for r in by_mr[k])),
             "units": sorted(units.items()), "actual": S("Actualwt"), "gross": S("Gross"),
             "claims": S("Totclaim"), "net": S("Netamt")}
    return path, stats
