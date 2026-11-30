"""Retained activity entry failure and source-gated navigation checks."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import activity_rewards as activity
import reward_flow as flow
from home_notifications import detect_home_reward_notification

FIXTURES = Path(__file__).parent / "fixtures/recognition"


class ActivityEntryRepairTests(unittest.TestCase):
    def test_reward_title_gate_accepts_cross_day_home_backgrounds(self):
        for name in ("home-bright-video-background.png", "home-black-video-background.png",
                     "business-entry-unchanged-home.png"):
            with self.subTest(name=name), Image.open(FIXTURES / name) as image:
                self.assertTrue(flow._recognize_actionable_home(image)[0])

    def test_activity_navigation_waits_through_network_without_retrying(self):
        image = Image.new("RGB", (100, 60))
        click = MagicMock()
        with patch.object(flow, "safe_capture_client", return_value=image), \
                patch.object(flow, "classify_state", return_value=("loading", {})), \
                patch.object(flow.time, "monotonic", side_effect=[0, 1000]), \
                patch.object(flow.time, "sleep"):
            ok, _, _ = activity.navigate_from_home(
                123, image, activity.HOME_ACTIVITY_POINT, key="home_activity_reentry",
                recognize=MagicMock(side_effect=[(False, {}), (True, {})]),
                label="reopened", logger=MagicMock(), timeout=1, click=click,
            )
        self.assertTrue(ok)
        click.assert_called_once()

    def test_unrecognized_page_stops_and_unchanged_home_has_two_click_limit(self):
        image = Image.new("RGB", (100, 60))
        for source in (False, True):
            with self.subTest(source=source), \
                    patch.object(flow, "safe_capture_client", return_value=image), \
                    patch.object(flow, "_recognize_actionable_home", return_value=(source, {})):
                click = MagicMock()
                wait = MagicMock(return_value=(False, image, {}))
                logger = MagicMock()
                ok, _, _ = activity.navigate_from_home(
                    123, image, activity.HOME_ACTIVITY_POINT, key="home_activity_reentry",
                    recognize=lambda _: (False, {}), label="reopened", logger=logger,
                    attempts=activity.MAX_ACTIVITY_ENTRY_CLICKS, click=click, wait=wait,
                )
                self.assertFalse(ok)
                self.assertEqual(click.call_count, 2 if source else 1)

    def test_retained_failure_is_actionable_home_not_activity(self):
        with Image.open(FIXTURES / "activity-reentry-unchanged-home-2304x1296.png") as image:
            self.assertFalse(activity.recognize_activity_navigation(image)[0])
            self.assertTrue(flow._recognize_actionable_home(image)[0])
            self.assertTrue(detect_home_reward_notification(image, "events")[0])
        for name in ("activity-index-20261130-2304x1296.png",
                     "activity-page-misclassified-overlay-2304x1296.png"):
            with self.subTest(name=name), Image.open(FIXTURES / name) as image:
                self.assertTrue(activity.recognize_activity_navigation(image)[0])
                covered = image.copy()
                covered.paste("black", (275, 0, 510, 105))
                self.assertFalse(activity.recognize_activity_navigation(covered)[0])

    def test_real_fresh_frame_controls_retry_or_late_success(self):
        for name, success, clicks in (
            ("activity-reentry-unchanged-home-2304x1296.png", True, 2),
            ("home-ad-visible-menu-20261126.png", False, 1),
            ("pass-task-claim-unchanged-2304x1296.png", False, 1),
            ("activity-index-20261130-2304x1296.png", True, 1),
        ):
            with self.subTest(name=name), Image.open(FIXTURES / name) as fresh:
                stale = Image.new("RGB", fresh.size)
                click = MagicMock()
                wait = MagicMock(side_effect=[(False, stale, {}), (True, fresh, {})])
                with patch.object(flow, "safe_capture_client", return_value=fresh):
                    ok, _, _ = activity.navigate_from_home(
                        123, stale, activity.HOME_ACTIVITY_POINT,
                        key="home_activity_reentry", recognize=activity._is_activity_page,
                        label="reopened", logger=MagicMock(),
                        attempts=activity.MAX_ACTIVITY_ENTRY_CLICKS, click=click, wait=wait,
                    )
                self.assertEqual((ok, click.call_count), (success, clicks))
                if clicks == 2:
                    self.assertIs(click.call_args.args[1], fresh)


if __name__ == "__main__":
    unittest.main()
