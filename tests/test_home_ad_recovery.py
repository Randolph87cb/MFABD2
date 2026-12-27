from __future__ import annotations

import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image, ImageDraw, ImageFilter

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import daily_automation as daily
import reward_flow
from free_gacha import classify_state, _overlay_border_coverage
from game_text_recognition import LabelRecognitionSession, recognize_home_ad_labels

FIXTURES = Path(__file__).parent / "fixtures/recognition"


class HomeAdRecoveryTests(unittest.TestCase):
    def test_recorded_ad_wins_over_visible_home_menu_at_multiple_sizes(self):
        with Image.open(FIXTURES / "home-ad-visible-menu-20261126.png") as image:
            for size in (image.size, (1280, 720)):
                with self.subTest(size=size):
                    state, details = classify_state(image.resize(size))
                    self.assertEqual(state, "blocking_ad_overlay")
                    self.assertEqual(details["classification_rule"], "home_ad_suppression_control")

    def test_existing_home_and_adjacent_pages_do_not_become_ads(self):
        for name, expected in (("home-black-video-background.png", "real_home"),
                               ("home-bright-video-background.png", "real_home"),
                               ("quick-hunt-map.png", "quick_hunt_map"),
                               ("entry-home-signin-overlay-v2318.png", "blocking_ad_overlay"),
                               ("home-special-pass-overlay-3421x1927.png", "blocking_ad_overlay"),
                               ("home-promotion-transition-20261126.png", "unknown")):
            with self.subTest(name=name), Image.open(FIXTURES / name) as image:
                self.assertEqual(classify_state(image)[0], expected)

    def test_crop_rereads_when_full_frame_box_misses_control(self):
        with Image.open(FIXTURES / "home-ad-visible-menu-20261126.png") as image:
            session = LabelRecognitionSession(image)
            with patch.object(session, "recognize", return_value=({"suppression": []}, {}, None)):
                matched, details = recognize_home_ad_labels(image, session=session)
        self.assertTrue(matched)
        self.assertTrue(details["crop_reread"])

    def test_return_wait_clears_recorded_ad_and_verifies_fresh_home(self):
        with ExitStack() as stack:
            frames = [stack.enter_context(Image.open(FIXTURES / name)).convert("RGB") for name in (
                "home-promotion-transition-20261126.png", "home-ad-visible-menu-20261126.png",
                "home-black-video-background.png")]
            stack.enter_context(patch.object(reward_flow, "safe_capture_client", side_effect=frames))
            stack.enter_context(patch.object(reward_flow.time, "sleep"))
            click = stack.enter_context(patch.object(reward_flow, "click_ratio_logged"))
            logger = MagicMock()
            ok, image, details = reward_flow.wait_for_returned_home(123, logger=logger, label="return")
        self.assertTrue(ok)
        self.assertIs(image, frames[-1])
        self.assertEqual(details["state"], "real_home")
        click.assert_called_once_with(123, frames[1], reward_flow.CLICK_POINTS["dismiss_overlay"],
                                      key="dismiss_overlay", logger=logger)
        self.assertEqual([entry.kwargs["found"] for entry in logger.event.call_args_list],
                         [False, False, True])

    def test_return_wait_leaves_unknown_and_unverified_overlays_alone(self):
        for state, rule, clicks in (("unknown", None, 0),
                                    ("blocking_ad_overlay", "blocking_overlay_brightness", 0),
                                    ("blocking_ad_overlay", "home_ad_suppression_control", 2),
                                    ("loading", None, 0), ("network_timeout", None, 0)):
            with self.subTest(state=state, rule=rule), ExitStack() as stack:
                elapsed = [0.0]
                captures = []
                stack.enter_context(patch.object(reward_flow, "MAX_NON_DOWNLOAD_WAIT", 12))
                stack.enter_context(patch.object(reward_flow.time, "monotonic", side_effect=lambda: elapsed[0]))
                def sleep(seconds):
                    elapsed[0] += seconds
                stack.enter_context(patch.object(reward_flow.time, "sleep", side_effect=sleep))
                stack.enter_context(patch.object(reward_flow, "safe_capture_client",
                                                 side_effect=lambda *a, **k: captures.append(elapsed[0])))
                click = stack.enter_context(patch.object(reward_flow, "click_ratio_logged"))
                evidence = {"state": state, "state_details": {"classification_rule": rule}}
                ok, _, details = reward_flow.wait_for_returned_home(
                    123, logger=MagicMock(), label="return", timeout=6,
                    recognize=MagicMock(return_value=(False, evidence)))
                self.assertFalse(ok)
                self.assertEqual(details["state"], state)
                self.assertEqual(click.call_count, clicks)
                self.assertEqual(elapsed[0], {"loading": 12, "network_timeout": 0}.get(state, 6))
                self.assertLess(max(captures), 12)

    def test_return_wait_cannot_accept_home_read_after_hard_limit(self):
        with patch.object(reward_flow.time, "monotonic", side_effect=[0, 601, 601]), \
                patch.object(reward_flow, "safe_capture_client") as capture, \
                patch.object(reward_flow, "click_ratio_logged") as click:
            logger = MagicMock()
            ok, image, _ = reward_flow.wait_for_returned_home(
                123, logger=logger, label="return", recognize=MagicMock(return_value=(True, {"state": "real_home"})))
        self.assertFalse(ok)
        self.assertIs(image, capture.return_value)
        self.assertFalse(logger.event.call_args_list[0].kwargs["found"])
        self.assertEqual(logger.event.call_args.kwargs["action"], "wait_timeout")
        click.assert_not_called()

    def test_ad_artwork_without_suppression_control_is_not_text_evidence(self):
        with Image.open(FIXTURES / "home-ad-visible-menu-20261126.png") as source:
            image = source.convert("RGB")
        image.paste("black", (round(image.width * .60), round(image.height * .10),
                              round(image.width * .85), round(image.height * .30)))
        self.assertFalse(recognize_home_ad_labels(image, session=LabelRecognitionSession(image))[0])

    def test_dark_ad_border_is_recognized_without_suppression_text(self):
        with Image.open(FIXTURES / "home-ad-visible-menu-20261126.png") as source:
            image = source.convert("RGB")
        image.paste("black", (round(image.width * .60), round(image.height * .10),
                              round(image.width * .85), round(image.height * .30)))
        for size in (image.size, (1280, 720)):
            with self.subTest(size=size):
                state, details = classify_state(image.resize(size))
                self.assertEqual(state, "blocking_ad_overlay")
                self.assertEqual(details["classification_rule"], "blocking_overlay_brightness")

    def test_colour_border_still_requires_value_increase_and_sharp_edge(self):
        # Dark red is much brighter in HSV value than the dim surround,
        # while its grayscale luminance differs by less than 20.
        panel = Image.new("RGB", (384, 216), (18, 18, 18))
        ImageDraw.Draw(panel).rectangle((90, 56, 294, 172), fill=(80, 0, 0))
        self.assertGreaterEqual(min(_overlay_border_coverage(panel).values()), .55)
        self.assertLess(min(_overlay_border_coverage(panel.filter(ImageFilter.GaussianBlur(16))).values()), .55)
        # A saturation change at equal HSV value is insufficient.
        equal_value = Image.new("RGB", (384, 216), (30, 30, 30))
        ImageDraw.Draw(equal_value).rectangle((90, 56, 294, 172), fill=(0, 0, 30))
        self.assertLess(min(_overlay_border_coverage(equal_value).values()), .55)

    def test_wider_bands_do_not_turn_smooth_brightness_into_a_panel(self):
        panel = Image.new("RGB", (384, 216), (18, 18, 18))
        ImageDraw.Draw(panel).rectangle((90, 56, 294, 172), fill=(244, 244, 244))
        self.assertGreaterEqual(min(_overlay_border_coverage(panel).values()), .55)
        self.assertLess(min(_overlay_border_coverage(panel.filter(ImageFilter.GaussianBlur(16))).values()), .55)

    def recover(self, states, ticks=None):
        image = Image.new("RGB", (384, 216))
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            for name, result in (("recognize_cabin_navigation", ("unknown", {})),
                                 ("_confirm_pass_reward_page", (False, {})),
                                 ("recognize_activity_navigation", (False, {})),
                                 ("recognize_skin_draw_navigation", (False, {})),
                                 ("recognize_season_navigation", ("unknown", {})),
                                 ("recognize_return_home_control", (False, {})),
                                 ("recognize_entry_status", ("unknown", {}))):
                stack.enter_context(patch.object(daily, name, return_value=result))
            stack.enter_context(patch("open_game.find_game_window", return_value=123))
            stack.enter_context(patch.object(daily, "safe_capture_client", return_value=image))
            stack.enter_context(patch.object(daily, "classify_state", side_effect=[(s, {}) for s in states]))
            stack.enter_context(patch.object(daily.time, "sleep"))
            stack.enter_context(patch("builtins.print"))
            if ticks is not None:
                stack.enter_context(patch.object(daily.time, "monotonic", side_effect=ticks))
            click = stack.enter_context(patch.object(daily, "click_with_fixed_retry",
                                                    return_value=(True, "real_home", image, "closed")))
            ok, reason = daily.ensure_home(timeout=10, log_root=Path(directory))
            return ok, reason, [call.args[2] for call in click.call_args_list]

    def test_resume_observes_promotion_then_dismisses_only_recognized_ad(self):
        ok, reason, clicks = self.recover(["unknown", "gacha_animation", "blocking_ad_overlay", "real_home"])
        self.assertTrue(ok, reason)
        self.assertEqual(clicks, ["dismiss_overlay"])

    def test_alternating_unrecognized_artwork_cannot_extend_stall_deadline(self):
        # The timeout diagnostic checks the absolute limit after the loop exits.
        ok, reason, clicks = self.recover(["unknown", "gacha_animation", "unknown"], [0, 1, 2, 3, 11, 11])
        self.assertFalse(ok)
        self.assertIn("no progress", reason)
        self.assertEqual(clicks, [])


if __name__ == "__main__":
    unittest.main()
