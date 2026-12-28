"""Picks the next unposted script in scripts/spoofs/, renders (V1), runs check.py, and posts to IG + YT.

If only one platform succeeds, its post ID is recorded immediately so the next run retries only the failed platform.

Usage:
  python tools/daily_insta.py --dry-run
  python tools/daily_insta.py
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPOOF_DIR = ROOT / "scripts" / "spoofs"
LOG_FILE = ROOT / "content" / "posted-spoofs.json"


def _meta(script: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw in script.read_text(encoding="utf-8").splitlines():
        if m := re.match(r"^#\s*(left|right|set|category|source)\s*:\s*(\S+)", raw.strip(), re.I):
            out[m.group(1).lower()] = m.group(2)
    return out


def _is_approved(script: Path) -> bool:
    return bool(re.search(r"^#\s*approved\s*:\s*true\b", script.read_text(encoding="utf-8"), re.I | re.M))


def _yt_configured() -> bool:
    if os.environ.get("YT_REFRESH_TOKEN"):
        return True
    env_file = ROOT / ".env"
    return env_file.is_file() and "YT_REFRESH_TOKEN=" in env_file.read_text(encoding="utf-8")


def _load_records() -> list[dict | str]:
    if not LOG_FILE.is_file():
        return []
    return json.loads(LOG_FILE.read_text(encoding="utf-8"))


def _record_map(records: list[dict | str]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for item in records:
        if isinstance(item, str):
            out[item] = {"slug": item, "ig_done": True, "yt_done": True}
        elif isinstance(item, dict) and item.get("slug"):
            out[item["slug"]] = item
    return out


def _is_complete(rec: dict | None, need_yt: bool) -> bool:
    if not rec:
        return False
    if rec.get("ig_done") and (rec.get("yt_done") or not need_yt):
        return True
    has_ig = bool(rec.get("ig_media_id"))
    has_yt = bool(rec.get("youtube_id"))
    return has_ig and (has_yt or not need_yt)


def _next_script(records: dict[str, dict], need_yt: bool) -> Path | None:
    for p in sorted(SPOOF_DIR.glob("*.txt")):
        if not _is_approved(p):
            continue
        if not _is_complete(records.get(p.stem), need_yt):
            return p
    return None


def _sync_record(records: list[dict | str], slug: str, meta: dict[str, str], folder: Path) -> None:
    posted_f = folder / "posted.json"
    posted = json.loads(posted_f.read_text(encoding="utf-8")) if posted_f.is_file() else {}
    entry = {
        "slug": slug,
        "category": meta.get("category", "unknown"),
        "ig_media_id": posted.get("media_id"),
        "ig_permalink": posted.get("permalink"),
        "youtube_id": posted.get("youtube_id"),
        "youtube_url": posted.get("youtube_url"),
        "posted_at": posted.get("posted_at") or posted.get("youtube_at") or datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    if not (entry["ig_media_id"] or entry["youtube_id"]):
        return
    for i, item in enumerate(records):
        if isinstance(item, dict) and item.get("slug") == slug:
            records[i] = entry
            break
    else:
        records.append(entry)
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    LOG_FILE.write_text(json.dumps(records, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dry-run", action="store_true", help="Check and preview without posting or recording")
    p.add_argument("--no-story", action="store_true", help="Skip posting to Instagram Story")
    args = p.parse_args()

    need_yt = _yt_configured()
    records = _load_records()
    rec_map = _record_map(records)
    script = _next_script(rec_map, need_yt)
    if not script:
        print("No unposted approved scripts left in scripts/spoofs/.")
        return

    meta = _meta(script)
    slug = script.stem
    existing = rec_map.get(slug, {})
    folder = ROOT / "content" / "custom" / slug
    posted_f = folder / "posted.json"
    folder_posted = json.loads(posted_f.read_text(encoding="utf-8")) if posted_f.is_file() else {}
    ig_already = bool(existing.get("ig_media_id") or folder_posted.get("media_id"))
    yt_already = bool(existing.get("youtube_id") or folder_posted.get("youtube_id"))

    print(f"Next spoof: {script.name} (category={meta.get('category', 'unknown')}) -> {folder}", flush=True)

    # Render if reel.mp4 doesn't exist yet
    if not (folder / "reel.mp4").is_file():
        cmd = [sys.executable, str(ROOT / "run.py"), "modes/v1.toml", str(script), "--visuals", "off", "--name", slug]
        if meta.get("left"):
            cmd += ["--left", meta["left"]]
        if meta.get("right"):
            cmd += ["--right", meta["right"]]
        if meta.get("set"):
            bg = f"public/backgrounds/sets/{meta['set']}.png"
            cmd += ["--set", f"compose.background.image_file={bg}"]
        subprocess.run(cmd, check=True, cwd=ROOT)
    elif not (folder / "description.txt").is_file() and "--- description" in script.read_text(encoding="utf-8"):
        desc = script.read_text(encoding="utf-8").split("--- description", 1)[1].strip()
        (folder / "description.txt").write_text(desc + "\n", encoding="utf-8")

    import vibekhor_captions as vc
    pc = vc.for_folder(folder)
    if pc:
        errs = vc.validate_platform_captions(pc)
        if errs:
            sys.exit(f"Invalid platform captions for {slug}: {'; '.join(errs)}")
        (folder / "platform_captions.json").write_text(json.dumps(pc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # Mandatory quality gate
    subprocess.run([sys.executable, str(ROOT / "check.py"), "--folder", str(folder)], check=True, cwd=ROOT)

    errors: list[str] = []

    if ig_already:
        print(f"Instagram already posted for {slug}; skipping IG.")
    else:
        ig_cmd = [sys.executable, str(ROOT / "tools" / "instagram-publisher" / "publish.py"), "--folder", str(folder)]
        if args.no_story:
            ig_cmd.append("--no-story")
        if args.dry_run:
            ig_cmd.append("--dry-run")
        r_ig = subprocess.run(ig_cmd, cwd=ROOT)
        if r_ig.returncode != 0:
            errors.append(f"Instagram publish failed (exit {r_ig.returncode})")

    if need_yt:
        if yt_already:
            print(f"YouTube already posted for {slug}; skipping YT.")
        else:
            yt_cmd = [sys.executable, str(ROOT / "tools" / "youtube-publisher" / "publish.py"), "--folder", str(folder)]
            if args.dry_run:
                yt_cmd.append("--dry-run")
            r_yt = subprocess.run(yt_cmd, cwd=ROOT)
            if r_yt.returncode != 0:
                errors.append(f"YouTube publish failed (exit {r_yt.returncode})")

    if not args.dry_run:
        _sync_record(records, slug, meta, folder)
        print(f"Synced posting record for {slug} in {LOG_FILE}")

    if errors:
        sys.exit("; ".join(errors))


if __name__ == "__main__":
    main()
