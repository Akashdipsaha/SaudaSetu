"""Render the confirmed sauda as a SLIP IMAGE the purchaser forwards to
the broker on WhatsApp.

PNG, not PDF: an image previews inline in the chat, so the broker sees the
sauda number without opening anything. Drawn with Pillow (no browser, no
LibreOffice) so it renders identically on any Windows PC.

Layout mirrors the printed company stationery: navy header band with the
company name, a red rule, the SAUDA NO in a boxed panel, then a two-column
field table, then the terms/footer line.
"""
from __future__ import annotations
from pathlib import Path
from datetime import datetime

import config

W = 1080                               # portrait, WhatsApp-friendly
_BUILD_TAG = "akashdip"                # build/provenance tag
# company palette, taken from the STIL logo
NAVY = (31, 35, 41)                    # charcoal wordmark
RED = (127, 0, 21)                     # logo maroon
RED2 = (168, 22, 52)                   # brighter maroon for gradients
GOLD = (212, 165, 55)                  # warm accent
ROSE = (252, 241, 243)                 # maroon tint (zebra rows)
ROSE2 = (246, 214, 220)
LABEL = (150, 60, 76)                  # maroon-muted labels
INK = (24, 28, 34)
MUTE = (110, 118, 128)
LINE = (226, 214, 217)
BAND = (246, 247, 249)
WHITE = (255, 255, 255)


def _grad(w: int, h: int, c1, c2):
    """Horizontal gradient tile c1 -> c2."""
    from PIL import Image
    g = Image.new("RGB", (w, h), c1)
    px = g.load()
    for x in range(w):
        t = x / max(1, w - 1)
        c = tuple(round(c1[i] + (c2[i] - c1[i]) * t) for i in range(3))
        for y in range(h):
            px[x, y] = c
    return g


def group_parts() -> list[str]:
    """'STIL / MREL / HMPL' -> ['STIL', 'MREL', 'HMPL']"""
    return [p.strip() for p in str(config.GROUP_TITLE).split("/")
            if p.strip()] or [str(config.GROUP_TITLE)]


def _spaced_w(d, text, font, track):
    return sum(d.textlength(ch, font=font) for ch in text) + track * (len(text) - 1)


def _spaced(d, x, y, text, font, fill, track):
    for ch in text:
        d.text((x, y), ch, font=font, fill=fill)
        x += d.textlength(ch, font=font) + track
    return x - track


def _group_title(d, x, y, font, fill, sep, track=5, gap=26, bar_h=None):
    """The three group companies as a letter-spaced wordmark with slim
    gold dividers:  S T I L  |  M R E L  |  H M P L"""
    parts = group_parts()
    asc = font.getbbox("H")
    th = asc[3] - asc[1]
    bar_h = bar_h or th
    for i, p in enumerate(parts):
        if i:
            x += gap
            d.rectangle([x, y + asc[1] + (th - bar_h) // 2, x + 3,
                         y + asc[1] + (th + bar_h) // 2], fill=sep)
            x += 3 + gap
        x = _spaced(d, x, y, p, font, fill, track)
    return x


def _group_title_w(d, font, track=5, gap=26):
    parts = group_parts()
    return (sum(_spaced_w(d, p, font, track) for p in parts)
            + (len(parts) - 1) * (2 * gap + 3))


def _chips(img, x, y, h, font, gap=10, pad=30, slant=None):
    """The group mark: one slanted chip per company, echoing the chevrons
    of the group's mills --  [STIL][MREL][HMPL]  in maroon, green and
    gold. Returns the x where the ribbon ends."""
    from PIL import Image, ImageDraw
    d = ImageDraw.Draw(img)
    slant = slant if slant is not None else h // 3
    fills = [(RED, RED2, WHITE), ((12, 98, 64), (30, 138, 90), WHITE),
             (GOLD, (234, 196, 104), NAVY)]
    bb = font.getbbox("H")
    cap = bb[3] - bb[1]
    for i, name in enumerate(group_parts()):
        c1, c2, fg = fills[i % 3]
        tw = int(_spaced_w(d, name, font, 5))
        w = tw + 2 * pad + slant
        tile = _grad(w, h, c1, c2)
        mask = Image.new("L", (w, h), 0)
        ImageDraw.Draw(mask).polygon([(slant, 0), (w, 0), (w - slant, h), (0, h)],
                                     fill=255)
        img.paste(tile, (x, y), mask)
        # a thin light edge along the top for depth
        ImageDraw.Draw(img).line([(x + slant, y), (x + w, y)],
                                 fill=tuple(min(255, c + 40) for c in c2), width=2)
        _spaced(d, x + (w - tw) // 2, y + (h - cap) // 2 - bb[1], name, font, fg, 5)
        x += w - slant + gap
    return x + slant - gap


def _stripes(img, box, color, alpha=40, step=34, width=16):
    """Slanted stripes inside box -- the chevron motif of the logo."""
    from PIL import Image, ImageDraw
    x0, y0, x1, y1 = box
    ov = Image.new("RGBA", (x1 - x0, y1 - y0), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    h = y1 - y0
    for x in range(-h, x1 - x0 + h, step):
        d.polygon([(x, h), (x + width, h), (x + width + h, 0), (x + h, 0)],
                  fill=color + (alpha,))
    img.paste(ov, (x0, y0), ov)


def _font(size: int, bold: bool = False):
    """Prefer real DejaVu/Arial; fall back to Pillow's bitmap font so the
    slip still renders on a bare Windows box."""
    from PIL import ImageFont
    names = (["DejaVuSans-Bold.ttf", "arialbd.ttf", "Arialbd.ttf"] if bold
             else ["DejaVuSans.ttf", "arial.ttf", "Arial.ttf"])
    roots = ["", "C:/Windows/Fonts/", "/usr/share/fonts/truetype/dejavu/",
             "/usr/share/fonts/truetype/liberation/"]
    for r in roots:
        for n in names:
            try:
                return ImageFont.truetype(r + n, size)
            except Exception:
                continue
    try:
        return ImageFont.load_default(size)
    except Exception:
        return ImageFont.load_default()


def _wrap(draw, text: str, font, max_w: int) -> list[str]:
    words, lines, cur = str(text).split(), [], ""
    for w in words:
        t = (cur + " " + w).strip()
        if draw.textlength(t, font=font) <= max_w or not cur:
            cur = t
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines or [""]


def build_slip(sauda: dict, out_dir: Path | None = None) -> Path:
    """sauda keys: sauda_no, broker_name, broker_code, date, price,
    qty_qtl, lorries, mukam, area_code, grade, delivery_date, created_at,
    by. Returns the PNG path."""
    from PIL import Image, ImageDraw
    out_dir = Path(out_dir or (config.DATA_DIR / "slips"))
    out_dir.mkdir(parents=True, exist_ok=True)

    # drawn on a tall canvas and cropped at the end, so a slip with every
    # optional field filled can never run into the footer
    img = Image.new("RGB", (W, 2600), WHITE)
    d = ImageDraw.Draw(img)
    M = 56                                   # page margin

    # ---------------- header: the group mark ----------------
    #   [ STIL ][ MREL ][ HMPL ]   on white, document name on the right,
    #   a maroon-to-crimson bar with a gold edge underneath
    y = 34
    ch = 78
    _chips(img, M, y, ch, _font(38, True), gap=10, pad=26)
    lf = _font(24, True)
    lab = "SAUDA CONFIRMATION"
    lw = _spaced_w(d, lab, lf, 3)
    _spaced(d, W - M - lw, y + 8, lab, lf, RED, 3)
    d.rectangle([W - M - lw, y + 44, W - M, y + 47], fill=GOLD)
    sub = "Generated by SaudaSetu App"
    d.text((W - M - d.textlength(sub, font=_font(16)), y + 56), sub,
           font=_font(16), fill=MUTE)
    y += ch + 30
    img.paste(_grad(W, 14, RED, RED2), (0, y))
    d.rectangle([0, y + 14, W, y + 18], fill=GOLD)
    y += 18 + 40

    # ---------------- hero: sauda number (compact) ----------------
    hh = 108
    hero = _grad(W - 2 * M, hh, NAVY, (58, 18, 30))
    mask = Image.new("L", hero.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, hero.width - 1, hh - 1],
                                           radius=18, fill=255)
    img.paste(hero, (M, y), mask)
    _stripes(img, (W - M - 230, y + 2, W - M - 18, y + hh - 2), RED2,
             alpha=70, step=36, width=16)
    d.rounded_rectangle([M, y, M + 10, y + hh], radius=5, fill=GOLD)
    d.text((M + 36, y + 20), "SAUDA NO.", font=_font(16, True),
           fill=(236, 190, 198))
    d.text((M + 36, y + 44), str(sauda.get("sauda_no") or "—"),
           font=_font(40, True), fill=WHITE)
    dt_txt = str(sauda.get("date") or "—")
    df = _font(28, True)
    rx = W - M - 36
    d.text((rx - d.textlength("DATE", font=_font(16, True)), y + 20), "DATE",
           font=_font(16, True), fill=(236, 190, 198))
    d.text((rx - d.textlength(dt_txt, font=df), y + 46), dt_txt, font=df,
           fill=WHITE)
    y += hh + 22

    # ---------------- broker: the name the slip is for ----------------
    bname = str(sauda.get("broker_name") or "—")
    bcode = str(sauda.get("broker_code") or "")
    bfont = _font(38, True)
    blines = _wrap(d, bname, bfont, W - 2 * M - 80 - (190 if bcode else 0))
    bh2 = 58 + 46 * len(blines) + 18
    d.rounded_rectangle([M, y, W - M, y + bh2], radius=18, fill=ROSE,
                        outline=ROSE2, width=2)
    d.rounded_rectangle([M, y, M + 10, y + bh2], radius=5, fill=RED)
    _spaced(d, M + 36, y + 20, "BROKER", _font(16, True), LABEL, 3)
    by_ = y + 50
    for ln in blines:
        d.text((M + 36, by_), ln, font=bfont, fill=RED)
        by_ += 46
    if bcode:
        cf = _font(20, True)
        ct = f"CODE  {bcode}"
        cw = int(d.textlength(ct, font=cf)) + 36
        cx, cy = W - M - 28 - cw, y + (bh2 - 42) // 2
        d.rounded_rectangle([cx, cy, cx + cw, cy + 42], radius=21, fill=RED)
        d.text((cx + 18, cy + 9), ct, font=cf, fill=WHITE)
    y += bh2 + 26

    # ---------------- stat tiles ----------------
    from arrival_report import _num as _f      # tolerant: '14,500' / None / junk
    q = _f(sauda.get("qty_qtl"))
    tiles = [("BASIS PRICE", f"Rs. {_f(sauda.get('price')):,.2f}",
              "as per SB TD5", RED),
             ("QUANTITY", f"{q:,.2f} Qtl", f"{q / 10:,.2f} MT", NAVY),
             ("LORRIES", str(sauda.get("lorries") or "—"), "", GOLD)]
    gap = 22
    tw_ = (W - 2 * M - 2 * gap) // 3
    th = 128
    for i, (lab_, val, sub_, col) in enumerate(tiles):
        tx = M + i * (tw_ + gap)
        d.rounded_rectangle([tx, y, tx + tw_, y + th], radius=16,
                            fill=WHITE, outline=LINE, width=2)
        d.rounded_rectangle([tx, y, tx + tw_, y + 10], radius=5, fill=col)
        d.rectangle([tx, y + 5, tx + tw_, y + 10], fill=col)
        d.text((tx + 24, y + 28), lab_, font=_font(16, True), fill=RED)
        vf = _font(32, True)
        while d.textlength(val, font=vf) > tw_ - 40 and vf.size > 20:
            vf = _font(vf.size - 2, True)
        d.text((tx + 24, y + 56), val, font=vf, fill=INK)
        if sub_:
            d.text((tx + 24, y + 96), sub_, font=_font(17), fill=MUTE)
    y += th + 38

    # ---------------- details ----------------
    d.rectangle([M, y + 4, M + 6, y + 28], fill=RED)
    d.text((M + 18, y), "DETAILS", font=_font(22, True), fill=NAVY)
    y += 44
    booked = str(sauda.get("created_at") or sauda.get("booked_at") or "")
    bd = str(sauda.get("broker_date") or "")
    rows = [("BOOKED AT", booked or "—")]
    opt = [("BROKER'S DATE", bd if bd and bd != str(sauda.get("date")) else ""),
           # area written instead of a mukam: MUKAM stays blank, AREA shows it
           ("MUKAM", (sauda.get("mukam") or "—") if sauda.get("area_code") else ""),
           ("AREA", config.area_group(sauda.get("area_code")) or ""),
           ("GRADE", sauda.get("grade") or ""),
           ("PREMIUM", ((f"- Rs. {abs(_f(sauda.get('premium'))):,.2f} per Qtl (less)"
                         if _f(sauda.get('premium')) < 0 else
                         f"Rs. {_f(sauda.get('premium')):,.2f} per Qtl")
                        if sauda.get("premium") not in (None, "") else "")),
           ("DELIVERY DATE", sauda.get("delivery_date") or ""),
           ("BOOKED BY", sauda.get("booked_by_name") or "")]
    rows += [(k, v) for k, v in opt if str(v).strip()]

    lbl_f, val_f = _font(18, True), _font(24)
    LBL_W = 300
    val_w = W - 2 * M - LBL_W - 56
    top = y
    for i, (k, v) in enumerate(rows):
        lines = _wrap(d, v, val_f, val_w)
        rh = max(60, 22 + 32 * len(lines))
        d.rectangle([M, y, W - M, y + rh], fill=ROSE if i % 2 == 0 else WHITE)
        d.text((M + 26, y + (rh - 20) // 2), k, font=lbl_f, fill=LABEL)
        ly = y + (rh - 32 * len(lines)) // 2 + 2
        for ln in lines:
            d.text((M + LBL_W + 28, ly),
                   ln, font=_font(24, True) if k == "BROKER" else val_f,
                   fill=INK)
            ly += 32
        y += rh
    # rounded frame over the zebra block
    d.rounded_rectangle([M, top, W - M, y], radius=14, outline=ROSE2, width=2)
    d.line([M + LBL_W, top + 8, M + LBL_W, y - 8], fill=ROSE2, width=2)
    y += 34

    # ---------------- terms ----------------
    terms = "Satta/penalty and other terms as per company policy."
    t_lines = _wrap(d, terms, _font(18), W - 2 * M - 60)
    th2 = 50 + 26 * len(t_lines) + 18
    d.rounded_rectangle([M, y, W - M, y + th2], radius=14, fill=BAND)
    d.rounded_rectangle([M, y, M + 10, y + th2], radius=5, fill=GOLD)
    d.text((M + 30, y + 18), "TERMS", font=_font(18, True), fill=RED)
    ty = y + 48
    for ln in t_lines:
        d.text((M + 30, ty), ln, font=_font(18), fill=INK)
        ty += 26
    y += th2 + 36

    # ---------------- footer ----------------
    stamp = sauda.get("created_at") or datetime.now().strftime(
        "%d-%m-%Y %H:%M:%S")
    who = sauda.get("booked_by_name") or ""
    d.text((M, y), f"Booked {stamp}" + (f"  ·  by {who}" if who else ""),
           font=_font(16), fill=MUTE)
    ref = f"ref {sauda.get('sauda_no') or 'draft'}/{_BUILD_TAG}"
    d.text((W - M - d.textlength(ref, font=_font(11)), y + 4), ref,
           font=_font(11), fill=(214, 218, 224))
    y += 40
    fh = 70
    d.rectangle([0, y, W, y + 4], fill=GOLD)
    img.paste(_grad(W, fh, RED, RED2), (0, y + 4))
    _stripes(img, (W - 300, y + 4, W, y + 4 + fh), (255, 255, 255), alpha=22)
    ff = _font(19, True)
    fb = ff.getbbox("H")
    ty_ = y + 4 + (fh - (fb[3] - fb[1])) // 2 - fb[1]
    right = "SAUDA " + str(sauda.get("sauda_no") or "")
    _spaced(d, M, ty_, right, ff, WHITE, 3)
    _group_title(d, W - M - _group_title_w(d, ff, track=4, gap=14), ty_, ff,
                 (246, 214, 220), GOLD, track=4, gap=14)
    H = y + 4 + fh
    img = img.crop((0, 0, W, H))

    name = f"Sauda_{sauda.get('sauda_no') or 'draft'}.png"
    path = out_dir / name
    from PIL import PngImagePlugin
    meta = PngImagePlugin.PngInfo()
    meta.add_text("Author", _BUILD_TAG)
    meta.add_text("Software", f"SaudaSetu/{_BUILD_TAG}")
    img.save(path, "PNG", optimize=True, pnginfo=meta)
    return path
