"""Category-aware Hinglish script factory: Writer -> Rule Linter -> Comedy Judge -> Drafts.

Only scripts explicitly approved (moved/marked `# approved: true` in scripts/spoofs/) can auto-publish.
The AI judge only filters weak drafts; a human reviews facts, humour, and approves.

Usage:
  python tools/make_spoof_script.py --batch 3 --category tech
  python tools/make_spoof_script.py --situation tech-5g-battery-drain --source https://...
  python tools/make_spoof_script.py --approve scripts/drafts/001-house-ac-remote-war.txt
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
import tomllib
import urllib.request
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import run as main_run  # noqa: E402

BANKS_PATH = ROOT / "tools" / "spoof_banks.toml"
DRAFTS_DIR = ROOT / "scripts" / "drafts"
SPOOFS_DIR = ROOT / "scripts" / "spoofs"
HISTORY_FILE = ROOT / "content" / "spoof-history.json"
VALID_CATEGORIES = ("house", "tech", "fact")

HINDI_WORDS = {
    "hai", "hain", "ho", "hoon", "tha", "thi", "the", "kya", "kyun", "kaise", "kaun", "kahan",
    "kab", "nahi", "nai", "mat", "haan", "arre", "bhai", "yaar", "bro", "bhava", "main", "mera",
    "meri", "mere", "tu", "tera", "teri", "tere", "tum", "hum", "aap", "woh", "yeh", "is", "us",
    "ko", "ka", "ki", "ke", "se", "mein", "par", "pe", "aur", "toh", "bhi", "hi", "sirf",
    "bas", "ab", "abhi", "kal", "aaj", "raat", "din", "paisa", "paise", "kaam", "karo", "kar",
    "kiya", "diya", "liya", "dekh", "sun", "bol", "bolo", "ruko", "chup", "chalo", "band", "le",
    "de", "dunga", "dega", "sab", "kuch", "koi", "ek", "do", "teen", "poora", "saara", "wapas",
    "lay", "bhari", "vishay", "hard", "rada", "kalti", "scene", "sorted",
}


def _api_key() -> str:
    if k := os.environ.get("GEMINI_API_KEY"):
        return k
    env = ROOT / ".env"
    if env.is_file():
        for raw in env.read_text(encoding="utf-8").splitlines():
            if m := re.match(r"^\s*GEMINI_API_KEY\s*=\s*(.*?)\s*$", raw):
                if val := m.group(1).strip("'\""):
                    return val
    sys.exit("GEMINI_API_KEY not found in environment or .env")


def _call_gemini(prompt: str) -> str:
    key = _api_key()
    payload = {"contents": [{"parts": [{"text": prompt}]}]}
    err = ""
    for model in ("gemini-3.5-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite"):
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        try:
            resp = json.loads(urllib.request.urlopen(req, timeout=90).read())
            text = resp["candidates"][0]["content"]["parts"][0]["text"].strip()
            return re.sub(r"^```[a-z]*\n|\n```$", "", text).strip()
        except Exception as e:
            err += f"{model}: {e}; "
    raise RuntimeError(f"Gemini call failed: {err}")


def load_banks() -> dict:
    return tomllib.loads(BANKS_PATH.read_text(encoding="utf-8"))


def load_history() -> dict:
    if HISTORY_FILE.is_file():
        return json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
    return {"used": []}


def save_history(hist: dict) -> None:
    HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    HISTORY_FILE.write_text(json.dumps(hist, indent=2) + "\n", encoding="utf-8")


def pick_situation(banks: dict, hist: dict, only_id: str | None = None, category: str | None = None) -> dict:
    sits = banks["situations"]
    if only_id:
        for s in sits:
            if s["id"] == only_id:
                return s
        sys.exit(f"Unknown situation {only_id!r}")
    if category:
        sits = [s for s in sits if s.get("category") == category]
        if not sits:
            sys.exit(f"No situations found for category {category!r}")
    cutoff = (date.today() - timedelta(days=banks["rules"]["situation_cooldown_days"])).isoformat()
    recent = {u["situation"] for u in hist["used"] if u.get("date", "") >= cutoff}
    avail = [s for s in sits if s["id"] not in recent] or sits
    return random.choice(avail)


def pick_set(banks: dict, hist: dict) -> dict:
    sets = banks["sets"]
    cutoff = (date.today() - timedelta(days=banks["rules"]["set_cooldown_days"])).isoformat()
    recent = {u["set"] for u in hist["used"] if u.get("date", "") >= cutoff}
    avail = [s for s in sets if s["id"] not in recent] or sets
    return random.choice(avail)


def pick_cast(banks: dict, count: int = 3) -> tuple[dict, ...]:
    """Pick 2 or 3 distinct characters (run.py supports at most 3, third shares left side)."""
    lefts = [c for c in banks["cast"].values() if c["side"] == "left"]
    rights = [c for c in banks["cast"].values() if c["side"] == "right"]
    c_left = random.choice(lefts)
    c_right = random.choice(rights)
    if count <= 2:
        return (c_left, c_right)
    others = [c for c in banks["cast"].values() if c["header_id"] not in (c_left["header_id"], c_right["header_id"])]
    c_third = random.choice(others)
    return (c_left, c_right, c_third)


def _header_value(raw_text: str, key: str) -> str:
    m = re.search(rf"^#\s*{re.escape(key)}\s*:\s*(.+)$", raw_text, re.I | re.M)
    return m.group(1).strip() if m else ""


def lint_script(raw_text: str, banks: dict, chars: dict) -> list[str]:
    """Hard structural & brand-safety rules for original Vibekhor scripts."""
    rules = banks["rules"]
    errors: list[str] = []
    if "--- description" not in raw_text:
        return ["missing '--- description' section"]

    body, desc = raw_text.split("--- description", 1)
    tmp = ROOT / "work" / "_lint_tmp.txt"
    tmp.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_text(body.strip() + "\n", encoding="utf-8")
    try:
        parsed = main_run.parse_script(tmp, chars)
    except SystemExit as e:
        return [f"parse_script error: {e}"]
    finally:
        tmp.unlink(missing_ok=True)

    lines = parsed["lines"]
    speakers = {ln["speaker"] for ln in lines}
    if not (2 <= len(speakers) <= 3):
        errors.append(f"must have 2 or 3 speakers (got {len(speakers)})")

    if not parsed.get("hook_card"):
        errors.append("missing 'hook:' line")
    elif len(parsed["hook_card"].split()) > rules.get("max_hook_words", 6):
        errors.append(f"hook too long ({len(parsed['hook_card'].split())} words; max {rules.get('max_hook_words', 6)})")

    if not (rules["min_lines"] <= len(lines) <= rules["max_lines"]):
        errors.append(f"must have {rules['min_lines']}-{rules['max_lines']} spoken lines (got {len(lines)})")

    total_words = sum(len(ln["text"].split()) for ln in lines)
    if total_words > rules.get("max_words", 85):
        errors.append(f"too many words ({total_words}; max {rules.get('max_words', 85)})")

    max_first = rules.get("max_first_line_words", 5)
    if lines:
        first_wc = len(lines[0]["text"].split())
        if first_wc > max_first:
            errors.append(f"first spoken line has {first_wc} words (max {max_first}): {lines[0]['text']!r}")

    for idx, ln in enumerate(lines, 1):
        wc = len(ln["text"].split())
        if wc > rules["max_words_per_line"]:
            errors.append(f"line {idx} has {wc} words (max {rules['max_words_per_line']}): {ln['text']!r}")

    if sum(1 for ln in lines if ln["expression"] == "shocked") > 2:
        errors.append("at most 2 (shocked) lines allowed")

    has_cue = any(ln.get("stamp") or ln.get("ok") or ln.get("rewind") or ln.get("card") for ln in lines)
    if not has_cue:
        errors.append("must include at least one visual cue ([stamp: ...], [rewind], [card: ...], or [ok: ...])")

    all_words = [re.sub(r"[^a-z]", "", w.lower()) for ln in lines for w in ln["text"].split()]
    all_words = [w for w in all_words if w]
    hindi_ratio = sum(1 for w in all_words if w in HINDI_WORDS) / max(1, len(all_words))
    if hindi_ratio < rules["min_hindi_share"]:
        errors.append(f"not Hinglish enough ({hindi_ratio:.2f} < {rules['min_hindi_share']})")

    if re.search(r"[\u0900-\u097F]", body):
        errors.append("use Roman script only (no Devanagari)")

    cat = _header_value(body, "category").lower()
    if cat and cat not in VALID_CATEGORIES:
        errors.append(f"invalid # category: {cat!r} (must be house, tech, or fact)")
    if cat in ("tech", "fact"):
        src = _header_value(body, "source")
        if not re.match(r"^https?://\S+", src):
            errors.append(f"category {cat!r} requires a valid '# source: https://...' header")

    lowered = raw_text.lower()
    for term in rules.get("banned_terms", []):
        if re.search(rf"\b{re.escape(term.lower())}\b", lowered):
            errors.append(f"contains banned real-person/show term: {term!r}")

    tags = re.findall(r"#[A-Za-z0-9_]+", desc)
    if not (3 <= len(tags) <= 5):
        errors.append(f"description needs 3-5 hashtags (got {len(tags)})")
    if len(desc.strip().splitlines()) < 3:
        errors.append("description needs searchable title, recap/CTA, and hashtags")

    return errors


def judge_script(raw_text: str, situation: dict) -> tuple[int, str]:
    prompt = f"""You are a strict comedy editor filtering weak Hinglish Reel drafts (6-8 lines, ~20-28s).
Evaluate this draft for "{situation['title']}" (category: {situation.get('category', 'house')}):
---
{raw_text}
---
Check:
1. Hook & Opener: Is line 1 punchy (<=5 words) and does it pull the viewer into the conflict?
2. Character Voice:
   - Headshot OP: fast gamer terms (lobby, revive, GG), jumps in confidently & gets it wrong.
   - Sur Saab: soft, dramatic singer, turns things into emotion, hums original lines (never real songs).
   - Aura Anna: quick Pune slang (bhava, lay bhari, vishay hard), asks viewer's question, hypes.
   - Bhau: dry, deadpan senior Pune rapper, lands the real answer in 4-7 words.
   Personality must show in what they DO, not just tacked-on slang (max 1 catchphrase per character).
3. Structure & Ending: ONE clear problem, ONE sharp turn ([rewind] or reversal), and a varied closing (question, choice, or punchline).
4. Originality: Zero real-person names, real song titles, or real TV show references.

Reply ONLY in JSON: {{"score": <int 1-10>, "notes": "<short actionable fix if <7>"}}"""
    raw = _call_gemini(prompt)
    if m := re.search(r"\{.*\}", raw, re.S):
        d = json.loads(m.group(0))
        return int(d.get("score", 5)), str(d.get("notes", ""))
    return 5, "Could not parse judge output"


def write_one(
    situation: dict,
    bg_set: dict,
    cast_tuple: tuple[dict, ...],
    banks: dict,
    chars: dict,
    source_url: str = "",
) -> tuple[str, int]:
    c_left, c_right = cast_tuple[0], cast_tuple[1]
    cast_desc = "\n".join(
        f"- {c['name']} (header id `{c['header_id']}`): Voice: {c['voice']}. Job: {c['job']}. Never: {c['never']}."
        for c in cast_tuple
    )
    cat = situation.get("category", "house")
    allowed_tags = list(dict.fromkeys(situation["tags"] + ["#vibekhor", "#cartooncomedy", "#hinglishcomedy", "#desicomedy"]))
    src_header = f"# source: {source_url}\n" if source_url else ""
    ending_style = random.choice([
        "End with a funny viewer question.",
        "End with a two-option choice for comments.",
        "End on a dry 4-7 word Bhau punchline (no forced question).",
    ])
    base_prompt = f"""Write a tight, funny 6-8 line Hinglish comedy Reel script (Roman script only, NO Devanagari).

CATEGORY: {cat}
SITUATION: {situation['title']} — {situation['premise']}
SET: {bg_set['id']} ({bg_set['label']})
CAST (use EXACT names before the colon; 2 or 3 speakers only):
{cast_desc}

STRICT STRUCTURE & RULES:
1. Header lines at top:
# approved: false
# category: {cat}
# situation: {situation['id']}
{src_header}# left: {c_left['header_id']}
# right: {c_right['header_id']}
# set: {bg_set['id']}
hook: <3-5 WORD ALL CAPS HOOK>

2. Story Arc (6 to 8 spoken lines TOTAL):
   - Line 1 MUST be 5 words or fewer (hook right into the conflict).
   - Every other line: MAX 12 words per line.
   - At most 1 catchphrase per character; show personality through actions & reactions.
   - Include at least one visual cue (`[stamp: ...]`, `[rewind]`, `[card: ...]`, or `[ok: ...]`).
   - At most 2 `(shocked)` lines total.
   - {ending_style}
   - NEVER use any real celebrity/influencer names, real song titles, or real TV show names.

3. `--- description` block at the bottom:
   - Line 1: Searchable Hinglish title
   - Line 2: 1-line funny recap
   - Line 3: Share/comment trigger
   - Line 4: 3 to 5 hashtags strictly matching the reel (from: {' '.join(allowed_tags)})

Output ONLY the raw script text, no markdown fences."""

    feedback = ""
    best_text, best_score = "", 0
    for _ in range(1, 5):
        prompt = base_prompt + (f"\n\nFIX THESE ISSUES FROM PREVIOUS DRAFT:\n{feedback}" if feedback else "")
        raw = _call_gemini(prompt)
        errs = lint_script(raw, banks, chars)
        if errs:
            feedback = "Rule violations:\n- " + "\n- ".join(errs)
            continue
        score, notes = judge_script(raw, situation)
        if score > best_score:
            best_text, best_score = raw, score
        if score >= banks["rules"]["judge_min_score"]:
            return raw + "\n", score
        feedback = f"Judge scored {score}/10: {notes}"

    if best_text:
        return best_text + "\n", best_score
    raise RuntimeError(f"Failed to produce valid script after 4 attempts. Last feedback: {feedback}")


def _next_num() -> int:
    nums = []
    for d in (DRAFTS_DIR, SPOOFS_DIR):
        if d.is_dir():
            for p in d.glob("*.txt"):
                if m := re.match(r"^(\d+)-", p.name):
                    nums.append(int(m.group(1)))
    return max(nums, default=0) + 1


def approve_script(draft_path: Path) -> Path:
    if not draft_path.is_file():
        sys.exit(f"Not found: {draft_path}")
    text = draft_path.read_text(encoding="utf-8")
    if re.search(r"^#\s*approved\s*:", text, re.M):
        text = re.sub(r"^#\s*approved\s*:.*$", "# approved: true", text, flags=re.M)
    else:
        text = "# approved: true\n" + text
    SPOOFS_DIR.mkdir(parents=True, exist_ok=True)
    dest = SPOOFS_DIR / draft_path.name
    dest.write_text(text, encoding="utf-8")
    if draft_path.parent.resolve() == DRAFTS_DIR.resolve():
        draft_path.unlink()
    print(f"Approved -> {dest}")
    return dest


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--batch", type=int, default=0, help="Generate N drafts in scripts/drafts/")
    p.add_argument("--category", choices=VALID_CATEGORIES, help="Restrict situation to one category")
    p.add_argument("--situation", help="Specific situation id from tools/spoof_banks.toml")
    p.add_argument("--source", default="", help="Verified source URL (required for tech/fact)")
    p.add_argument("--approve", type=Path, help="Mark a draft approved and move it into scripts/spoofs/")
    args = p.parse_args()

    if args.approve:
        approve_script(args.approve)
        return

    banks = load_banks()
    hist = load_history()
    chars = main_run.characters()
    count = max(1, args.batch)

    DRAFTS_DIR.mkdir(parents=True, exist_ok=True)
    for _ in range(count):
        sit = pick_situation(banks, hist, only_id=args.situation, category=args.category)
        if sit.get("category") in ("tech", "fact") and not args.source:
            sys.exit(f"Category {sit['category']!r} requires --source <verified URL>")
        bg = pick_set(banks, hist)
        cast_t = pick_cast(banks, count=random.choice((2, 3)))
        text, score = write_one(sit, bg, cast_t, banks, chars, source_url=args.source)
        n = _next_num()
        out = DRAFTS_DIR / f"{n:03d}-{sit['id']}.txt"
        out.write_text(text, encoding="utf-8")
        hist["used"].append({"date": date.today().isoformat(), "situation": sit["id"], "category": sit.get("category"), "set": bg["id"], "file": out.name})
        save_history(hist)
        print(f"Draft saved (judge {score}/10, unapproved): {out}")


if __name__ == "__main__":
    main()
