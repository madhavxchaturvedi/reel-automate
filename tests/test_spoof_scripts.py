from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import run as main_run
import make_spoof_script as ms
import daily_insta as di


VALID_HOUSE = """# approved: false
# category: house
# situation: house-ac-remote-war
# left: headshot_op
# right: bhau
# set: 10-living-room
hook: AC REMOTE KAHAN HAI
Headshot OP: Bhai AC 16 pe hai!
Aura Anna: Thand mein mera gala jam gaya bhava, kya scene hai!
Headshot OP (shocked): Bro FPS boost hota hai thande kamre mein! [stamp: FAKE LOGIC]
Aura Anna: Bhava, 16 degree se kaunsa lobby clutch hone wala hai? [rewind]
Bhau: Remote mere jeb mein hai. [card: SCENE SORTED]
Aura Anna: Vishay hard bhava, ab kaun jeeta comment karo!

--- description
AC remote war in the house | Hinglish comedy
Headshot OP ne gaming FPS ke naam pe room ko freezer bana diya.
Aapka kaunsa roommate AC 16 pe rakhta hai? Comment karo!
#housecomedy #roommates #hinglishcomedy #desicomedy #vibekhor
"""


def test_linter_accepts_valid_house_draft():
    banks = ms.load_banks()
    chars = main_run.characters()
    assert ms.lint_script(VALID_HOUSE, banks, chars) == []


def test_linter_rejects_long_opener_and_banned_terms():
    banks = ms.load_banks()
    chars = main_run.characters()
    bad = VALID_HOUSE.replace(
        "Headshot OP: Bhai AC 16 pe hai!",
        "Headshot OP: Bhai aaj toh Qazi ka AC bilkul freeze ho gaya!",
    )
    errs = ms.lint_script(bad, banks, chars)
    assert any("first spoken line" in e for e in errs)
    assert any("banned" in e for e in errs)


def test_linter_requires_source_for_tech_and_fact():
    banks = ms.load_banks()
    chars = main_run.characters()
    tech_no_src = VALID_HOUSE.replace("# category: house", "# category: tech")
    errs = ms.lint_script(tech_no_src, banks, chars)
    assert any("requires a valid '# source:" in e for e in errs)

    tech_with_src = tech_no_src.replace(
        "# category: tech",
        "# category: tech\n# source: https://support.apple.com/en-us/108384",
    )
    assert ms.lint_script(tech_with_src, banks, chars) == []


def test_linter_rejects_missing_description():
    banks = ms.load_banks()
    chars = main_run.characters()
    bad = "hook: TEST HOOK\nHeadshot OP: Hello bhai.\nBhau: Haan bhai.\n"
    errs = ms.lint_script(bad, banks, chars)
    assert any("missing '--- description'" in e for e in errs)


def test_daily_insta_blocks_unapproved_and_handles_partial_retry(tmp_path):
    f = tmp_path / "001-test.txt"
    f.write_text("# approved: false\nhook: HI\nHeadshot OP: Hello.\n", encoding="utf-8")
    assert not di._is_approved(f)
    f.write_text("# approved: true\nhook: HI\nHeadshot OP: Hello.\n", encoding="utf-8")
    assert di._is_approved(f)

    # Partial success: IG succeeded, YT failed -> must NOT be considered complete when YT is needed
    rec_ig_only = {"slug": "001-test", "ig_media_id": "123", "youtube_id": None}
    assert not di._is_complete(rec_ig_only, need_yt=True)
    assert di._is_complete(rec_ig_only, need_yt=False)

    rec_both = {"slug": "001-test", "ig_media_id": "123", "youtube_id": "abc"}
    assert di._is_complete(rec_both, need_yt=True)
