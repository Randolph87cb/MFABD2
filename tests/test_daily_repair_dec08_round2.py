"""No-action completion requires current evidence, a full scan and home."""
import json
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import activity_rewards as activity

FIXTURES = Path(__file__).parent / "fixtures/recognition"


class InactiveExchangeTests(unittest.TestCase):
    def test_original_and_continued_run_prove_same_empty_pool_without_input(self):
        with Image.open(FIXTURES / "activity-exchange-exhausted-dec08.png") as source, \
                Image.open(FIXTURES / "activity-empty-no-refresh-continued.png") as current:
            logger = MagicMock()
            with patch.object(activity, "safe_capture_client", return_value=current) as capture, \
                    patch.object(activity.time, "sleep"), patch.object(activity, "click_ratio_logged") as click:
                verified, frame = activity._verify_inactive_exchange(1, source, logger=logger)
            self.assertTrue(verified)
            self.assertIs(frame, current)
            capture.assert_called_once()
            click.assert_not_called()
            self.assertEqual(logger.save_image.call_count, 2)
            self.assertTrue(logger.event.call_args.kwargs["verified"])
            self.assertFalse(logger.event.call_args.kwargs["input_sent"])
            # The adjacent activity source cannot inherit empty-pool evidence.
            with Image.open(FIXTURES / "activity-marked-exchange-source-2304x1296.png") as other, \
                    patch.object(activity, "safe_capture_client") as capture:
                self.assertFalse(activity._verify_inactive_exchange(1, other, logger=MagicMock())[0])
                capture.assert_not_called()

    def test_refresh_caption_and_fraction_must_both_remain_readable(self):
        with Image.open(FIXTURES / "activity-empty-no-refresh-continued.png") as image:
            for box in ((1765, 345, 1900, 405), (1624, 343, 1698, 408)):
                covered = image.copy()
                covered.paste("black", box)
                with self.subTest(box=box), patch.object(activity, "safe_capture_client") as capture:
                    self.assertFalse(activity._verify_inactive_exchange(1, covered, logger=MagicMock())[0])
                    capture.assert_not_called()

    def test_unknown_changed_or_available_resources_never_become_no_action(self):
        image = Image.new("RGB", (2304, 1296))
        controls = ({"page": ["活动"], "token_exchange": ["兑换1次"]},
                    {"anchors": {"token_refresh": [{"text": "即刻刷新"}]}})
        # The same zero fraction is insufficient without full field grammar,
        # confidence, page controls and matching detail identity in both frames.
        cases = (
            ([(0, 195), (0, 195)], ["0/1", "0/1"], [.99, .99], [True, True], ["Anniversary"] * 2, True),
            ([(0, 195), (1, 195)], ["0/1"], [.99], [True, True], ["Anniversary"], False),
            ([(0, 195)] * 2, ["0/1", "1/1"], [.99] * 2, [True] * 2, ["Anniversary"] * 2, False),
            ([(0, 195)], ["0/1"], [.949], [True], ["Anniversary"], False),
            ([(0, 195)], ["奖励0/1"], [.99], [True], ["Anniversary"], False),
            ([(0, 195)] * 2, ["0/1"], [.99], [True, False], ["Anniversary"], False),
            ([(0, 195)] * 2, ["0/1"] * 2, [.99] * 2, [True] * 2, ["Anniversary", "Other Event"], False),
        )
        for pools, fractions, scores, pages, identities, expected in cases:
            with self.subTest(pools=pools, fractions=fractions, scores=scores, pages=pages), ExitStack() as stack:
                stack.enter_context(patch.object(activity, "_exchange_remaining", side_effect=[(p, {}) for p in pools]))
                stack.enter_context(patch.object(activity, "recognize_activity_controls", return_value=controls))
                stack.enter_context(patch.object(activity, "_is_activity_page", side_effect=[(p, {}) for p in pages]))
                stack.enter_context(patch.object(activity, "recognize_reward_overlay_labels", return_value=(False, {})))
                stack.enter_context(patch.object(activity, "read_controls", side_effect=[
                    ({}, [{"text": t, "score": s}]) for t, s in zip(fractions, scores)]))
                stack.enter_context(patch.object(activity, "_read_texts_at", side_effect=[([t], {}) for t in identities]))
                stack.enter_context(patch.object(activity, "safe_capture_client", return_value=image))
                stack.enter_context(patch.object(activity.time, "sleep"))
                click = stack.enter_context(patch.object(activity, "click_ratio_logged"))
                self.assertEqual(activity._verify_inactive_exchange(1, image, logger=MagicMock())[0], expected)
                click.assert_not_called()

    def test_checked_card_cannot_hide_a_different_card_or_detail_animation(self):
        source = Image.new("RGB", (2304, 1296))
        detail = source.copy()
        detail.paste("white", (800, 340, 1800, 1000))
        self.assertTrue(activity._same_checked_activity_card(source, detail, .3))
        # A local card replacement is too small for the broad scrolling progress
        # detector. It must still invalidate the position's cached check.
        changed = source.copy()
        changed.paste("white", (410, 420, 580, 490))
        self.assertFalse(activity._same_checked_activity_card(source, changed, .3))
        self.assertFalse(activity._same_checked_activity_card(source, source.resize((1152, 648)), .3))


class InactiveActivityScanTests(unittest.TestCase):
    def run_scan(self, root, *, reward=False, verified=True, home=True, unknown=False, clipped=False):
        image = Image.new("RGB", (2304, 1296))
        first, second = {"center": (.26, .3)}, {"center": (.26, .5)}
        scans = [[first, second], [first, second], [first], [first]] if reward else [[first], [first]]
        if clipped:
            scans[-1] = [first, {"center": (.26, .75)}]
        kinds = ["token_exchange", "regular", "token_exchange"] if reward else ["token_exchange"]
        results = [(False, image, "deferred:活动兑换池剩余数量为 0")]
        if reward:
            results += [(True, image, "claimed"), results[0]]
        with ExitStack() as stack:
            for name, value in (("find_game_window", 1), ("safe_capture_client", image),
                                ("recognize_home_labels", (False, {})),
                                ("_click_marked_activity", (True, image, "selected")),
                                ("_activity_list_at_end", (True, {}))):
                stack.enter_context(patch.object(activity, name, return_value=value))
            stack.enter_context(patch.object(activity, "_is_activity_page", side_effect=(
                [(True, {}), (True, {}), (False, {})] if unknown else None), return_value=(True, {})))
            stack.enter_context(patch.object(activity, "find_red_exclamation_badges", side_effect=scans))
            stack.enter_context(patch.object(activity, "recognize_activity_kind", side_effect=[(kind, {}) for kind in kinds]))
            handler = stack.enter_context(patch.object(activity, "_handle_activity", side_effect=results))
            verify = stack.enter_context(patch.object(activity, "_verify_inactive_exchange",
                side_effect=[(value, image) for value in verified] if isinstance(verified, tuple) else None,
                return_value=(verified, image)))
            home_call = stack.enter_context(patch.object(activity, "return_to_home", return_value=(home, "home")))
            stack.enter_context(patch.object(activity, "MAX_ACTIVITY_SWIPES", 0))
            stack.enter_context(patch.object(activity, "_finish_at_home", side_effect=AssertionError("unaccounted generic badge bypass")))
            result = activity.run_activity_rewards(dry_run=False, log_root=root)
        return result, handler.call_count, verify.call_count, home_call.call_count

    def test_verified_no_action_finishes_only_after_full_scan_and_home_each_run(self):
        with tempfile.TemporaryDirectory() as temporary:
            for index in (1, 2):
                root = Path(temporary) / str(index)
                (ok, reason), handlers, checks, homes = self.run_scan(root)
                self.assertTrue(ok, reason)
                self.assertTrue(reason.startswith("skipped:"))
                self.assertEqual((handlers, checks, homes), (1, 1, 1))
                self.assertFalse((root / "failure.txt").exists())
                events = [json.loads(line) for line in (root / "events.jsonl").read_text(encoding="utf-8").splitlines()]
                self.assertTrue(any(e["action"] == "activity_inactive_scan_finished" and e["returned_home"] for e in events))

    def test_claimed_reward_invalidates_previous_no_action_proof(self):
        for outcomes in ((True, True), (True, False)):
            with self.subTest(outcomes=outcomes), tempfile.TemporaryDirectory() as temporary:
                (ok, reason), handlers, checks, homes = self.run_scan(Path(temporary), reward=True, verified=outcomes)
                self.assertEqual(ok, outcomes[-1], reason)
                self.assertEqual(reason.startswith("completed:"), outcomes[-1])
                self.assertEqual((handlers, checks, homes), (3, 2, 1))

    def test_unknown_or_clipped_card_or_failed_home_never_finishes_scan(self):
        for kwargs in (dict(unknown=True), dict(clipped=True), dict(home=False), dict(verified=False)):
            with self.subTest(kwargs=kwargs), tempfile.TemporaryDirectory() as temporary:
                (ok, reason), _, _, _ = self.run_scan(Path(temporary), **kwargs)
                self.assertFalse(ok, reason)
                self.assertTrue((Path(temporary) / "failure.txt").exists())


if __name__ == "__main__":
    unittest.main()
