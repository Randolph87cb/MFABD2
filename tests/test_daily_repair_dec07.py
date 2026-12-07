"""Native failures: isolate fields and bind navigation to current controls."""
import sys
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import chapter_collection as chapter
import daily_settlement as settlement
import season_activity as season
import settlement_batch as batch
import weekly_cabin as cabin
import test_chapter_collection as chapter_tests

FIXTURES = Path(__file__).parent / "fixtures/recognition"


def load(name):
    with Image.open(FIXTURES / name) as source:
        return source.convert("RGB")


class Dec07RecognitionTests(unittest.TestCase):
    def test_counts_in_different_scroll_positions_and_missing_field(self):
        image = load("settlement-count-padding-dec07.png")
        state, details = settlement.recognize_settlement_page(image)
        self.assertEqual(state, "daily")
        rows = batch.read_claims(image, details)
        self.assertEqual(rows["counts"], [0, 1, 1, 1])
        covered = image.copy()
        covered.paste("black", (1980, 772, 2050, 813))
        with self.assertRaisesRegex(ValueError, "content count missing.*末日之书"):
            batch.read_claims(covered, details)
        # Original bottom probe and later settled source have different row
        # positions; the earlier cross-day regression remains applicable too.
        earlier = load("settlement-count-thin-digit-2304x1296.png")
        self.assertEqual(batch.read_claims(earlier, settlement.recognize_settlement_page(earlier)[1])["counts"],
                         rows["counts"])

    def test_narrow_field_still_rejects_caption_uncertainty_and_duplicates(self):
        for text, score, count in (("1", .949, 1), ("奖励1", .999, 1), ("7", .999, 1),
                                   ("11", .999, 1), ("1", .999, 2)):
            with self.subTest(text=text, score=score, count=count), patch.object(
                    batch, "_entries", return_value=[(30, 30, text, score)] * count):
                with self.assertRaises(ValueError):
                    batch._content_count(Image.new("RGB", (100, 60)), [], (0, 0, 70, 40), "count")

    def test_season_badge_reread_ignores_artwork_but_requires_unique_full_badge(self):
        image = load("season-home-badge-noise-dec07.png")
        found, details = season.recognize_season_home(image, entry=True)
        self.assertTrue(found, details.get("error"))
        self.assertEqual(details["balances"], (192716, 122897159, 1238203))
        for box in ((1900, 810, 2120, 895), (1880, 975, 2150, 1035)):
            covered = image.copy()
            covered.paste("black", box)
            self.assertFalse(season.recognize_season_home(covered, entry=True)[0])
        for entries in ([(100, 100, "D-9", .949)], [(100, 100, "D-9", .999)] * 2,
                        [(100, 100, "D-9奖励", .999)]):
            with patch.object(season, "_entries", return_value=entries), \
                    patch.object(season, "_home_balance", return_value=re.fullmatch('0', '0')):
                self.assertFalse(season.recognize_season_home(image, entry=True)[0])

    def test_portal_tracks_pixel_camera_offset_and_hidden_control_stays_unavailable(self):
        image = load("chapter-field-portal-offset-dec07.png")
        state, details = chapter.recognize_chapter_page(image)
        self.assertEqual(state, "field")
        self.assertFalse(details["portal_hand"])
        self.assertEqual(details["portal_point"], (1010, 657))
        covered = image.copy()
        covered.paste("black", (928, 550, 1062, 750))
        state, details = chapter.recognize_chapter_page(covered)
        self.assertEqual(state, "field")
        self.assertFalse(details["ground_portal"])

    def test_cabin_text_anchors_house_icon_and_never_uses_wrong_page(self):
        for name in ("season-home-badge-noise-dec07.png", "cabin-entry-unchanged-home.png"):
            image = load(name)
            self.assertEqual(cabin.cabin_entry_point(image), (198, 183))
            for box in ((130, 210, 275, 260), (160, 145, 240, 215)):
                covered = image.copy()
                covered.paste("black", box)
                with self.assertRaises(RuntimeError):
                    cabin.cabin_entry_point(covered)
        wrong = load("cabin-entry-wrong-settlement-dec07.png")
        self.assertEqual(cabin.recognize_cabin_page(wrong)[0], "unknown")
        with self.assertRaises(RuntimeError):
            cabin.cabin_entry_point(wrong)


class Dec07TransitionTests(unittest.TestCase):
    def test_portal_source_network_wait_marks_loading_without_another_input(self):
        image = Image.new("RGB", (2304, 1296))
        def wait(hwnd, *, label, recognize, **kwargs):
            if label == "chapter-portal-source":
                with patch.object(chapter, "recognize_chapter_page", return_value=("unknown", {})), \
                        patch.object(chapter, "classify_state", return_value=("loading", {})):
                    found, details = recognize(image)
                self.assertFalse(found)
                self.assertTrue(details["network_loading"])
                # The shared polling loop extends its deadline for this flag;
                # stop this mock here to check no input was authorized.
                return False, image, details
            if label == "chapter-collection":
                details = dict(state="chapter_card", chapter_one_point=(320, 670))
            elif label.startswith("chapter-map-"):
                details = dict(state="map_ready")
            else:
                details = dict(state="field", scene="circle", portal_hand=False, ground_portal=False)
            return True, image, details
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(chapter, "find_game_window", return_value=123), \
                patch.object(chapter, "prepare_actionable_home", return_value=(True, image, "home")), \
                patch.object(chapter, "wait_for_recognition", side_effect=wait), \
                patch.object(chapter, "click_ratio_logged") as click, patch.object(chapter.time, "sleep"):
            root = Path(directory)
            ok, reason = chapter.run_chapter_absorb(dry_run=False, log_root=root / "logs", state_root=root / "state")
            self.assertFalse(ok)
            self.assertIn("chapter-portal-source", reason)
            self.assertEqual([call.kwargs["key"] for call in click.call_args_list],
                             ["chapter_collection_entry", "chapter_one", "chapter_map", "chapter_map_back"])
            self.assertFalse((root / "state").exists())

    def test_cabin_wrong_destination_does_not_retry_or_create_like_record(self):
        image = load("season-home-badge-noise-dec07.png")
        wrong = load("cabin-entry-wrong-settlement-dec07.png")
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(cabin, "find_game_window", return_value=123), \
                patch.object(cabin, "prepare_actionable_home", return_value=(True, image, "home")), \
                patch.object(cabin, "wait_for_recognition", return_value=(False, wrong, {})), \
                patch("reward_flow.safe_capture_client", return_value=wrong), \
                patch("reward_flow._recognize_actionable_home", return_value=(False, {})), \
                patch.object(cabin, "click_ratio_logged") as click:
            root = Path(directory)
            ok, reason = cabin.run_weekly_cabin(dry_run=False, log_root=root / "logs", state_root=root / "state")
            self.assertFalse(ok)
            self.assertIn("未确认自家小屋", reason)
            click.assert_called_once()
            self.assertEqual(click.call_args.args[2], (198 / 2304, 183 / 1296))
            self.assertFalse((root / "state").exists())

    def test_offset_portal_opens_once_and_missing_destination_never_casts(self):
        helper = chapter_tests.ChapterFlowTests()
        for fail in (None, "chapter-portal"):
            with tempfile.TemporaryDirectory() as directory:
                clicks = []
                (ok, reason), events, _ = helper.run_flow(
                    Path(directory), arrival_image=load("chapter-field-portal-offset-dec07.png"),
                    fail=fail, clicks=clicks)
                self.assertEqual(ok, fail is None, reason)
                self.assertIn(("chapter_visible_portal", (1010 / 2304, 657 / 1296)), clicks)
                self.assertEqual(events.count("chapter_visible_portal"), 1)
                self.assertEqual(events.count("chapter_cast_absorb_once"), int(fail is None))

    def test_unsettled_portal_source_observes_again_before_any_portal_input(self):
        helper = chapter_tests.ChapterFlowTests()
        for fail in (None, "chapter-portal-source"):
            with tempfile.TemporaryDirectory() as directory:
                (ok, reason), events, checks = helper.run_flow(
                    Path(directory), change=("chapter-field", dict(portal_hand=False, ground_portal=False)),
                    fail=fail)
                self.assertIn("chapter-portal-source", checks)
                self.assertEqual(ok, fail is None, reason)
                self.assertEqual(events.count("chapter_portal_hand"), int(fail is None))
                self.assertEqual(events.count("chapter_cast_absorb_once"), int(fail is None))


if __name__ == "__main__":
    unittest.main()
