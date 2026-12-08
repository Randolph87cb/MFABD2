"""Clipped collection navigation and independent activity scans stay fail-closed."""
import json
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image, ImageEnhance

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import activity_rewards as activity
import weekly_lastnight as weekly
import test_weekly_lastnight as weekly_tests

FIXTURES = Path(__file__).parent / "fixtures/recognition"


class Dec08RepairTests(unittest.TestCase):
    def test_clipped_collection_is_navigation_only_and_needs_both_header_controls(self):
        with Image.open(FIXTURES / "lastnight-collection-clipped-dec08.png") as image:
            self.assertEqual(weekly.recognize_lastnight_page(image)[0], "collection_scroll")
            for box in ((280, 20, 550, 95), (1770, 25, 2100, 95), (175, 25, 240, 95)):
                covered = image.copy()
                covered.paste("black", box)
                self.assertEqual(weekly.recognize_lastnight_page(covered)[0], "unknown")
            self.assertEqual(weekly.recognize_lastnight_page(ImageEnhance.Brightness(image).enhance(.45))[0], "unknown")
        # Existing cross-day collection targets remain directly selectable.
        for suffix in ("", "-selected"):
            with Image.open(FIXTURES / f"lastnight-collection{suffix}-2304x1296.png") as image:
                self.assertEqual(weekly.recognize_lastnight_page(image)[0], "collection")

    def test_collection_scroll_is_bounded_and_unknown_never_grants_selection(self):
        harness = weekly_tests.LastNightTests()
        for path, success, scrolls in ((("collection_scroll",), True, 1),
                                       (("collection_scroll",) * 4, False, 3),
                                       (("collection_scroll", "unknown"), False, 1)):
            with self.subTest(path=path), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                # The real wait helper rejects unknown; mirror its contract here.
                failure = 1 if "unknown" in path else None
                (ok, reason), actions = harness.run_flow(root, collection_path=path, fail_at=failure)
                self.assertEqual(ok, success, reason)
                self.assertEqual(sum(key.startswith("lastnight_collection_scroll_") for key in actions), scrolls)
                self.assertEqual(actions.count("lastnight_start_once"), int(success))
                if not success:
                    self.assertFalse((root / "state").exists())

    def test_new_navigation_failure_can_retry_without_a_battle_intent(self):
        harness = weekly_tests.LastNightTests()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.assertFalse(harness.run_flow(root, fail_at=0)[0][0])
            self.assertFalse((root / "state").exists())
            (ok, reason), actions = harness.run_flow(root)
            self.assertTrue(ok, reason)
            self.assertEqual(actions.count("lastnight_start_once"), 1)

    def test_week_change_before_battle_has_no_intent_or_battle(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (ok, _), actions = weekly_tests.LastNightTests().run_flow(root, cross_at=5)
            self.assertFalse(ok)
            self.assertNotIn("lastnight_start_once", actions)
            self.assertFalse((root / "state").exists())

    def test_real_empty_pool_is_complete_numeric_field_and_never_consumes(self):
        with Image.open(FIXTURES / "activity-exchange-exhausted-dec08.png") as image:
            self.assertEqual(activity._exchange_remaining(image)[0], (0, 195))
            with patch.object(activity, "click_ratio_logged") as click:
                ok, _, reason = activity._handle_token_exchange(1, image, logger=MagicMock(), dry_run=False)
            self.assertFalse(ok)
            self.assertTrue(reason.startswith("deferred:"))
            click.assert_not_called()
            covered = image.copy()
            covered.paste("black", (1209, 364, 1521, 410))
            self.assertIsNone(activity._exchange_remaining(covered)[0])

    def test_remaining_rejects_low_confidence_partial_and_conflicting_fields(self):
        for text, score, expected in (("剩余数量：0/195", .99, (0, 195)),
                                      ("剩余数量：1/195", .99, (1, 195)),
                                      ("剩余数量：0/195", .949, None),
                                      ("奖励0/195", .99, None), ("0/195", .99, None),
                                      ("剩余数量：196/195", .99, None),
                                      ("剩余数量：0/195剩余数量：0/195", .99, None)):
            with self.subTest(text=text, score=score), patch.object(activity, "read_controls", return_value=(
                    {}, [{"text": text, "score": score}])):
                self.assertEqual(activity._exchange_remaining(Image.new("RGB", (2304, 1296)))[0], expected)

    def test_empty_pool_keeps_error_but_scans_sibling_and_rechecks_next_run(self):
        image = Image.new("RGB", (2304, 1296))
        first, second = {"center": (.26, .3)}, {"center": (.26, .5)}
        with tempfile.TemporaryDirectory() as temporary:
            for attempt in (1, 2):
                with ExitStack() as stack:
                    for name, value in (("find_game_window", 1), ("safe_capture_client", image),
                                        ("recognize_home_labels", (False, {})), ("_is_activity_page", (True, {})),
                                        ("_click_marked_activity", (True, image, "selected")),
                                        ("_activity_list_at_end", (True, {})),
                                        ("_activity_list_visual_progress", (False, {})),
                                        ("return_to_home", (True, "home"))):
                        stack.enter_context(patch.object(activity, name, return_value=value))
                    stack.enter_context(patch.object(activity, "find_red_exclamation_badges",
                        side_effect=[[first, second], [first, second], [first]]))
                    stack.enter_context(patch.object(activity, "recognize_activity_kind",
                        side_effect=[("token_exchange", {}), ("regular", {})]))
                    handler = stack.enter_context(patch.object(activity, "_handle_activity", side_effect=[
                        (False, image, "deferred:活动兑换池剩余数量为 0"), (True, image, "claimed")]))
                    ok, reason = activity.run_activity_rewards(dry_run=False, log_root=Path(temporary) / str(attempt))
                    self.assertFalse(ok)
                    self.assertIn("剩余数量为 0", reason)
                    self.assertEqual([call.args[0] for call in handler.call_args_list], ["token_exchange", "regular"])
                events = [json.loads(line) for line in (Path(temporary) / str(attempt) / "events.jsonl").read_text(encoding="utf-8").splitlines()]
                self.assertTrue(any(event["action"] == "activity_deferred_scan_finished" and event["returned_home"] for event in events))


if __name__ == "__main__":
    unittest.main()
