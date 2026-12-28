"""Read-only per-reel and per-category insights for Vibekhor (Instagram + YouTube).

Shows "missing" for any metric unavailable from the API (never 0).
Computes category medians separately for Instagram and YouTube.

Usage:
  python tools/spoof_insights.py
  python tools/spoof_insights.py --include-archived
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import smtplib
import statistics as st
import sys
import tomllib
import urllib.parse
from datetime import datetime, timezone
from email.message import EmailMessage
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


def _build_email(posts: list[dict], ig_rows: list[dict], yt_rows: list[dict], cats: list[str], yt_note: str) -> tuple[str, str, str]:
    latest = posts[-1]
    subject = f"Vibekhor Daily Report: {latest['slug']} ({latest['category']})"
    lines = [subject, ""]
    if latest.get("ig_permalink"):
        lines.append(f"Instagram: {latest['ig_permalink']}")
    if latest.get("youtube_url"):
        lines.append(f"YouTube:   {latest['youtube_url']}")
    lines += ["", "=== INSTAGRAM REELS ==="]
    for p, ig in zip(posts, ig_rows):
        lines.append(f"{p['slug']} [{p['category']}]: views={_fmt(ig.get('views'))}, likes={_fmt(ig.get('likes'))}, "
                     f"comm={_fmt(ig.get('comments'))}, sh/1k={_fmt(ig.get('shares_1k'))}, "
                     f"sv/1k={_fmt(ig.get('saves_1k'))}, skip={_fmt(ig.get('skip_rate'), '%')}")
    lines += ["", "=== YOUTUBE SHORTS ==="]
    if yt_note:
        lines.append(f"(Analytics note: {yt_note[:140]})")
    for p, yt in zip(posts, yt_rows):
        lines.append(f"{p['slug']} [{p['category']}]: views={_fmt(yt.get('views'))}, engaged={_fmt(yt.get('engaged'))}, "
                     f"avg%={_fmt(yt.get('avg_pct'), '%')}, likes={_fmt(yt.get('likes'))}, comm={_fmt(yt.get('comments'))}")
    lines += ["", "=== CATEGORY MEDIANS ==="]
    for plat, rows, fields in (
        ("Instagram", ig_rows, ("views", "likes", "comments", "shares_1k", "saves_1k")),
        ("YouTube", yt_rows, ("views", "engaged", "avg_pct", "likes", "comments")),
    ):
        lines.append(plat)
        for c in cats:
            sub = [r for r in rows if r["cat"] == c]
            lines.append(f"  {c} (n={len(sub)}): " + ", ".join(f"{f}={_fmt(_median([r.get(f) for r in sub]))}" for f in fields))

    def td(v: str) -> str:
        return f"<td style='padding:6px 10px;border-bottom:1px solid #eee'>{html.escape(v)}</td>"

    def th(v: str) -> str:
        return f"<th style='padding:6px 10px;text-align:left;border-bottom:2px solid #ccc;background:#f7f7f7'>{html.escape(v)}</th>"

    ig_trs = "".join(
        "<tr>" + "".join(td(x) for x in (
            p["slug"], p["category"], _fmt(ig.get("views")), _fmt(ig.get("likes")), _fmt(ig.get("comments")),
            _fmt(ig.get("shares_1k")), _fmt(ig.get("saves_1k")), _fmt(ig.get("skip_rate"), "%")
        )) + "</tr>"
        for p, ig in zip(posts, ig_rows)
    )
    yt_trs = "".join(
        "<tr>" + "".join(td(x) for x in (
            p["slug"], p["category"], _fmt(yt.get("views")), _fmt(yt.get("engaged")),
            _fmt(yt.get("avg_pct"), "%"), _fmt(yt.get("likes")), _fmt(yt.get("comments"))
        )) + "</tr>"
        for p, yt in zip(posts, yt_rows)
    )
    med_html = ""
    for plat, rows, fields in (
        ("Instagram", ig_rows, ("views", "likes", "comments", "shares_1k", "saves_1k")),
        ("YouTube", yt_rows, ("views", "engaged", "avg_pct", "likes", "comments")),
    ):
        med_html += f"<h4 style='margin:10px 0 4px'>{plat}</h4><ul style='margin:0 0 8px 18px'>"
        for c in cats:
            sub = [r for r in rows if r["cat"] == c]
            s = ", ".join(f"{f}={_fmt(_median([r.get(f) for r in sub]))}" for f in fields)
            med_html += f"<li><b>{html.escape(c)}</b> (n={len(sub)}): {html.escape(s)}</li>"
        med_html += "</ul>"

    links_html = ""
    if latest.get("ig_permalink"):
        links_html += f"<p>Instagram: <a href='{html.escape(latest['ig_permalink'])}'>{html.escape(latest['ig_permalink'])}</a></p>"
    if latest.get("youtube_url"):
        links_html += f"<p>YouTube: <a href='{html.escape(latest['youtube_url'])}'>{html.escape(latest['youtube_url'])}</a></p>"

    html_body = (
        f"<html><body style='font-family:Arial,sans-serif;color:#222;max-width:780px'>"
        f"<h2>{html.escape(subject)}</h2>{links_html}"
        f"<h3>Instagram Reels</h3><table style='border-collapse:collapse;width:100%'>"
        f"<tr>{''.join(th(h) for h in ('Reel', 'Category', 'Views', 'Likes', 'Comm', 'Shares/1k', 'Saves/1k', 'Skip %'))}</tr>{ig_trs}</table>"
        f"<h3>YouTube Shorts</h3><table style='border-collapse:collapse;width:100%'>"
        f"<tr>{''.join(th(h) for h in ('Short', 'Category', 'Views', 'Engaged', 'Avg %', 'Likes', 'Comm'))}</tr>{yt_trs}</table>"
        f"<h3>Category Medians</h3>{med_html}</body></html>"
    )
    return subject, "\n".join(lines), html_body


def _send_email(cfg: dict, subject: str, text_body: str, html_body: str) -> None:
    rep = cfg["report"]
    user = os.environ.get(rep["smtp_user_env"], "").strip()
    password = os.environ.get(rep["smtp_password_env"], "").strip()
    to_addr = os.environ.get(rep["to_env"], "").strip() or user
    if not user or not password:
        print(f"Email skipped: set {rep['smtp_user_env']} and {rep['smtp_password_env']} to send the daily report.")
        return
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = user
    msg["To"] = to_addr
    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype="html")
    with smtplib.SMTP_SSL(rep["smtp_host"], rep["smtp_port"], timeout=60) as s:
        s.login(user, password)
        s.send_message(msg)
    print(f"Sent daily report email to {to_addr}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--include-archived", action="store_true", help="Include archived reels such as 001-bada-ghar-finale")
    p.add_argument("--email", action="store_true", help="Send the report via Gmail SMTP (SMTP_USER + SMTP_PASSWORD)")
    p.add_argument("--preview-html", type=Path, help="Write the HTML email preview to a file without sending")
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

    if args.email or args.preview_html:
        subject, text_body, html_body = _build_email(posts, ig_rows, yt_rows, cats, yt_note)
        if args.preview_html:
            args.preview_html.write_text(html_body, encoding="utf-8")
            print(f"Wrote HTML preview to {args.preview_html}")
        if args.email:
            _send_email(cfg, subject, text_body, html_body)


if __name__ == "__main__":
    main()
