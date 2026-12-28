"""Query Gemini Extended Voice Library (GET /v1beta/voices) and list Indian/Hindi voices.

Usage:
  python tools/voice-generator/list_indian_voices.py
  python tools/voice-generator/list_indian_voices.py --all
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _api_key() -> str:
    if k := os.environ.get("GEMINI_API_KEY"):
        return k
    env = ROOT / ".env"
    if env.is_file():
        for raw in env.read_text(encoding="utf-8").splitlines():
            if m := re.match(r"^\s*GEMINI_API_KEY\s*=\s*(.*?)\s*$", raw):
                if val := m.group(1).strip("'\""):
                    return val
    sys.exit("GEMINI_API_KEY not found")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--all", action="store_true", help="Print all voices, not just Indian/Hindi matches")
    args = p.parse_args()

    key = _api_key()
    voices = []
    token = ""
    while True:
        url = "https://generativelanguage.googleapis.com/v1beta/voices?pageSize=200" + (f"&pageToken={token}" if token else "")
        req = urllib.request.Request(url, headers={"x-goog-api-key": key})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                data = json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            sys.exit(f"HTTP {e.code}: {body[:400]}")
        voices.extend(data.get("voices") or [])
        token = data.get("next_page_token") or data.get("nextPageToken") or ""
        if not token:
            break

    print(f"Total voices returned: {len(voices)}")
    if voices and args.all:
        print("Sample entry:", json.dumps(voices[0], indent=2)[:400])
    for v in voices:
        blob = json.dumps(v).lower()
        if args.all or any(k in blob for k in ("india", "hindi", "hinglish", "en-in", "hi-in", "pune", "mumbai", "south asian")):
            print(json.dumps(v, ensure_ascii=False))


if __name__ == "__main__":
    main()
