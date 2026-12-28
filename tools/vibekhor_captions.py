"""Parse and validate per-platform captions (ig_caption, yt_title, yt_description) from vibekhor_captions.md."""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MD = ROOT / "scripts" / "spoofs" / "vibekhor_captions.md"


def parse_captions_md(md_path: Path = DEFAULT_MD) -> dict[str, dict[str, str]]:
    """Return { '001': {'ig_caption': ..., 'yt_title': ..., 'yt_description': ...}, ... }."""
    if not md_path.is_file():
        return {}
    text = md_path.read_text(encoding="utf-8")
    sections = re.split(r"(?m)^##\s+(\d{3})\b[^\n]*\n", text)
    out: dict[str, dict[str, str]] = {}
    for i in range(1, len(sections) - 1, 2):
        num = sections[i].strip()
        body = sections[i + 1]
        blocks = re.findall(r"###\s+(Instagram|YouTube)\s*\n(.*?)(?=\n###\s+|\Z)", body, flags=re.S)
        entry: dict[str, str] = {}
        for kind, blk in blocks:
            if kind == "Instagram":
                m = re.search(r"```\n?(.*?)\n?```", blk, flags=re.S)
                if m:
                    entry["ig_caption"] = m.group(1).strip()
            elif kind == "YouTube":
                mt = re.search(r"Title:\s*\n```\n?(.*?)\n?```", blk, flags=re.S)
                md = re.search(r"Description:\s*\n```\n?(.*?)\n?```", blk, flags=re.S)
                if mt:
                    entry["yt_title"] = mt.group(1).strip()
                if md:
                    entry["yt_description"] = md.group(1).strip()
        if entry:
            out[num] = entry
    return out


def validate_platform_captions(entry: dict[str, str], max_ig_tags: int = 5, max_yt_title: int = 100, yt_tags: int = 3) -> list[str]:
    errors: list[str] = []
    ig = entry.get("ig_caption", "")
    if ig:
        tags = re.findall(r"#\w+", ig)
        if len(tags) > max_ig_tags:
            errors.append(f"ig_caption has {len(tags)} hashtags (max {max_ig_tags})")
    yt_title = entry.get("yt_title", "")
    if yt_title and len(yt_title) > max_yt_title:
        errors.append(f"yt_title is {len(yt_title)} chars (max {max_yt_title})")
    yt_desc = entry.get("yt_description", "")
    if yt_desc:
        tags = re.findall(r"#\w+", yt_desc)
        if len(tags) != yt_tags:
            errors.append(f"yt_description has {len(tags)} hashtags (expected {yt_tags})")
    return errors


def for_folder(folder: Path, md_path: Path = DEFAULT_MD) -> dict[str, str]:
    """Load platform captions from folder/platform_captions.json or vibekhor_captions.md by 3-digit prefix."""
    pc = folder / "platform_captions.json"
    if pc.is_file():
        return json.loads(pc.read_text(encoding="utf-8"))
    m = re.match(r"^(\d{3})\b", folder.name)
    if m:
        return parse_captions_md(md_path).get(m.group(1), {})
    return {}
