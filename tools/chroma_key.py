"""Removes solid #00FF00 green background from generated character images -> transparent PNG.

Usage:
  python tools/chroma_key.py input.jpg output.png
"""
from __future__ import annotations

import sys
from pathlib import Path
import numpy as np
from PIL import Image


def remove_green_bg(src: Path, dst: Path) -> Path:
    img = Image.open(src).convert("RGBA")
    arr = np.array(img, dtype=np.float32)
    r, g, b, a = arr[..., 0], arr[..., 1], arr[..., 2], arr[..., 3]

    # Green dominance over max(R, B)
    max_rb = np.maximum(r, b)
    green_excess = g - max_rb

    # Smooth alpha mask: fully transparent where green dominates, opaque where not
    # Typical #00FF00 has green_excess ~200+; anti-aliased edges sit around 25..90
    alpha_mask = np.clip(1.0 - (green_excess - 25.0) / 55.0, 0.0, 1.0)
    # Despill green fringe on semi-transparent edge pixels
    arr[..., 1] = np.where(green_excess > 20.0, np.minimum(g, max_rb + 12.0), g)
    arr[..., 3] = a * alpha_mask

    out = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), mode="RGBA")
    # Trim empty transparent margins on top/sides while keeping bottom grounded
    bbox = out.getbbox()
    if bbox:
        out = out.crop((bbox[0], max(0, bbox[1] - 10), bbox[2], out.height))
    dst.parent.mkdir(parents=True, exist_ok=True)
    out.save(dst, "PNG")
    return dst


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit("Usage: python tools/chroma_key.py <input> <output.png>")
    out_path = remove_green_bg(Path(sys.argv[1]), Path(sys.argv[2]))
    print(f"Saved transparent PNG: {out_path}")
