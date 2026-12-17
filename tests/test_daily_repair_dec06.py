"""Retained Dec 6 failures: isolated numbers, source-gated card retry, old intent."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import activity_rewards as activity
import daily_settlement as settlement
import settlement_arena as arena
import settlement_batch as batch

FIXTURES = Path(__file__).parent / "fixtures/recognition"


class RetainedRepairTests(unittest.TestCase):
    def test_thin_counts_survive_omitted_merged_and_uncertain_full_image_ocr(self):
        with Image.open(FIXTURES / "settlement-count-thin-digit-2304x1296.png") as image:
            state, details = settlement.recognize_settlement_page(image)
            self.assertEqual(state, "daily")
            original = batch.read_claims(image, details)
            self.assertEqual(original["counts"], [0, 1, 1, 1])
            for mode in ("omitted", "merged", "uncertain"):
                entries = []
                for x, y, text, score in details["texts"]:
                    if 1480 <= x <= 1555 and 530 <= y <= 630:
                        if mode == "omitted":
                            continue
                        text, score = ("派遣0", .999) if mode == "merged" else (text, .80)
                    entries.append((x, y, text, score))
                self.assertEqual(batch.read_claims(image, {**details, "texts": entries}), original)
            # A missing digit remains a failure even when old OCR text exists
            # elsewhere. Keep the full field grammar and .95 confidence.
            covered = image.copy()
            covered.paste("black", (1980, 530, 2050, 575))
            with self.assertRaisesRegex(ValueError, "content count missing.*末日之书.*roi"):
                batch.read_claims(covered, details)
            covered = image.copy()
            covered.paste("black", (300, 875, 940, 925))
            with self.assertRaisesRegex(ValueError, "assistant unlocked/unknown"):
                batch.read_claims(covered, details)

    def test_scaled_count_never_extracts_or_accepts_low_confidence_digits(self):
        image = Image.new("RGB", (100, 60))
        for text, score in (("1", .949), ("奖励1", .999), ("11", .999), ("7", .999)):
            with self.subTest(text=text, score=score), \
                    patch.object(batch, "_entries", return_value=[(10, 10, text, score)]):
                with self.assertRaisesRegex(ValueError, "content count missing"):
                    batch._content_count(image, [], (0, 0, 50, 40), "counter")

    def activity_source(self):
        before = Image.open(FIXTURES / "activity-marked-exchange-source-2304x1296.png").convert("RGB")
        current = Image.open(FIXTURES / "activity-marked-exchange-unchanged-2304x1296.png").convert("RGB")
        badge = activity._visible_activity_badges(activity.find_red_exclamation_badges(
            current, activity.ACTIVITY_LIST_BADGE_REGION))[0]
        identity, _ = activity._read_activity_card_identity(before, badge)
        details, _ = activity._read_texts_at(before, activity.ACTIVITY_DETAIL_IDENTITY_REGION)
        return before, current, badge, identity, details

    def test_real_unchanged_source_grants_current_title_target_only(self):
        before, current, badge, identity, details = self.activity_source()
        point = activity._unchanged_activity_target(before, current, badge, identity, details)
        self.assertIsNotNone(point)
        self.assertTrue(.168 <= point[0] <= .273)
        self.assertGreater(point[1], badge["center"][1])
        # Artwork OCR changes between frames; the complete card label and
        # unchanged details/list, rather than exact decorative text, prove it.
        self.assertNotEqual(identity, activity._read_activity_card_identity(current, badge)[0])
        for box in ((275, 0, 510, 105), (600, 825, 630, 860), (380, 895, 630, 935)):
            covered = current.copy()
            covered.paste("black", box)
            self.assertIsNone(activity._unchanged_activity_target(before, covered, badge, identity, details))
        self.assertIsNone(activity._unchanged_activity_target(
            before, current, badge, ["Another Event", "拼图活动"], details))
        with patch.object(activity, "_activity_detail_progressed", return_value=True):
            self.assertIsNone(activity._unchanged_activity_target(before, current, badge, identity, details))
        with patch.object(activity, "recognize_activity_kind", return_value=("unknown", {})):
            self.assertIsNone(activity._unchanged_activity_target(before, current, badge, identity, details))

    def test_retry_uses_final_observation_once_and_keeps_failure_if_ineffective(self):
        before, current, badge, _identity, _details = self.activity_source()
        for second_success in (False, True):
            with self.subTest(second_success=second_success), \
                    patch.object(activity, "click_ratio_logged") as click, \
                    patch.object(activity, "_wait_for_image", side_effect=[(False, current), (second_success, current)]):
                ok, _, _ = activity._click_marked_activity(123, before, badge, logger=MagicMock(), dry_run=False)
                self.assertEqual(ok, second_success)
                self.assertEqual(click.call_count, 2)
                self.assertIs(click.call_args.args[1], current)
                self.assertTrue(click.call_args.kwargs["foreground"])
        unknown = Image.new("RGB", before.size)
        with patch.object(activity, "click_ratio_logged") as click, \
                patch.object(activity, "_wait_for_image", return_value=(False, unknown)):
            self.assertFalse(activity._click_marked_activity(123, before, badge, logger=MagicMock(), dry_run=False)[0])
            click.assert_called_once()

    def test_exchange_card_cannot_succeed_on_different_regular_detail(self):
        image = Image.new("RGB", (100, 60))
        with patch.object(activity, "_read_activity_card_identity", return_value=(["Event Name", "活动兑换所"], {})), \
                patch.object(activity, "_read_texts_at", side_effect=[(["Old detail"], {}), (["New daily task"], {})]), \
                patch.object(activity, "_is_activity_page", return_value=(True, {})), \
                patch.object(activity, "recognize_activity_kind", return_value=("regular", {})), \
                patch.object(activity, "click_ratio_logged"), \
                patch.object(activity, "_unchanged_activity_target", return_value=None), \
                patch.object(activity, "_wait_for_image", side_effect=lambda *args, **kw: (kw["predicate"](image), image)):
            self.assertFalse(activity._click_marked_activity(
                123, image, {"center": (.2, .3)}, logger=MagicMock(), dry_run=False)[0])

    def test_activity_network_loading_stops_at_ten_minutes_without_extra_input(self):
        image = Image.new("RGB", (100, 60))
        clock = [0.0]
        def capture(*args, **kwargs):
            clock[0] += 100
            return image
        predicate = MagicMock(return_value=False)
        logger = MagicMock()
        with patch.object(activity, "safe_capture_client", side_effect=capture), \
                patch.object(activity, "classify_state", return_value=("loading", {})), \
                patch.object(activity.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(activity.time, "sleep"), patch.object(activity, "click_ratio_logged") as click:
            self.assertFalse(activity._wait_for_image(
                123, logger=logger, label="network", predicate=predicate, timeout=1)[0])
            self.assertEqual(clock[0], 600)
            self.assertEqual(logger.event.call_args.kwargs["action"], "wait_timeout")
            click.assert_not_called()

    def test_exhausted_exchange_pool_does_not_open_confirmation(self):
        image = Image.new("RGB", (100, 60))
        with patch.object(activity, "_exchange_remaining", return_value=((0, 195), {})), \
                patch.object(activity, "click_ratio_logged") as click:
            ok, _, reason = activity._handle_token_exchange(123, image, logger=MagicMock(), dry_run=False)
        self.assertFalse(ok)
        self.assertIn("剩余数量为 0", reason)
        click.assert_not_called()

    def test_same_game_day_pending_arena_is_readonly_before_window_lookup(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = root / "journal"
            state.mkdir()
            path = state / "2026-12-05.json"
            source = root / "old-source.png"
            content = json.dumps(dict(version=1, game_day="2026-12-05", status="action_pending",
                                      source=str(source),
                                      reserved_at="2026-12-05T12:13:17+08:00"))
            path.write_text(content, encoding="utf-8")
            with patch.object(arena, "STATE_ROOT", state), \
                    patch.object(arena, "game_day_key", return_value="2026-12-05"), \
                    patch.object(arena, "find_game_window") as window, patch.object(arena, "_click") as click:
                ok, reason = arena.run_settlement_arena(dry_run=False, log_root=root / "logs")
                Image.new("RGB", (10, 10)).save(source)
                retry_ok, with_source = arena.run_settlement_arena(dry_run=False, log_root=root / "retry")
            self.assertFalse(ok)
            self.assertFalse(retry_ok)
            self.assertIn("current_day=2026-12-05", reason)
            self.assertEqual(reason, with_source + f"; missing_source_file={source}")
            self.assertIn("day=2026-12-05", reason)
            self.assertIn("missing_evidence=['result', 'post', 'home_screenshot']", reason)
            self.assertIn(str(path), reason)
            self.assertEqual(path.read_text(encoding="utf-8"), content)
            window.assert_not_called()
            click.assert_not_called()


if __name__ == "__main__":
    unittest.main()
