"""Offline recovery and navigation from a clipped cartridge collection."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import daily_automation as daily
import game_text_recognition as recognition
import weekly_lastnight as weekly


FIXTURES = Path(__file__).parent / "fixtures/recognition"


class CollectionRecoveryTests(unittest.TestCase):
    def test_clipped_collection_returns_home_but_field_bar_is_not_a_collection(self):
        with Image.open(FIXTURES / "arena-cartridge-bar-gameplay-selected-annotated-2048x1200.png") as bar:
            self.assertEqual(daily.classify_state(bar)[0], "arena_cartridge_bar")
        with (Image.open(FIXTURES / "lastnight-collection-clipped-dec08.png") as clipped,
              Image.open(FIXTURES / "lastnight-home-2304x1296.png") as home,
              tempfile.TemporaryDirectory() as temp,
              patch("open_game.find_game_window", return_value=1),
              patch.object(daily, "safe_capture_client", side_effect=[clipped, home]),
              patch.object(daily, "recognize_settlement_page", return_value=("unknown", {})),
              patch.object(daily, "_confirm_pass_reward_page", return_value=(False, {})),
              patch.object(daily, "recognize_activity_navigation", return_value=(False, {})),
              patch.object(daily, "click_with_fixed_retry", return_value=(True, "loading", home, "")) as click):
            ok, reason = daily.ensure_home(timeout=60, log_root=Path(temp))
            self.assertTrue(ok, reason)
            click.assert_called_once()
            self.assertEqual(click.call_args.args[2], "result_back")
            self.assertFalse(click.call_args.kwargs["verify"]("arena_cartridge_bar", clipped))

    def test_missing_header_is_reread_and_covered_controls_never_authorize_back(self):
        session = MagicMock()
        session.recognize.side_effect = lambda groups: (
            {"title": [], "battle_rewards": ["?查看战场奖励"], "gameplay_cards": []},
            {"title": [], "battle_rewards": ["查看战场奖励"], "gameplay_cards": []}, None)
        with Image.open(FIXTURES / "chapter-collection-top.png") as image:
            self.assertTrue(recognition.recognize_arena_cartridge_labels(image, session=session)[1]["ready"])
            for box in ((270, 15, 560, 105), (175, 25, 240, 95)):
                covered = image.copy()
                covered.paste("black", box)
                self.assertFalse(recognition.recognize_arena_cartridge_labels(covered, session=session)[1]["ready"])
            self.assertEqual(weekly.recognize_lastnight_page(image)[0], "collection_scroll")
            image.paste("black", (2255, 1150, 2280, 1260))
            self.assertEqual(weekly.recognize_lastnight_page(image)[0], "unknown")

    def test_battle_row_follows_scroll_but_missing_captions_do_not_grant_another_scroll(self):
        with (Image.open(FIXTURES / "lastnight-collection-2304x1296.png") as source,
              Image.open(FIXTURES / "lastnight-collection-clipped-dec08.png") as clipped):
            # Keep the header and lower track fixed and move only the list.
            for offset in (420, 710):
                frame = clipped.copy()
                frame.paste("black", (0, 140, 2220, 1296))
                frame.paste(source.crop((0, 140, 2220, 1296 - offset)), (0, 140 + offset))
                state, details = weekly.recognize_lastnight_page(frame)
                self.assertEqual(state, "collection", details)
                x, y = details["point"]
                self.assertAlmostEqual(x, 1332, delta=5)
                self.assertAlmostEqual(y, 352 + offset, delta=5)

            for box in ((1230, 478, 1430, 516), (1230, 450, 1430, 478), (1560, 478, 1770, 516)):
                covered = frame.copy()
                left, top, right, bottom = box
                covered.paste("black", (left, top + offset, right, bottom + offset))
                state, details = weekly.recognize_lastnight_page(covered)
                self.assertEqual(state, "unknown", details)
                self.assertNotIn("point", details)

    def test_scroll_uses_track_and_waits_for_stationary_cards_before_selection(self):
        with (Image.open(FIXTURES / "lastnight-collection-clipped-dec08.png") as clipped,
              Image.open(FIXTURES / "lastnight-collection-selected-2304x1296.png") as moving,
              Image.open(FIXTURES / "lastnight-collection-2304x1296.png") as settled,
              tempfile.TemporaryDirectory() as temp):
            root = Path(temp)
            frames = iter([clipped, moving, settled, settled])
            readings = {frame.filename: weekly.recognize_lastnight_page(frame)
                        for frame in (clipped, moving, settled)}
            observed = []

            def wait(*args, label, recognize, **kwargs):
                if label == "lastnight-spawn":
                    return False, settled, {}
                for frame in frames:
                    found, details = recognize(frame)
                    observed.append(found)
                    if found:
                        return True, frame, details
                self.fail("no verified destination")

            with (patch.object(weekly, "find_game_window", return_value=1),
                  patch.object(weekly, "prepare_actionable_home", return_value=(True, clipped, "")),
                  patch.object(weekly, "recognize_lastnight_page", side_effect=lambda frame: readings[frame.filename]),
                  patch.object(weekly, "click_ratio_logged") as click,
                  patch.object(weekly, "swipe_ratio_logged") as swipe,
                  patch.object(weekly, "wait_for_recognition", side_effect=wait),
                  patch.object(weekly.time, "sleep")):
                ok, reason = weekly.run_weekly_lastnight(dry_run=False, log_root=root / "log", state_root=root / "state")
            self.assertFalse(ok)
            self.assertIn("lastnight-spawn", reason)
            self.assertEqual(observed, [True, False, False, True])
            swipe.assert_not_called()
            self.assertEqual([c.kwargs["key"] for c in click.call_args_list],
                             ["lastnight_open_collection", "lastnight_collection_scroll_1", "lastnight_select_cartridge"])
            self.assertEqual(click.call_args_list[1].args[2], (2268 / 2304, 1210 / 1296))
            self.assertIs(click.call_args.args[1], settled)
            self.assertFalse((root / "state").exists())
