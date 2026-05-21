#!/usr/bin/env python3
"""Assemble les vignettes des photos 'keep' en planches-contact étiquetées,
pour un pré-tri sémantique visuel rapide (peu coûteux en tokens).

Lit le triage_report.json produit par triage_photos.py, prend les photos
decision == 'keep', et compose des grilles de COLS x ROWS vignettes, chacune
portant un numéro global visible. Produit :
  - <out>/montages/m000.jpg, m001.jpg, ...
  - <out>/montage_index.json : { "<numéro>": "<fichier original>" }

Usage : python build_montages.py <triage_dir> [--cols 5 --rows 5 --tile 300]
"""
import argparse
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

try:
    import matplotlib
    FONT_PATH = str(Path(matplotlib.get_data_path()) / "fonts/ttf/DejaVuSans-Bold.ttf")
    ImageFont.truetype(FONT_PATH, 22)
except Exception:
    FONT_PATH = None


def font(sz):
    try:
        return ImageFont.truetype(FONT_PATH, sz) if FONT_PATH else ImageFont.load_default()
    except Exception:
        return ImageFont.load_default()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("triage_dir")
    ap.add_argument("--cols", type=int, default=5)
    ap.add_argument("--rows", type=int, default=5)
    ap.add_argument("--tile", type=int, default=300)
    args = ap.parse_args()

    tdir = Path(args.triage_dir)
    rep = json.load(open(tdir / "triage_report.json"))
    keep = [r for r in rep if r["decision"] == "keep" and r.get("thumb")]

    mdir = tdir / "montages"
    mdir.mkdir(exist_ok=True)
    lblh = 26
    cell_w, cell_h = args.tile, args.tile + lblh
    per = args.cols * args.rows
    index = {}

    n_montages = (len(keep) + per - 1) // per
    for m in range(n_montages):
        chunk = keep[m * per:(m + 1) * per]
        W, H = args.cols * cell_w, args.rows * cell_h
        canvas = Image.new("RGB", (W, H), (245, 245, 243))
        draw = ImageDraw.Draw(canvas)
        for j, r in enumerate(chunk):
            num = m * per + j + 1
            index[str(num)] = r["file"]
            cx, cy = (j % args.cols) * cell_w, (j // args.cols) * cell_h
            try:
                thumb = Image.open(tdir / r["thumb"]).convert("RGB")
                thumb.thumbnail((args.tile - 6, args.tile - 6), Image.LANCZOS)
                ox = cx + (args.tile - thumb.width) // 2
                oy = cy + lblh + (args.tile - thumb.height) // 2
                canvas.paste(thumb, (ox, oy))
            except Exception:
                draw.rectangle([cx, cy + lblh, cx + args.tile, cy + cell_h], fill=(60, 60, 60))
            # bandeau numéro
            draw.rectangle([cx, cy, cx + cell_w, cy + lblh], fill=(30, 30, 30))
            draw.text((cx + 5, cy + 3), f"#{num}", fill=(255, 235, 120), font=font(20))
        out = mdir / f"m{m:03d}.jpg"
        canvas.save(out, "JPEG", quality=82)
        print(f"{out.name}: photos #{m*per+1}-{m*per+len(chunk)}")

    json.dump(index, open(tdir / "montage_index.json", "w"), ensure_ascii=False, indent=0)
    print(f"\n{len(keep)} photos -> {n_montages} planches ({per}/planche). Index: montage_index.json")


if __name__ == "__main__":
    main()
