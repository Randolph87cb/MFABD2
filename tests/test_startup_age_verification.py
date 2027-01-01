from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import daily_automation as daily
from daily_supervisor import completion_report, latest_summary


FIXTURES = Path(__file__).parent / "fixtures" / "recognition"


class StartupAgeVerificationTests(unittest.TestCase):
    def setUp(self) -> None:
        with Image.open(FIXTURES / "startup-age-verification.png") as image:
            self.verification = image.convert("RGB")

    def test_foreground_verification_takes_priority_over_startup_text(self) -> None:
        state, details = daily.recognize_entry_status(self.verification)
        self.assertEqual(state, "age_verification_required")
        self.assertEqual(details["verification"]["texts"]["confirm"], ["确认"])

        for box in ((535, 198, 617, 227), (506, 307, 639, 332), (548, 427, 599, 451)):
            with self.subTest(box=box):
                incomplete = self.verification.copy()
                incomplete.paste((40, 45, 54), box)
                self.assertIn(daily.recognize_entry_status(incomplete)[0], {"startup_waiting", "unknown"})

    def test_download_to_age_verification_records_start_failure_without_input(self) -> None:
        with Image.open(FIXTURES / "entry-downloading-v2318-2048x1128.png") as image:
            download = image.convert("RGB")
        splash = Image.new("RGB", (2000, 1000), "white")
        ImageDraw.Draw(splash).rectangle((800, 250, 1000, 750), fill="black")
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(daily.os, "chdir"),
            patch.object(daily, "DesktopActivityGuard"),
            patch.object(daily, "wait_for_network", return_value=True),
            patch.object(daily, "find_game_window", return_value=None),
            patch.object(daily, "open_game", return_value=123),
            patch.object(daily, "mute_game_audio", return_value=True),
            patch.object(daily.time, "sleep"),
            patch.object(daily, "safe_capture_client", side_effect=[download, splash, self.verification]),
            patch.object(daily, "_click_logged_ratio") as click,
            patch.object(daily, "click_with_fixed_retry") as click_retry,
            patch("builtins.print"),
        ):
            root = Path(temporary)
            self.assertEqual(daily.run_daily(project_root=root, force=False, network_timeout=1), 2)
            summary_path = latest_summary(root)
            summary = json.loads(summary_path.read_text(encoding="utf-8"))
            report = completion_report(root)
            start_log = next(summary_path.parent.glob("*/01-enter-game"))
            events = [json.loads(line) for line in (start_log / "events.jsonl").read_text(encoding="utf-8").splitlines()]
            observations = [event for event in events if event["action"] == "classify"]
            self.assertTrue((start_log / "failure.txt").is_file())
            self.assertTrue(Path(observations[-1]["screenshot"]).is_file())
        self.assertTrue(summary["age_verification_required"])
        self.assertEqual(set(summary["failures"]), {"start"})
        self.assertEqual(report["statuses"]["quick_hunt"], "pending")
        self.assertEqual(report["receipt_blocked"], [])
        self.assertEqual([event["entry_state"] for event in observations],
                         ["download_waiting", "unknown", "age_verification_required"])
        click.assert_not_called()
        click_retry.assert_not_called()

    def test_promotion_to_age_verification_does_not_confirm_startup_progress(self) -> None:
        with Image.open(FIXTURES / "startup-pickup-promotion-2304x1296.png") as image:
            promotion = image.convert("RGB")

        def verify_navigation(_hwnd, _image, _key, *, verify, **_kwargs):
            verify("loading", self.verification)
            self.fail("the age modal must interrupt transition observation")

        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(daily, "find_game_window", return_value=None),
            patch.object(daily, "open_game", return_value=123),
            patch.object(daily, "mute_game_audio", return_value=True),
            patch.object(daily, "safe_capture_client", return_value=promotion),
            patch.object(daily, "click_with_fixed_retry", side_effect=verify_navigation) as click,
            patch("builtins.print"),
        ):
            root = Path(temporary)
            with self.assertRaises(daily.AgeVerificationRequired):
                daily.enter_game_logged(timeout=240, log_root=root)
            self.assertTrue((root / "age-verification.png").is_file())
        click.assert_called_once()

    def test_home_recovery_stops_before_return_controls_on_age_verification(self) -> None:
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch("open_game.find_game_window", return_value=123),
            patch.object(daily, "safe_capture_client", return_value=self.verification),
            patch.object(daily, "recognize_settlement_page") as settlement,
            patch.object(daily, "click_with_fixed_retry") as click,
            patch("builtins.print"),
        ):
            root = Path(temporary)
            with self.assertRaises(daily.AgeVerificationRequired):
                daily.ensure_home(timeout=120, log_root=root)
            self.assertTrue((root / "age-verification.png").is_file())
            self.assertTrue((root / "failure.txt").is_file())
        settlement.assert_not_called()
        click.assert_not_called()

    def test_age_verification_in_final_navigation_frame_is_preserved(self) -> None:
        with Image.open(FIXTURES / "entry-home-signin-overlay-v2318.png") as image:
            overlay = image.convert("RGB")
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch("open_game.find_game_window", return_value=123),
            patch.object(daily, "safe_capture_client", return_value=overlay),
            patch.object(daily, "click_with_fixed_retry", return_value=(
                False, "unknown", self.verification, "overlay no longer visible",
            )) as click,
            patch("builtins.print"),
        ):
            root = Path(temporary)
            with self.assertRaises(daily.AgeVerificationRequired):
                daily.ensure_home(timeout=120, log_root=root)
            self.assertTrue((root / "age-verification.png").is_file())
        click.assert_called_once()
        self.assertEqual(click.call_args.args[2], "dismiss_overlay")
