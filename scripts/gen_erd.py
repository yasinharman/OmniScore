#!/usr/bin/env python3
"""Crow's Foot ERD uretir -> docs/erd.svg (+ PNG icin HTML sarmalayici).

Kolonlar, SQL veri tipleri, PK/FK/UNIQUE rozetleri ve FK ebeveynleri CANLI
SEMADAN okunur; elle tutulan tek sey yerlesim (x,y) ve iliski fiilleridir.
Boylece diyagram ile 01_schema_ddl.sql arasinda sapma imkansiz olur.

Kullanim:  .venv/bin/python scripts/gen_erd.py
Gereksinim: MySQL 'omniscore' veritabani guncel (scripts/reset_db.sh).
"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from engine import db  # noqa: E402


def q(sql):
    with db.connect() as conn:
        return [list(r) for r in conn.execute(sql).fetchall()]


# ------------------------------------------------------------ canli sema
cols_raw = q("""
SELECT c.TABLE_NAME, c.COLUMN_NAME,
       CASE WHEN c.COLUMN_TYPE = 'tinyint(1)' THEN 'BOOLEAN'
            WHEN c.EXTRA LIKE '%%VIRTUAL GENERATED%%'
                 THEN CONCAT(UPPER(c.COLUMN_TYPE), ' GENERATED')
            ELSE UPPER(c.COLUMN_TYPE) END,
       c.IS_NULLABLE
  FROM information_schema.COLUMNS c
  JOIN information_schema.TABLES t ON t.TABLE_NAME = c.TABLE_NAME
                                  AND t.TABLE_SCHEMA = c.TABLE_SCHEMA
 WHERE c.TABLE_SCHEMA = DATABASE() AND t.TABLE_TYPE = 'BASE TABLE'
 ORDER BY c.TABLE_NAME, c.ORDINAL_POSITION""".replace("%%", "%"))

pk_raw = q("""
SELECT TABLE_NAME, COLUMN_NAME FROM information_schema.KEY_COLUMN_USAGE
 WHERE TABLE_SCHEMA = DATABASE() AND CONSTRAINT_NAME = 'PRIMARY'""")

fk_raw = q("""
SELECT k.TABLE_NAME, k.COLUMN_NAME, k.REFERENCED_TABLE_NAME, rc.DELETE_RULE
  FROM information_schema.KEY_COLUMN_USAGE k
  JOIN information_schema.REFERENTIAL_CONSTRAINTS rc
    ON rc.CONSTRAINT_SCHEMA = k.TABLE_SCHEMA AND rc.CONSTRAINT_NAME = k.CONSTRAINT_NAME
 WHERE k.TABLE_SCHEMA = DATABASE() AND k.REFERENCED_TABLE_NAME IS NOT NULL
   AND k.ORDINAL_POSITION = 1""")   # composite tenant FKs: the client_id part is not a 2nd edge

uq_raw = q("""
SELECT k.TABLE_NAME, k.COLUMN_NAME
  FROM information_schema.TABLE_CONSTRAINTS tc
  JOIN information_schema.KEY_COLUMN_USAGE k
    ON k.TABLE_SCHEMA = tc.TABLE_SCHEMA AND k.TABLE_NAME = tc.TABLE_NAME
   AND k.CONSTRAINT_NAME = tc.CONSTRAINT_NAME
 WHERE tc.TABLE_SCHEMA = DATABASE() AND tc.CONSTRAINT_TYPE = 'UNIQUE'""")

PK = {(t, c) for t, c in pk_raw}
UQ = {(t, c) for t, c in uq_raw}
FK = {(t, c): (p, d) for t, c, p, d in fk_raw}

COLS = {}
for t, c, ty, nullable in cols_raw:
    COLS.setdefault(t, []).append((c, ty, nullable))

# ------------------------------------------------------------- yerlesim
# tablo -> (x, y, modul).  Modul: A abone · B veri alimi · C yuklenen veri · D skorlama
LAYOUT = {
 "clients":          (  40,   88, "A"),
 "datasets":         (  40,  348, "B"),
 "column_mappings":  (  40,  608, "B"),
 "customers":        ( 620,   88, "C"),
 "transactions":     ( 620,  388, "C"),
 "categories":       ( 620,  748, "C"),
 "scoring_models":   (1200,   88, "D"),
 "segments":         (1200,  448, "D"),
 "score_runs":       (1780,   88, "D"),
 "customer_scores":  (1780,  508, "D"),
 "export_documents": (1200,  830, "E"),
 "export_document_segments": (620, 960, "E"),
}
WEAK = {"customer_scores", "export_document_segments"}          # kendi anahtari yok: kimligi ebeveynlerinden gelir

BOX_W, ROW_H, HEAD_H, PAD = 420, 20, 34, 10
W, H = 2250, 1290

MOD_COLOR = {"A": "#0f766e", "B": "#b45309", "C": "#1d4ed8", "D": "#6b21a8", "E": "#be123c"}
MOD_FILL  = {"A": "#f0fdfa", "B": "#fffbeb", "C": "#eff6ff", "D": "#faf5ff", "E": "#fff1f2"}

# ------------------------------------------------------------- iliskiler
# (parent, parent_kenar, child, child_kenar, fiil, parent_kard, child_kard, stil[, etiket_konumu])
R = [
 ("clients","B","datasets","T",          "uploads",      "1","0+","tenant"),
 ("clients","B","categories","T",        "defines",      "1","0+","tenant"),
 ("clients","R","customers","L",         "owns",         "1","0+","tenant"),
 ("clients","R","transactions","L",      "owns",         "1","0+","tenant"),
 ("clients","R","scoring_models","L",    "configures",   "1","1+","tenant"),
 ("clients","R","score_runs","L",        "runs",         "1","0+","tenant"),
 ("datasets","B","column_mappings","T",  "is mapped by", "1","1+","solid"),
 ("datasets","R","customers","L",        "introduces",   "1","0+","prov"),
 ("datasets","R","transactions","L",     "introduces",   "1","0+","prov"),
 ("datasets","R","score_runs","L",       "is scored in", "1","0+","prov"),
 ("categories","R","transactions","B",   "classifies",   "1","0+","solid"),
 ("customers","B","transactions","T",    "makes",        "1","0+","solid", 0.38),
 ("customers","R","customer_scores","L", "is scored as", "1","0+","solid", 0.14),
 ("scoring_models","B","segments","T",   "contains",     "1","1+","solid", 0.34),
 ("scoring_models","R","score_runs","L", "parameterises","1","0+","solid"),
 ("segments","R","customer_scores","L",  "classifies",   "1","0+","solid", 0.40),
 ("score_runs","B","customer_scores","T","produces",     "1","1+","solid"),
 ("score_runs","L","export_documents","R","is exported as","1","0+","solid", 0.85),
 ("clients","B","export_documents","L",   "is accountable for","1","0+","tenant"),
 ("export_documents","L","export_document_segments","R","lists","1","1+","solid", 0.5),
 ("segments","L","export_document_segments","R","is exported in","1","0+","solid", 0.35),
]

STYLE = {"solid":  ("#334155", "none", 2.0),
         "tenant": ("#94a3b8", "7,5",  1.4),
         "prov":   ("#a78bfa", "2,4",  1.4)}


def box_geom(name):
    x, y, _ = LAYOUT[name]
    return x, y, BOX_W, HEAD_H + len(COLS[name]) * ROW_H + PAD


def anchor(name, side, slot=0.5):
    x, y, w, h = box_geom(name)
    if side == "L": return (x, y + h * slot), (-1, 0)
    if side == "R": return (x + w, y + h * slot), (1, 0)
    if side == "T": return (x + w * slot, y), (0, -1)
    return (x + w * slot, y + h), (0, 1)


def foot(px, py, dx, dy, kind, color):
    """Crow's foot sembolu. (dx,dy) = kutudan DISARI dogru birim vektor."""
    s = []
    ux, uy = dx, dy
    nx, ny = -uy, ux
    def pt(d, n): return (px + ux * d + nx * n, py + uy * d + ny * n)
    if kind.endswith("+"):                      # many
        a = pt(0, 0)
        for n in (-7, 0, 7):
            b = pt(13, n)
            s.append(f'<line x1="{a[0]:.1f}" y1="{a[1]:.1f}" x2="{b[0]:.1f}" '
                     f'y2="{b[1]:.1f}" stroke="{color}" stroke-width="1.6"/>')
    else:                                       # one
        p1, p2 = pt(13, -6), pt(13, 6)
        s.append(f'<line x1="{p1[0]:.1f}" y1="{p1[1]:.1f}" x2="{p2[0]:.1f}" '
                 f'y2="{p2[1]:.1f}" stroke="{color}" stroke-width="1.8"/>')
    if kind.startswith("0"):                    # opsiyonel
        c = pt(20, 0)
        s.append(f'<circle cx="{c[0]:.1f}" cy="{c[1]:.1f}" r="4.5" fill="#fff" '
                 f'stroke="{color}" stroke-width="1.6"/>')
    else:                                       # zorunlu
        p1, p2 = pt(20, -6), pt(20, 6)
        s.append(f'<line x1="{p1[0]:.1f}" y1="{p1[1]:.1f}" x2="{p2[0]:.1f}" '
                 f'y2="{p2[1]:.1f}" stroke="{color}" stroke-width="1.8"/>')
    return "".join(s)


# --------------------------------------------------------------- cizim
out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" '
       f'viewBox="0 0 {W} {H}" font-family="Carlito, Calibri, sans-serif">',
       f'<rect width="{W}" height="{H}" fill="#ffffff"/>']

slots = {}
for p, ps, c, cs, *_ in R:
    slots.setdefault((p, ps), []).append(None)
    slots.setdefault((c, cs), []).append(None)
used = {k: 0 for k in slots}


def next_slot(key):
    n = len(slots[key]); i = used[key]; used[key] += 1
    return (i + 1) / (n + 1)


feet = []
for parent, pside, child, cside, verb, pcard, ccard, st, *rest in R:
    color, dash, wdt = STYLE[st]
    (x1, y1), (d1x, d1y) = anchor(parent, pside, next_slot((parent, pside)))
    (x2, y2), (d2x, d2y) = anchor(child,  cside, next_slot((child,  cside)))
    out.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
               f'stroke="{color}" stroke-width="{wdt}" stroke-dasharray="{dash}"/>')
    feet.append(foot(x1, y1, d1x, d1y, pcard, color))
    feet.append(foot(x2, y2, d2x, d2y, ccard, color))
    if st == "tenant":          # 6 adet client_id cizgisi: etiket kalabalik yapar,
        continue                # lejant "tenant key (client_id)" diye aciklıyor
    t = rest[0] if rest else 0.5
    mx, my = x1 + t * (x2 - x1), y1 + t * (y2 - y1)
    tw = len(verb) * 6.1 + 12
    out.append(f'<rect x="{mx-tw/2:.1f}" y="{my-10:.1f}" width="{tw:.1f}" height="17" '
               f'rx="3" fill="#ffffff" opacity="0.94"/>')
    out.append(f'<text x="{mx:.1f}" y="{my+2:.1f}" font-size="11.5" fill="{color}" '
               f'text-anchor="middle" font-style="italic">{verb}</text>')

# kutular
for name, (x, y, mod) in LAYOUT.items():
    _, _, w, h = box_geom(name)
    col, fill = MOD_COLOR[mod], MOD_FILL[mod]
    out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="5" fill="{fill}" '
               f'stroke="{col}" stroke-width="2"/>')
    if name in WEAK:                            # zayif varlik: cift cerceve
        out.append(f'<rect x="{x+5}" y="{y+5}" width="{w-10}" height="{h-10}" rx="3" '
                   f'fill="none" stroke="{col}" stroke-width="1.5"/>')
    out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{HEAD_H}" rx="5" fill="{col}"/>')
    out.append(f'<rect x="{x}" y="{y+HEAD_H-6}" width="{w}" height="6" fill="{col}"/>')
    out.append(f'<text x="{x+12}" y="{y+23}" font-size="15" font-weight="700" '
               f'fill="#ffffff">{name}</text>')
    tag = "M:N junction · weak" if name in WEAK else ""
    if tag:
        out.append(f'<text x="{x+w-12}" y="{y+23}" font-size="9.5" fill="#ffffff" '
                   f'text-anchor="end" font-weight="700">{tag}</text>')

    for i, (cn, ty, nullable) in enumerate(COLS[name]):
        row_y = y + HEAD_H + 16 + i * ROW_H
        is_pk = (name, cn) in PK
        fk = FK.get((name, cn))
        badge = ("PFK" if is_pk and fk else "PK" if is_pk
                 else "FK" if fk else "U" if (name, cn) in UQ else "")
        bc = {"PK": "#b91c1c", "PFK": "#b91c1c", "FK": "#1d4ed8",
              "U": "#15803d", "": "#64748b"}[badge]
        if badge:
            out.append(f'<text x="{x+12}" y="{row_y}" font-size="9" font-weight="700" '
                       f'fill="{bc}">{badge}</text>')
        under = ' text-decoration="underline"' if is_pk else ''
        out.append(f'<text x="{x+48}" y="{row_y}" font-size="11.5" fill="#1b1f24"'
                   f'{under} font-family="DejaVu Sans Mono, monospace">{cn}</text>')
        tytxt = ty + (f' &#8594; {fk[0]}' if fk else '')
        tcol = "#1d4ed8" if fk else "#475569"
        out.append(f'<text x="{x+238}" y="{row_y}" font-size="10.5" fill="{tcol}" '
                   f'font-family="DejaVu Sans Mono, monospace">{tytxt}</text>')

out.extend(feet)

# ozyineli iliski: categories -> categories
cx, cy, cw, ch = box_geom("categories")
lx, ly = cx + cw, cy + ch * 0.78
out.append(f'<path d="M {lx} {ly} h 52 v -{ch*0.52:.0f} h -52" fill="none" '
           f'stroke="#1d4ed8" stroke-width="2"/>')
out.append(foot(lx, ly, 1, 0, "0+", "#1d4ed8"))
out.append(foot(lx, ly - ch * 0.52, 1, 0, "0", "#1d4ed8"))
out.append(f'<text x="{lx+60}" y="{ly-ch*0.26:.0f}" font-size="11.5" fill="#1d4ed8" '
           f'font-style="italic">is parent of</text>')

# baslik
out.append('<text x="40" y="40" font-size="23" font-weight="700" fill="#0f172a">'
           'OmniScore — Entity Relationship Diagram (Crow&#8217;s Foot)</text>')
out.append('<text x="40" y="64" font-size="12.5" fill="#475569">'
           'Multi-Channel Customer Value Scoring &amp; Segmentation Platform · '
           'Squad 11 · Lab 3 · MySQL 8.4 (InnoDB) · her kolon SQL veri tipiyle, her FK ebeveyn '
           'tablosuyla etiketli</text>')

# lejant
lgx, lgy = 1780, 880
out.append(f'<rect x="{lgx}" y="{lgy}" width="420" height="356" rx="6" fill="#f8fafc" '
           f'stroke="#cbd5e1" stroke-width="1.5"/>')
out.append(f'<text x="{lgx+16}" y="{lgy+26}" font-size="14" font-weight="700" '
           f'fill="#0f172a">Legend</text>')
ly2 = lgy + 50
for sym, label in [("||", "exactly one"), ("o|", "zero or one"),
                   ("|&lt;", "one or many"), ("o&lt;", "zero or many")]:
    out.append(f'<text x="{lgx+18}" y="{ly2}" font-size="12.5" font-weight="700" '
               f'fill="#334155" font-family="DejaVu Sans Mono, monospace">{sym}</text>')
    out.append(f'<text x="{lgx+60}" y="{ly2}" font-size="11.5" fill="#334155">{label}</text>')
    ly2 += 19
ly2 += 7
for st, label in [("solid", "structural relationship"),
                  ("tenant", "tenant key (client_id)"),
                  ("prov", "provenance (source_dataset_id)")]:
    color, dash, wdt = STYLE[st]
    out.append(f'<line x1="{lgx+18}" y1="{ly2-4}" x2="{lgx+52}" y2="{ly2-4}" '
               f'stroke="{color}" stroke-width="{wdt}" stroke-dasharray="{dash}"/>')
    out.append(f'<text x="{lgx+60}" y="{ly2}" font-size="11.5" fill="#334155">{label}</text>')
    ly2 += 19
ly2 += 7
for badge, label, c in [("PK", "primary key (underlined)", "#b91c1c"),
                        ("FK", "foreign key &#8594; parent table", "#1d4ed8"),
                        ("PFK", "primary + foreign (composite)", "#b91c1c"),
                        ("U", "part of a UNIQUE constraint", "#15803d")]:
    out.append(f'<text x="{lgx+18}" y="{ly2}" font-size="9.5" font-weight="700" '
               f'fill="{c}">{badge}</text>')
    out.append(f'<text x="{lgx+60}" y="{ly2}" font-size="11.5" fill="#334155">{label}</text>')
    ly2 += 19
ly2 += 7
out.append(f'<rect x="{lgx+18}" y="{ly2-11}" width="16" height="13" rx="2" fill="none" '
           f'stroke="#6b21a8" stroke-width="2"/>')
out.append(f'<rect x="{lgx+21}" y="{ly2-8}" width="10" height="7" rx="1" fill="none" '
           f'stroke="#6b21a8" stroke-width="1.2"/>')
out.append(f'<text x="{lgx+60}" y="{ly2}" font-size="11.5" fill="#334155">'
           f'double border = weak entity</text>')
ly2 += 21
MODS = [("A", "Module A — Subscriber"), ("B", "Module B — Data intake"),
        ("C", "Module C — Uploaded data"), ("D", "Module D — Scoring"),
        ("E", "Module E — Compliance")]
for i, (mod, label) in enumerate(MODS):
    cx = lgx + 18 + (i % 2) * 200
    cy = ly2 + (i // 2) * 18
    out.append(f'<rect x="{cx}" y="{cy-10}" width="15" height="12" rx="2" '
               f'fill="{MOD_FILL[mod]}" stroke="{MOD_COLOR[mod]}" stroke-width="2"/>')
    out.append(f'<text x="{cx+24}" y="{cy}" font-size="11.5" fill="#334155">{label}</text>')

ncol = sum(len(v) for v in COLS.values())
out.append(f'<text x="40" y="{H-18}" font-size="11.5" fill="#64748b">'
           f'{len(LAYOUT)} entities · {ncol} attributes, each with its SQL type · '
           f'{len(FK)} foreign keys (8 composite with client_id: same subscriber) · 2 M:N resolved by junction entities '
           f'(customer_scores, export_document_segments) · 1 recursive (categories) · 0 one-to-one, deliberately '
           f'· generated from the live schema by scripts/gen_erd.py</text>')
out.append("</svg>")

svg = "\n".join(out)
pathlib.Path("docs").mkdir(exist_ok=True)
pathlib.Path("docs/erd.svg").write_text(svg, encoding="utf-8")
pathlib.Path("scripts/_erd_wrapper.html").write_text(
    f'<!doctype html><html><head><meta charset="utf-8">'
    f'<style>@page{{size:{W}px {H}px;margin:0}}html,body{{margin:0;padding:0}}</style>'
    f'</head><body>{svg}</body></html>', encoding="utf-8")
print(f"docs/erd.svg yazildi — {len(LAYOUT)} kutu, {ncol} kolon (tipli), "
      f"{len(R)}+1 iliski, {len(FK)} FK, {W}x{H}")
