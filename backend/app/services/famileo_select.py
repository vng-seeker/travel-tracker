"""Gazette Famileo — auto-selection of candidate photos for one edition.

Pure numpy/Pillow (no OpenCV). Per photo we derive three cheap signals:

- **phash** : a 64-bit difference hash (dHash) for near-duplicate detection.
- **blur_score** : variance of the Laplacian — low means out of focus.
- **is_screenshot** : a conservative "flatness" heuristic (large uniform UI
  areas). The iOS Shortcut already excludes screenshots at the source, so this
  is only a safety net.

Face count comes from the existing InsightFace service (to favour photos with
people). The selection then: drops blurry/screenshot photos, collapses near
duplicates, groups the rest into moments (close in time and place) keeping 1-2
per moment, and trims/pads toward the 10-15 target.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime

import numpy as np
from PIL import Image

from ..config import settings

logger = logging.getLogger(__name__)


# ── Image signals ────────────────────────────────────────────

def _dhash(gray: Image.Image, size: int = 8) -> str:
    """64-bit difference hash as a 16-char hex string."""
    small = gray.resize((size + 1, size), Image.LANCZOS)
    arr = np.asarray(small, dtype=np.int16)
    diff = arr[:, 1:] > arr[:, :-1]
    bits = 0
    for b in diff.flatten():
        bits = (bits << 1) | int(b)
    return f"{bits:016x}"


def _laplacian_variance(gray: Image.Image) -> float:
    """Variance of the Laplacian on a ≤256px grayscale — sharpness proxy."""
    g = gray.copy()
    g.thumbnail((256, 256), Image.LANCZOS)
    a = np.asarray(g, dtype=np.float64)
    if a.ndim != 2 or min(a.shape) < 3:
        return 0.0
    lap = (
        -4.0 * a[1:-1, 1:-1]
        + a[:-2, 1:-1] + a[2:, 1:-1]
        + a[1:-1, :-2] + a[1:-1, 2:]
    )
    return float(lap.var())


def _flatness(img: Image.Image) -> float:
    """Fraction of pixels sharing the most common coarse colour. UI screenshots
    have large flat areas (high flatness); real photos are smooth (low)."""
    small = img.convert("RGB").resize((64, 64), Image.LANCZOS)
    a = np.asarray(small, dtype=np.uint8) >> 4  # quantise to 4 bits/channel
    packed = (a[:, :, 0].astype(np.int32) << 8) | (a[:, :, 1].astype(np.int32) << 4) | a[:, :, 2]
    _, counts = np.unique(packed, return_counts=True)
    return float(counts.max()) / float(packed.size)


def compute_signals(image_path) -> dict:
    """phash + blur_score + is_screenshot + dimensions for one image."""
    try:
        img = Image.open(image_path)
        img = img.convert("RGB")
        gray = img.convert("L")
        flat = _flatness(img)
        return {
            "phash": _dhash(gray),
            "blur_score": _laplacian_variance(gray),
            "is_screenshot": flat >= settings.famileo_flatness_threshold,
            "width": img.width,
            "height": img.height,
        }
    except Exception:
        logger.exception("Famileo signals failed for %s", image_path)
        return {"phash": None, "blur_score": None, "is_screenshot": False, "width": 0, "height": 0}


def hamming(a: str | None, b: str | None) -> int:
    """Hamming distance between two hex phash strings (max 64; 999 if missing)."""
    if not a or not b:
        return 999
    return bin(int(a, 16) ^ int(b, 16)).count("1")


# ── Selection ────────────────────────────────────────────────

@dataclass
class Cand:
    """A photo under consideration, decoupled from the ORM row by id."""
    id: int
    taken_at: datetime | None
    city: str | None
    phash: str | None
    blur_score: float | None
    is_screenshot: bool
    face_count: int
    width: int
    height: int

    def quality(self) -> float:
        """Higher = better keep. People dominate, then sharpness, then size."""
        return (
            self.face_count * 1000.0
            + (self.blur_score or 0.0)
            + (self.width * self.height) / 1_000_000.0
        )


def _dedup(cands: list[Cand]) -> list[Cand]:
    """Collapse near-duplicates (phash Hamming ≤ threshold): keep the best."""
    kept: list[Cand] = []
    for c in sorted(cands, key=lambda x: x.quality(), reverse=True):
        if any(hamming(c.phash, k.phash) <= settings.famileo_phash_distance for k in kept):
            continue
        kept.append(c)
    return kept


def _group_moments(cands: list[Cand]) -> list[list[Cand]]:
    """Split a time-sorted list into moments: a new moment starts on a time gap
    over the threshold, or when the city changes."""
    ordered = sorted(cands, key=lambda c: (c.taken_at or datetime.min))
    gap = settings.famileo_moment_gap_minutes * 60
    moments: list[list[Cand]] = []
    cur: list[Cand] = []
    last_t: datetime | None = None
    last_city: str | None = None
    for c in ordered:
        new = False
        if cur:
            if c.taken_at and last_t and (c.taken_at - last_t).total_seconds() > gap:
                new = True
            if c.city and last_city and c.city != last_city:
                new = True
        if new:
            moments.append(cur)
            cur = []
        cur.append(c)
        last_t = c.taken_at or last_t
        last_city = c.city or last_city
    if cur:
        moments.append(cur)
    return moments


def select(cands: list[Cand]) -> list[list[Cand]]:
    """Return the chosen photos grouped by moment (order preserved for display).

    1. drop screenshots and clearly blurry photos
    2. collapse near-duplicates
    3. group into moments, keep 1-2 best each (2 only in richer moments)
    4. trim toward target_max / pad toward target_min, favouring people.
    """
    usable = [
        c for c in cands
        if not c.is_screenshot
        and (c.blur_score is None or c.blur_score >= settings.famileo_blur_threshold)
    ]
    if not usable:
        # Everything looked blurry/screenshot — fall back to the raw set so the
        # owner still gets a draft rather than an empty gazette.
        usable = list(cands)

    usable = _dedup(usable)
    moments = _group_moments(usable)

    chosen_by_moment: list[list[Cand]] = []
    for m in moments:
        ranked = sorted(m, key=lambda c: c.quality(), reverse=True)
        keep_n = 2 if len(m) >= 4 else 1
        chosen_by_moment.append(ranked[:keep_n])

    total = sum(len(m) for m in chosen_by_moment)

    # Trim: too many → drop the weakest extra picks, but keep ≥1 per moment.
    if total > settings.famileo_target_max:
        extras = []
        for mi, picks in enumerate(chosen_by_moment):
            for c in picks[1:]:
                extras.append((c.quality(), mi, c))
        extras.sort()  # weakest first
        to_drop = total - settings.famileo_target_max
        drop_ids = {id(c) for _, _, c in extras[:to_drop]}
        chosen_by_moment = [[c for c in picks if id(c) not in drop_ids] for picks in chosen_by_moment]
        total = sum(len(m) for m in chosen_by_moment)

    # Pad: too few → add the best not-yet-chosen photos (favouring people).
    if total < settings.famileo_target_min:
        chosen_ids = {id(c) for picks in chosen_by_moment for c in picks}
        leftovers = sorted(
            (c for c in usable if id(c) not in chosen_ids),
            key=lambda c: c.quality(), reverse=True,
        )
        # Map a leftover back to its moment to keep display grouping coherent.
        moment_of = {id(c): mi for mi, m in enumerate(moments) for c in m}
        need = settings.famileo_target_min - total
        for c in leftovers[:need]:
            mi = moment_of.get(id(c), 0)
            if mi < len(chosen_by_moment):
                chosen_by_moment[mi].append(c)

    # Drop now-empty moments and re-sort each moment chronologically.
    result = []
    for picks in chosen_by_moment:
        if picks:
            result.append(sorted(picks, key=lambda c: (c.taken_at or datetime.min)))
    return result
