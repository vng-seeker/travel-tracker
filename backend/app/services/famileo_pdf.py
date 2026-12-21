"""Souvenir PDF for one gazette edition.

Two layers, split on purpose:

* ``build_gazette_html`` — a pure, fully testable function that composes the
  « journal souvenir » HTML (cover + one section per moment, « à publier »
  photos only, in the canonical order). Images are referenced by ``file://``
  URIs under the web-renditions directory so WeasyPrint reads them off disk
  (no auth, no network).
* ``render_pdf`` — a thin WeasyPrint boundary. WeasyPrint needs Pango/Cairo,
  present only in the built backend image, so it is smoke-tested separately,
  never in the unit suite.
"""
from __future__ import annotations

import html as _html
from datetime import date, datetime
from pathlib import Path

from sqlalchemy.orm import Session

from ..config import settings
from . import famileo as famileo_svc

_MOIS = ["", "janvier", "février", "mars", "avril", "mai", "juin", "juillet",
         "août", "septembre", "octobre", "novembre", "décembre"]


def _fr_date(d: datetime | None) -> str:
    if d is None:
        return ""
    return f"{d.day} {_MOIS[d.month]} {d.year}"


def _period_label(closing: date) -> str:
    start, end = famileo_svc.period_bounds(closing)
    s, e = start.date() if isinstance(start, datetime) else start, \
        end.date() if isinstance(end, datetime) else end
    if s.year == e.year:
        return f"du {s.day} {_MOIS[s.month]} au {e.day} {_MOIS[e.month]} {e.year}"
    return f"du {s.day} {_MOIS[s.month]} {s.year} au {e.day} {_MOIS[e.month]} {e.year}"


_CSS = """
@page { size: A4; margin: 1.6cm; }
* { box-sizing: border-box; }
body { font-family: Georgia, 'Times New Roman', serif; color: #2b2b2b; margin: 0; }
.cover { height: 25cm; display: flex; flex-direction: column; justify-content: center;
         align-items: center; text-align: center; page-break-after: always; }
.cover .kicker { letter-spacing: .35em; text-transform: uppercase; font-size: 12pt;
                 color: #b45309; margin-bottom: .6cm; }
.cover h1 { font-size: 34pt; margin: 0 0 .3cm; font-weight: 700; }
.cover .period { font-size: 14pt; color: #555; font-style: italic; margin-bottom: 1cm; }
.cover .hero { width: 15cm; height: 15cm; object-fit: cover; border-radius: 6px;
               box-shadow: 0 6px 18px rgba(0,0,0,.18); }
.cover .note { margin-top: 1cm; max-width: 14cm; font-size: 12pt; color: #444;
               line-height: 1.5; white-space: pre-wrap; }
.moment { page-break-before: always; }
.moment h2 { font-size: 20pt; border-bottom: 2px solid #e5b062; padding-bottom: .2cm;
             margin: 0 0 .1cm; }
.moment .when { color: #888; font-size: 11pt; font-style: italic; margin: 0 0 .6cm; }
figure { margin: 0 0 1cm; page-break-inside: avoid; }
figure img { width: 100%; max-height: 17cm; object-fit: contain; border-radius: 4px; }
figcaption { font-size: 12pt; line-height: 1.5; margin-top: .3cm; color: #333; }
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
    family_note = (gs.family_note if gs else None) or ""

    hero = ordered[0]
    parts: list[str] = []
    parts.append(f'<section class="cover">')
    parts.append('<div class="kicker">Gazette de la famille</div>')
    parts.append(f'<h1>Notre gazette</h1>')
    parts.append(f'<div class="period">{esc(_period_label(closing))}</div>')
    parts.append(f'<img class="hero" src="{esc(_src(hero))}" alt="">')
    if family_note.strip():
        parts.append(f'<div class="note">{esc(family_note)}</div>')
    parts.append('</section>')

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
        title = esc(m.city or "Nos photos")
        when = _fr_date(m.started_at) or _fr_date(photos[0].taken_at)
        parts.append('<section class="moment">')
        parts.append(f'<h2>{title}</h2>')
        if when:
            parts.append(f'<p class="when">{esc(when)}</p>')
        for p in photos:
            cap = esc(p.caption or "")
            parts.append('<figure>')
            parts.append(f'<img src="{esc(_src(p))}" alt="">')
            if cap:
                parts.append(f'<figcaption>{cap}</figcaption>')
            parts.append('</figure>')
        parts.append('</section>')

    body = "\n".join(parts)
    return (
        "<!DOCTYPE html>\n<html lang=\"fr\"><head><meta charset=\"utf-8\">"
        f"<title>Gazette — {esc(_period_label(closing))}</title>"
        f"<style>{_CSS}</style></head><body>\n{body}\n</body></html>"
    )


def render_pdf(html_str: str) -> bytes:
    """Render composed HTML to PDF bytes via WeasyPrint. Thin boundary — import is
    local so the unit suite (no Pango/Cairo) can import this module freely."""
    from weasyprint import HTML  # noqa: PLC0415

    return HTML(string=html_str).write_pdf()
