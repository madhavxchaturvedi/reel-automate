"""Read-only per-reel and per-category insights for Vibekhor (Instagram + YouTube).

Shows "missing" for any metric unavailable from the API (never 0).
Computes category medians separately for Instagram and YouTube.

Usage:
  python tools/spoof_insights.py
  python tools/spoof_insights.py --include-archived
"""
from __future__ import annotations

import argparse
import json
import os
import re
import statistics as st
import sys
import tomllib
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools" / "report"))
import report  # noqa: E402

LOG_FILE = ROOT / "content" / "posted-spoofs.json"
REPORT_CFG = ROOT / "tools" / "report" / "config.toml"


def _fmt(val, suffix: str = "") -> str:
    if val is None:
        return "missing"
    if isinstance(val, float):
        return f"{val:.1f}{suffix}"
    return f"{val:,}{suffix}" if isinstance(val, int) else f"{val}{suffix}"


def _per_1k(part, views) -> float | None:
    if part is None or not views:
        return None
    return float(part) / float(views) * 1000.0


def _script_category(slug: str) -> str:
    for folder in ("spoofs", "drafts", "archive"):
        p = ROOT / "scripts" / folder / f"{slug}.txt"
        if p.is_file():
            if m := re.search(r"^#\s*category\s*:\s*(\S+)", p.read_text(encoding="utf-8"), re.I | re.M):
                return m.group(1).lower()
    return "unknown"


def _load_posts(include_archived: bool) -> list[dict]:
    raw = json.loads(LOG_FILE.read_text(encoding="utf-8")) if LOG_FILE.is_file() else []
    items: list[dict] = []
    for r in raw:
        if isinstance(r, str):
            slug = r
            if not include_archived and (ROOT / "scripts" / "archive" / f"{slug}.txt").is_file():
                continue
            posted_f = ROOT / "content" / "custom" / slug / "posted.json"
            p = json.loads(posted_f.read_text(encoding="utf-8")) if posted_f.is_file() else {}
            items.append({
                "slug": slug,
                "category": _script_category(slug),
                "ig_media_id": p.get("media_id"),
                "youtube_id": p.get("youtube_id"),
                "posted_at": p.get("posted_at") or p.get("youtube_at"),
            })
        elif isinstance(r, dict) and r.get("slug"):
            slug = r["slug"]
            if not include_archived and (ROOT / "scripts" / "archive" / f"{slug}.txt").is_file():
                continue
            items.append({**r, "category": r.get("category") or _script_category(slug)})
    return items


def _fetch_ig(cfg: dict, media_id: str) -> dict:
    token = os.environ.get(cfg["token_env"], "")
    if not token or not media_id:
        return {}
    base = f"https://graph.facebook.com/{cfg['api_version']}"
    q = lambda path, **p: report.get_json(f"{base}/{path}?" + urllib.parse.urlencode({**p, "access_token": token}))
    out: dict = {}
    try:
        base_fields = q(media_id, fields="like_count,comments_count,timestamp,permalink")
        out["likes"] = base_fields.get("like_count")
        out["comments"] = base_fields.get("comments_count")
    except RuntimeError:
        return out

    def fetch(ms: list[str]) -> dict:
        ins = q(f"{media_id}/insights", metric=",".join(ms))
        return {d["name"]: (d.get("values") or [{}])[0].get("value", d.get("total_value", {}).get("value"))
                for d in ins.get("data", [])}

    vals, _ = report.tolerant(fetch, list(cfg["media_metrics"]))
    out["views"] = vals.get("views")
    out["saves"] = vals.get("saved")
    out["shares"] = vals.get("shares")
    avg_ms = vals.get("ig_reels_avg_watch_time")
    out["avg_watch_s"] = avg_ms / 1000.0 if avg_ms is not None else None
    out["skip_rate"] = vals.get("reels_skip_rate")
    out["shares_1k"] = _per_1k(out["shares"], out["views"])
    out["saves_1k"] = _per_1k(out["saves"], out["views"])
    return out


def _fetch_yt_batch(cfg: dict, video_ids: list[str]) -> tuple[dict[str, dict], str]:
    ids = {k: os.environ.get(cfg[f"{k}_env"], "") for k in ("client_id", "client_secret", "refresh_token")}
    if not all(ids.values()) or not video_ids:
        return {}, "YT secrets not set"
    token = report.get_json(
        "https://oauth2.googleapis.com/token",
        urllib.parse.urlencode({**ids, "grant_type": "refresh_token"}).encode(),
    )["access_token"]
    auth = {"Authorization": f"Bearer {token}"}
    got = report.get_json(
        f"https://www.googleapis.com/youtube/v3/videos?part=snippet,statistics&id={','.join(video_ids)}",
        headers=auth,
    ).get("items", [])
    out: dict[str, dict] = {}
    for v in got:
        stt = v.get("statistics", {})
        out[v["id"]] = {
            "views": int(stt["viewCount"]) if "viewCount" in stt else None,
            "likes": int(stt["likeCount"]) if "likeCount" in stt else None,
            "comments": int(stt["commentCount"]) if "commentCount" in stt else None,
            "engaged": None,
            "avg_pct": None,
        }
    anote = ""
    try:
        q = urllib.parse.urlencode({
            "ids": "channel==MINE",
            "startDate": "2026-12-01",
            "endDate": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
            "dimensions": "video",
            "filters": f"video=={','.join(video_ids)}",
            "metrics": "views,engagedViews,averageViewPercentage",
        })
        ana = report.get_json(f"https://youtubeanalytics.googleapis.com/v2/reports?{q}", headers=auth)
        for row in ana.get("rows") or []:
            vid, _views, eng, pct = row[0], row[1], row[2], row[3]
            if vid in out:
                out[vid]["engaged"] = int(eng) if eng is not None else None
                out[vid]["avg_pct"] = float(pct) if pct is not None else None
    except RuntimeError as e:
        anote = str(e)
    return out, anote


def _median(vals: list[float | int | None]) -> float | None:
    clean = [float(v) for v in vals if v is not None]
    return st.median(clean) if clean else None


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--include-archived", action="store_true", help="Include archived reels such as 001-bada-ghar-finale")
    args = p.parse_args()

    cfg = tomllib.loads(REPORT_CFG.read_text(encoding="utf-8"))
    report.load_env_files([ROOT / ".env"])
    posts = _load_posts(args.include_archived)
    if not posts:
        print("No posted reels found.")
        return

    yt_ids = [p["youtube_id"] for p in posts if p.get("youtube_id")]
    yt_data, yt_note = _fetch_yt_batch(cfg["youtube"], yt_ids)

    now = datetime.now(timezone.utc)
    ig_rows, yt_rows = [], []

    print("=== INSTAGRAM REELS ===")
    print(f"{'slug':28} {'cat':7} {'age_h':6} {'views':8} {'likes':6} {'comm':6} {'sh/1k':7} {'sv/1k':7} {'skip%':7}")
    for p in posts:
        age_h = None
        if p.get("posted_at"):
            age_h = (now - datetime.fromisoformat(p["posted_at"].replace("Z", "+00:00"))).total_seconds() / 3600
        ig = _fetch_ig(cfg["instagram"], p.get("ig_media_id") or "")
        ig_rows.append({"cat": p["category"], **ig})
        print(
            f"{p['slug'][:28]:28} {p['category'][:7]:7} {_fmt(round(age_h) if age_h is not None else None):6} "
            f"{_fmt(ig.get('views')):8} {_fmt(ig.get('likes')):6} {_fmt(ig.get('comments')):6} "
            f"{_fmt(ig.get('shares_1k')):7} {_fmt(ig.get('saves_1k')):7} {_fmt(ig.get('skip_rate'), '%'):7}"
        )

    print("\n=== YOUTUBE SHORTS ===")
    if yt_note:
        print(f"(Analytics note: {yt_note[:140]})")
    print(f"{'slug':28} {'cat':7} {'views':8} {'engaged':8} {'avg%':7} {'likes':6} {'comm':6}")
    for p in posts:
        yt = yt_data.get(p.get("youtube_id") or "", {})
        yt_rows.append({"cat": p["category"], **yt})
        print(
            f"{p['slug'][:28]:28} {p['category'][:7]:7} {_fmt(yt.get('views')):8} {_fmt(yt.get('engaged')):8} "
            f"{_fmt(yt.get('avg_pct'), '%'):7} {_fmt(yt.get('likes')):6} {_fmt(yt.get('comments')):6}"
        )

    cats = sorted({p["category"] for p in posts})
    print("\n=== CATEGORY MEDIANS (SEPARATE BY PLATFORM) ===")
    for plat, rows, fields in (
        ("Instagram", ig_rows, ("views", "likes", "comments", "shares_1k", "saves_1k")),
        ("YouTube", yt_rows, ("views", "engaged", "avg_pct", "likes", "comments")),
    ):
        print(f"\n{plat}:")
        for c in cats:
            sub = [r for r in rows if r["cat"] == c]
            summary = ", ".join(f"{f}={_fmt(_median([r.get(f) for r in sub]))}" for f in fields)
            print(f"  {c:8} (n={len(sub)}): {summary}")


if __name__ == "__main__":
    main()
