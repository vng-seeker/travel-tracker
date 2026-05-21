#!/usr/bin/env python3
"""Tri local de photos avant import : doublons, quasi-doublons et photos ratées.

Ne supprime RIEN. Produit :
  - <out>/triage_report.json  : décision par photo (machine-readable)
  - <out>/report.html         : revue visuelle (vignettes) à ouvrir dans un navigateur
  - <out>/thumbs/             : vignettes référencées par le HTML

Heuristiques :
  - doublon exact     : même md5 du fichier
  - quasi-doublon     : perceptual hash (DCT 8x8), distance de Hamming <= --phash-dist ;
                        au sein d'une grappe on garde la photo la plus nette
  - floue             : variance du Laplacien < --blur-min
  - sous/sur-exposée  : luminance moyenne hors [--dark-min, --bright-max]

Conçu pour tourner dans l'image backend (Pillow, pillow-heif, numpy, opencv).
Usage :
  python triage_photos.py /in /out [--phash-dist 8] [--blur-min 60] \
      [--dark-min 25] [--bright-max 232]
"""
import argparse
import base64
import hashlib
import json
import sys
from html import escape
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

try:
    import pillow_heif
    pillow_heif.register_heif_opener()
except Exception:
    pass

IMAGE_EXTS = {".heic", ".heif", ".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}
VIDEO_EXTS = {".mov", ".mp4", ".m4v", ".avi", ".3gp"}


def md5_of(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_gray(path: Path, size: int = 256):
    """Load image (HEIC ok), EXIF-upright, return (gray_uint8 resized, ok)."""
    img = ImageOps.exif_transpose(Image.open(path)).convert("L")
    arr = np.asarray(img)
    if arr.size == 0:
        raise ValueError("image vide")
    small = cv2.resize(arr, (size, size), interpolation=cv2.INTER_AREA)
    return small, arr


def phash(gray256: np.ndarray) -> np.ndarray:
    """64-bit perceptual hash via DCT, returned as a boolean array."""
    f = cv2.resize(gray256, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
    dct = cv2.dct(f)
    low = dct[:8, :8]
    med = np.median(low.flatten()[1:])  # exclure le terme DC
    return (low > med).flatten()


def blur_score(gray_full: np.ndarray) -> float:
    """Variance du Laplacien (plus c'est bas, plus c'est flou)."""
    g = gray_full
    if max(g.shape) > 1024:  # normaliser l'échelle pour comparabilité
        s = 1024 / max(g.shape)
        g = cv2.resize(g, (int(g.shape[1] * s), int(g.shape[0] * s)), interpolation=cv2.INTER_AREA)
    return float(cv2.Laplacian(g, cv2.CV_64F).var())


def hamming(a: np.ndarray, b: np.ndarray) -> int:
    return int(np.count_nonzero(a != b))


def make_thumb(path: Path, dest: Path, size: int = 220):
    img = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    img.thumbnail((size, size), Image.LANCZOS)
    img.save(dest, "JPEG", quality=78)


class UnionFind:
    def __init__(self, n):
        self.p = list(range(n))

    def find(self, x):
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[rb] = ra


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("indir")
    ap.add_argument("outdir")
    ap.add_argument("--phash-dist", type=int, default=8, help="distance de Hamming max pour quasi-doublon")
    ap.add_argument("--blur-min", type=float, default=60.0, help="seuil de netteté (var Laplacien) sous lequel = flou")
    ap.add_argument("--dark-min", type=float, default=25.0)
    ap.add_argument("--bright-max", type=float, default=232.0)
    args = ap.parse_args()

    indir, outdir = Path(args.indir), Path(args.outdir)
    thumbs = outdir / "thumbs"
    thumbs.mkdir(parents=True, exist_ok=True)

    files = sorted(p for p in indir.rglob("*") if p.suffix.lower() in IMAGE_EXTS)
    videos = sorted(p for p in indir.rglob("*") if p.suffix.lower() in VIDEO_EXTS)
    print(f"{len(files)} images, {len(videos)} vidéos trouvées", flush=True)

    photos = []  # dict par image
    md5_seen = {}
    for i, path in enumerate(files):
        rec = {"file": str(path.relative_to(indir)), "path": str(path),
               "flags": [], "exact_dup_of": None}
        try:
            digest = md5_of(path)
            if digest in md5_seen:
                rec["exact_dup_of"] = md5_seen[digest]
            else:
                md5_seen[digest] = rec["file"]
            gray256, gray_full = load_gray(path)
            rec["phash"] = phash(gray256)
            rec["blur"] = round(blur_score(gray_full), 1)
            rec["bright"] = round(float(gray256.mean()), 1)
        except Exception as e:
            rec["error"] = str(e)
            rec["flags"].append("illisible")
            rec["phash"] = None
            rec["blur"] = rec["bright"] = None
        photos.append(rec)
        if (i + 1) % 50 == 0:
            print(f"  analysé {i+1}/{len(files)}", flush=True)

    # --- Grappes de quasi-doublons (sur les images hashables) ---
    idxs = [i for i, r in enumerate(photos) if r["phash"] is not None and r["exact_dup_of"] is None]
    uf = UnionFind(len(photos))
    for a in range(len(idxs)):
        for b in range(a + 1, len(idxs)):
            ia, ib = idxs[a], idxs[b]
            if hamming(photos[ia]["phash"], photos[ib]["phash"]) <= args.phash_dist:
                uf.union(ia, ib)

    groups = {}
    for i in idxs:
        groups.setdefault(uf.find(i), []).append(i)
    dup_groups = {root: members for root, members in groups.items() if len(members) > 1}

    # keeper = la plus nette de la grappe
    keeper_of = {}
    for root, members in dup_groups.items():
        keeper = max(members, key=lambda i: photos[i]["blur"] or 0)
        for i in members:
            keeper_of[i] = keeper

    # --- Décisions ---
    gid_map = {}
    for n, root in enumerate(sorted(dup_groups), 1):
        gid_map[root] = n

    for i, r in enumerate(photos):
        reasons = []
        if r["exact_dup_of"]:
            reasons.append(f"doublon exact de {r['exact_dup_of']}")
        if r["phash"] is not None:
            root = uf.find(i)
            if root in dup_groups:
                r["group"] = gid_map[root]
                if keeper_of[i] != i:
                    reasons.append(f"quasi-doublon (grappe {gid_map[root]}, garder {photos[keeper_of[i]]['file']})")
            if r["blur"] is not None and r["blur"] < args.blur_min:
                reasons.append(f"floue (netteté {r['blur']})")
            if r["bright"] is not None and r["bright"] < args.dark_min:
                reasons.append(f"sous-exposée ({r['bright']})")
            if r["bright"] is not None and r["bright"] > args.bright_max:
                reasons.append(f"sur-exposée ({r['bright']})")
        if "illisible" in r["flags"]:
            reasons.append("illisible")
        r["reasons"] = reasons
        if any("doublon" in x for x in reasons):
            r["decision"] = "cull"      # doublons : écarter d'office (fiable)
        elif reasons:
            r["decision"] = "review"    # flou / exposition / illisible : à juger à l'œil
        else:
            r["decision"] = "keep"
        # vignette
        try:
            tname = f"t{i:04d}.jpg"
            make_thumb(Path(r["path"]), thumbs / tname)
            r["thumb"] = f"thumbs/{tname}"
        except Exception:
            r["thumb"] = None

    keep = [r for r in photos if r["decision"] == "keep"]
    cull = [r for r in photos if r["decision"] == "cull"]
    review = [r for r in photos if r["decision"] == "review"]

    # --- JSON ---
    out_json = []
    for r in photos:
        out_json.append({k: v for k, v in r.items() if k != "phash"})
    (outdir / "triage_report.json").write_text(json.dumps(out_json, ensure_ascii=False, indent=1))

    # --- HTML de revue ---
    def card(r, badge=""):
        t = f'<img src="{r["thumb"]}" loading="lazy">' if r.get("thumb") else "(pas de vignette)"
        rs = "<br>".join(escape(x) for x in r["reasons"]) or "—"
        return (f'<div class="c {r["decision"]}">{t}'
                f'<div class="m">{escape(r["file"])}{badge}<br><span class=r>{rs}</span></div></div>')

    html = ["<!doctype html><meta charset=utf-8><title>Triage photos</title><style>",
            "body{font-family:sans-serif;margin:16px;background:#f7f7f5}",
            ".c{display:inline-block;width:230px;vertical-align:top;margin:6px;background:#fff;border-radius:8px;overflow:hidden;box-shadow:0 1px 4px #0002}",
            ".c img{width:230px;height:170px;object-fit:cover;display:block}",
            ".c .m{padding:6px 8px;font-size:11px;color:#333;word-break:break-all}",
            ".c .r{color:#b00}.keep{outline:2px solid #2a2}.cull{outline:2px solid #d33}.review{outline:2px solid #e90}",
            "h2{margin-top:28px}.tag{font-weight:bold}</style>"]
    html.append(f"<h1>Triage — {len(files)} images</h1>")
    html.append(f"<p><b>{len(keep)} à garder</b> · <b>{len(cull)} à écarter (doublons)</b> · "
                f"<b>{len(review)} à revoir</b> "
                f"({len(dup_groups)} grappes de quasi-doublons, "
                f"{sum(1 for r in photos if r['exact_dup_of'])} doublons exacts, "
                f"{sum(1 for r in photos if any('floue' in x for x in r['reasons']))} floues, "
                f"{sum(1 for r in photos if any('exposée' in x for x in r['reasons']))} mal exposées). "
                f"{len(videos)} vidéos ignorées.</p>")
    html.append("<h2>Grappes de quasi-doublons</h2>")
    for root in sorted(dup_groups, key=lambda r: gid_map[r]):
        members = sorted(dup_groups[root], key=lambda i: -(photos[i]["blur"] or 0))
        html.append(f'<h3>Grappe {gid_map[root]} — {len(members)} photos</h3>')
        for i in members:
            badge = ' <span class=tag style="color:#2a2">★ garder</span>' if keeper_of[i] == i else ' <span class=tag style="color:#d33">écarter</span>'
            html.append(card(photos[i], badge))
    html.append("<h2>À revoir (floues / mal exposées / illisibles) — jugement humain</h2>")
    for r in review:
        html.append(card(r))
    (outdir / "report.html").write_text("\n".join(html))

    print(f"\n=== RÉSULTAT ===\n{len(keep)} à garder · {len(cull)} à écarter (doublons) · {len(review)} à revoir")
    print(f"  doublons exacts : {sum(1 for r in photos if r['exact_dup_of'])}")
    print(f"  grappes quasi-doublons : {len(dup_groups)}")
    print(f"  floues : {sum(1 for r in photos if any('floue' in x for x in r['reasons']))}")
    print(f"  mal exposées : {sum(1 for r in photos if any('exposée' in x for x in r['reasons']))}")
    print(f"  illisibles : {sum(1 for r in photos if 'illisible' in r['flags'])}")
    print(f"\nRapport : {outdir/'report.html'}  et  {outdir/'triage_report.json'}")


if __name__ == "__main__":
    main()
