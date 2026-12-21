"""Souvenir PDF for one gazette edition — an editorial « journal souvenir ».

Two layers, split on purpose:

* ``build_gazette_html`` — a pure, fully testable function that composes the
  HTML: a full-bleed cover, an optional « mot de la famille », then one section
  per moment (« à publier » photos only, in the canonical order) with elegant
  captions. Images and bundled fonts are referenced by absolute ``file://``
  URIs so WeasyPrint reads them off disk (no auth, no network).
* ``render_pdf`` — a thin WeasyPrint boundary. WeasyPrint needs Pango/Cairo,
  present only in the built backend image, so it is smoke-tested separately,
  never in the unit suite.

Typography: Playfair Display (titles) + EB Garamond (text/italics), bundled
under ``assets/fonts`` (SIL Open Font License).
"""
from __future__ import annotations

import html as _html
from datetime import date, datetime
from pathlib import Path

from sqlalchemy.orm import Session

from ..config import settings
from . import famileo as famileo_svc

_FONTS_DIR = Path(__file__).resolve().parent.parent / "assets" / "fonts"

_MOIS = ["", "janvier", "février", "mars", "avril", "mai", "juin", "juillet",
         "août", "septembre", "octobre", "novembre", "décembre"]


def _fr_date(d: datetime | None) -> str:
    if d is None:
        return ""
    return f"{d.day} {_MOIS[d.month]} {d.year}"


def _period_label(closing: date) -> str:
    start, end = famileo_svc.period_bounds(closing)
    s = start.date() if isinstance(start, datetime) else start
    e = end.date() if isinstance(end, datetime) else end
    if s.year == e.year:
        return f"du {s.day} {_MOIS[s.month]} au {e.day} {_MOIS[e.month]} {e.year}"
    return f"du {s.day} {_MOIS[s.month]} {s.year} au {e.day} {_MOIS[e.month]} {e.year}"


def _font_uri(name: str) -> str:
    return (_FONTS_DIR / name).as_uri()


def _css() -> str:
    # Static instances (variable-font weight ranges are rejected by WeasyPrint).
    # PlayfairDisplay-Bold is already the wght=800 cut, so headings stay
    # font-weight:normal to avoid synthesized (faux) bold.
    pf = _font_uri("PlayfairDisplay-Bold.ttf")
    ebg = _font_uri("EBGaramond-Regular.ttf")
    ebgi = _font_uri("EBGaramond-Italic.ttf")
    return f"""
@font-face {{ font-family: 'Playfair'; src: url('{pf}') format('truetype');
             font-weight: normal; font-style: normal; }}
@font-face {{ font-family: 'Garamond'; src: url('{ebg}') format('truetype');
             font-weight: normal; font-style: normal; }}
@font-face {{ font-family: 'Garamond'; src: url('{ebgi}') format('truetype');
             font-weight: normal; font-style: italic; }}

:root {{ --paper:#f7f1e7; --ink:#272320; --soft:#6f6456; --accent:#b4552d;
         --accent-soft:#d9b38c; }}
* {{ box-sizing: border-box; }}

@page {{ size: A4; margin: 1.9cm 1.9cm 2.1cm;
  @bottom-left {{ content: 'Notre gazette'; font-family:'Garamond'; font-size:8.5pt;
    letter-spacing:.22em; text-transform:uppercase; color:#b9a88c; }}
  @bottom-right {{ content: counter(page); font-family:'Garamond'; font-size:9pt;
    color:#b9a88c; }}
}}
@page cover {{ margin: 0; @bottom-left {{ content: none; }} @bottom-right {{ content: none; }} }}

html {{ background: var(--paper); }}
body {{ font-family:'Garamond', Georgia, serif; color: var(--ink); margin: 0;
        background: var(--paper); line-height: 1.5; }}

/* ── Cover ───────────────────────────────────────────── */
.cover {{ page: cover; position: relative; width: 21cm; height: 29.7cm; overflow: hidden; }}
.cover-img {{ position: absolute; top:0; left:0; width:21cm; height:29.7cm; object-fit: cover; }}
.cover-veil {{ position: absolute; top:0; left:0; width:21cm; height:29.7cm;
  background: linear-gradient(to bottom, rgba(26,16,10,.28) 0%, rgba(26,16,10,0) 32%,
              rgba(26,16,10,.12) 62%, rgba(20,12,8,.82) 100%); }}
.cover-text {{ position: absolute; left: 2.2cm; right: 2.2cm; bottom: 2.6cm; color:#fdf8f0; }}
.cover-eyebrow {{ font-family:'Garamond'; text-transform:uppercase; letter-spacing:.42em;
  font-size:11pt; color:#f0d9bd; margin-bottom:.45cm; }}
.cover h1 {{ font-family:'Playfair'; font-weight:normal; font-size:52pt; line-height:1.02;
  margin:0 0 .35cm; }}
.cover-period {{ font-family:'Garamond'; font-style:italic; font-size:16pt; color:#f3e6d2; }}
.cover-tick {{ width:1.7cm; height:3px; background:var(--accent); margin:.2cm 0 .7cm; }}

/* ── Mot de la famille ───────────────────────────────── */
.intro {{ page-break-before: always; page-break-after: always; padding-top: 6cm; text-align:center; }}
.intro .label {{ font-family:'Garamond'; text-transform:uppercase; letter-spacing:.34em;
  font-size:10pt; color:var(--accent); margin-bottom:.8cm; }}
.intro p {{ font-family:'Garamond'; font-style:italic; font-size:16pt; line-height:1.7;
  color:#4a4238; max-width:13cm; margin:0 auto; white-space:pre-wrap; }}
.intro .flourish {{ width:2cm; height:2px; background:var(--accent-soft); margin:1cm auto 0; }}

/* ── Moment ──────────────────────────────────────────── */
.moment {{ page-break-before: always; }}
.moment .eyebrow {{ font-family:'Garamond'; text-transform:uppercase; letter-spacing:.3em;
  font-size:10pt; color:var(--accent); }}
.moment h2 {{ font-family:'Playfair'; font-weight:normal; font-size:30pt; line-height:1.03;
  margin:.12cm 0 0; }}
.moment .tick {{ width:1.4cm; height:3px; background:var(--accent); margin:.5cm 0 .9cm; }}

figure {{ margin:0 0 1.15cm; page-break-inside: avoid; }}
figure img {{ display:block; width:100%; max-height:19cm; object-fit: contain; }}
figcaption {{ font-family:'Garamond'; font-style:italic; font-size:13pt; line-height:1.5;
  color:#3c352c; margin-top:.4cm; padding-left:.45cm; border-left:2px solid var(--accent-soft); }}
"""


def build_gazette_html(db: Session, closing: date, web_dir: Path | str | None = None) -> str:
    """Compose the souvenir HTML for ``closing``'s edition. Returns "" when the
    edition is absent or has no « à publier » photo."""
    from ..models import FamileoPhoto, GazetteEdition, GazetteMoment, GazetteSettings

    base = Path(web_dir) if web_dir is not None else Path(settings.famileo_web_path)
    edition = (
        db.query(GazetteEdition).filter(GazetteEdition.closing_date == closing).first()
    )
    if edition is None:
        return ""
    ordered = famileo_svc.included_photos_ordered(db, edition)
    if not ordered:
        return ""

    def _src(p: "FamileoPhoto") -> str:
        # resolve() → absolute (famileo_web_path defaults to a RELATIVE path, and
        # a bare "file://" + relative path makes WeasyPrint read the first segment
        # as a host → empty images). as_uri() also percent-encodes special chars.
        return (base / (p.web_path or p.filename)).resolve().as_uri()

    esc = _html.escape

    gs = db.get(GazetteSettings, 1)
    family_note = ((gs.family_note if gs else None) or "").strip()

    hero = ordered[0]
    parts: list[str] = []

    # Cover
    parts.append('<section class="cover">')
    parts.append(f'<img class="cover-img" src="{esc(_src(hero))}" alt="">')
    parts.append('<div class="cover-veil"></div>')
    parts.append('<div class="cover-text">')
    parts.append('<div class="cover-eyebrow">Carnet de famille</div>')
    parts.append('<h1>Notre gazette</h1>')
    parts.append('<div class="cover-tick"></div>')
    parts.append(f'<div class="cover-period">{esc(_period_label(closing))}</div>')
    parts.append('</div></section>')

    # Mot de la famille
    if family_note:
        parts.append('<section class="intro">')
        parts.append('<div class="label">Le mot de la famille</div>')
        parts.append(f'<p>{esc(family_note)}</p>')
        parts.append('<div class="flourish"></div>')
        parts.append('</section>')

    # Moments
    moments = (
        db.query(GazetteMoment)
        .filter(GazetteMoment.edition_id == edition.id)
        .order_by(GazetteMoment.position)
        .all()
    )
    for m in moments:
        photos = [p for p in ordered if p.moment_id == m.id]
        if not photos:
            continue
        when = _fr_date(m.started_at) or _fr_date(photos[0].taken_at)
        parts.append('<section class="moment">')
        if when:
            parts.append(f'<div class="eyebrow">{esc(when)}</div>')
        parts.append(f'<h2>{esc(m.city or "Nos photos")}</h2>')
        parts.append('<div class="tick"></div>')
        for p in photos:
            parts.append('<figure>')
            parts.append(f'<img src="{esc(_src(p))}" alt="">')
            if p.caption:
                parts.append(f'<figcaption>{esc(p.caption)}</figcaption>')
            parts.append('</figure>')
        parts.append('</section>')

    body = "\n".join(parts)
    return (
        "<!DOCTYPE html>\n<html lang=\"fr\"><head><meta charset=\"utf-8\">"
        f"<title>Gazette — {esc(_period_label(closing))}</title>"
        f"<style>{_css()}</style></head><body>\n{body}\n</body></html>"
    )


def render_pdf(html_str: str) -> bytes:
    """Render composed HTML to PDF bytes via WeasyPrint. Thin boundary — import is
    local so the unit suite (no Pango/Cairo) can import this module freely."""
    from weasyprint import HTML  # noqa: PLC0415

    return HTML(string=html_str).write_pdf()
