"""Runs check.py quality gate and then publishes a reel to YouTube Shorts and/or Instagram Reels.

Usage:
  python publish_reel.py --folder content/custom/bada-ghar-finale --dry-run
  python publish_reel.py --folder content/custom/bada-ghar-finale --youtube --instagram
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--folder", type=Path, required=True)
    p.add_argument("--youtube", action="store_true", help="Publish to YouTube Shorts")
    p.add_argument("--instagram", action="store_true", help="Publish to Instagram Reels")
    p.add_argument("--dry-run", action="store_true", help="Validate tokens and preview posts without uploading")
    args = p.parse_args()

    # 1. Always enforce check.py before publishing
    print("== check.py quality gate", flush=True)
    subprocess.run([sys.executable, str(ROOT / "check.py"), "--folder", str(args.folder)], check=True, cwd=ROOT)

    do_yt = args.youtube or not (args.youtube or args.instagram)
    do_ig = args.instagram or not (args.youtube or args.instagram)
    extra = ["--dry-run"] if args.dry_run else []

    if do_yt:
        print("\n== youtube-publisher", flush=True)
        subprocess.run(
            [sys.executable, str(ROOT / "tools" / "youtube-publisher" / "publish.py"), "--folder", str(args.folder), *extra],
            check=True, cwd=ROOT,
        )
    if do_ig:
        print("\n== instagram-publisher", flush=True)
        subprocess.run(
            [sys.executable, str(ROOT / "tools" / "instagram-publisher" / "publish.py"), "--folder", str(args.folder), "--no-story", *extra],
            check=True, cwd=ROOT,
        )


if __name__ == "__main__":
    main()
