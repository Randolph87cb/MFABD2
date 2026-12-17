"""Complete detail identity after settlement, without reading names from the list."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import activity_rewards as activity

FIXTURES = Path(__file__).parent / "fixtures/recognition"
AFTER_REWARD = "activity-exchange-selected-after-reward-2304x1296.png"


class ActivityDetailIdentityTests(unittest.TestCase):
    def select_same_detail(self, image, badge):
        def observe(*args, **kwargs):
            return kwargs["predicate"](image), image
        logger = MagicMock()
        with patch.object(activity, "click_ratio_logged") as click, \
                patch.object(activity, "_wait_for_image", side_effect=observe), \
                patch.object(activity, "_unchanged_activity_target", return_value=None) as retry:
            ok, _, reason = activity._click_marked_activity(
                123, image, badge, logger=logger, dry_run=False)
        selection = next(call.kwargs for call in logger.event.call_args_list
                         if call.kwargs.get("action") == "recognize_activity_selection")
        return ok, reason, click, retry, selection

    def test_same_selected_exchange_continues_after_reward_across_events_and_sizes(self):
        # Both the current post-exchange reset and the older Bingo board must
        # work without inventing a detail change or retrying a selected card.
        for name in (AFTER_REWARD, "activity-bingo-exchange-unchanged-2304x1296.png"):
            with Image.open(FIXTURES / name) as source:
                badge = activity._visible_activity_badges(activity.find_red_exclamation_badges(
                    source, activity.ACTIVITY_LIST_BADGE_REGION))[0]
                for size in (source.size, (1920, 1080)):
                    with self.subTest(name=name, size=size):
                        image = source.resize(size)
                        # Reuse the normalized, observed native badge. This
                        # checks detail OCR at scale, not resized badge art.
                        ok, reason, click, retry, selection = self.select_same_detail(image, badge)
                        self.assertTrue(ok, reason)
                        self.assertTrue(selection["same_activity"])
                        self.assertFalse(selection["detail_progressed"])
                        self.assertEqual(selection["kind"], "token_exchange")
                        click.assert_called_once()
                        retry.assert_not_called()

    def test_card_list_cannot_supply_missing_detail_identity(self):
        with Image.open(FIXTURES / AFTER_REWARD) as source:
            image = source.convert("RGB")
        badge = activity._visible_activity_badges(activity.find_red_exclamation_badges(
            image, activity.ACTIVITY_LIST_BADGE_REGION))[0]
        covered = image.copy()
        covered.paste("black", (660, 317, 1230, 870))
        # The marked Anniversary card and both exchange controls remain visible.
        self.assertEqual(activity.recognize_activity_kind(covered)[0], "token_exchange")
        self.assertEqual(activity._read_activity_card_identity(image, badge)[0],
                         activity._read_activity_card_identity(covered, badge)[0])
        ok, _, click, _, selection = self.select_same_detail(covered, badge)
        self.assertFalse(ok)
        self.assertFalse(selection["identity_matched"])
        self.assertFalse(selection["same_activity"])
        click.assert_called_once()

    def test_unselected_card_and_wrong_detail_type_do_not_authorize_continuation(self):
        with Image.open(FIXTURES / "activity-marked-exchange-unchanged-2304x1296.png") as image:
            badge = activity._visible_activity_badges(activity.find_red_exclamation_badges(
                image, activity.ACTIVITY_LIST_BADGE_REGION))[0]
            ok, _, click, _, selection = self.select_same_detail(image, badge)
        self.assertFalse(ok)
        self.assertEqual(selection["expected_kind"], "token_exchange")
        self.assertEqual(selection["kind"], "regular")
        self.assertFalse(selection["identity_matched"])
        click.assert_called_once()

    def test_selected_empty_pool_does_not_authorize_the_visible_batch_button(self):
        with Image.open(FIXTURES / AFTER_REWARD) as image, patch.object(activity, "_click_ratio_logged") as click:
            self.assertEqual(activity._exchange_remaining(image)[0], (0, 195))
            ok, _, reason = activity._handle_activity("token_exchange", 123, image, logger=MagicMock(), dry_run=True)
            self.assertFalse(ok)
            self.assertTrue(reason.startswith("deferred:"))
            click.assert_not_called()

    def test_old_unsettled_exchange_is_saved_from_original_board_without_input(self):
        with Image.open(FIXTURES / "activity-exchange-available.png") as image, \
                tempfile.TemporaryDirectory() as folder, \
                patch.object(activity, "EXCHANGE_STATE_ROOT", Path(folder)), \
                patch.object(activity, "click_ratio_logged") as click:
            logger = activity.RunLogger(Path(folder) / "log")
            scaled = image.resize((1600, 900))
            self.assertTrue(activity._same_exchange_board(image, scaled))
            self.assertFalse(activity._handle_token_exchange(123, scaled, logger=logger, dry_run=False)[0])
            path, record = activity._pending_exchange()
            self.assertTrue(path.is_file())
            self.assertEqual((record["game_day"], record["balance"], record["count"]), ("2026-12-17", 595, 95))
            self.assertNotIn("reward", record)
            self.assertFalse(activity._handle_token_exchange(123, image, logger=logger, dry_run=False)[0])
            click.assert_not_called()

    def test_next_exchange_uses_current_balance_and_ocr_button_after_selection(self):
        with Image.open(FIXTURES / "activity-exchange-available.png") as image:
            self.assertEqual(activity._exchange_remaining(image)[0], (100, 195))
            badge = activity._visible_activity_badges(activity.find_red_exclamation_badges(
                image, activity.ACTIVITY_LIST_BADGE_REGION))[0]
            self.assertTrue(self.select_same_detail(image, badge)[0])
            logger = MagicMock()
            # Exercise real dispatch/resource/control recognition. Dry run is
            # intentional: this cannot confirm a live exchange or spend tokens.
            with patch.object(activity, "_click_ratio_logged") as click, \
                    patch.object(activity, "_wait_for_image") as wait:
                ok, _, _ = activity._handle_activity(
                    "token_exchange", 123, image, logger=logger, dry_run=True)
            self.assertTrue(ok)
            click.assert_called_once()
            self.assertEqual(click.call_args.kwargs["key"], "activity_token_exchange_batch")
            targets = [call.kwargs for call in logger.event.call_args_list
                       if call.kwargs.get("action") == "ocr_action_target"]
            self.assertEqual(targets[0]["text"], "兑换95次")
            self.assertEqual(click.call_args.args[2], targets[0]["point"])
            wait.assert_not_called()


if __name__ == "__main__":
    unittest.main()
