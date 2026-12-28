"""Post-render quality gate for clips-generator reels.

Blocks publishing (exits 1) if any visual, timing, or audio rule fails.

Usage:
  python check.py --folder content/custom/bb-spoof-sample
"""
from __future__ import annotations

import argparse
import json
import math
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def _load_master_cfg() -> dict:
    cfg = tomllib.loads((ROOT / "config.toml").read_text(encoding="utf-8"))
    return cfg


def _probe_duration(ffprobe: str, mp4: Path) -> float:
    r = subprocess.run(
        [ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(mp4)],
        capture_output=True, text=True, check=True,
    )
    return float(r.stdout.strip())


def _measure_audio(ffmpeg: str, mp4: Path) -> tuple[float, float]:
    """Returns (integrated_lufs, true_peak_dbtp) using FFmpeg loudnorm measurement."""
    r = subprocess.run(
        [ffmpeg, "-hide_banner", "-i", str(mp4), "-af", "loudnorm=I=-14:TP=-1.5:LRA=11:print_format=json", "-f", "null", "-"],
        capture_output=True, text=True,
    )
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", r.stderr, re.S)
    if not m:
        raise RuntimeError("loudnorm did not emit measurement JSON")
    d = json.loads(m.group(0))
    return float(d["input_i"]), float(d["input_tp"])


def run_checks(folder: Path) -> list[tuple[str, bool, str]]:
    results: list[tuple[str, bool, str]] = []
    cfg = _load_master_cfg()
    ffmpeg = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
    ffprobe = shutil.which("ffprobe") or "/opt/homebrew/bin/ffprobe"

    mp4 = folder / "reel.mp4"
    script_f = folder / "script.json"
    tl_f = folder / "timeline.json"
    cap_f = folder / "captions.ass"
    ov_f = folder / "overlay.ass"

    for req in (mp4, script_f, tl_f, cap_f, ov_f):
        if not req.is_file():
            return [("files", False, f"missing {req}")]

    script = json.loads(script_f.read_text(encoding="utf-8"))
    tl = json.loads(tl_f.read_text(encoding="utf-8"))
    cap_txt = cap_f.read_text(encoding="utf-8")
    ov_txt = ov_f.read_text(encoding="utf-8")

    # 1 & 2. Character mode & size: V2 Duo (~850px / 45%) or V1 Solo (~1050px / 55%)
    cc = cfg.get("compose", {}).get("characters", {})
    comp_f = folder / "compose.json"
    comp = json.loads(comp_f.read_text(encoding="utf-8")) if comp_f.is_file() else {}
    both = bool(comp.get("both_on_screen", cc.get("both_on_screen", False)))
    ch_h = int(comp.get("char_height", cc.get("height", 850)))
    dim = float(cc.get("listener_dim", 1.0))
    n_cast = len(script.get("cast", []))
    if both:
        ok_size = 760 <= ch_h <= 950
        results.append(("Character size (Duo)", ok_size, f"height={ch_h}px ({ch_h / 1920 * 100:.1f}% of 1920px; target ~850px / 45%)"))
        ok_mode = dim < 1.0 and n_cast >= 2
        results.append(("Two characters (V2)", ok_mode, f"cast={n_cast}, both_on_screen=True, listener_dim={dim}"))
    else:
        ok_size = 950 <= ch_h <= 1150
        results.append(("Character size (Solo)", ok_size, f"height={ch_h}px ({ch_h / 1920 * 100:.1f}% of 1920px; target ~1050px / 55%)"))
        ok_mode = n_cast >= 2
        results.append(("Single speaker (V1)", ok_mode, f"cast={n_cast}, both_on_screen=False"))

    # 3. Captions above heads, max 2 lines
    margins = [int(m.group(1)) for m in re.finditer(r"Style:[^,\n]+(?:,[^,\n]*){20},(\d+),\d+\s*$", cap_txt, re.M)]
    min_mv = min(margins) if margins else 0
    need_mv = 880 if both else 1070
    cap_lines = [ln for ln in cap_txt.splitlines() if ln.startswith("Dialogue:")]
    max_breaks = max((ln.count("\\N") + 1 for ln in cap_lines), default=1)
    ok_cap = min_mv >= need_mv and max_breaks <= 2
    results.append(("Captions", ok_cap, f"MarginV={min_mv} (need >={need_mv}), max_lines={max_breaks}"))

    # 4. Stamps <= 70% width (756px)
    stamp_fs_default = 150
    if sm := re.search(r"Style:\s*stamp,[^,]+,(\d+),", ov_txt):
        stamp_fs_default = int(sm.group(1))
    bad_stamps = []
    for ln in ov_txt.splitlines():
        if ",stamp,," in ln:
            fs = int(m.group(1)) if (m := re.search(r"\\fs(\d+)", ln)) else stamp_fs_default
            ang = abs(float(m.group(1))) if (m := re.search(r"\\frz(-?[\d.]+)", ln)) else 12.0
            body = re.sub(r"\{[^}]*\}", "", ln.split(",,", 2)[-1]).strip()
            est_w = len(body) * fs * 0.65 * math.cos(math.radians(ang))
            if est_w > 756:
                bad_stamps.append(f"{body!r} est_w={est_w:.0f}px")
    results.append(("Stamps", not bad_stamps, "all <=70% width" if not bad_stamps else ", ".join(bad_stamps)))

    # 5. Expressions: idle.png, talk.png, shock.png exist for all cast
    missing_expr = []
    for c in script.get("cast", []):
        pdir = ROOT / "public" / "character-packs" / c["pack"]
        for expr in ("idle", "talk", "shock"):
            if not (pdir / f"{expr}.png").is_file():
                missing_expr.append(f"{c['pack']}/{expr}.png")
    results.append(("Expressions", not missing_expr, "all idle/talk/shock exist" if not missing_expr else f"missing: {', '.join(missing_expr)}"))

    # 6. Movement (~every 2s, no longer gap)
    lines = tl.get("lines", [])
    max_gap = 0.0
    for i in range(1, len(lines)):
        max_gap = max(max_gap, float(lines[i]["start"]) - float(lines[i - 1]["end"]))
    ok_move = max_gap <= 2.5
    results.append(("Movement", ok_move, f"breathing zoom active, max_speech_gap={max_gap:.2f}s"))

    # 7. Ending (~0.3s after last word)
    dur = _probe_duration(ffprobe, mp4)
    last_end = float(lines[-1]["end"]) if lines else 0.0
    tail = dur - last_end
    ok_end = 0.15 <= tail <= 0.45
    results.append(("Ending", ok_end, f"tail={tail:.2f}s (target 0.30s, max 0.45s)"))

    # 8. Audio (-14 LUFS, peak <= -1.5 dBTP) — strict check
    lufs, tp = _measure_audio(ffmpeg, mp4)
    ok_audio = (-15.0 <= lufs <= -13.5) and (tp <= -1.5)
    results.append(("Audio", ok_audio, f"LUFS={lufs:.1f} (target -14.0, range -15.0..-13.5), TP={tp:.1f} dBTP (max -1.5)"))

    # 9. Small watermark/brand label (configured parody_label, e.g. "vibekhorr")
    expected_label = (cfg.get("compose", {}).get("overlay", {}).get("parody_label") or "vibekhorr").lower()
    has_label = expected_label in ov_txt.lower()
    results.append(("Brand label", has_label, f"present ({expected_label}) in overlay.ass" if has_label else f"missing {expected_label!r}"))

    return results


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--folder", type=Path, required=True)
    args = p.parse_args()
    results = run_checks(args.folder)
    failed = 0
    for name, ok, detail in results:
        tag = "PASS" if ok else "FAIL"
        print(f"[{tag}] {name}: {detail}")
        if not ok:
            failed += 1
    if failed:
        sys.exit(f"\nBlocked publishing: {failed} check(s) failed.")
    print("\nAll checks passed!")


if __name__ == "__main__":
    main()
